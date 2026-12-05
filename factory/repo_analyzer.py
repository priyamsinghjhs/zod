"""Repository analyzer reading strictly from an unmodified git base_commit."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory.git_utils import (
    list_files_at_commit,
    read_file_at_commit,
    upstream_commits_after,
)

EXPORT_VALUE_RE = re.compile(
    r"^\s*export\s+(?:async\s+)?(?:function|const|class|enum)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)

EXPORT_RE = re.compile(
    r"^\s*export\s+(?:async\s+)?(?:function|const|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)

METHOD_RE = re.compile(
    r"^\s*(?:public\s+)?([a-zA-Z_$][\w$]*)\s*(?:<[^>{]+>)?\s*\([^)]*\)\s*(?::\s*[^;{]+)?\s*[;{]",
    re.MULTILINE,
)


@dataclass
class SubsystemSpec:
    """Architectural subsystem group used to drive substantive task variation."""

    key: str
    category: str
    difficulty: str
    description: str
    files: list[str]
    example_tests: list[str] = field(default_factory=list)
    export_guide: str = ""
    anchor_terms: list[str] = field(default_factory=list)


def extract_anchored_view(
    content: str,
    query_terms: list[str],
    *,
    max_chars: int = 7500,
) -> str:
    """Extract header imports + keyword-anchored slices + tail so large TS files show exact relevant patterns."""
    if len(content) <= max_chars:
        return content

    lines = content.splitlines()
    n = len(lines)
    header_end = 18 if n > 300 else min(40, n)
    tail_count = 25 if n > 300 else 60
    ranges: list[tuple[int, int]] = [(0, min(header_end, n)), (max(0, n - tail_count), n)]

    lowered_terms = [t.lower() for t in query_terms if len(t) >= 3]
    hit_scores: list[tuple[int, int]] = []
    for idx, line in enumerate(lines):
        low = line.lower()
        score = sum(
            (3 if "export " in low else 1) for term in lowered_terms if term in low
        )
        if score > 0:
            hit_scores.append((score, idx))

    hit_scores.sort(key=lambda item: (-item[0], item[1]))
    chosen_centers: list[int] = []
    for _, idx in hit_scores:
        if all(abs(idx - c) > 65 for c in chosen_centers):
            chosen_centers.append(idx)
            ranges.append((max(0, idx - 22), min(n, idx + 40)))
        if len(chosen_centers) >= 4:
            break

    ranges.sort()
    merged: list[tuple[int, int]] = []
    for start, end in ranges:
        if not merged or start > merged[-1][1] + 5:
            merged.append((start, end))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))

    parts: list[str] = []
    prev_end = 0
    for start, end in merged:
        if start > prev_end:
            parts.append(f"/* ... [lines {prev_end + 1}-{start} omitted] ... */")
        parts.append("\n".join(lines[start:end]))
        prev_end = end
    if prev_end < n:
        parts.append(f"/* ... [lines {prev_end + 1}-{n} omitted] ... */")
    out = "\n".join(parts)
    return out[:max_chars] if len(out) > max_chars else out


@dataclass
class RepoProfile:
    """Analyzed repository metadata and context index at a specific base_commit."""

    repo_dir: Path
    base_commit: str
    kind: str
    language: str
    test_runner: str
    license: str
    all_files: list[str]
    source_files: list[str]
    pass_to_pass_tests: list[str]
    subsystems: list[SubsystemSpec]
    upstream_after_base: list[str]
    file_cache: dict[str, str] = field(default_factory=dict)

    def read(self, rel_path: str) -> str:
        norm = rel_path.replace("\\", "/").lstrip("/")
        if norm not in self.file_cache:
            self.file_cache[norm] = read_file_at_commit(self.repo_dir, self.base_commit, norm)
        return self.file_cache[norm]

    def extract_exports(self, rel_path: str) -> list[str]:
        text = self.read(rel_path)
        seen: list[str] = []
        for regex in (EXPORT_VALUE_RE, EXPORT_RE):
            for match in regex.finditer(text):
                name = match.group(1)
                if name not in seen:
                    seen.append(name)
        return seen

    def build_context_pack(
        self,
        paths: list[str],
        *,
        max_chars_per_file: int = 7500,
        max_total_chars: int = 24000,
        anchor_terms: list[str] | None = None,
    ) -> str:
        """Assemble bounded, exact file context slices for LLM prompts."""
        chunks: list[str] = []
        total = 0
        for rel in paths:
            if rel not in self.all_files:
                continue
            try:
                content = self.read(rel)
            except Exception:
                continue
            if "\0" in content:
                continue

            exports = self.extract_exports(rel)
            header = f"<<<FILE path=\"{rel}\" lines={len(content.splitlines())} exports={exports[:25]}>>>"
            if len(content) <= max_chars_per_file:
                body = content
            elif anchor_terms:
                body = extract_anchored_view(content, anchor_terms, max_chars=max_chars_per_file)
            else:
                head_len = int(max_chars_per_file * 0.55)
                tail_len = max_chars_per_file - head_len - 120
                body = (
                    content[:head_len]
                    + "\n/* ... [middle omitted for context budget] ... */\n"
                    + content[-max(tail_len, 800):]
                )
            block = f"{header}\n{body}\n<<<END FILE>>>"
            if total + len(block) > max_total_chars and chunks:
                break
            chunks.append(block)
            total += len(block)
        return "\n\n".join(chunks)


def _curated_zod_p2p(all_tests: list[str], sample_size: int) -> list[str]:
    """Select fast, representative Zod v4 pass-to-pass regression tests."""
    preferred = [
        "packages/zod/src/v4/classic/tests/anyunknown.test.ts",
        "packages/zod/src/v4/classic/tests/apply.test.ts",
        "packages/zod/src/v4/classic/tests/array.test.ts",
        "packages/zod/src/v4/classic/tests/base.test.ts",
        "packages/zod/src/v4/classic/tests/default.test.ts",
        "packages/zod/src/v4/classic/tests/error-utils.test.ts",
        "packages/zod/src/v4/classic/tests/error.test.ts",
        "packages/zod/src/v4/classic/tests/firstparty.test.ts",
        "packages/zod/src/v4/classic/tests/number.test.ts",
        "packages/zod/src/v4/classic/tests/object.test.ts",
        "packages/zod/src/v4/classic/tests/pipe.test.ts",
        "packages/zod/src/v4/classic/tests/registries.test.ts",
        "packages/zod/src/v4/classic/tests/string.test.ts",
        "packages/zod/src/v4/classic/tests/to-json-schema-methods.test.ts",
        "packages/zod/src/v4/classic/tests/to-json-schema.test.ts",
        "packages/zod/src/v4/classic/tests/deep-partial.test.ts",
        "packages/zod/src/v4/core/tests/extend.test.ts",
        "packages/zod/src/v4/core/tests/index.test.ts",
        "packages/zod/src/v4/mini/tests/index.test.ts",
    ]
    selected = [p for p in preferred if p in all_tests]
    if len(selected) < sample_size:
        for t in all_tests:
            if t not in selected and "/locales/" not in t:
                selected.append(t)
            if len(selected) >= sample_size:
                break
    return selected[:sample_size]


def analyze_repository(
    repo_dir: Path,
    base_commit: str,
    *,
    p2p_sample_size: int = 12,
) -> RepoProfile:
    """Inspect a local git clone at `base_commit` and build a structured RepoProfile."""
    all_files = list_files_at_commit(repo_dir, base_commit)
    upstream_after = upstream_commits_after(repo_dir, base_commit)

    is_zod = "packages/zod/package.json" in all_files and "packages/zod/src/v4/classic/schemas.ts" in all_files
    if is_zod:
        source_files = [
            p
            for p in all_files
            if p.startswith("packages/zod/src/v4/")
            and p.endswith(".ts")
            and "/tests/" not in p
            and "/locales/" not in p
        ]
        all_tests = [
            p
            for p in all_files
            if p.startswith("packages/zod/src/v4/")
            and p.endswith(".test.ts")
        ]
        p2p_tests = _curated_zod_p2p(all_tests, p2p_sample_size)

        subsystems = [
            SubsystemSpec(
                key="error_diagnostics",
                category="api_extension",
                difficulty="easy",
                description=(
                    "Error diagnostics, formatting, filtering, or summary helpers in "
                    "packages/zod/src/v4/core/errors.ts (re-exported to `zod/v4` via packages/zod/src/v4/classic/external.ts)."
                ),
                files=[
                    "packages/zod/src/v4/core/errors.ts",
                ],
                example_tests=["packages/zod/src/v4/classic/tests/error-utils.test.ts"],
                export_guide=(
                    "Implement new exported error helper function(s) directly in `packages/zod/src/v4/core/errors.ts` "
                    "(where `$ZodError`, `$ZodIssue`, `$ZodIssueBase`, `toDotPath`, `formatError`, `flattenError`, `treeifyError`, `prettifyError` already exist). "
                    "Prefer `error: $ZodError<any>` (or `issues: readonly $ZodIssueBase[]`); `$ZodIssueBase` ONLY guarantees `code`, `path`, `message`, `input` (NEVER `.expected` or `.schema` without narrowing). "
                    "Avoid unused `<T>` generics and use `Record<string, ...>` (NOT `Record<$ZodIssueCode, ...>`). "
                    "Do NOT edit `classic/external.ts` (top-level `zod/v4` re-exports are wired automatically). "
                    "NEVER import from `./external.js` inside `errors.ts`."
                ),
                anchor_terms=["$ZodIssueBase", "toDotPath", "prettifyError", "flattenError"],
            ),
            SubsystemSpec(
                key="string_validation_rules",
                category="schema_rule",
                difficulty="medium",
                description=(
                    "Reusable string validation checks, refinements, and normalization rules in "
                    "packages/zod/src/v4/core/api.ts and packages/zod/src/v4/core/checks.ts."
                ),
                files=[
                    "packages/zod/src/v4/core/api.ts",
                    "packages/zod/src/v4/core/checks.ts",
                ],
                example_tests=["packages/zod/src/v4/classic/tests/validations.test.ts"],
                export_guide=(
                    "Export clean public camelCase validation/transform check builders at EOF of `packages/zod/src/v4/core/api.ts` "
                    "using `_overwrite((input: string) => ...)` or `_superRefine<string>((input, ctx) => { if (...) ctx.addIssue({ code: 'custom', message: '...' }); })` "
                    "(returning `checks.$ZodCheck<string>` or `checks.$ZodCheckOverwrite<string>`, attached by callers via `z.string().check(myRule())`). "
                    "A rule builder must take no schema argument; do not create a new `$ZodCheck` class or call `new checks.$ZodCheck(...)`. "
                    "CRITICAL: inside `core/api.ts`, NEVER write `core.$Zod*` (because `core` is `./core.js`) — ALWAYS use `checks.*`, `schemas.*`, `errors.*`, `util.*`! "
                    "Name exported symbols cleanly in camelCase (NO leading `$` or `_`). NEVER edit `classic/checks.ts` or `classic/external.ts` directly."
                ),
                anchor_terms=["_overwrite", "_trim", "_slugify", "_superRefine", "_minLength"],
            ),
            SubsystemSpec(
                key="schema_behavior_methods",
                category="behavior_change",
                difficulty="medium",
                description=(
                    "Parsing and batch/fallback validation utilities in "
                    "packages/zod/src/v4/classic/parse.ts (using safeParse, parse, ZodError, and ZodSafeParseResult)."
                ),
                files=[
                    "packages/zod/src/v4/classic/parse.ts",
                ],
                example_tests=["packages/zod/src/v4/classic/tests/apply.test.ts"],
                export_guide=(
                    "Export clean parsing/validation behavior functions at EOF of `packages/zod/src/v4/classic/parse.ts`. "
                    "CRITICAL: validate a schema ONLY via top-level `safeParse(schema, value)` or `parse(schema, value)` (NEVER call `schema._parse(...)`, NEVER call `core._...`, and NEVER call `schema.safeParse(...)` on `core.$ZodType`!). "
                    "Do NOT redeclare `ZodSafeParseResult` / `ZodSafeParseSuccess` / `ZodSafeParseError` (they already exist at top of `classic/parse.ts`)."
                ),
                anchor_terms=["safeParse", "ZodSafeParseResult", "parse"],
            ),
            SubsystemSpec(
                key="json_schema_interop",
                category="feature",
                difficulty="medium",
                description=(
                    "JSON Schema conversion, inspection, metadata, and round-trip utilities in "
                    "packages/zod/src/v4/core/json-schema-processors.ts "
                    "and packages/zod/src/v4/classic/from-json-schema.ts."
                ),
                files=[
                    "packages/zod/src/v4/core/json-schema-processors.ts",
                    "packages/zod/src/v4/classic/from-json-schema.ts",
                ],
                example_tests=["packages/zod/src/v4/classic/tests/to-json-schema-methods.test.ts"],
                export_guide=(
                    "Export clean JSON Schema conversion/inspection helper functions at EOF of `packages/zod/src/v4/core/json-schema-processors.ts` "
                    "(ALWAYS type schema inputs as `schemas.$ZodType`, NEVER `ZodSchema`; call public `toJSONSchema(schema, params)` — NEVER call internal `initializeContext`, `extractDefs`, or `finalize`) "
                    "OR at EOF of `packages/zod/src/v4/classic/from-json-schema.ts` (using `schema: JSONSchema.JSONSchema`, `fromJSONSchema`, `ZodType`, `z`). Top-level `zod/v4` re-exports are wired automatically."
                ),
                anchor_terms=["export function toJSONSchema", "export function fromJSONSchema"],
            ),
            SubsystemSpec(
                key="registry_and_traversal",
                category="composition",
                difficulty="hard",
                description=(
                    "Metadata registry query/batch helpers and recursive schema traversal/transform utilities in "
                    "packages/zod/src/v4/core/registries.ts and packages/zod/src/v4/classic/deep-partial.ts."
                ),
                files=[
                    "packages/zod/src/v4/core/registries.ts",
                    "packages/zod/src/v4/classic/deep-partial.ts",
                ],
                example_tests=["packages/zod/src/v4/classic/tests/registries.test.ts"],
                export_guide=(
                    "Export clean metadata-registry helper functions at EOF of `packages/zod/src/v4/core/registries.ts` "
                    "(use `$ZodRegistry<any>`, `$ZodType`, `globalRegistry`, `registry`, `reg.get(s)`, `reg.has(s)`, `reg.add(s, meta)`, `reg._idmap` — "
                    "CRITICAL: NEVER write `core.$Zod*` inside `registries.ts`, and NEVER access `schema._zod.id` because IDs are stored in `reg._idmap`, NOT on `schema._zod`!) "
                    "OR schema-tree traversal utilities at EOF of `packages/zod/src/v4/classic/deep-partial.ts` "
                    "(using `visit(schema, handlers) as unknown as core.SomeType`, casting `(s as schemas.ZodObject)`). Top-level `zod/v4` re-exports are wired automatically."
                ),
                anchor_terms=["$ZodRegistry", "globalRegistry", "deepPartial", "visit"],
            ),
        ]
        # Keep only paths that actually exist in base_commit
        for sub in subsystems:
            sub.files = [f for f in sub.files if f in all_files]
            sub.example_tests = [t for t in sub.example_tests if t in all_files]

        return RepoProfile(
            repo_dir=repo_dir,
            base_commit=base_commit,
            kind="zod-vitest",
            language="TypeScript",
            test_runner="vitest",
            license="MIT",
            all_files=all_files,
            source_files=source_files,
            pass_to_pass_tests=p2p_tests,
            subsystems=subsystems,
            upstream_after_base=upstream_after,
        )

    # Generic fallback for non-Zod repositories
    source_files = [
        p
        for p in all_files
        if p.endswith((".ts", ".js", ".py", ".cpp", ".h"))
        and "test" not in p.lower()
    ]
    test_files = [p for p in all_files if ".test." in p or "_test." in p or p.startswith("tests/")]
    return RepoProfile(
        repo_dir=repo_dir,
        base_commit=base_commit,
        kind="generic",
        language="TypeScript" if any(p.endswith(".ts") for p in source_files) else "Python",
        test_runner="vitest" if any(p.endswith(".ts") for p in source_files) else "pytest",
        license="MIT",
        all_files=all_files,
        source_files=source_files,
        pass_to_pass_tests=test_files[:p2p_sample_size],
        subsystems=[
            SubsystemSpec(
                key="core",
                category="feature",
                difficulty="medium",
                description="Primary repository modules",
                files=source_files[:8],
                example_tests=test_files[:2],
            )
        ],
        upstream_after_base=upstream_after,
    )
