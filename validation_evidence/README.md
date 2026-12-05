# Validation Evidence

This directory is reserved for evidence produced by real factory runs.

- `unit-test-transcript.txt` records the factory unit test run.
- `generation_transcript.txt` records the five-task generation and validation
  run.
- `validation_report.json` records per-task sandbox results, mutation scores,
  model telemetry, and Harbor outcomes.
- `harbor_runs/` contains raw Harbor `nop` and `oracle` run artifacts.

## Manual fix recorded

The generated QA test failure reported TS2345 for an issue-shaped literal with
`message` and `code` fields but no `path`. The static test validator previously
only rejected mocks containing `path` and skipped the check if any other test
used `safeParse`. It now rejects issue-shaped `code`/`message` literals
regardless of field order or other tests in the same file. The focused
regression case is included in `tests_factory/test_factory.py`.

The factory unit test transcript is the evidence for that change; generation
and Harbor results are recorded separately and must be inspected before
claiming a full submission validation pass.

The unit suite also verifies that Harbor validation uses two concurrent
workers when requested, keeps report order deterministic, and fails clearly
when no task packages exist.

## Current submission status

The retained sample `task-01-group-issues-by-path` passed its sandbox checks:
15/15 F2P tests, P2P, type-check, build, and all 3 mutation checks. Harbor
reported the expected `nop=0.0` and `oracle=1.0`. The aggregate report still
records only 1 of 5 requested tasks, so it is not a complete five-task
submission.

The latest `gemma4:12b` attempt is recorded under `gemma4/`. It stopped after
Ollama returned HTTP 500 during source generation while the machine had less
than 1 GB of free RAM; it did not produce an additional package. Do not count
that attempt as a successful generation or Harbor run.

A subsequent `qwen2.5-coder:3b` run exercised retries across the five
subsystems but produced no accepted package. The model proposed duplicate
exports, invalid test mocks, and TypeScript-incompatible APIs. Its transcript
is `qwen3b-final/generation_transcript.txt`; do not count it as a passing run.
The retry/reporting changes were then covered by the factory unit tests.

The `openai-no-key-check/` diagnostic run verifies that missing credentials
stop after one request, return a clean CLI error, and write a structured
`LLM_REQUEST_FAILED` report. It deliberately makes no network request and does
not validate model access or count as a generated task.
