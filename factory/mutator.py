"""Automated semantic mutation generator for proving generated F2P test suite strength."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class MutantSpec:
    name: str
    description: str
    file_path: str
    mutated_content: str


def _parse_added_lines_by_file(patch_text: str) -> dict[str, list[str]]:
    by_file: dict[str, list[str]] = {}
    current_file: str | None = None
    for raw in patch_text.splitlines():
        if raw.startswith("+++ b/"):
            current_file = raw[6:].strip()
            by_file.setdefault(current_file, [])
        elif raw.startswith("+") and not raw.startswith("+++") and current_file:
            by_file[current_file].append(raw[1:])
    return by_file


_MUTATION_RULES: list[tuple[str, str, re.Pattern[str], str]] = [
    (
        "flip_gte_to_gt",
        "Mutate >= boundary check to > (off-by-one boundary fault)",
        re.compile(r"(?<!=)>=(?!=)"),
        ">",
    ),
    (
        "flip_lte_to_lt",
        "Mutate <= boundary check to < (off-by-one boundary fault)",
        re.compile(r"(?<!=)<=(?!=)"),
        "<",
    ),
    (
        "flip_strict_eq_to_neq",
        "Invert === equality predicate to !==",
        re.compile(r"==="),
        "!==",
    ),
    (
        "flip_strict_neq_to_eq",
        "Invert !== inequality predicate to ===",
        re.compile(r"!=="),
        "===",
    ),
    (
        "flip_boolean_true_to_false",
        "Invert boolean literal `true` to `false` in added logic",
        re.compile(r"\btrue\b"),
        "false",
    ),
    (
        "flip_boolean_false_to_true",
        "Invert boolean literal `false` to `true` in added logic",
        re.compile(r"\bfalse\b"),
        "true",
    ),
    (
        "invert_if_negation",
        "Remove boolean negation in conditional guard `if (!...)`",
        re.compile(r"\bif\s*\(\s*!(?!=)"),
        "if (",
    ),
    (
        "drop_array_push",
        "Replace `.push(...)` accumulation statement with no-op `void 0;`",
        re.compile(r"[A-Za-z_$][\w$\[\].]*\.push\([^\n;]+\)\s*;"),
        "void 0;",
    ),
    (
        "empty_fallback_array",
        "Mutate `x ?? []` fallback operand to constant empty array `[]`",
        re.compile(r"[A-Za-z_$][\w$.]*\s*\?\?\s*\[\]"),
        "[]",
    ),
    (
        "invert_logical_and_to_or",
        "Mutate logical conjunction && to disjunction ||",
        re.compile(r"&&"),
        "||",
    ),
    (
        "invert_gt_to_lt",
        "Invert > comparison to <",
        re.compile(r"(?<=\s)>(?=\s)"),
        "<",
    ),
    (
        "invert_lt_to_gt",
        "Invert < comparison to >",
        re.compile(r"(?<=\s)<(?=\s)"),
        ">",
    ),
    (
        "drop_throw_error",
        "Suppress error throw with no-op void 0",
        re.compile(r"throw\s+new\s+\w+\([^;\n]*\)\s*;"),
        "void 0;",
    ),
    (
        "drop_issue_push",
        "Suppress issue recording in validation check",
        re.compile(r"(?:payload|ctx)\.issues\.push\([^\n;]+\)\s*;"),
        "void 0;",
    ),
]


def generate_mutants(
    *,
    patch_text: str,
    patched_files: dict[str, str],
    max_mutants: int = 4,
) -> list[MutantSpec]:
    """Generate targeted semantic mutants confined strictly to added patch hunks."""
    added_by_file = _parse_added_lines_by_file(patch_text)
    mutants: list[MutantSpec] = []
    seen_contents: set[tuple[str, str]] = set()

    for rel_path, added_lines in added_by_file.items():
        if rel_path not in patched_files or rel_path.endswith("external.ts"):
            continue
        source = patched_files[rel_path]
        for line in added_lines:
            stripped = line.strip()
            if not stripped or stripped.startswith(("//", "/*", "*", "import ", "export type ")):
                continue
            for rule_name, desc, pattern, replacement in _MUTATION_RULES:
                if not pattern.search(line):
                    continue
                mutated_line = pattern.sub(replacement, line, count=1)
                if mutated_line == line or source.count(line) != 1:
                    continue
                mutated_content = source.replace(line, mutated_line, 1)
                key = (rel_path, mutated_content)
                if key in seen_contents:
                    continue
                seen_contents.add(key)
                mutants.append(
                    MutantSpec(
                        name=f"{rule_name}_{len(mutants) + 1}",
                        description=f"{desc} on `{stripped[:70]}`",
                        file_path=rel_path,
                        mutated_content=mutated_content,
                    )
                )
                if len(mutants) >= max_mutants:
                    return mutants
    return mutants
