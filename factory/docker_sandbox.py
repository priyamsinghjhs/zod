"""Docker-isolated verification sandbox for Zod tasks (F2P pre/post, tsc, build, P2P, git diff)."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory.harbor_packager import render_dockerfile
from factory.llm import strip_ansi
from factory.mutator import MutantSpec, generate_mutants


class DockerUnavailableError(RuntimeError):
    """Raised when the Docker CLI needed for sandbox verification cannot be started."""


class DockerEngineError(RuntimeError):
    """Raised when Docker Engine keeps failing sandbox commands."""


def _run_docker(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    try:
        return subprocess.run(args, **kwargs)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1455:
            raise DockerEngineError(
                "Windows could not start Docker because the paging file is too small "
                "(WinError 1455). Increase the Windows virtual memory/page file or close "
                "memory-heavy applications, then restart Docker Desktop and retry."
            ) from exc
        raise


@dataclass
class MutantResult:
    name: str
    description: str
    file_path: str
    killed: bool
    exit_code: int
    reason: str = ""


@dataclass
class SandboxVerificationResult:
    ok: bool
    stage: str
    diagnostics: str = ""
    patch_text: str = ""
    f2p_pre_passed: bool = False
    f2p_post_passed: bool = False
    f2p_total_tests: int = 0
    f2p_passed_tests: int = 0
    p2p_passed: bool = False
    tsc_passed: bool = False
    build_passed: bool = False
    mutants: list[MutantResult] = field(default_factory=list)

    @property
    def mutation_score(self) -> float:
        if not self.mutants:
            return 0.0
        return sum(1 for m in self.mutants if m.killed) / len(self.mutants)


def ensure_base_image(
    *,
    docker_image: str,
    repo_url: str,
    base_commit: str,
) -> None:
    """Build the cached Docker base image if not already present locally."""
    try:
        inspect = _run_docker(
            ["docker", "image", "inspect", docker_image],
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise DockerUnavailableError(
            "Docker CLI was not found. Install Docker Desktop, make sure `docker` is on PATH, "
            "and reopen PowerShell. Docker is required for sandbox verification; "
            "`--skip-harbor` only skips Harbor task validation."
        ) from exc
    if inspect.returncode == 0:
        return

    with tempfile.TemporaryDirectory(prefix="zod-docker-base-") as tmp:
        tmp_path = Path(tmp)
        dockerfile = render_dockerfile(repo_url=repo_url, base_commit=base_commit)
        (tmp_path / "Dockerfile").write_text(dockerfile, encoding="utf-8", newline="\n")
        proc = _run_docker(
            ["docker", "build", "-t", docker_image, str(tmp_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Failed to build Docker image {docker_image}:\n{proc.stderr}\n{proc.stdout}")


def _tar_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for rel_path, content in files.items():
            norm = rel_path.replace("\\", "/").lstrip("/")
            data = content.replace("\r\n", "\n").encode("utf-8")
            info = tarfile.TarInfo(name=norm)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _copy_into_container(cid: str, files: dict[str, str]) -> None:
    payload = _tar_bytes(files)
    for attempt in range(3):
        proc = _run_docker(
            ["docker", "exec", "-i", cid, "tar", "-xf", "-", "-C", "/app"],
            input=payload,
            capture_output=True,
        )
        if proc.returncode == 0:
            return
        error = proc.stderr.decode(errors="replace")
        if "500 Internal Server Error" not in error or attempt == 2:
            raise RuntimeError(f"Failed copying files into container {cid}: {error}")
        time.sleep(0.5 * (attempt + 1))


def _exec_container(cid: str, cmd: str, *, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    for attempt in range(3):
        proc = _run_docker(
            ["docker", "exec", cid, "sh", "-c", cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        output = f"{proc.stderr}\n{proc.stdout}"
        if proc.returncode == 0 or "request returned 500 Internal Server Error" not in output:
            return proc
        if attempt == 2:
            raise DockerEngineError(
                f"Docker Engine returned HTTP 500 on all attempts to execute a sandbox command: "
                f"{output.strip()[-1200:]}"
            )
        time.sleep(0.5 * (attempt + 1))
    raise AssertionError("unreachable")


def _format_build_failure(stdout: str, stderr: str) -> str:
    raw_b = strip_ansi(stdout + "\n" + stderr).strip()
    priority: list[str] = []
    for ln in raw_b.splitlines():
        low = ln.lower()
        if "lint/" in low or "error ts" in low or "syntaxerror" in low or "typeerror" in low or "err_pnpm_" in low:
            priority.append(ln.strip())
    if priority:
        return ("\n".join(priority[:15]) + "\n\n" + raw_b)[:3500]
    return raw_b[:3500]


def verify_source_patch_in_docker(
    *,
    docker_image: str,
    base_files: dict[str, str],
    patched_files: dict[str, str],
    p2p_tests: list[str],
) -> tuple[bool, str, str]:
    """Verify source edits compile (tsc), build (pnpm build), pass P2P regressions, and return (ok, diagnostics, patch_text)."""
    changed_files = {
        k: v
        for k, v in patched_files.items()
        if k not in base_files or base_files[k] != v
    }
    if not changed_files:
        return False, "No source files were modified by the edits.", ""

    start = _run_docker(
        ["docker", "run", "-d", "--rm", docker_image, "sleep", "600"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if start.returncode != 0:
        raise RuntimeError(f"Failed to start Docker sandbox container: {start.stderr}")
    cid = start.stdout.strip()
    try:
        _copy_into_container(cid, changed_files)
        untracked_new = [k for k in changed_files if k not in base_files]
        if untracked_new:
            quoted_new = " ".join(f'"{p}"' for p in untracked_new)
            _exec_container(cid, f"git add -N {quoted_new}")
        patch_text = _exec_container(cid, "git diff -- packages/").stdout
        if untracked_new:
            quoted_new = " ".join(f'"{p}"' for p in untracked_new)
            _exec_container(cid, f"git reset -q -- {quoted_new}")
        if not patch_text.strip():
            return False, "git diff produced an empty patch.", ""

        tsc = _exec_container(cid, "pnpm exec tsc -p packages/zod/tsconfig.test.json --noEmit")
        if tsc.returncode != 0:
            return False, strip_ansi(tsc.stdout + "\n" + tsc.stderr).strip()[:3500], patch_text

        # Fast targeted Biome lint check (noForEach / syntax rules) in ~1s; full pnpm build + P2P run in Phase B
        pkg_rel = [k.removeprefix("packages/zod/") for k in changed_files if k.startswith("packages/zod/")]
        if pkg_rel:
            quoted_pkg = " ".join(f'"{p}"' for p in pkg_rel)
            biome = _exec_container(cid, f"cd /app/packages/zod && pnpm exec biome lint --no-errors-on-unmatched {quoted_pkg}")
            if biome.returncode != 0:
                return False, _format_build_failure(biome.stdout, biome.stderr), patch_text

        return True, "", patch_text
    finally:
        _run_docker(["docker", "rm", "-f", cid], capture_output=True)


def _parse_vitest_json_report(raw_stdout: str) -> tuple[int, int, str]:
    """Extract (total_tests, passed_tests, failure_summary) from appended Vitest JSON report."""
    json_marker = raw_stdout.rfind('{"numTotalTestSuites"')
    if json_marker == -1:
        return 0, 0, ""
    try:
        report = json.loads(raw_stdout[json_marker:])
    except Exception:
        return 0, 0, ""

    total_tests = int(report.get("numTotalTests") or 0)
    passed_tests = int(report.get("numPassedTests") or 0)
    failure_lines: list[str] = []
    for suite in report.get("testResults") or []:
        suite_msg = strip_ansi(str(suite.get("message") or "")).strip()
        if suite.get("status") == "failed" and suite_msg and not suite.get("assertionResults"):
            failure_lines.append(suite_msg[:1200])
        for assertion in suite.get("assertionResults") or []:
            if assertion.get("status") == "failed":
                name = str(assertion.get("fullName") or assertion.get("title") or "unknown test")
                msgs = [strip_ansi(str(m)).strip() for m in (assertion.get("failureMessages") or []) if m]
                failure_lines.append(f"FAIL {name}:\n" + "\n".join(msgs)[:1200])
    return total_tests, passed_tests, "\n\n".join(failure_lines)


def verify_and_mutate_in_docker(
    *,
    docker_image: str,
    test_file_path: str,
    test_code: str,
    base_files: dict[str, str],
    patched_files: dict[str, str],
    p2p_tests: list[str],
    run_mutation: bool = True,
) -> SandboxVerificationResult:
    """Run full F2P-before, patch, tsc, build, F2P-after, P2P, and mutation testing inside Docker."""
    start = _run_docker(
        ["docker", "run", "-d", "--rm", docker_image, "sleep", "900"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if start.returncode != 0:
        raise RuntimeError(f"Failed to start Docker sandbox container: {start.stderr}")
    cid = start.stdout.strip()

    try:
        norm_test = test_file_path.replace("\\", "/").lstrip("/")
        # 1. Pre-patch: upload ONLY the new feature test file -> MUST FAIL
        _copy_into_container(cid, {norm_test: test_code})
        pre = _exec_container(
            cid,
            f'rm -f /tmp/pre.json; pnpm exec vitest run --reporter=json --outputFile=/tmp/pre.json "{norm_test}" >/tmp/vitest_pre.out 2>&1; rc=$?; cat /tmp/vitest_pre.out; if [ -f /tmp/pre.json ]; then cat /tmp/pre.json; fi; exit $rc',
        )
        if pre.returncode == 0:
            return SandboxVerificationResult(
                ok=False,
                stage="F2P_PREPATCH_UNEXPECTED_PASS",
                diagnostics=(
                    "Feature test passed BEFORE applying reference implementation.\n"
                    + pre.stdout[-2000:]
                ),
                f2p_pre_passed=True,
            )

        pre_total, pre_passed, pre_failures = _parse_vitest_json_report(pre.stdout)
        if pre_total == 0 or pre_passed >= pre_total or "FAIL " not in pre_failures:
            return SandboxVerificationResult(
                ok=False,
                stage="F2P_PREPATCH_INVALID_FAILURE",
                diagnostics=("Pre-patch run did not report a failing test case; "
                             "a runner, collection, or setup error cannot establish fail-to-pass.\n"
                             + strip_ansi(pre.stdout + "\n" + pre.stderr)[-3000:]),
            )

        # 2. Apply patched source files and extract clean unified diff (excluding postbuild churn)
        changed_files = {
            k: v
            for k, v in patched_files.items()
            if k not in base_files or base_files[k] != v
        }
        if not changed_files:
            return SandboxVerificationResult(
                ok=False,
                stage="EMPTY_PATCH",
                diagnostics="No source files were modified by the reference edits.",
            )
        _copy_into_container(cid, changed_files)

        diff_proc = _exec_container(cid, "git diff -- packages/")
        untracked_new = [k for k in changed_files if k not in base_files]
        if untracked_new:
            quoted_new = " ".join(f'"{p}"' for p in untracked_new)
            _exec_container(cid, f"git add -N {quoted_new}")
            diff_proc = _exec_container(cid, "git diff -- packages/")
            _exec_container(cid, f"git reset -q -- {quoted_new}")
        patch_text = diff_proc.stdout
        if not patch_text.strip():
            return SandboxVerificationResult(
                ok=False,
                stage="EMPTY_PATCH",
                diagnostics="git diff produced an empty patch.",
            )

        # 3. Fast TypeScript check (6s) before running Vitest / full build
        tsc = _exec_container(cid, "pnpm exec tsc -p packages/zod/tsconfig.test.json --noEmit")
        if tsc.returncode != 0:
            return SandboxVerificationResult(
                ok=False,
                stage="BUILD_OR_TYPECHECK_FAILED",
                diagnostics=strip_ansi(tsc.stdout + "\n" + tsc.stderr).strip()[:3500],
                patch_text=patch_text,
            )

        # 4. Post-patch F2P test execution before slower full pnpm build (capture JSON report even on non-zero exit)
        post = _exec_container(
            cid,
            f'rm -f /tmp/post.json; pnpm exec vitest run --reporter=json --outputFile=/tmp/post.json "{norm_test}" >/tmp/vitest_post.out 2>&1; rc=$?; cat /tmp/vitest_post.out; if [ -f /tmp/post.json ]; then cat /tmp/post.json; fi; exit $rc',
        )
        total_tests, passed_tests, json_failures = _parse_vitest_json_report(post.stdout)
        if post.returncode != 0 or total_tests == 0 or passed_tests != total_tests:
            raw_fallback = strip_ansi(post.stdout.split('{"numTotalTestSuites"')[0] + "\n" + post.stderr).strip()
            detail = json_failures or raw_fallback[-2500:]
            return SandboxVerificationResult(
                ok=False,
                stage="F2P_POSTPATCH_FAILED",
                diagnostics=f"Expected all F2P tests to pass (passed {passed_tests}/{total_tests}).\n{detail}"[:3500],
                patch_text=patch_text,
                tsc_passed=True,
                f2p_total_tests=total_tests,
                f2p_passed_tests=passed_tests,
            )

        # 5. Full package build (ESM/CJS/dts)
        build = _exec_container(cid, "pnpm build")
        if build.returncode != 0:
            return SandboxVerificationResult(
                ok=False,
                stage="BUILD_OR_TYPECHECK_FAILED",
                diagnostics=_format_build_failure(build.stdout, build.stderr),
                patch_text=patch_text,
                tsc_passed=True,
                f2p_post_passed=True,
                f2p_total_tests=total_tests,
                f2p_passed_tests=passed_tests,
            )

        # 5. Pass-to-Pass regression suite
        if p2p_tests:
            p2p_args = " ".join(f'"{t}"' for t in p2p_tests)
            p2p = _exec_container(cid, f"pnpm exec vitest run {p2p_args}")
            if p2p.returncode != 0:
                return SandboxVerificationResult(
                    ok=False,
                    stage="P2P_REGRESSION_FAILED",
                    diagnostics=(p2p.stdout + "\n" + p2p.stderr)[-3500:],
                    patch_text=patch_text,
                    tsc_passed=True,
                    build_passed=True,
                    f2p_post_passed=True,
                    f2p_total_tests=total_tests,
                    f2p_passed_tests=passed_tests,
                )

        # 6. Mutation testing on changed source files
        mutant_results: list[MutantResult] = []
        if run_mutation:
            mutants: list[MutantSpec] = generate_mutants(
                patch_text=patch_text,
                patched_files=changed_files,
                max_mutants=4,
            )
            for m in mutants:
                _copy_into_container(cid, {m.file_path: m.mutated_content})
                m_run = _exec_container(
                    cid,
                    f'pnpm exec vitest run "{norm_test}"',
                    timeout=180,
                )
                # Restore clean patched file immediately
                _copy_into_container(cid, {m.file_path: changed_files[m.file_path]})
                mutant_results.append(
                    MutantResult(
                        name=m.name,
                        description=m.description,
                        file_path=m.file_path,
                        killed=(m_run.returncode != 0),
                        exit_code=m_run.returncode,
                        reason="" if m_run.returncode != 0 else "Tests still passed with mutant active",
                    )
                )

        return SandboxVerificationResult(
            ok=True,
            stage="VERIFIED",
            patch_text=patch_text,
            f2p_pre_passed=False,
            f2p_post_passed=True,
            f2p_total_tests=total_tests,
            f2p_passed_tests=passed_tests,
            p2p_passed=True,
            tsc_passed=True,
            build_passed=True,
            mutants=mutant_results,
        )
    finally:
        _run_docker(["docker", "rm", "-f", cid], capture_output=True)
