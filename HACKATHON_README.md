# Zod Track 1 Coding Task Factory

This project generates feature-development benchmark tasks for
[`colinhacks/zod`](https://github.com/colinhacks/zod). Each task is based on the
clean `v4.5.4` commit (`e8e206fa33ac5fe7ce20a2beb12d57b1cb3df653`) and packaged
for Harbor 0.25.x.

## Requirements

- Python 3.11 or newer
- Git
- Docker Desktop running Linux containers
- Harbor CLI 0.25.x (installed with the project dependencies)
- An LLM provider: Ollama locally, or a supported cloud provider

For the default local model, install and start Ollama, then pull the model:

```powershell
ollama pull qwen2.5-coder:3b
```

For cloud providers, supply credentials in environment variables; never commit
API keys. The supported provider names are `openai`, `openai-compatible`,
`gemini`, and `anthropic`.

OpenAI-compatible requests retry HTTP 429 and retryable 5xx responses with
bounded exponential backoff. A 429 may still stop the run after retries if
the account is out of quota or the requested model is unavailable. The CLI
reports quota/billing errors separately from rate limits; verify the provider's
model access, billing, and rate-limit dashboard before repeating a failed run.

## Install

From the root of this checkout, in PowerShell:

```powershell
py -3.11 -m venv .venv-factory
.\.venv-factory\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
```

If PowerShell blocks activation, use the venv interpreter directly:
`.venv-factory\Scripts\python.exe`.

## Generate the five-task submission set

Run from the root of the clean Zod checkout:

```powershell
python -m factory.cli generate --repo . --count 5
```

The default provider/model are Ollama and `qwen2.5-coder:3b`. They can be
overridden explicitly, for example:

```powershell
python -m factory.cli generate --repo . --count 5 --provider ollama --model qwen2.5-coder:3b
```

Gemma 4 models are also supported through Ollama. Requests disable Gemma's
optional reasoning mode to avoid unnecessary latency:

```powershell
python -m factory.cli generate --repo . --count 5 --provider ollama --model gemma4:12b --skip-harbor --out generated_tasks\gemma4 --evidence validation_evidence\gemma4
python -m factory.cli validate-harbor --tasks-dir generated_tasks\gemma4 --evidence validation_evidence\gemma4 --workers 2
```

On memory-constrained hosts, reduce Ollama's context window before generation
(the default is 8192 tokens). For example:

```powershell
$env:ZOD_FACTORY_NUM_CTX = "4096"
python -m factory.cli generate --repo . --count 5 --provider ollama --model gemma4:12b --skip-harbor --out generated_tasks\gemma4-4k --evidence validation_evidence\gemma4-4k
```

Slow local models can exceed the default 900-second request timeout. For the
submission's Gemma 4 12B run, use a 4k context and a one-hour timeout:

```powershell
$env:ZOD_FACTORY_NUM_CTX = "4096"
python -m factory.cli generate --repo . --count 5 --provider ollama --model gemma4:12b --llm-timeout-sec 3600 --out generated_tasks\submission --evidence validation_evidence\submission
```

`--llm-timeout-sec` can be adjusted per run, or set through
`$env:ZOD_FACTORY_TIMEOUT_SEC` in PowerShell.

The factory verifies the base commit, analyzes the repository, builds/reuses a
Docker verification image, generates each feature and its tests, checks the
patch in Docker, and packages accepted tasks. Harbor `nop` and `oracle`
validation and mutation testing run by default. `--skip-harbor` skips only the
Harbor validation pass; Docker is still required for compilation and test
verification. `--skip-mutation` skips the recommended mutation analysis.
For a passing Harbor check, `nop=0.0` is expected (tests fail without the
solution) and `oracle=1.0` is expected (tests pass with the reference patch).

Generated packages are written to `generated_tasks/`; task metadata, model
telemetry, sandbox results, and validation summaries are written under
`validation_evidence/`. The report records the base commit and task-level
results. Keep those generated deliverables with the submission.

To re-run Harbor validation for existing packages:

```powershell
python -m factory.cli validate-harbor --tasks-dir generated_tasks --evidence validation_evidence --workers 2
```

For a five-task run, Harbor validation can be deferred and run two packages at
a time after generation:

```powershell
python -m factory.cli generate --repo . --count 5 --skip-harbor
python -m factory.cli validate-harbor --tasks-dir generated_tasks --evidence validation_evidence --workers 2
```

The worker count is bounded to avoid overloading Docker. Generation itself
remains sequential so each planner sees the tasks already accepted and can
enforce substantive variation.

## Tests

Run the factory's unit tests:

```powershell
python -m unittest tests_factory.test_factory
```

The tests cover repository/base-commit checks, task generation guards,
Harbor-package loading, static test validation, Docker error handling, and
bounded parallel Harbor validation.
The Harbor `nop`/`oracle` runs are separate integration checks and require
Docker.

## Submission contents

- `factory/`: generator, repository analyzer, Docker sandbox, Harbor packaging,
  and CLI.
- `tests_factory/`: factory unit tests.
- `generated_tasks/`: generated Harbor task packages.
- `validation_evidence/`: machine-readable run results and validation evidence.
- `docs/TECHNICAL_EXPLANATION.md`: architecture, assumptions, and validation
  design.

The walkthrough video is a separate submission artifact; it should show a real
generation/validation run and its resulting task packages, not simulated
output.
