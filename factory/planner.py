"""Feature-only task planner enforcing substantive variation across 5 tasks."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from factory.config import BUGFIX_FORBIDDEN_RE_TERMS, DIFFICULTIES, FEATURE_CATEGORIES
from factory.llm import LLMClient
from factory.repo_analyzer import RepoProfile, SubsystemSpec

BUGFIX_WORD_RE = re.compile(r"\b(?:bugfix|bug-fix|hotfix|regression|fix(?:es|ed|ing)?\s+(?:a\s+)?bug)\b", re.IGNORECASE)
TOKEN_RE = re.compile(r"[a-z0-9]+")


class PlannedTaskIdea(BaseModel):
    """Validated task proposal produced by the automated planner."""

    task_id: str
    subsystem_key: str
    title: str
    category: str
    difficulty: str
    target_files: list[str] = Field(min_length=1)
    public_symbols: list[str] = Field(min_length=1)
    summary: str
    behavior_rules: list[str] = Field(min_length=2)
    acceptance_criteria: list[str] = Field(min_length=3)
    test_file_path: str


def _tokenize(text: str) -> set[str]:
    stop = {"the", "and", "for", "with", "into", "from", "that", "this", "zod", "schema", "feature", "add", "new"}
    return {t for t in TOKEN_RE.findall(text.lower()) if len(t) > 2 and t not in stop}


def jaccard_similarity(a: str, b: str) -> float:
    ta, tb = _tokenize(a), _tokenize(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def is_bugfix_proposal(title: str, summary: str, category: str) -> bool:
    combined = f"{title} {summary} {category}".lower()
    if any(term in combined for term in BUGFIX_FORBIDDEN_RE_TERMS):
        return True
    if BUGFIX_WORD_RE.search(combined):
        return True
    if re.match(r"^\s*fix\b", title.strip(), re.IGNORECASE):
        return True
    return False


def overlaps_upstream(title: str, public_symbols: list[str], upstream_commits: list[str]) -> str | None:
    if not upstream_commits:
        return None
    joined_commits = "\n".join(upstream_commits).lower()
    for sym in public_symbols:
        clean = sym.replace("z.", "").replace(".", "").strip().lower()
        if len(clean) >= 5 and re.search(rf"\b{re.escape(clean)}\b", joined_commits):
            return sym
    title_tokens = _tokenize(title)
    for line in upstream_commits:
        if jaccard_similarity(" ".join(title_tokens), line) >= 0.45:
            return line
    return None


def _validate_candidate(
    raw: dict[str, Any],
    *,
    subsystem: SubsystemSpec,
    idx: int,
    profile: RepoProfile,
    accepted: list[PlannedTaskIdea],
    avoid_ideas: list[PlannedTaskIdea] | None = None,
) -> tuple[PlannedTaskIdea | None, str]:
    title = str(raw.get("title") or "").strip()
    summary = str(raw.get("summary") or "").strip()
    category = str(raw.get("category") or subsystem.category).strip()
    difficulty = str(raw.get("difficulty") or subsystem.difficulty).strip()
    if category not in FEATURE_CATEGORIES:
        category = subsystem.category
    if difficulty not in DIFFICULTIES:
        difficulty = subsystem.difficulty

    if not title or not summary:
        return None, "missing title or summary"
    if is_bugfix_proposal(title, summary, category):
        return None, f"rejected bugfix-like proposal: {title!r}"

    target_files = [
        str(p).strip().replace("\\", "/")
        for p in (raw.get("target_files") or [])
        if str(p).strip().replace("\\", "/") in profile.all_files
        and "/tests/" not in str(p).replace("\\", "/")
    ]
    if not target_files:
        target_files = subsystem.files[:2]

    symbols = [str(s).strip() for s in (raw.get("public_symbols") or []) if str(s).strip()]
    if not symbols:
        return None, "missing public_symbols"

    # Reject symbols that already exist verbatim in target/subsystem/core exports
    existing_exports: set[str] = set()
    check_files = list(dict.fromkeys([
        *target_files,
        *subsystem.files,
        "packages/zod/src/v4/classic/external.ts",
        "packages/zod/src/v4/core/index.ts",
    ]))
    for tf in check_files:
        if tf in profile.all_files:
            existing_exports.update(e.lower() for e in profile.extract_exports(tf))

    for sym in symbols:
        if sym.startswith("$"):
            return None, f"symbol `{sym}` looks like an internal/type name; propose a runtime function or method"
        bare = sym.split(".")[-1].replace("()", "").strip()
        if not re.match(r"^[a-z][A-Za-z0-9_]*$", bare):
            return None, f"symbol `{sym}` must be a camelCase runtime function or method name (e.g. `summarizeIssues` or `z.string().nonBlank`)"
        if bare.lower() in existing_exports:
            return None, f"symbol `{sym}` already exists in repository exports"

    rules = [
        re.sub(r"packages/zod/[^\s`'\"]*/tests/[^\s`'\"]*", "unit tests", str(r).strip())
        for r in (raw.get("behavior_rules") or [])
        if str(r).strip()
    ]
    acs = [
        re.sub(r"packages/zod/[^\s`'\"]*/tests/[^\s`'\"]*", "unit tests", str(a).strip())
        for a in (raw.get("acceptance_criteria") or [])
        if str(a).strip()
    ]
    summary = re.sub(r"packages/zod/[^\s`'\"]*/tests/[^\s`'\"]*", "unit tests", summary)
    if len(rules) < 2 or len(acs) < 3:
        return None, "insufficient behavior_rules or acceptance_criteria"

    upstream_hit = overlaps_upstream(title, symbols, profile.upstream_after_base)
    if upstream_hit:
        return None, f"overlaps upstream post-base commit ({upstream_hit})"

    # Ensure substantive variation across accepted and previously failed/avoided tasks
    candidate_sig = f"{title} {summary} {' '.join(symbols)} {' '.join(rules)}"
    for prev in [*accepted, *(avoid_ideas or [])]:
        prev_sig = f"{prev.title} {prev.summary} {' '.join(prev.public_symbols)} {' '.join(prev.behavior_rules)}"
        if jaccard_similarity(candidate_sig, prev_sig) >= 0.45:
            return None, f"too similar to {prev.task_id} ({prev.title})"
        if {s.lower() for s in symbols} & {s.lower() for s in prev.public_symbols}:
            return None, f"duplicate public symbol with {prev.task_id} ({prev.public_symbols})"

    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:36] or f"feature-{idx}"
    test_path = str(raw.get("test_file_path") or "").strip().replace("\\", "/")
    if not test_path.startswith("packages/zod/src/v4/") or not test_path.endswith(".test.ts"):
        test_path = f"packages/zod/src/v4/classic/tests/task-{idx}-{slug}.feature.test.ts"
    if test_path in profile.all_files:
        test_path = f"packages/zod/src/v4/classic/tests/task-{idx}-{slug}.feature.test.ts"

    idea = PlannedTaskIdea(
        task_id=f"TASK-{idx}",
        subsystem_key=subsystem.key,
        title=title,
        category=category,
        difficulty=difficulty,
        target_files=target_files,
        public_symbols=symbols,
        summary=summary,
        behavior_rules=rules,
        acceptance_criteria=acs,
        test_file_path=test_path,
    )
    return idea, ""


def plan_single_task(
    *,
    client: LLMClient,
    profile: RepoProfile,
    sub: SubsystemSpec,
    idx: int,
    count: int,
    accepted: list[PlannedTaskIdea],
    avoid_ideas: list[PlannedTaskIdea] | None = None,
) -> PlannedTaskIdea:
    """Plan one valid, distinct feature-development task for `sub`."""
    upstream_note = "\n".join(profile.upstream_after_base[:25]) or "(none)"
    context_pack = profile.build_context_pack(
        sub.files[:2],
        max_chars_per_file=3500,
        max_total_chars=7000,
        anchor_terms=sub.anchor_terms,
    )
    existing_syms: list[str] = []
    for sf in [*sub.files, "packages/zod/src/v4/classic/external.ts"]:
        if sf in profile.all_files:
            for ex in profile.extract_exports(sf):
                if ex not in existing_syms:
                    existing_syms.append(ex)
    existing_syms_note = ", ".join(existing_syms[:40])
    already_planned = (
        "\n".join(
            f"- {t.task_id} [{t.subsystem_key} | {t.category} | {t.difficulty}]: {t.title} "
            f"(symbols: {', '.join(t.public_symbols)})"
            for t in accepted
        )
        or "(none yet)"
    )
    avoid_note = (
        f"\nNOTE: Previous {len(avoid_ideas)} proposal(s) in this subsystem could not be verified. "
        "Choose a COMPLETELY DIFFERENT problem angle and a brand-new function/method name (e.g. grouping, filtering, summarizing, extracting, or transforming rather than formatting).\n"
        if avoid_ideas
        else ""
    )

    feedback = ""
    for attempt in range(5):
        system = (
            "You are a senior TypeScript library architect designing realistic feature-development "
            "benchmark tasks for colinhacks/zod v4.5.4.\n"
            "Rules:\n"
            "1. Invent a BRAND-NEW feature, new exported function, or new schema/error/registry method "
            "that DOES NOT exist in Zod v4.5.4 yet.\n"
            "2. Bug-fix tasks are STRICTLY forbidden.\n"
            "3. Choose a brand-new, unused camelCase runtime function or method name starting with lowercase a-z (e.g. \"summarizeIssues\", \"wordCountCheck\", \"inspectSchema\") — NEVER start with `$` or `_`, NO interfaces, NO existing exports.\n"
            "4. Keep scope clean and implementable in 1-3 source files without changing `$ZodTypes` union members "
            "(so firstparty.test.ts remains untouched).\n"
            "5. Every task must be substantively distinct in behavior, rules, and API."
        )
        user = (
            f"Design Task #{idx} of {count} for subsystem `{sub.key}`.\n"
            f"Required category: `{sub.category}` | Required difficulty: `{sub.difficulty}`\n"
            f"Subsystem description: {sub.description}\n"
            f"Architecture note: {sub.export_guide}\n\n"
            f"Previously planned tasks:\n{already_planned}\n"
            f"{avoid_note}\n"
            f"Forbidden existing exports (choose NEW unused symbol names):\n{existing_syms_note}\n\n"
            f"Upstream commits after v4.5.4 (DO NOT duplicate):\n{upstream_note[:1200]}\n\n"
            f"Repository code excerpts:\n{context_pack}\n"
            f"{feedback}\n\n"
            "Return ONE JSON object with keys:\n"
            "{\n"
            '  "title": "concise feature title (no bugfix wording)",\n'
            '  "category": "' + sub.category + '",\n'
            '  "difficulty": "' + sub.difficulty + '",\n'
            '  "target_files": ["exact relative repo path(s) from the files above"],\n'
            '  "public_symbols": ["camelCaseHelperName"],\n'
            '  "summary": "2-4 sentence description of the new feature and why Zod users need it",\n'
            '  "behavior_rules": ["exact concrete behavioral rule 1", "rule 2", "rule 3"],\n'
            '  "acceptance_criteria": ["observable runtime behavior 1", "observable behavior 2", "nested/edge case behavior 3", "empty/boundary valid-type input behavior 4"],\n'
            '  "test_file_path": "packages/zod/src/v4/classic/tests/<kebab-name>.feature.test.ts"\n'
            "}\n"
            "NOTE: Every acceptance criterion must test concrete TypeScript/Zod runtime behavior (never mention documentation, file paths, or real-world usage, and NEVER specify passing literal `null` or `undefined` to typed TypeScript parameters unless nullable)."
        )
        raw = client.complete_json(
            role=f"planner_{sub.key}",
            system=system,
            user=user,
            temperature=min(0.65, client.config.temperature_planner + attempt * 0.1),
            max_tokens=1400,
        )
        idea, err = _validate_candidate(
            raw,
            subsystem=sub,
            idx=idx,
            profile=profile,
            accepted=accepted,
            avoid_ideas=avoid_ideas,
        )
        if idea is not None:
            return idea
        print(f"      [planner-retry] {sub.key} attempt {attempt + 1}: {err} (raw title={raw.get('title')!r}, symbols={raw.get('public_symbols')!r})")
        feedback = f"\nPrevious proposal was rejected: {err}. Pick a completely new unused symbol name and novel capability."
    raise RuntimeError(f"Failed to plan valid distinct task #{idx} for subsystem {sub.key}")


def plan_distinct_tasks(
    *,
    client: LLMClient,
    profile: RepoProfile,
    count: int = 5,
) -> list[PlannedTaskIdea]:
    """Plan `count` substantively different, non-bugfix feature tasks across repository subsystems."""
    accepted: list[PlannedTaskIdea] = []
    subsystems = profile.subsystems
    for idx in range(1, count + 1):
        sub = subsystems[(idx - 1) % len(subsystems)]
        accepted.append(
            plan_single_task(
                client=client,
                profile=profile,
                sub=sub,
                idx=idx,
                count=count,
                accepted=accepted,
            )
        )
    return accepted
