"""Configuration models and constants for the Zod Track 1 Coding Task Factory."""

from __future__ import annotations

import os
from pathlib import Path
from pydantic import BaseModel, Field

DEFAULT_BASE_REF = "v4.5.4"
DEFAULT_BASE_COMMIT = "e8e206fa33ac5fe7ce20a2beb12d57b1cb3df653"
DEFAULT_REPO_URL = "https://github.com/colinhacks/zod"
DEFAULT_DOCKER_IMAGE = "zod-harbor-base:v4.5.4"
DEFAULT_PNPM_VERSION = "10.12.1"
DEFAULT_NODE_IMAGE = "node:24-bookworm-slim"

# Paths that belong to the hackathon task factory submission wrapper when placed
# inside a checkout of colinhacks/zod, kept strictly separate from upstream Zod sources.
SUBMISSION_OWNED_TOP_LEVEL = frozenset({
    "factory",
    "tests_factory",
    "generated_tasks",
    "validation_evidence",
    "validation_evidence_gemma4",
    "docs",
    "HACKATHON_README.md",
    "pyproject.toml",
    "zod_task_factory.egg-info",
    "build",
    ".pytest_cache",
    "__pycache__",
    ".venv",
    "harbor-runs",
    "jobs",
})

FEATURE_CATEGORIES = (
    "feature",
    "api_extension",
    "behavior_change",
    "schema_rule",
    "composition",
)

DIFFICULTIES = ("easy", "medium", "hard")

BUGFIX_FORBIDDEN_RE_TERMS = (
    "bugfix",
    "bug-fix",
    "bug fix",
    "fix bug",
    "regression fix",
    "crash fix",
    "hotfix",
)


class LLMConfig(BaseModel):
    """LLM backend configuration supporting local Ollama and cloud API keys."""

    provider: str = Field(default_factory=lambda: os.environ.get("ZOD_FACTORY_PROVIDER", "ollama"))
    model: str = Field(default_factory=lambda: os.environ.get("ZOD_FACTORY_MODEL", "qwen2.5-coder:3b"))
    base_url: str = Field(default_factory=lambda: os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434"))
    api_key_env: str | None = None
    timeout_sec: float = Field(
        default_factory=lambda: float(os.environ.get("ZOD_FACTORY_TIMEOUT_SEC", "180.0")),
        gt=0,
    )
    temperature_planner: float = 0.3
    temperature_author: float = 0.05
    num_ctx: int = Field(default_factory=lambda: int(os.environ.get("ZOD_FACTORY_NUM_CTX", "8192")), gt=0)


class FactoryConfig(BaseModel):
    """Top-level configuration for a factory generation and validation run."""

    repo_dir: Path
    output_dir: Path
    evidence_dir: Path
    base_ref: str = DEFAULT_BASE_REF
    base_commit: str = DEFAULT_BASE_COMMIT
    repo_url: str = DEFAULT_REPO_URL
    task_count: int = 5
    max_repair_rounds: int = 2
    docker_image: str = DEFAULT_DOCKER_IMAGE
    run_harbor: bool = True
    run_mutation: bool = True
    strict_clean: bool = False
    p2p_sample_size: int = 12
    target_subsystems: list[str] = Field(default_factory=list)
    llm: LLMConfig = Field(default_factory=LLMConfig)
