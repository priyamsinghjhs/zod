"""Unit tests for the automated Zod Coding Task Factory."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
import httpx
import sys


from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harbor.models.task.task import Task

import factory.config  # pyright: ignore[reportMissingImports]
import factory.docker_sandbox  # pyright: ignore[reportMissingImports]
from factory.cli import _subsystem_retry_order, main  # pyright: ignore[reportMissingImports]
from factory.generator import (  # pyright: ignore[reportMissingImports]
    CodeEdit,
    GeneratedTaskDraft,
    _extract_failing_test_block,
    _qualify_bare_zod_core_refs,
    _file_specific_ts_hints,
    _wire_external_reexports,
    apply_edits_in_memory,
    repair_task_draft,
    sanitize_instruction_md,
    validate_edits_static,
    validate_test_code,
)
from factory.git_utils import resolve_commit, verify_clean_base  # pyright: ignore[reportMissingImports]
from factory.harbor_packager import write_harbor_task_package  # pyright: ignore[reportMissingImports]
from factory.llm import (  # pyright: ignore[reportMissingImports]
    LLMClient,
    LLMError,
    LLMRequestError,
    extract_code_block,
    extract_edit_blocks,
    extract_json_object,
)
import factory.mutator  # pyright: ignore[reportMissingImports]
from factory.planner import PlannedTaskIdea, is_bugfix_proposal, overlaps_upstream  # pyright: ignore[reportMissingImports]
import factory.repo_analyzer  # pyright: ignore[reportMissingImports]

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestDockerSetup(unittest.TestCase):
    def test_prepatch_runner_error_cannot_verify_a_task(self) -> None:
        with patch("factory.docker_sandbox._run_docker", return_value=subprocess.CompletedProcess([], 0, "container", "")), \
             patch("factory.docker_sandbox._copy_into_container"), \
             patch("factory.docker_sandbox._exec_container", return_value=subprocess.CompletedProcess([], 1, "failed to load configuration", "")):
            result = factory.docker_sandbox.verify_and_mutate_in_docker(
                docker_image="test", test_file_path="test.ts", test_code="test",
                base_files={"x.ts": "before"}, patched_files={"x.ts": "after"}, p2p_tests=[],
            )
        self.assertFalse(result.ok)
        self.assertEqual(result.stage, "F2P_PREPATCH_INVALID_FAILURE")

    def test_copy_retries_transient_docker_api_500(self) -> None:
        transient = subprocess.CompletedProcess(
            args=["docker"],
            returncode=1,
            stdout=b"",
            stderr=b"request returned 500 Internal Server Error",
        )
        success = subprocess.CompletedProcess(args=["docker"], returncode=0, stdout=b"", stderr=b"")
        with (
            patch("factory.docker_sandbox.subprocess.run", side_effect=[transient, success]) as run,
            patch("factory.docker_sandbox.time.sleep"),
        ):
            factory.docker_sandbox._copy_into_container("container-id", {"packages/zod/src/example.ts": "export {};"})

        self.assertEqual(run.call_count, 2)

    def test_exec_retries_transient_docker_api_500(self) -> None:
        transient = subprocess.CompletedProcess(
            args=["docker"],
            returncode=1,
            stdout="",
            stderr="request returned 500 Internal Server Error",
        )
        success = subprocess.CompletedProcess(
            args=["docker"],
            returncode=0,
            stdout="ok",
            stderr="",
        )
        with (
            patch("factory.docker_sandbox.subprocess.run", side_effect=[transient, success]) as run,
            patch("factory.docker_sandbox.time.sleep"),
        ):
            result = factory.docker_sandbox._exec_container("container-id", "pnpm test")

        self.assertEqual(result.stdout, "ok")
        self.assertEqual(run.call_count, 2)

    def test_exec_raises_environment_error_when_docker_500_persists(self) -> None:
        transient = subprocess.CompletedProcess(
            args=["docker"],
            returncode=1,
            stdout="",
            stderr="request returned 500 Internal Server Error",
        )
        with (
            patch("factory.docker_sandbox.subprocess.run", return_value=transient) as run,
            patch("factory.docker_sandbox.time.sleep"),
        ):
            with self.assertRaisesRegex(factory.docker_sandbox.DockerEngineError, "HTTP 500"):
                factory.docker_sandbox._exec_container("container-id", "pnpm test")

        self.assertEqual(run.call_count, 3)

    def test_exec_reports_windows_paging_file_exhaustion(self) -> None:
        resource_error = OSError("paging file too small")
        resource_error.winerror = 1455
        with patch("factory.docker_sandbox.subprocess.run", side_effect=resource_error):
            with self.assertRaisesRegex(factory.docker_sandbox.DockerEngineError, "WinError 1455.*page file"):
                factory.docker_sandbox._exec_container("container-id", "pnpm test")

    def test_missing_docker_cli_has_actionable_error(self) -> None:
        with patch("factory.docker_sandbox.subprocess.run", side_effect=FileNotFoundError("docker")):
            with self.assertRaisesRegex(factory.docker_sandbox.DockerUnavailableError, "Install Docker Desktop"):
                factory.docker_sandbox.ensure_base_image(
                    docker_image="zod-harbor-base:v4.5.4",
                    repo_url="https://github.com/colinhacks/zod",
                    base_commit=factory.config.DEFAULT_BASE_COMMIT,
                )

    def test_cli_reports_missing_docker_without_traceback(self) -> None:
        stderr = io.StringIO()
        with patch("factory.cli.run_factory", side_effect=factory.docker_sandbox.DockerUnavailableError("Docker CLI was not found")):
            with redirect_stderr(stderr):
                result = main(["generate", "--skip-harbor"])

        self.assertEqual(result, 2)
        self.assertEqual(stderr.getvalue(), "Error: Docker CLI was not found\n")

    def test_cli_reports_docker_engine_failure_without_traceback(self) -> None:
        stderr = io.StringIO()
        message = "Windows could not start Docker (WinError 1455)"
        with patch("factory.cli.run_factory", side_effect=factory.docker_sandbox.DockerEngineError(message)):
            with redirect_stderr(stderr):
                result = main(["generate", "--skip-harbor"])

        self.assertEqual(result, 2)
        self.assertEqual(stderr.getvalue(), f"Error: {message}\n")

    def test_cli_llm_timeout_option_sets_request_timeout(self) -> None:
        with patch("factory.cli.run_factory") as run_factory:
            result = main(["generate", "--llm-timeout-sec", "600"])

        self.assertEqual(result, 0)
        self.assertEqual(run_factory.call_args.args[0].llm.timeout_sec, 600)

    def test_cli_uses_900_second_timeout_by_default(self) -> None:
        with patch.dict(os.environ, {}, clear=True), patch("factory.cli.run_factory") as run_factory:
            result = main(["generate"])

        self.assertEqual(result, 0)
        self.assertEqual(run_factory.call_args.args[0].llm.timeout_sec, 900)

    def test_cli_reports_llm_failure_without_traceback(self) -> None:
        stderr = io.StringIO()
        with patch("factory.cli.run_factory", side_effect=LLMError("rate limit persisted")):
            with redirect_stderr(stderr):
                result = main(["generate", "--skip-harbor"])

        self.assertEqual(result, 2)
        self.assertEqual(stderr.getvalue(), "Error: rate limit persisted\n")


class TestSubsystemRetryOrder(unittest.TestCase):
    def test_retries_rotate_from_preferred_subsystem(self) -> None:
        subsystems = ["errors", "strings", "schemas"]
        self.assertEqual(_subsystem_retry_order(subsystems, 1), ["strings", "schemas", "errors"])


class TestTaskDraftRepair(unittest.TestCase):
    def test_partial_f2p_failure_repairs_source_before_tests(self) -> None:
        source_path = "packages/zod/src/v4/core/errors.ts"
        test_path = "packages/zod/src/v4/classic/tests/summarize-issues.feature.test.ts"
        original_edits = [CodeEdit(path=source_path, mode="append_eof", replace="")]
        repaired_edits = [
            CodeEdit(path=source_path, mode="append_eof", replace="export function summarizeIssues() {}\n")
        ]
        test_code = (
            'import { expect, test } from "vitest";\n'
            'import { summarizeIssues } from "zod/v4";\n'
            'test("summarizes issues", () => { expect(summarizeIssues([])).toEqual({}); });\n'
        )
        idea = PlannedTaskIdea(
            task_id="TASK-1",
            subsystem_key="error_diagnostics",
            title="Summarize issues",
            category="api_extension",
            difficulty="easy",
            target_files=[source_path],
            public_symbols=["summarizeIssues"],
            summary="Summarize validation issues.",
            behavior_rules=["Return a summary of issues.", "Preserve issues from distinct paths."],
            acceptance_criteria=[
                "AC-1 summarizes issues.",
                "AC-2 groups matching paths.",
                "AC-3 returns an empty result for no issues.",
            ],
            test_file_path=test_path,
        )
        draft = GeneratedTaskDraft(
            idea=idea,
            instruction_md="# Summarize issues\n",
            test_file_path=test_path,
            test_code=test_code,
            edits=original_edits,
        )
        profile = SimpleNamespace(
            all_files=[source_path],
            subsystems=[],
            read=lambda _path: "export {};\n",
        )
        client = SimpleNamespace(
            complete_text=lambda **_kwargs: self.fail("source repair should not rewrite the tests")
        )

        with patch("factory.generator.repair_source_edits", return_value=repaired_edits) as repair_source:
            repaired = repair_task_draft(
                client=client,
                profile=profile,
                draft=draft,
                failure_stage="F2P_POSTPATCH_FAILED",
                diagnostics=(
                    "Expected all F2P tests to pass (passed 11/15).\n"
                    "FAIL AC-4: summarizeIssues counts unique codes even with same paths"
                ),
            )

        repair_source.assert_called_once()
        self.assertEqual(repaired.edits, repaired_edits)
        self.assertEqual(repaired.test_code, test_code)

    def test_full_test_rewrite_fallback_handles_rejected_edit_snippets(self) -> None:
        source_path = "packages/zod/src/v4/core/api.ts"
        test_path = "packages/zod/src/v4/classic/tests/case-check.feature.test.ts"
        original_test = (
            'import { expect, test } from "vitest";\n'
            'import { z, validateCaseConsistency } from "zod/v4";\n'
            'test("case check", () => { expect(z.string().check(validateCaseConsistency()).safeParse("x").success).toBe(false); });\n'
        )
        fixed_test = (
            'import { expect, test } from "vitest";\n'
            'import { z, validateCaseConsistency } from "zod/v4";\n'
            'test("case check", () => { expect(z.string().check(validateCaseConsistency()).safeParse("x").success).toBe(true); });\n'
        )
        idea = PlannedTaskIdea(
            task_id="TASK-1",
            subsystem_key="string_validation_rules",
            title="Validate string case",
            category="schema_rule",
            difficulty="easy",
            target_files=[source_path],
            public_symbols=["validateCaseConsistency"],
            summary="Validate the requested string case.",
            behavior_rules=["Accept matching case.", "Reject non-matching case."],
            acceptance_criteria=[
                "AC-1 accepts matching case.",
                "AC-2 rejects non-matching case.",
                "AC-3 handles an empty string.",
            ],
            test_file_path=test_path,
        )
        original_edits = [CodeEdit(path=source_path, mode="append_eof", replace="")]
        draft = GeneratedTaskDraft(
            idea=idea,
            instruction_md="# Validate string case\n",
            test_file_path=test_path,
            test_code=original_test,
            edits=original_edits,
        )
        rejected_edit = (
            f'<<<EDIT path="{test_path}" mode="replace_exact">>>\n'
            "<<<SEARCH>>>\n"
            "not an exact test snippet\n"
            "<<<REPLACE>>>\n"
            "fixed\n"
            "<<<END EDIT>>>"
        )
        rewrite_with_bad_edit = (
            rejected_edit + "\n```ts\n" + fixed_test + "```"
        )
        responses = iter([rejected_edit, rewrite_with_bad_edit])
        client = SimpleNamespace(complete_text=lambda **_kwargs: next(responses))
        profile = SimpleNamespace(
            all_files=[source_path],
            subsystems=[],
            read=lambda _path: "export function validateCaseConsistency() {}\n",
        )

        with patch("factory.generator.repair_source_edits", return_value=original_edits):
            repaired = repair_task_draft(
                client=client,
                profile=profile,
                draft=draft,
                failure_stage="F2P_POSTPATCH_FAILED",
                diagnostics="Expected all F2P tests to pass (passed 1/2).\nFAIL AC-1: case check",
            )

        self.assertEqual(repaired.test_code, fixed_test)

    def test_later_qa_retry_can_apply_a_structured_test_edit(self) -> None:
        source_path = "packages/zod/src/v4/core/api.ts"
        test_path = "packages/zod/src/v4/classic/tests/case-check.feature.test.ts"
        original_test = (
            'import { expect, test } from "vitest";\n'
            'import { z, validateCaseConsistency } from "zod/v4";\n'
            'test("AC-1: lowercase check", () => {\n'
            "  const res = z.string().check(validateCaseConsistency('lowercase')).safeParse('hello');\n"
            "  expect(res.success).toBe(false);\n"
            "});\n"
        )
        idea = PlannedTaskIdea(
            task_id="TASK-1",
            subsystem_key="string_validation_rules",
            title="Validate string case",
            category="schema_rule",
            difficulty="easy",
            target_files=[source_path],
            public_symbols=["validateCaseConsistency"],
            summary="Validate the requested string case.",
            behavior_rules=["Accept matching case", "Reject non-matching case"],
            acceptance_criteria=["AC-1 accepts lowercase", "AC-2 accepts uppercase", "AC-3 checks patterns"],
            test_file_path=test_path,
        )
        draft = GeneratedTaskDraft(
            idea=idea,
            instruction_md="# Validate string case\n",
            test_file_path=test_path,
            test_code=original_test,
            edits=[CodeEdit(path=source_path, mode="append_eof", replace="")],
        )
        responses = iter([
            '<<<EDIT path="{}" mode="replace_exact">>>\n'
            "<<<SEARCH>>>\n"
            "text that does not occur in the test\n"
            "<<<REPLACE>>>\n"
            "fixed test\n"
            "<<<END EDIT>>>".format(test_path),
            '<<<EDIT path="{}" mode="replace_exact">>>\n'
            "<<<SEARCH>>>\n"
            "  expect(res.success).toBe(false);\n"
            "<<<REPLACE>>>\n"
            "  expect(res.success).toBe(true);\n"
            "<<<END EDIT>>>".format(test_path),
        ])
        client = SimpleNamespace(complete_text=lambda **_kwargs: next(responses))
        profile = SimpleNamespace(
            all_files=[source_path],
            subsystems=[],
            read=lambda _path: "export function validateCaseConsistency() {}\n",
        )

        repaired = repair_task_draft(
            client=client,
            profile=profile,
            draft=draft,
            failure_stage="BUILD_OR_TYPECHECK_FAILED",
            diagnostics=(
                f"{test_path}:6:5 - error TS2532: Object is possibly 'undefined'.\n"
            ),
        )

        self.assertIn("expect(res.success).toBe(true)", repaired.test_code)
        self.assertNotIn("expect(res.success).toBe(false)", repaired.test_code)


class TestParallelHarborValidation(unittest.TestCase):
    def test_validate_harbor_runs_concurrently_and_preserves_task_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks_dir = root / "tasks"
            evidence_dir = root / "evidence"
            evidence_dir.mkdir()
            (evidence_dir / "validation_report.json").write_text(
                json.dumps(
                    {
                        "tasks": [{"folder": "task-a"}, {"folder": "task-b"}],
                        "suite_summary": {"harbor_validated": 0},
                    }
                ),
                encoding="utf-8",
            )
            for name in ("task-b", "task-a"):
                task_dir = tasks_dir / name
                task_dir.mkdir(parents=True)
                (task_dir / "task.toml").write_text("", encoding="utf-8")

            state = {"running": 0, "peak": 0}
            lock = threading.Lock()

            def validate(*, task_dir: Path, evidence_runs_dir: Path) -> dict[str, Any]:
                with lock:
                    state["running"] += 1
                    state["peak"] = max(state["peak"], state["running"])
                time.sleep(0.05)
                with lock:
                    state["running"] -= 1
                return {
                    "task_folder": task_dir.name,
                    "harbor_passed": True,
                    "nop": {"reward": 0.0},
                    "oracle": {"reward": 1.0},
                }

            with patch("factory.cli.validate_task_with_harbor", side_effect=validate):
                result = main([
                    "validate-harbor",
                    "--tasks-dir",
                    str(tasks_dir),
                    "--evidence",
                    str(evidence_dir),
                    "--workers",
                    "2",
                ])

            self.assertEqual(result, 0)
            self.assertEqual(state["peak"], 2)
            report = json.loads((evidence_dir / "harbor_validation.json").read_text(encoding="utf-8"))
            self.assertEqual([item["task_folder"] for item in report["results"]], ["task-a", "task-b"])
            validation_report = json.loads((evidence_dir / "validation_report.json").read_text(encoding="utf-8"))
            self.assertTrue(all(task["harbor"]["harbor_passed"] for task in validation_report["tasks"]))
            self.assertEqual(validation_report["suite_summary"]["harbor_validated"], 2)

    def test_validate_harbor_fails_when_no_task_packages_exist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                result = main(["validate-harbor", "--tasks-dir", tmp, "--evidence", tmp])

        self.assertEqual(result, 2)
        self.assertIn("no Harbor task packages found", stderr.getvalue())


class TestLLMExtraction(unittest.TestCase):
    def test_llm_timeout_can_be_configured_with_environment_variable(self) -> None:
        with patch.dict(os.environ, {"ZOD_FACTORY_TIMEOUT_SEC": "600"}):
            self.assertEqual(factory.config.LLMConfig().timeout_sec, 600)

    def test_text_timeout_error_suggests_increasing_timeout(self) -> None:
        client = LLMClient(factory.config.LLMConfig(provider="ollama", model="gemma4:12b", timeout_sec=600))
        with patch.object(client, "_dispatch", side_effect=httpx.ReadTimeout("timed out")):
            with self.assertRaisesRegex(LLMError, "timed out after 600s.*--llm-timeout-sec"):
                client.complete_text(role="repair_qa_ts_TASK-1", system="", user="")

    def test_ollama_context_size_can_be_configured_for_low_memory_hosts(self) -> None:
        with patch.dict(os.environ, {"ZOD_FACTORY_NUM_CTX": "4096"}):
            self.assertEqual(factory.config.LLMConfig(provider="ollama", model="gemma4:12b").num_ctx, 4096)

    def test_json_request_does_not_retry_permanent_api_errors(self) -> None:
        client = LLMClient(factory.config.LLMConfig(provider="openai", model="gpt-test"))
        with patch.object(client, "_dispatch", side_effect=LLMRequestError("missing key")) as dispatch:
            with self.assertRaisesRegex(LLMError, "missing key") as raised:
                client.complete_json(role="planner", system="", user="{}")

        self.assertNotIn("after retries", str(raised.exception))
        self.assertEqual(dispatch.call_count, 1)

    def test_openai_compat_retries_http_429(self) -> None:
        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")

        class FakeResponse:
            def __init__(self, status: int, data: dict[str, Any]) -> None:
                self.status_code = status
                self.headers = httpx.Headers({"retry-after": "0"})
                self._data = data

            def raise_for_status(self) -> None:
                if self.status_code >= 400:
                    response = httpx.Response(
                        self.status_code,
                        request=request,
                        headers=self.headers,
                        json=self._data,
                    )
                    raise httpx.HTTPStatusError(
                        "rate limited",
                        request=request,
                        response=response,
                    )

            def json(self) -> dict[str, Any]:
                return self._data

        responses = [
            FakeResponse(429, {}),
            FakeResponse(
                200,
                {"choices": [{"message": {"content": '{"ready":true}'}}], "usage": {}},
            ),
        ]

        class FakeClient:
            def __init__(self, timeout: float) -> None:
                self.timeout = timeout

            def __enter__(self) -> "FakeClient":
                return self

            def __exit__(self, *args: Any) -> None:
                pass

            def post(self, url: str, **kwargs: Any) -> FakeResponse:
                return responses.pop(0)

        with patch("factory.llm.httpx.Client", FakeClient), patch("factory.llm.time.sleep"):
            content, prompt_tokens, completion_tokens = LLMClient(
                factory.config.LLMConfig(provider="openai", model="gpt-test")
            )._call_openai_compat(
                base_url="https://api.openai.com/v1",
                api_key="test-key",
                system="Return JSON.",
                user="Ready?",
                temperature=0,
                max_tokens=16,
            )

        self.assertEqual(content, '{"ready":true}')
        self.assertEqual((prompt_tokens, completion_tokens), (0, 0))

    def test_openai_compat_reports_quota_429_without_retrying(self) -> None:
        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        response = httpx.Response(
            429,
            request=request,
            json={"error": {"code": "insufficient_quota", "message": "billing limit reached"}},
        )
        calls = [0]

        class FakeClient:
            def __init__(self, timeout: float) -> None:
                pass

            def __enter__(self) -> "FakeClient":
                return self

            def __exit__(self, *args: Any) -> None:
                pass

            def post(self, url: str, **kwargs: Any) -> httpx.Response:
                calls[0] += 1
                raise httpx.HTTPStatusError("quota", request=request, response=response)

        with patch("factory.llm.httpx.Client", FakeClient):
            with self.assertRaisesRegex(LLMError, "quota/billing limit reached") as raised:
                LLMClient(factory.config.LLMConfig(provider="openai", model="gpt-test"))._call_openai_compat(
                    base_url="https://api.openai.com/v1",
                    api_key="test-key",
                    system="Return JSON.",
                    user="Ready?",
                    temperature=0,
                    max_tokens=16,
                )

        self.assertIn("insufficient_quota", str(raised.exception))
        self.assertEqual(calls[0], 1)

    def test_extracts_json_with_think_and_fences(self) -> None:
        raw = '<think>reasoning {not json}</think>\n```json\n{"a": 1, "b": "{braces}"}\n```'
        self.assertEqual(extract_json_object(raw), {"a": 1, "b": "{braces}"})

    def test_rejects_missing_json(self) -> None:
        with self.assertRaises(LLMError):
            extract_json_object("plain text only")

    def test_extracts_code_and_edit_blocks(self) -> None:
        code = extract_code_block('Here:\n```ts\nimport { expect, test } from "vitest";\ntest("x", () => expect(1).toBe(1));\n```')
        self.assertIn('from "vitest"', code)
        edits = extract_edit_blocks(
            '<<<EDIT path="packages/zod/src/v4/core/errors.ts" mode="replace_exact">>>\n'
            "<<<SEARCH>>>\nexport function a() {}\n<<<REPLACE>>>\nexport function a() {}\nexport function b() {}\n<<<END EDIT>>>"
        )
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["path"], "packages/zod/src/v4/core/errors.ts")
        stray_fence = extract_edit_blocks(
            '<<<EDIT path="packages/zod/src/v4/core/errors.ts" mode="append_eof">>>\n'
            "<<<REPLACE>>>\nexport const x = 1;\n```\n<<<END EDIT>>>"
        )
        self.assertEqual(stray_fence[0]["replace"], "export const x = 1;")
        unclosed = extract_edit_blocks(
            '<<<EDIT path="packages/zod/src/v4/core/errors.ts" mode="append_eof">>>\n'
            "<<<REPLACE>>>\nexport function helper() { return 42; }"
        )
        self.assertEqual(len(unclosed), 1)
        self.assertEqual(unclosed[0]["replace"], "export function helper() { return 42; }")

    def test_gemma4_ollama_requests_disable_reasoning(self) -> None:
        captured: list[dict[str, Any]] = []

        class FakeResponse:
            def raise_for_status(self) -> None:
                pass

            def json(self) -> dict[str, Any]:
                return {"message": {"content": '{"ready":true}'}}

        class FakeClient:
            def __init__(self, timeout: float) -> None:
                self.timeout = timeout

            def __enter__(self) -> "FakeClient":
                return self

            def __exit__(self, *args: Any) -> None:
                pass

            def post(self, url: str, *, json: dict[str, Any]) -> FakeResponse:
                captured.append(json)
                return FakeResponse()

        with patch("factory.llm.httpx.Client", FakeClient):
            LLMClient(factory.config.LLMConfig(provider="ollama", model="gemma4:12b"))._call_ollama(
                system="Return JSON.",
                user="Ready?",
                temperature=0,
                max_tokens=16,
            )

        self.assertIs(captured[0]["think"], False)

    def test_ollama_request_error_includes_json_error_detail(self) -> None:
        request = httpx.Request("POST", "http://127.0.0.1:11434/api/chat")
        response = httpx.Response(400, request=request, json={"error": "input exceeds context window"})

        class FakeClient:
            def __init__(self, timeout: float) -> None:
                pass

            def __enter__(self) -> "FakeClient":
                return self

            def __exit__(self, *args: Any) -> None:
                pass

            def post(self, url: str, **kwargs: Any) -> httpx.Response:
                return response

        with patch("factory.llm.httpx.Client", FakeClient):
            with self.assertRaisesRegex(LLMRequestError, "Ollama HTTP 400: input exceeds context window"):
                LLMClient(factory.config.LLMConfig(provider="ollama"))._call_ollama(
                    system="", user="", temperature=0, max_tokens=16
                )

    def test_ollama_request_error_includes_plain_text_detail(self) -> None:
        request = httpx.Request("POST", "http://127.0.0.1:11434/api/chat")
        response = httpx.Response(400, request=request, text="invalid request payload")

        class FakeClient:
            def __init__(self, timeout: float) -> None:
                pass

            def __enter__(self) -> "FakeClient":
                return self

            def __exit__(self, *args: Any) -> None:
                pass

            def post(self, url: str, **kwargs: Any) -> httpx.Response:
                return response

        with patch("factory.llm.httpx.Client", FakeClient):
            with self.assertRaisesRegex(LLMRequestError, "Ollama HTTP 400: invalid request payload"):
                LLMClient(factory.config.LLMConfig(provider="ollama"))._call_ollama(
                    system="", user="", temperature=0, max_tokens=16
                )


class TestGitAndRepoAnalysis(unittest.TestCase):
    def test_resolves_v454_and_verifies_clean_upstream(self) -> None:
        sha = resolve_commit(REPO_ROOT, "v4.5.4")
        self.assertEqual(sha, factory.config.DEFAULT_BASE_COMMIT)
        verify_clean_base(REPO_ROOT, sha, strict_clean=False)

    def test_analyzes_five_subsystems_and_valid_p2p(self) -> None:
        profile = factory.repo_analyzer.analyze_repository(REPO_ROOT, factory.config.DEFAULT_BASE_COMMIT, p2p_sample_size=10)
        self.assertEqual(profile.kind, "zod-vitest")
        self.assertEqual(len(profile.subsystems), 5)
        self.assertEqual(len(profile.pass_to_pass_tests), 10)
        self.assertTrue(all(p.endswith(".test.ts") for p in profile.pass_to_pass_tests))
        self.assertTrue(any("currencyCode" in c for c in profile.upstream_after_base))


class TestPlannerGuards(unittest.TestCase):
    def test_rejects_bugfix_proposals(self) -> None:
        self.assertTrue(is_bugfix_proposal("Fix crash on recursive union", "Fixes a regression", "feature"))
        self.assertTrue(is_bugfix_proposal("Bugfix for parsing", "Handles error", "bugfix_hardening"))
        self.assertFalse(is_bugfix_proposal("Add schema summary formatter", "Adds new helper", "api_extension"))

    def test_detects_upstream_feature_overlap(self) -> None:
        upstream = ["cc4cd4ee feat: add z.currencyCode() over a vendored ISO 4217 list"]
        self.assertIsNotNone(overlaps_upstream("Add currencyCode validator", ["z.currencyCode"], upstream))
        self.assertIsNone(overlaps_upstream("Add error path filtering helper", ["filterErrorIssues"], upstream))


class TestGeneratorAndMutator(unittest.TestCase):
    def test_parse_module_hints_fix_type_only_runtime_error(self) -> None:
        hints = _file_specific_ts_hints("packages/zod/src/v4/classic/parse.ts")

        self.assertIn("TS1361", hints)
        self.assertIn("replace that value use with the already imported `ZodRealError`", hints)
        self.assertIn("do NOT remove its `type` modifier", hints)
        self.assertIn("use `new ZodRealError(issues)`", hints)
        self.assertIn("it has no `.create()` method", hints)

    def test_leak_guard_and_test_validation(self) -> None:
        with self.assertRaises(ValueError):
            sanitize_instruction_md("Check fix.patch for details", "packages/zod/src/v4/classic/tests/x.feature.test.ts")
        scrubbed = sanitize_instruction_md(
            "Run packages/zod/src/v4/classic/tests/x.feature.test.ts",
            "packages/zod/src/v4/classic/tests/x.feature.test.ts",
        )
        self.assertNotIn("x.feature.test.ts", scrubbed)
        clean = sanitize_instruction_md("# Add feature\nDetails here.", "packages/zod/src/v4/classic/tests/x.feature.test.ts")
        self.assertTrue(clean.endswith("\n"))

        issues = validate_test_code('import { expect, test } from "vitest"; test("a", () => { console.log(1); expect(1).toBe(1); });')
        self.assertTrue(any("console" in i for i in issues))
        self.assertEqual(
            validate_test_code('import { expect, test } from "vitest"; test("a", () => { expect(1).toBe(1); });'),
            [],
        )
        manual_issue = validate_test_code(
            'import { expect, test } from "vitest";\n'
            'import { z, summarizeIssues } from "zod/v4";\n'
            'test("summarizes issues", () => { expect(summarizeIssues([{ message: "bad", code: "invalid_type" }])).toBeDefined(); });\n'
            'test("parses input", () => { expect(z.string().safeParse(1).success).toBe(false); });',
            required_symbols=["summarizeIssues"],
        )
        self.assertTrue(any("issue-shaped objects" in issue for issue in manual_issue))
        partial_issue = validate_test_code(
            'import { expect, test } from "vitest";\n'
            'import { summarizeIssues } from "zod/v4";\n'
            'test("summarizes issues", () => { expect(summarizeIssues([{ code: "invalid_type" }])).toBeDefined(); });',
            required_symbols=["summarizeIssues"],
        )
        self.assertTrue(any("partial { code: ... } mocks" in issue for issue in partial_issue))
        self.assertEqual(
            validate_test_code(
                'import { expect, test } from "vitest";\n'
                'import type {\n  $ZodError,\n} from "zod/v4/core";\n'
                'import { groupIssues } from "zod/v4";\n'
                'test("a", () => { const fn: (e: $ZodError) => unknown = groupIssues; expect(fn).toBeDefined(); });',
                required_symbols=["groupIssues"],
            ),
            [],
        )
        self.assertTrue(
            any(
                "undeclared `$ZodError`" in msg
                for msg in validate_test_code(
                    'import { expect, test } from "vitest"; test("a", () => { const x: $ZodError = null as any; expect(x).toBeNull(); });'
                )
            )
        )
        # String literals & comments mentioning $ZodError must NOT trigger undeclared error
        self.assertEqual(
            validate_test_code(
                'import { expect, test } from "vitest";\n'
                '// handles $ZodError safely\n'
                'test("formats $ZodError", () => { expect(1).toBe(1); });'
            ),
            [],
        )
        qualified = _qualify_bare_zod_core_refs(
            'import { expect, test } from "vitest";\n'
            'import { z, $ZodError, groupIssues } from "zod/v4";\n'
            'test("for $ZodError", () => {\n'
            '  const err = null as unknown as $ZodError;\n'
            '  expect(groupIssues(err)).toBeDefined();\n'
            '});'
        )
        self.assertIn('import { z, groupIssues } from "zod/v4";', qualified)
        self.assertIn('test("for $ZodError"', qualified)
        self.assertIn("as z.core.$ZodError", qualified)
        self.assertEqual(validate_test_code(qualified, required_symbols=["groupIssues"]), [])
        ts2440 = validate_test_code(
            'import { expect, test } from "vitest";\n'
            'import { z, groupIssues } from "zod/v4";\n'
            'const groupIssues = () => ({});\n'
            'test("a", () => { expect(groupIssues()).toBeDefined(); });',
            required_symbols=["groupIssues"],
        )
        self.assertTrue(any("TS2440" in m for m in ts2440))

        base_err = {"packages/zod/src/v4/core/errors.ts": "export function prev() {}\n"}
        bad_rec = {"packages/zod/src/v4/core/errors.ts": "export function prev() {}\nexport const x = (error: any) => {\n  const out: Record<$ZodIssueCode, number> = {};\n  const issues = Array.isArray(error) ? error : error.issues;\n  const incomplete =\n};\n"}
        static_errs = validate_edits_static(base_err, bad_rec)
        self.assertTrue(any("TS2740" in e for e in static_errs))
        self.assertTrue(any("TS2339" in e for e in static_errs))
        self.assertTrue(any("TS1109" in e for e in static_errs))
        dup_fn = {"packages/zod/src/v4/core/errors.ts": "export function prev() {}\nexport function dupFn() {}\nexport const dupFn = 1;\n"}
        self.assertTrue(any("TS2323" in e for e in validate_edits_static(base_err, dup_fn)))
        overload_base = {"packages/zod/src/v4/core/errors.ts": "export function ov(a: string): string;\nexport function ov(a: number): number;\nexport function ov(a: any) { return a; }\n"}
        self.assertEqual(
            validate_edits_static(
                overload_base,
                {"packages/zod/src/v4/core/errors.ts": overload_base["packages/zod/src/v4/core/errors.ts"] + "export function brandNew() { return 1; }\n"},
            ),
            [],
        )
        self.assertTrue(
            any(
                "TS2393" in e
                for e in validate_edits_static(
                    overload_base,
                    {"packages/zod/src/v4/core/errors.ts": overload_base["packages/zod/src/v4/core/errors.ts"] + "export function ov(x: string) { return x; }\n"},
                )
            )
        )
        bad_null = validate_test_code(
            'import { expect, test } from "vitest";\n'
            'import { z, groupIssues } from "zod/v4";\n'
            'test("a", () => { expect(groupIssues(null)).toEqual({}); expect(z.string().safeParse(null).success).toBe(false); });',
            required_symbols=["groupIssues"],
            non_nullable_symbols=["groupIssues"],
        )
        self.assertTrue(any("TS2345" in m for m in bad_null))

    def test_apply_edits_and_mutation_generation(self) -> None:
        base = {"packages/zod/src/v4/core/errors.ts": "export function foo(n: number) {\n  return n >= 10;\n}\n"}
        edits = [
            CodeEdit(
                path="packages/zod/src/v4/core/errors.ts",
                mode="replace_exact",
                search="  return n >= 10;",
                replace="  return n >= 10 && n !== 42;",
            )
        ]
        updated, errs = apply_edits_in_memory(base, edits)
        self.assertEqual(errs, [])
        patch = (
            "--- a/packages/zod/src/v4/core/errors.ts\n"
            "+++ b/packages/zod/src/v4/core/errors.ts\n"
            "@@ -1,3 +1,3 @@\n"
            "-  return n >= 10;\n"
            "+  return n >= 10 && n !== 42;\n"
        )
        mutants = factory.mutator.generate_mutants(patch_text=patch, patched_files=updated, max_mutants=3)
        self.assertGreaterEqual(len(mutants), 2)
        self.assertTrue(any(">" in m.mutated_content for m in mutants))

        push_src = {
            "packages/zod/src/v4/core/errors.ts": (
                "export function groupErr(e: any) {\n"
                "  const out: any = {};\n"
                "  for (const issue of e.issues) {\n"
                "    const p = String(issue.path ?? []);\n"
                "    if (!out[p]) out[p] = [];\n"
                "    out[p].push(issue);\n"
                "  }\n"
                "  return out;\n"
                "}\n"
            )
        }
        push_patch = (
            "--- a/packages/zod/src/v4/core/errors.ts\n"
            "+++ b/packages/zod/src/v4/core/errors.ts\n"
            "+    const p = String(issue.path ?? []);\n"
            "+    if (!out[p]) out[p] = [];\n"
            "+    out[p].push(issue);\n"
        )
        push_mutants = factory.mutator.generate_mutants(patch_text=push_patch, patched_files=push_src, max_mutants=4)
        self.assertGreaterEqual(len(push_mutants), 3)
        self.assertTrue(any("void 0;" in m.mutated_content for m in push_mutants))

        ext_base = {
            "packages/zod/src/v4/classic/external.ts": 'export {\n  flattenError,\n} from "../core/index.js";\n',
            "packages/zod/src/v4/core/errors.ts": "",
            "packages/zod/src/v4/classic/from-json-schema.ts": "",
        }
        wired = _wire_external_reexports(
            [
                CodeEdit(path="packages/zod/src/v4/core/errors.ts", mode="append_eof", replace="function summarizeErr() { return 1; }\nexport { summarizeErr };"),
                CodeEdit(path="packages/zod/src/v4/classic/from-json-schema.ts", mode="append_eof", replace="export function inspectJson() { return 2; }"),
            ],
            ext_base,
            ["summarizeErr", "inspectJson"],
        )
        wired_files, wired_errs = apply_edits_in_memory(ext_base, wired)
        self.assertEqual(wired_errs, [])
        ext_out = wired_files["packages/zod/src/v4/classic/external.ts"]
        self.assertIn("summarizeErr,", ext_out)
        self.assertIn('export { inspectJson } from "./from-json-schema.js";', ext_out)

        vitest_out = 'JSON report written to /tmp/post.json\n' + json.dumps({
            "numTotalTestSuites": 1,
            "numTotalTests": 2,
            "numPassedTests": 1,
            "testResults": [{
                "status": "failed",
                "assertionResults": [
                    {"fullName": "test a", "status": "passed", "failureMessages": []},
                    {"fullName": "test b", "status": "failed", "failureMessages": ["AssertionError: expected 'x' to be 'y'"]},
                ],
            }],
        })
        tot, passed, summary = factory.docker_sandbox._parse_vitest_json_report(vitest_out)
        self.assertEqual((tot, passed), (2, 1))
        self.assertIn("FAIL test b", summary)
        self.assertIn("expected 'x' to be 'y'", summary)
        sample_tests = 'test("ok", () => {\n  expect(1).toBe(1);\n});\ntest("test b", () => {\n  expect("x").toBe("y");\n});\n'
        blk = _extract_failing_test_block(sample_tests, "FAIL test b:", [])
        self.assertIn('test("test b"', blk)
        self.assertNotIn('test("ok"', blk)


class TestHarborPackaging(unittest.TestCase):
    def test_harbor_package_loads_with_harbor_task_model(self) -> None:
        profile = factory.repo_analyzer.analyze_repository(REPO_ROOT, factory.config.DEFAULT_BASE_COMMIT, p2p_sample_size=3)
        idea = PlannedTaskIdea(
            task_id="TASK-1",
            subsystem_key="error_diagnostics",
            title="Add structured issue path formatter",
            category="api_extension",
            difficulty="easy",
            target_files=["packages/zod/src/v4/core/errors.ts"],
            public_symbols=["formatIssuePaths"],
            summary="Formats Zod issues into readable dot-path lines.",
            behavior_rules=["Formats nested paths", "Handles empty issues"],
            acceptance_criteria=["AC1 formats root", "AC2 formats nested", "AC3 handles empty"],
            test_file_path="packages/zod/src/v4/classic/tests/task-1-path-fmt.feature.test.ts",
        )
        draft = GeneratedTaskDraft(
            idea=idea,
            instruction_md="# Add structured issue path formatter\n",
            test_file_path=idea.test_file_path,
            test_code='import { expect, test } from "vitest";\ntest("sample", () => { expect(1).toBe(1); });\n',
            edits=[CodeEdit(path="packages/zod/src/v4/core/errors.ts", search="x", replace="y")],
        )
        with tempfile.TemporaryDirectory() as tmp:
            pkg_dir = write_harbor_task_package(
                output_dir=Path(tmp),
                draft=draft,
                patch_text="--- a/x\n+++ b/x\n",
                profile=profile,
                repo_url="https://github.com/colinhacks/zod",
                base_ref="v4.5.4",
                index=1,
            )
            loaded = Task(pkg_dir)
            self.assertEqual(loaded.config.metadata["base_commit"], factory.config.DEFAULT_BASE_COMMIT)
            self.assertEqual(loaded.config.metadata["harbor_version"], "0.25.x")
            self.assertEqual(json.loads((pkg_dir / "tests" / "fail_to_pass.json").read_text()), [idea.test_file_path])
            self.assertEqual(len(json.loads((pkg_dir / "tests" / "pass_to_pass.json").read_text())), 3)
            self.assertNotIn("\r\n", (pkg_dir / "tests" / "test.sh").read_text())
            self.assertNotIn("\r\n", (pkg_dir / "solution" / "solve.sh").read_text())


if __name__ == "__main__":
    unittest.main()
