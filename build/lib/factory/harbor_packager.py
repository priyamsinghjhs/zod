"""Harbor 0.25.x task package writer and structural validator."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from harbor.models.task.task import Task

from factory.config import DEFAULT_NODE_IMAGE, DEFAULT_PNPM_VERSION
from factory.generator import GeneratedTaskDraft
from factory.repo_analyzer import RepoProfile


def slugify(text: str, max_len: int = 44) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:max_len].strip("-")
    return slug or "task"


def _write_lf(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = content.replace("\r\n", "\n")
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(normalized)


def _toml_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ").strip()


def render_task_toml(
    *,
    draft: GeneratedTaskDraft,
    profile: RepoProfile,
    repo_url: str,
    base_ref: str,
    folder_name: str,
) -> str:
    idea = draft.idea
    return (
        'version = "1.0"\n\n'
        "[task]\n"
        f'name = "zod-factory/{_toml_escape(folder_name)}"\n'
        'version = "1.0.0"\n'
        f'description = "{_toml_escape(idea.title)}"\n'
        f'keywords = ["zod", "typescript", "{_toml_escape(idea.category)}", "{_toml_escape(idea.difficulty)}"]\n\n'
        "[metadata]\n"
        'author_name = "zod-task-factory"\n'
        f'task_id = "{_toml_escape(idea.task_id)}"\n'
        f'title = "{_toml_escape(idea.title)}"\n'
        f'category = "{_toml_escape(idea.category)}"\n'
        f'difficulty = "{_toml_escape(idea.difficulty)}"\n'
        'repository = "colinhacks/zod"\n'
        f'repository_url = "{_toml_escape(repo_url)}"\n'
        f'base_commit = "{profile.base_commit}"\n'
        f'base_ref = "{_toml_escape(base_ref)}"\n'
        'base_commit_verified = true\n'
        f'language = "{_toml_escape(profile.language)}"\n'
        f'test_runner = "{_toml_escape(profile.test_runner)}"\n'
        f'license = "{_toml_escape(profile.license)}"\n'
        'harbor_version = "0.25.x"\n\n'
        "[verifier]\n"
        "timeout_sec = 600.0\n\n"
        "[agent]\n"
        "timeout_sec = 600.0\n\n"
        "[environment]\n"
        "build_timeout_sec = 900.0\n"
        "cpus = 2\n"
        "memory_mb = 4096\n"
        "storage_mb = 10240\n"
    )


def render_dockerfile(*, repo_url: str, base_commit: str) -> str:
    git_url = repo_url.rstrip("/")
    if not git_url.endswith(".git"):
        git_url += ".git"
    return (
        f"FROM {DEFAULT_NODE_IMAGE}\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates bash && rm -rf /var/lib/apt/lists/*\n"
        f"RUN corepack enable && corepack prepare pnpm@{DEFAULT_PNPM_VERSION} --activate\n"
        "WORKDIR /app\n"
        f'RUN git clone "{git_url}" /app \\\n'
        f'    && git checkout "{base_commit}" \\\n'
        "    && pnpm config set fetch-retries 5 \\\n"
        "    && pnpm config set fetch-retry-mintimeout 20000 \\\n"
        "    && pnpm install --frozen-lockfile \\\n"
        "    && pnpm build\n"
        'CMD ["sleep", "infinity"]\n'
    )


def render_solve_sh() -> str:
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
        "cd /app\n"
        'git apply --check "${SCRIPT_DIR}/fix.patch"\n'
        'git apply "${SCRIPT_DIR}/fix.patch"\n'
        "pnpm build\n"
    )


def render_test_sh(*, f2p_tests: list[str], p2p_tests: list[str]) -> str:
    p2p_quoted = " ".join(f'"{p}"' for p in p2p_tests)
    f2p_quoted = " ".join(f'"{p}"' for p in f2p_tests)
    template = """#!/usr/bin/env bash
set -u
mkdir -p /logs/verifier
cd /app
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -d "${SCRIPT_DIR}/files" ]; then
  cp -r "${SCRIPT_DIR}/files/." /app/
fi

# 1. Existing regression suite (pass_to_pass): any failure yields reward 0.0
P2P_TESTS=(__P2P_QUOTED__)
if [ "${#P2P_TESTS[@]}" -gt 0 ]; then
  if ! pnpm exec vitest run "${P2P_TESTS[@]}"; then
    echo "Regression (pass_to_pass) suite failed -> reward 0.0"
    echo "0.0" > /logs/verifier/reward.txt
    exit 0
  fi
fi

# 2. Feature tests (fail_to_pass): Vitest runs runtime, AOT compile-mode, and TS typecheck
F2P_TESTS=(__F2P_QUOTED__)
if [ "${#F2P_TESTS[@]}" -eq 0 ]; then
  echo "0.0" > /logs/verifier/reward.txt
  exit 0
fi

rm -f /tmp/f2p-results.json
pnpm exec vitest run --reporter=json --outputFile=/tmp/f2p-results.json "${F2P_TESTS[@]}"
VITEST_EXIT=$?

node -e '
const fs = require("fs");
let reward = "0.0";
try {
  const data = JSON.parse(fs.readFileSync("/tmp/f2p-results.json", "utf8"));
  const total = Number(data.numTotalTests || 0);
  const passed = Number(data.numPassedTests || 0);
  const failed = Number(data.numFailedTests || 0);
  if (total > 0 && passed === total && failed === 0 && Number(process.argv[1]) === 0) {
    reward = "1.0";
  } else if (total > 0 && passed > 0) {
    reward = (passed / total).toFixed(4);
  }
} catch {
  reward = "0.0";
}
fs.writeFileSync("/logs/verifier/reward.txt", reward + "\\n");
console.log("Harbor verifier reward:", reward);
' "$VITEST_EXIT"
"""
    return template.replace("__P2P_QUOTED__", p2p_quoted).replace("__F2P_QUOTED__", f2p_quoted)


def write_harbor_task_package(
    *,
    output_dir: Path,
    draft: GeneratedTaskDraft,
    patch_text: str,
    profile: RepoProfile,
    repo_url: str,
    base_ref: str,
    index: int,
) -> Path:
    """Assemble and Harbor-validate a complete Harbor 0.25.x task package folder."""
    folder_name = f"task-{index:02d}-{slugify(draft.idea.title)}"
    task_dir = output_dir / folder_name
    task_dir.mkdir(parents=True, exist_ok=True)

    _write_lf(task_dir / "instruction.md", draft.instruction_md)
    _write_lf(
        task_dir / "task.toml",
        render_task_toml(
            draft=draft,
            profile=profile,
            repo_url=repo_url,
            base_ref=base_ref,
            folder_name=folder_name,
        ),
    )
    _write_lf(
        task_dir / "environment" / "Dockerfile",
        render_dockerfile(repo_url=repo_url, base_commit=profile.base_commit),
    )
    _write_lf(task_dir / "solution" / "fix.patch", patch_text)
    _write_lf(task_dir / "solution" / "solve.sh", render_solve_sh())

    test_rel = draft.test_file_path.replace("\\", "/").lstrip("/")
    _write_lf(task_dir / "tests" / "files" / Path(*test_rel.split("/")), draft.test_code)
    _write_lf(
        task_dir / "tests" / "fail_to_pass.json",
        json.dumps([test_rel], indent=2) + "\n",
    )
    _write_lf(
        task_dir / "tests" / "pass_to_pass.json",
        json.dumps(profile.pass_to_pass_tests, indent=2) + "\n",
    )
    _write_lf(
        task_dir / "tests" / "test.sh",
        render_test_sh(f2p_tests=[test_rel], p2p_tests=profile.pass_to_pass_tests),
    )

    # Validate directly against Harbor 0.25.x Task loader
    loaded = Task(task_dir)
    assert loaded.paths.instruction_path.exists()
    assert loaded.paths.solve_path.exists()
    assert loaded.paths.test_path.exists()
    return task_dir
