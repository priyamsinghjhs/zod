"""Git utilities enforcing clean base commits and reading repo snapshots cleanly."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from factory.config import SUBMISSION_OWNED_TOP_LEVEL

COMMIT_HASH_RE = re.compile(r"^[0-9a-f]{40}$")


class GitRepoError(RuntimeError):
    """Raised when repository verification or git inspection fails."""


def run_git(repo_dir: Path, args: list[str], *, check: bool = True) -> str:
    """Run a git command in `repo_dir` and return stripped UTF-8 stdout."""
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        raise GitRepoError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def resolve_commit(repo_dir: Path, ref: str) -> str:
    """Resolve a git ref or tag to a 40-character lowercase SHA-1 commit hash."""
    sha = run_git(repo_dir, ["rev-parse", f"{ref}^{{commit}}"]).strip().lower()
    if not COMMIT_HASH_RE.match(sha):
        raise GitRepoError(f"Resolved invalid commit hash for {ref!r}: {sha!r}")
    return sha


def verify_clean_base(
    repo_dir: Path,
    base_commit: str,
    *,
    strict_clean: bool = False,
) -> None:
    """Ensure no upstream source/config/test files are modified relative to `base_commit`."""
    if not COMMIT_HASH_RE.match(base_commit):
        raise GitRepoError(f"base_commit must be a 40-character hex hash, got {base_commit!r}")

    diff_out = run_git(repo_dir, ["diff", "--name-only", base_commit]).splitlines()
    upstream_modified = [
        p.strip()
        for p in diff_out
        if p.strip() and p.strip().split("/")[0] not in SUBMISSION_OWNED_TOP_LEVEL
    ]
    if upstream_modified:
        raise GitRepoError(
            "Repository has modified upstream files relative to base commit "
            f"{base_commit[:12]}: {upstream_modified[:10]}"
        )

    porcelain = run_git(repo_dir, ["status", "--porcelain"]).splitlines()
    dirty_paths: list[str] = []
    for line in porcelain:
        if len(line) < 4:
            continue
        path_part = line[3:].strip().strip('"').replace("\\", "/")
        top = path_part.split("/")[0]
        if not strict_clean and top in SUBMISSION_OWNED_TOP_LEVEL:
            continue
        dirty_paths.append(path_part)

    if dirty_paths:
        raise GitRepoError(
            "Tasks cannot start from a modified repository; found uncommitted changes in: "
            f"{dirty_paths[:10]}"
        )


def list_files_at_commit(repo_dir: Path, base_commit: str) -> list[str]:
    """List all tracked file paths strictly from the `base_commit` tree object."""
    out = run_git(repo_dir, ["ls-tree", "-r", "--name-only", base_commit])
    return [line.strip() for line in out.splitlines() if line.strip()]


def read_file_at_commit(repo_dir: Path, base_commit: str, rel_path: str) -> str:
    """Read UTF-8 text of `rel_path` strictly from `base_commit`."""
    norm = rel_path.replace("\\", "/").lstrip("/")
    return run_git(repo_dir, ["show", f"{base_commit}:{norm}"])


def upstream_commits_after(repo_dir: Path, base_commit: str, *, limit: int = 80) -> list[str]:
    """Return upstream commit subjects after `base_commit` (e.g. on origin/main) to prevent upstream overlap."""
    candidates = ["origin/main", "main"]
    for ref in candidates:
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--verify", ref],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            log = run_git(
                repo_dir,
                ["log", f"{base_commit}..{ref}", f"-n{limit}", "--oneline"],
                check=False,
            )
            return [line.strip() for line in log.splitlines() if line.strip()]
    return []
