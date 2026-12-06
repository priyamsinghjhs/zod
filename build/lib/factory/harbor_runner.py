"""Harbor 0.25.x CLI validation runner for nop (expected 0.0) and oracle (expected 1.0)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class HarborAgentRunResult:
    agent: str
    passed: bool
    reward: float | None
    expected_reward: float
    exit_code: int
    run_dir: Path
    result_json_path: Path | None = None
    error: str = ""


def find_harbor_executable() -> str:
    """Locate the `harbor` 0.25.x CLI executable on PATH or in Python Scripts."""
    found = shutil.which("harbor")
    if found:
        return found
    candidates = [
        Path(sys.executable).parent / "Scripts" / "harbor.exe",
        Path(sys.executable).parent / "harbor.exe",
        Path.home() / "AppData" / "Roaming" / "Python" / f"Python{sys.version_info.major}{sys.version_info.minor}" / "Scripts" / "harbor.exe",
    ]
    for cand in candidates:
        if cand.exists():
            return str(cand)
    raise FileNotFoundError("Could not locate `harbor` CLI executable. Install via `pip install \"harbor==0.25.*\"`.")


def _extract_reward(run_root: Path, agent: str) -> tuple[float | None, Path | None, str]:
    result_files = sorted(run_root.glob("**/result.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    # Top-level job result.json has stats.evals.<agent>__adhoc.metrics[0].mean
    for rf in result_files:
        try:
            data = json.loads(rf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if "stats" in data:
            evals = (data.get("stats") or {}).get("evals") or {}
            for key, block in evals.items():
                if key.startswith(f"{agent}__") or key == agent:
                    if block.get("n_errors", 0) > 0:
                        exc_stats = block.get("exception_stats") or {}
                        return None, rf, f"Harbor trial error: {exc_stats}"
                    metrics = block.get("metrics") or []
                    if metrics and "mean" in metrics[0]:
                        return float(metrics[0]["mean"]), rf, ""
        if "verifier_result" in data and data.get("verifier_result"):
            rewards = (data["verifier_result"] or {}).get("rewards") or {}
            if "reward" in rewards:
                return float(rewards["reward"]), rf, ""
    return None, (result_files[0] if result_files else None), "Missing reward in Harbor result.json"


def run_harbor_check(
    *,
    task_dir: Path,
    agent: str,
    out_dir: Path,
    expected_reward: float,
    harbor_bin: str | None = None,
) -> HarborAgentRunResult:
    """Execute `harbor run -p <task_dir> -a <agent> -k 1 -o <out_dir> --no-delete -y`."""
    exe = harbor_bin or find_harbor_executable()
    if out_dir.exists():
        shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        exe,
        "run",
        "-p",
        str(task_dir),
        "-a",
        agent,
        "-k",
        "1",
        "-o",
        str(out_dir),
        "--no-delete",
        "-y",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
    )
    reward, result_path, err = _extract_reward(out_dir, agent)
    ok = (
        proc.returncode == 0
        and reward is not None
        and abs(reward - expected_reward) < 1e-6
    )
    if not ok and not err:
        err = f"Expected reward {expected_reward}, got {reward} (exit={proc.returncode}).\n{proc.stderr[-1000:]}"
    return HarborAgentRunResult(
        agent=agent,
        passed=ok,
        reward=reward,
        expected_reward=expected_reward,
        exit_code=proc.returncode,
        run_dir=out_dir,
        result_json_path=result_path,
        error=err,
    )


def validate_task_with_harbor(
    *,
    task_dir: Path,
    evidence_runs_dir: Path,
) -> dict[str, Any]:
    """Run both Harbor nop (0.0) and oracle (1.0) validation passes for a task folder."""
    harbor_bin = find_harbor_executable()
    nop_res = run_harbor_check(
        task_dir=task_dir,
        agent="nop",
        out_dir=evidence_runs_dir / task_dir.name / "nop",
        expected_reward=0.0,
        harbor_bin=harbor_bin,
    )
    oracle_res = run_harbor_check(
        task_dir=task_dir,
        agent="oracle",
        out_dir=evidence_runs_dir / task_dir.name / "oracle",
        expected_reward=1.0,
        harbor_bin=harbor_bin,
    )
    return {
        "task_folder": task_dir.name,
        "harbor_passed": nop_res.passed and oracle_res.passed,
        "nop": {
            "passed": nop_res.passed,
            "reward": nop_res.reward,
            "expected": 0.0,
            "exit_code": nop_res.exit_code,
            "result_json": str(nop_res.result_json_path or ""),
            "error": nop_res.error,
        },
        "oracle": {
            "passed": oracle_res.passed,
            "reward": oracle_res.reward,
            "expected": 1.0,
            "exit_code": oracle_res.exit_code,
            "result_json": str(oracle_res.result_json_path or ""),
            "error": oracle_res.error,
        },
    }
