# Technical Explanation

## Objective and repository baseline

The factory automates Track 1 feature-task creation for `colinhacks/zod`. It
starts from upstream tag `v4.5.4`, commit
`e8e206fa33ac5fe7ce20a2beb12d57b1cb3df653`. The repository analyzer reads the
base commit from Git rather than trusting modified working-tree source files.
Submission-owned files and outputs are isolated from upstream Zod paths.

Tasks are new API or behavior additions. Bug-fix proposals, duplicate public
symbols, proposals overlapping later upstream commits, and proposals too
similar to accepted or rejected ideas are filtered before implementation.
For a five-task run, the planner rotates through the repository's five
analyzed subsystems and asks for distinct behavior, rules, and public APIs.
If a proposal cannot be planned or verified, its retries rotate across the
available subsystems rather than repeatedly exhausting only the preferred one.
If planning cannot be completed, the validation report records the failed task
and stage; unrecoverable model API errors stop immediately instead of consuming
retries in other subsystems.

## Pipeline

1. Resolve and verify the requested base ref; reject modified upstream files.
2. Analyze source files, candidate subsystems, existing tests, and upstream
   commits after the base.
3. Ensure a Docker image built from the pinned Zod commit, Node 24, and pinned
   pnpm is available.
4. Ask the configured LLM to plan a task, write its specification, and propose
   source edits. Static checks reject bug-fix wording and invalid edits.
5. Apply candidate source edits only in memory and use Docker to type-check,
   lint, and run selected pass-to-pass (P2P) tests. Generate feature tests
   (fail-to-pass, or F2P) from the specification and compiled API signatures.
6. Verify F2P fails on the unmodified base, passes with the patch, and leaves
   P2P tests green. Run the package build and optional mutation analysis.
7. Write a Harbor task package containing the instruction, patch, test runner,
   base metadata, and environment Dockerfile. By default, run Harbor's `nop`
   and `oracle` checks.

No candidate source patch is applied to the user's checkout. Docker commands
operate on a disposable container based on the pinned base image.

## Task package interface

Each generated task contains `instruction.md`, `solution/fix.patch`,
`solution/solve.sh`, `tests/test.sh`, `tests/fail_to_pass.json`,
`tests/pass_to_pass.json`, feature-test files under `tests/files/`, an
`environment/Dockerfile`, and `task.toml`. The task metadata records the
repository URL, base ref/commit, and Harbor version. The runner executes P2P
before F2P so a regression failure cannot be mistaken for a successful feature
test run.

The F2P suite is checked before and after the patch. The pre-patch check guards
against tests that accidentally pass without the feature; the post-patch check
requires all generated tests to pass. Mutation testing records which generated
mutants are killed as additional evidence of test sensitivity.

Harbor validation passing means `nop` earns `0.0` (the feature tests fail
without a patch) and `oracle` earns `1.0` (the reference patch passes them).
Therefore, a `nop` reward of `0.0` is expected, not a failed task.

## Models and configuration

The default backend is local Ollama with `qwen2.5-coder:3b`. The LLM client
also supports OpenAI-compatible endpoints, Gemini, and Anthropic. Model name,
provider, endpoint, and API keys are configuration, not source constants;
credentials are read from environment variables and must not be checked in.
Run reports include model names, call counts, latency, and token counts when
the provider returns them. For Ollama model names beginning with `gemma4`,
requests disable the model's optional reasoning mode; this keeps generation
focused on the required response and avoids reasoning-token latency.

LLM outputs are untrusted input. The factory parses structured responses,
validates required fields and edits, constrains edit targets to repository
files, checks test source statically, and compiles/runs candidates in a
container before packaging them. Generated test code must obtain real Zod
issues from `safeParse` rather than hand-crafted issue objects.

## Reproducibility and validation

The default submission command requests five tasks and keeps Harbor and
mutation validation enabled:

```powershell
python -m factory.cli generate --repo . --count 5
```

For a Gemma 4 12B run, use the lower context window and longer model timeout:

```powershell
$env:ZOD_FACTORY_NUM_CTX = "4096"
python -m factory.cli generate --repo . --count 5 --provider ollama --model gemma4:12b --llm-timeout-sec 3600 --out generated_tasks\submission --evidence validation_evidence\submission
```

The base commit, task records, validation outcomes, timing, mutation scores,
and LLM telemetry are written to
`validation_evidence/submission/validation_report.json` for this run (or
`validation_evidence/validation_report.json` for the default command).
Failed verification records also retain the latest generated test and
diagnostics so a failed run can be debugged without regenerating the task.
The task manifest for this run is `generated_tasks/submission/tasks.jsonl`
(or `generated_tasks/tasks.jsonl` for the default command). The standalone
Harbor command re-runs the `nop` and `oracle` checks for existing task folders.
It supports bounded parallel validation (`--workers 2` by default), because
task packages are isolated and their `nop`/`oracle` runs write to task-specific
evidence folders. Task generation remains sequential: each planner receives
the already accepted ideas so it can reject duplicate or overlapping tasks.
Unit tests are run with:

```powershell
python -m unittest tests_factory.test_factory
```

The factory unit suite does not replace full generation or Harbor integration
validation. Submission evidence should retain the actual command output and
generated report; do not describe an unexecuted integration check as passing.

## Assumptions and limitations

- Docker Desktop must be running and its CLI available on `PATH`; `--skip-harbor`
  does not disable Docker sandbox checks.
- The task environment must be able to fetch the public upstream repository
  and package dependencies during its Docker build.
- LLM planning and implementation are nondeterministic. The base commit,
  prompts' validation gates, test commands, and generated evidence are
  recorded, but a rerun is not guaranteed to reproduce identical task text.
- A task is retained only after the factory's checks pass. Harbor validation
  remains the final package-level check, and reviewers should inspect task
  clarity and substantive variation in addition to the automated metrics.
