"""CLI and end-to-end orchestration pipeline for the Zod Coding Task Factory."""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_BASE_COMMIT,
    DEFAULT_BASE_REF,
    DEFAULT_DOCKER_IMAGE,
    FactoryConfig,
    LLMConfig,
)
from .docker_sandbox import (
    DockerUnavailableError,
    ensure_base_image,
    verify_and_mutate_in_docker,
    verify_source_patch_in_docker,
)
from .generator import (
    GeneratedTaskDraft,
    apply_edits_in_memory,
    generate_spec_and_source,
    generate_tests_for_spec,
    refine_instruction_from_verified_source,
    repair_source_edits,
    repair_task_draft,
)
from .git_utils import resolve_commit, verify_clean_base
from .harbor_packager import write_harbor_task_package
from .harbor_runner import validate_task_with_harbor
from .llm import LLMClient, LLMError, LLMTelemetry
from .planner import PlannedTaskIdea, plan_single_task
from .repo_analyzer import analyze_repository


def _subsystem_retry_order(subsystems: list[Any], preferred_index: int) -> list[Any]:
    return subsystems[preferred_index:] + subsystems[:preferred_index]


def run_factory(config: FactoryConfig) -> dict[str, Any]:
    """Execute the full automated pipeline: verify base -> analyze -> plan -> generate/verify/repair -> package -> Harbor."""
    started = time.perf_counter()
    base_commit = resolve_commit(config.repo_dir, config.base_ref)
    verify_clean_base(config.repo_dir, base_commit, strict_clean=config.strict_clean)

    print(f"[1/6] Verified clean base repository at {config.base_ref} ({base_commit})")
    profile = analyze_repository(
        config.repo_dir,
        base_commit,
        p2p_sample_size=config.p2p_sample_size,
    )
    print(
        f"[2/6] Indexed {len(profile.source_files)} source files, "
        f"{len(profile.pass_to_pass_tests)} P2P tests, "
        f"{len(profile.upstream_after_base)} upstream commits after {config.base_ref}"
    )

    ensure_base_image(
        docker_image=config.docker_image,
        repo_url=config.repo_url,
        base_commit=base_commit,
    )
    print(f"[3/6] Docker verification image ready: {config.docker_image}")

    telemetry = LLMTelemetry()
    client = LLMClient(config.llm, telemetry=telemetry)

    config.output_dir.mkdir(parents=True, exist_ok=True)
    config.evidence_dir.mkdir(parents=True, exist_ok=True)
    harbor_runs_dir = config.evidence_dir / "harbor_runs"

    accepted_ideas: list[PlannedTaskIdea] = []
    task_records: list[dict[str, Any]] = []
    task_failures: list[dict[str, Any]] = []
    jsonl_lines: list[str] = []

    def _flush_reports() -> dict[str, Any]:
        rep = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "repository": config.repo_url,
            "base_ref": config.base_ref,
            "base_commit": base_commit,
            "harbor_version": "0.25.x",
            "elapsed_sec": round(time.perf_counter() - started, 2),
            "llm_telemetry": telemetry.summary(),
            "suite_summary": {
                "tasks_requested": config.task_count,
                "tasks_generated": len(task_records),
                "tasks_failed": len(task_failures),
                "sandbox_verified": sum(1 for r in task_records if r["sandbox"]["f2p_post_passed"] and r["sandbox"]["p2p_passed"]),
                "harbor_validated": sum(1 for r in task_records if (r["harbor"] or {}).get("harbor_passed")),
                "total_mutants": sum(len(r["sandbox"]["mutants"]) for r in task_records),
                "killed_mutants": sum(sum(1 for m in r["sandbox"]["mutants"] if m["killed"]) for r in task_records),
                "categories": sorted({r["category"] for r in task_records}),
                "difficulties": sorted({r["difficulty"] for r in task_records}),
            },
            "tasks": task_records,
            "task_failures": task_failures,
        }
        (config.output_dir / "tasks.jsonl").write_text("\n".join(jsonl_lines) + "\n", encoding="utf-8", newline="\n")
        (config.evidence_dir / "validation_report.json").write_text(
            json.dumps(rep, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        return rep

    def _record_task_failure(
        idx: int,
        stage: str,
        error: Exception,
        context: dict[str, Any] | None = None,
    ) -> None:
        failure_record = {
            "task_id": f"TASK-{idx}",
            "stage": stage,
            "error": str(error)[:1000],
        }
        if context:
            failure_record.update(context)
        task_failures.append(failure_record)
        _flush_reports()

    selected_subsystems = (
        [s for s in profile.subsystems if s.key in set(config.target_subsystems)]
        if config.target_subsystems
        else profile.subsystems
    )
    if not selected_subsystems:
        raise ValueError(f"No matching subsystems for {config.target_subsystems}")
    for idx in range(1, config.task_count + 1):
        preferred_subsystem_index = (idx - 1) % len(selected_subsystems)
        retry_subsystems = _subsystem_retry_order(
            selected_subsystems,
            preferred_subsystem_index,
        )
        avoid_ideas: dict[str, list[PlannedTaskIdea]] = {}
        t_start = time.perf_counter()
        draft = None
        ver_result = None
        last_test_code: str | None = None
        last_verification_diagnostics: str | None = None
        repair_history: list[dict[str, str]] = []
        idea = None

        for task_attempt in range(5):
            sub = retry_subsystems[task_attempt % len(retry_subsystems)]
            subsystem_avoid_ideas = avoid_ideas.setdefault(sub.key, [])
            try:
                idea = plan_single_task(
                    client=client,
                    profile=profile,
                    sub=sub,
                    idx=idx,
                    count=config.task_count,
                    accepted=accepted_ideas,
                    avoid_ideas=subsystem_avoid_ideas,
                )
            except LLMError as exc:
                _record_task_failure(idx, "LLM_REQUEST_FAILED", exc)
                raise
            except RuntimeError as exc:
                repair_history.append(
                    {
                        "round": f"plan_{task_attempt}",
                        "stage": "PLANNING_FAILED",
                        "error": str(exc)[:500],
                    }
                )
                print(
                    f"      -> Planner exhausted {sub.key}: {exc}; "
                    "trying another subsystem if available"
                )
                continue
            print(f"\n[4.{idx}/6] Planned {idea.task_id} [{idea.category}/{idea.difficulty}] ({sub.key}): {idea.title}")
            print(f"[5.{idx}/6] Phase A: Implementing & verifying source edits for {idea.task_id} (attempt {task_attempt + 1})...")
            try:
                instruction_md, edits, base_files = generate_spec_and_source(
                    client=client, profile=profile, idea=idea
                )
            except Exception as exc:
                if isinstance(exc, LLMError):
                    _record_task_failure(idx, "LLM_REQUEST_FAILED", exc)
                    raise
                print(f"      -> Source draft failed: {exc}; replanning if attempts remain")
                subsystem_avoid_ideas.append(idea)
                repair_history.append({"round": f"src_{task_attempt}", "stage": "SOURCE_DRAFT_FAILED", "error": str(exc)[:500]})
                continue

            src_ok = False
            patched_files: dict[str, str] = {}
            for s_round in range(config.max_repair_rounds + 1):
                edit_paths = list(dict.fromkeys([*idea.target_files, *(e.path for e in edits), "packages/zod/src/v4/classic/external.ts"]))
                base_files = {p: profile.read(p) for p in edit_paths if p in profile.all_files}
                patched_files, apply_errs = apply_edits_in_memory(base_files, edits)
                if apply_errs:
                    src_diag = "\n".join(apply_errs)
                else:
                    src_ok, src_diag, _ = verify_source_patch_in_docker(
                        docker_image=config.docker_image,
                        base_files=base_files,
                        patched_files=patched_files,
                        p2p_tests=profile.pass_to_pass_tests,
                    )
                if src_ok:
                    break
                first_line = next((ln.strip() for ln in src_diag.splitlines() if ln.strip()), "")[:120]
                print(f"      -> Source repair round {s_round + 1}: {first_line}")
                repair_history.append({"round": f"a{task_attempt}_src{s_round}", "stage": "SOURCE_COMPILE_OR_P2P", "error": src_diag[:800]})
                if s_round < config.max_repair_rounds:
                    try:
                        edits = repair_source_edits(
                            client=client,
                            profile=profile,
                            idea=idea,
                            instruction_md=instruction_md,
                            edits=edits,
                            base_files=base_files,
                            diagnostics=src_diag,
                        )
                    except LLMError as exc:
                        _record_task_failure(idx, "LLM_REQUEST_FAILED", exc)
                        raise

            if not src_ok:
                subsystem_avoid_ideas.append(idea)
                print(f"      -> Source implementation failed to compile/pass P2P for {idea.title}; replanning")
                continue

            instruction_md, decls = refine_instruction_from_verified_source(
                client=client,
                idea=idea,
                patched_files=patched_files,
                base_files=base_files,
            )

            print(f"      -> Source compiled & passed P2P! Phase B: Generating F2P Vitest tests...")
            try:
                test_code = generate_tests_for_spec(
                    client=client,
                    profile=profile,
                    idea=idea,
                    instruction_md=instruction_md,
                    public_declarations=decls,
                )
            except Exception as exc:
                if isinstance(exc, LLMError):
                    _record_task_failure(idx, "LLM_REQUEST_FAILED", exc)
                    raise
                print(f"      -> QA test generation failed: {exc}; replanning if attempts remain")
                subsystem_avoid_ideas.append(idea)
                repair_history.append({"round": f"qa_{task_attempt}", "stage": "QA_FAILED", "error": str(exc)[:500]})
                continue

            draft = GeneratedTaskDraft(
                idea=idea,
                instruction_md=instruction_md,
                test_file_path=idea.test_file_path,
                test_code=test_code,
                edits=edits,
            )
            last_test_code = draft.test_code

            ver_result = None
            for round_idx in range(config.max_repair_rounds + 1):
                edit_paths = list(dict.fromkeys([*idea.target_files, *(e.path for e in draft.edits), "packages/zod/src/v4/classic/external.ts"]))
                base_files = {p: profile.read(p) for p in edit_paths if p in profile.all_files}
                patched_files, apply_errs = apply_edits_in_memory(base_files, draft.edits)
                if apply_errs:
                    stage = "PATCH_APPLY_FAILED"
                    diag = "\n".join(apply_errs)
                    ver_result = None
                else:
                    ver_result = verify_and_mutate_in_docker(
                        docker_image=config.docker_image,
                        test_file_path=draft.test_file_path,
                        test_code=draft.test_code,
                        base_files=base_files,
                        patched_files=patched_files,
                        p2p_tests=profile.pass_to_pass_tests,
                        run_mutation=config.run_mutation,
                    )
                    if ver_result.ok:
                        break
                    stage = ver_result.stage
                    diag = ver_result.diagnostics

                last_verification_diagnostics = diag
                repair_history.append({"round": f"a{task_attempt}_r{round_idx}", "stage": stage, "error": diag[:800]})
                first_line = next((ln.strip() for ln in diag.splitlines() if ln.strip()), "")[:120]
                fail_detail = next((ln.strip() for ln in diag.splitlines() if "AssertionError" in ln or "FAIL " in ln or "error TS" in ln), "")[:140]
                extra = f" | {fail_detail}" if fail_detail and fail_detail != first_line else ""
                print(f"      -> F2P repair round {round_idx + 1} triggered ({stage}): {first_line}{extra}")
                if round_idx < config.max_repair_rounds:
                    try:
                        repaired_draft = repair_task_draft(
                            client=client,
                            profile=profile,
                            draft=draft,
                            failure_stage=stage,
                            diagnostics=diag,
                        )
                    except LLMError as exc:
                        _record_task_failure(
                            idx,
                            "LLM_REQUEST_FAILED",
                            exc,
                            {
                                "repair_history": repair_history,
                                "last_test_code": last_test_code,
                                "last_verification_diagnostics": last_verification_diagnostics[:5000]
                                if last_verification_diagnostics
                                else None,
                            },
                        )
                        raise
                    if repaired_draft.test_code == draft.test_code and repaired_draft.edits == draft.edits:
                        repair_history.append({
                            "round": f"a{task_attempt}_r{round_idx}",
                            "stage": "REPAIR_NO_PROGRESS",
                            "error": "Repair produced no changes; replanning the task.",
                        })
                        print("      -> Repair produced no changes; replanning a different task.")
                        break
                    draft = repaired_draft
                    last_test_code = draft.test_code
            if ver_result and ver_result.ok:
                accepted_ideas.append(idea)
                break
            subsystem_avoid_ideas.append(idea)
            print(f"      -> Verification failed for {idea.title}; replanning another feature in {sub.key}")

        if not draft or not idea or not ver_result or not ver_result.ok:
            failure = RuntimeError(
                f"TASK-{idx} failed sandbox verification after replanning: "
                f"{repair_history[-1] if repair_history else 'unknown error'}"
            )
            _record_task_failure(
                idx,
                "GENERATION_EXHAUSTED",
                failure,
                {
                    "repair_history": repair_history,
                    "last_test_code": last_test_code,
                    "last_verification_diagnostics": last_verification_diagnostics[:5000]
                    if last_verification_diagnostics
                    else None,
                },
            )
            raise failure

        task_dir = write_harbor_task_package(
            output_dir=config.output_dir,
            draft=draft,
            patch_text=ver_result.patch_text,
            profile=profile,
            repo_url=config.repo_url,
            base_ref=config.base_ref,
            index=idx,
        )
        print(
            f"      -> Verified in Docker! F2P={ver_result.f2p_passed_tests}/{ver_result.f2p_total_tests}, "
            f"P2P=PASS, Mutants killed={sum(m.killed for m in ver_result.mutants)}/{len(ver_result.mutants)}"
        )

        harbor_res: dict[str, Any] | None = None
        if config.run_harbor:
            print(f"      -> Running Harbor 0.25.x nop & oracle checks on {task_dir.name}...")
            harbor_res = validate_task_with_harbor(
                task_dir=task_dir,
                evidence_runs_dir=harbor_runs_dir,
            )
        if harbor_res is not None:
            print(
                f"      -> Harbor: nop={harbor_res['nop']['reward']} (ok={harbor_res['nop']['passed']}), "
                f"oracle={harbor_res['oracle']['reward']} (ok={harbor_res['oracle']['passed']})"
            )

        record = {
            "task_id": idea.task_id,
            "folder": task_dir.name,
            "title": idea.title,
            "category": idea.category,
            "difficulty": idea.difficulty,
            "subsystem": idea.subsystem_key,
            "target_files": idea.target_files,
            "public_symbols": idea.public_symbols,
            "test_file_path": draft.test_file_path,
            "elapsed_sec": round(time.perf_counter() - t_start, 2),
            "repair_rounds": len(repair_history),
            "repair_history": repair_history,
            "sandbox": {
                "f2p_pre_passed": ver_result.f2p_pre_passed,
                "f2p_post_passed": ver_result.f2p_post_passed,
                "f2p_total_tests": ver_result.f2p_total_tests,
                "f2p_passed_tests": ver_result.f2p_passed_tests,
                "p2p_passed": ver_result.p2p_passed,
                "tsc_passed": ver_result.tsc_passed,
                "build_passed": ver_result.build_passed,
                "mutation_score": round(ver_result.mutation_score, 4),
                "mutants": [
                    {
                        "name": m.name,
                        "description": m.description,
                        "file_path": m.file_path,
                        "killed": m.killed,
                        "exit_code": m.exit_code,
                    }
                    for m in ver_result.mutants
                ],
            },
            "harbor": harbor_res,
        }
        task_records.append(record)
        jsonl_lines.append(json.dumps({
            "task_id": idea.task_id,
            "folder": task_dir.name,
            "base_commit": base_commit,
            "category": idea.category,
            "difficulty": idea.difficulty,
            "title": idea.title,
            "instruction": draft.instruction_md,
            "patch": ver_result.patch_text,
            "fail_to_pass": [draft.test_file_path],
            "pass_to_pass": profile.pass_to_pass_tests,
        }))
        _flush_reports()

    report = _flush_reports()
    print(f"\n[6/6] Completed {len(task_records)} tasks in {report['elapsed_sec']}s -> {config.output_dir}")
    return report


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zod-factory",
        description="Automated Harbor 0.25.x Coding Task Factory for colinhacks/zod",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="Generate and validate Harbor task packages")
    gen.add_argument("--repo", type=Path, default=Path("."))
    gen.add_argument("--base-ref", default=DEFAULT_BASE_REF)
    gen.add_argument("--out", type=Path, default=Path("generated_tasks"))
    gen.add_argument("--evidence", type=Path, default=Path("validation_evidence"))
    gen.add_argument("--count", type=int, default=5)
    gen.add_argument("--provider", default="ollama")
    gen.add_argument("--model", default="qwen2.5-coder:3b")
    gen.add_argument(
        "--llm-timeout-sec",
        type=float,
        default=LLMConfig().timeout_sec,
        help="LLM request timeout in seconds (default: ZOD_FACTORY_TIMEOUT_SEC or 900)",
    )
    gen.add_argument("--docker-image", default=DEFAULT_DOCKER_IMAGE)
    gen.add_argument("--max-repairs", type=int, default=2)
    gen.add_argument(
        "--skip-harbor",
        action="store_true",
        help="Skip Harbor task validation (Docker is still required for sandbox verification)",
    )
    gen.add_argument("--skip-mutation", action="store_true")
    gen.add_argument("--strict-clean", action="store_true")
    gen.add_argument("--subsystem", action="append", default=[], help="Restrict generation to specific subsystem key(s)")

    val = sub.add_parser("validate-harbor", help="Run Harbor nop & oracle checks on existing task folders")
    val.add_argument("--tasks-dir", type=Path, default=Path("generated_tasks"))
    val.add_argument("--evidence", type=Path, default=Path("validation_evidence"))
    val.add_argument("--workers", type=int, default=2, help="Number of independent task packages to validate concurrently")
    return parser


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.command == "generate":
        if args.llm_timeout_sec <= 0:
            parser.error("--llm-timeout-sec must be greater than 0")
        repo_dir = args.repo.resolve()
        out_dir = args.out if args.out.is_absolute() else (repo_dir / args.out)
        evidence_dir = args.evidence if args.evidence.is_absolute() else (repo_dir / args.evidence)
        cfg = FactoryConfig(
            repo_dir=repo_dir,
            output_dir=out_dir,
            evidence_dir=evidence_dir,
            base_ref=args.base_ref,
            base_commit=DEFAULT_BASE_COMMIT,
            task_count=args.count,
            max_repair_rounds=args.max_repairs,
            docker_image=args.docker_image,
            run_harbor=not args.skip_harbor,
            run_mutation=not args.skip_mutation,
            strict_clean=args.strict_clean,
            target_subsystems=list(args.subsystem or []),
            llm=LLMConfig(
                provider=args.provider,
                model=args.model,
                timeout_sec=args.llm_timeout_sec,
            ),
        )
        try:
            run_factory(cfg)
        except DockerUnavailableError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        except LLMError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        return 0

    if args.command == "validate-harbor":
        if args.workers < 1:
            parser.error("--workers must be at least 1")
        tasks_dir = args.tasks_dir.resolve()
        evidence_dir = args.evidence.resolve()
        task_dirs = sorted(p for p in tasks_dir.iterdir() if p.is_dir() and (p / "task.toml").exists())
        if not task_dirs:
            print(f"Error: no Harbor task packages found in {tasks_dir}", file=sys.stderr)
            return 2

        results_by_task: dict[Path, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            future_to_task = {
                executor.submit(
                    validate_task_with_harbor,
                    task_dir=task_dir,
                    evidence_runs_dir=evidence_dir / "harbor_runs",
                ): task_dir
                for task_dir in task_dirs
            }
            for future in as_completed(future_to_task):
                task_dir = future_to_task[future]
                result = future.result()
                results_by_task[task_dir] = result
                print(
                    f"Validated {task_dir.name}: nop={result['nop']['reward']} "
                    f"oracle={result['oracle']['reward']} passed={result['harbor_passed']}"
                )
        results = [results_by_task[task_dir] for task_dir in task_dirs]
        (evidence_dir / "harbor_validation.json").write_text(
            json.dumps({"results": results}, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        rep_path = evidence_dir / "validation_report.json"
        if rep_path.exists():
            rep_data = json.loads(rep_path.read_text(encoding="utf-8"))
            by_folder = {r["task_folder"]: r for r in results}
            for t_rec in rep_data.get("tasks") or []:
                if t_rec.get("folder") in by_folder:
                    t_rec["harbor"] = by_folder[t_rec["folder"]]
            if isinstance(rep_data.get("suite_summary"), dict):
                rep_data["suite_summary"]["harbor_validated"] = sum(
                    1 for t_rec in (rep_data.get("tasks") or []) if (t_rec.get("harbor") or {}).get("harbor_passed")
                )
            rep_path.write_text(json.dumps(rep_data, indent=2) + "\n", encoding="utf-8", newline="\n")
        return 0 if all(r["harbor_passed"] for r in results) else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
