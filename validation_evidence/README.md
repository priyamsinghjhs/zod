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
