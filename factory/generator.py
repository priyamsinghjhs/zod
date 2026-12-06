"""Task artifact generator (instruction.md, Vitest F2P tests, structured code edits, and repair)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from factory.llm import LLMClient, LLMError, extract_code_block, extract_edit_blocks, strip_ansi
from factory.planner import PlannedTaskIdea
from factory.repo_analyzer import RepoProfile, extract_anchored_view

CONSOLE_CALL_RE = re.compile(r"\bconsole\.(log|info|warn|error|debug)\s*\(")
NODE_IMPORT_RE = re.compile(r"""from\s+["']node:""")
LEAK_MARKERS = ("diff --git", "+++ b/", "--- a/", "fix.patch", "solve.sh", "/solution/", "/logs/verifier")


class CodeEdit(BaseModel):
    """Search-and-replace or file-creation edit against the clean base commit."""

    path: str
    mode: str = "replace_exact"  # "replace_exact" | "create_file"
    search: str = ""
    replace: str


class GeneratedTaskDraft(BaseModel):
    """Complete mutable draft of a single feature-development task."""

    idea: PlannedTaskIdea
    instruction_md: str
    test_file_path: str
    test_code: str
    edits: list[CodeEdit] = Field(min_length=1)


def sanitize_instruction_md(md: str, test_file_path: str) -> str:
    """Validate and clean instruction.md so zero solution or test artifacts leak."""
    text = md.replace("\r\n", "\n").strip()
    if test_file_path in text:
        text = text.replace(test_file_path, "automated unit tests")
    text = re.sub(r"packages/zod/[^\s`'\"]*/tests/[^\s`'\"]*", "packages/zod", text)
    text = re.sub(r"[A-Za-z0-9_.-]+\.feature\.test\.ts", "feature tests", text)
    lower = text.lower()
    for marker in LEAK_MARKERS:
        if marker in lower:
            raise ValueError(f"instruction.md leaked forbidden marker {marker!r}")
    return text + "\n"


def _scan_ts_code_masks(code: str) -> list[bool]:
    """Return per-character boolean mask: True in TypeScript code, False inside strings or comments."""
    n = len(code)
    is_code = [True] * n
    i = 0
    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            end = code.find("\n", i)
            if end == -1:
                end = n
            for k in range(i, end):
                is_code[k] = False
            i = end
            continue
        if ch == "/" and nxt == "*":
            end = code.find("*/", i + 2)
            end = n if end == -1 else end + 2
            for k in range(i, end):
                is_code[k] = False
            i = end
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            is_code[i] = False
            i += 1
            while i < n:
                c = code[i]
                is_code[i] = False
                if c == "\\":
                    if i + 1 < n:
                        is_code[i + 1] = False
                        i += 2
                    else:
                        i += 1
                    continue
                i += 1
                if c == quote:
                    break
            continue
        i += 1
    return is_code


def _mask_ts_noncode(code: str) -> str:
    """Replace strings and comments with spaces while preserving line layout."""
    masks = _scan_ts_code_masks(code)
    return "".join(ch if (m or ch == "\n") else " " for ch, m in zip(code, masks))


def _qualify_bare_zod_core_refs(code: str) -> str:
    """Qualify bare `$Zod*` references in code with `z.core.` when `z` is imported from `zod/v4`."""
    if not code or not re.search(r'\bimport\b[\s\S]*?\bz\b[\s\S]*?from\s+["\']zod/v4["\']', code):
        return code

    # Remove invalid top-level `$Zod*` named imports from `"zod/v4"` (they live under `z.core.$Zod*`)
    def _clean_zod_import(m: re.Match[str]) -> str:
        inner = m.group(1)
        items = [part.strip() for part in inner.split(",") if part.strip()]
        kept = [part for part in items if not re.match(r"^(?:type\s+)?\$Zod[A-Za-z0-9_]+$", part)]
        if not kept:
            kept = ["z"]
        return f'import {{ {", ".join(kept)} }} from {m.group(2)}'

    normalized = re.sub(
        r'import\s*\{([\s\S]*?)\}\s*from\s*(["\']zod/v4["\'])',
        _clean_zod_import,
        code,
    )
    import_statements = "\n".join(re.findall(r"\bimport\b[\s\S]*?from\s+[\"'][^\"']+[\"']", normalized))
    masks = _scan_ts_code_masks(normalized)
    # Mark import statement spans as protected so imports aren't rewritten
    for im in re.finditer(r"\bimport\b[\s\S]*?from\s+[\"'][^\"']+[\"']\s*;?", normalized):
        for k in range(im.start(), im.end()):
            masks[k] = False

    out: list[str] = []
    last = 0
    for m in re.finditer(r"(?<![.\w$])(\$Zod[A-Za-z0-9_]+)(?![\w$])", normalized):
        if not all(masks[m.start() : m.end()]):
            continue
        sym = m.group(1)
        if re.search(rf"(?<![\w$]){re.escape(sym)}(?![\w$])", import_statements):
            continue
        out.append(normalized[last : m.start()])
        out.append(f"z.core.{sym}")
        last = m.end()
    out.append(normalized[last:])
    return "".join(out)


def validate_test_code(
    test_code: str,
    required_symbols: list[str] | None = None,
    non_nullable_symbols: list[str] | None = None,
) -> list[str]:
    """Static checks for Zod v4 Vitest compatibility before Docker execution."""
    issues: list[str] = []
    code = test_code.strip()
    if not code:
        return ["Empty test file"]
    if 'from "vitest"' not in code and "from 'vitest'" not in code:
        issues.append('Missing import from "vitest"')
    if "expect(" not in code and "expectTypeOf(" not in code:
        issues.append("No expect() or expectTypeOf() assertions found")
    if "test(" not in code and "it(" not in code:
        issues.append("No test(...) or it(...) blocks found")
    if CONSOLE_CALL_RE.search(code):
        issues.append("Remove console.* calls (Zod Vitest enables fail-on-console.ts)")
    if NODE_IMPORT_RE.search(code):
        issues.append('Remove node:* imports (Zod tsconfig sets "types": [])')
    if "<<<FILE" in code or "<<<END FILE" in code or "<<<EDIT" in code:
        issues.append("Remove template marker tags (<<<FILE/<<<EDIT)")
    if re.search(r"\{[^{}]*\bcode\s*:", code):
        issues.append(
            "Obtain real errors/issues via schema.safeParse(...) instead of hand-crafted issue-shaped objects, including partial { code: ... } mocks"
        )
    if re.search(r"\b(?:err|error)\.errors\b", code):
        issues.append("In Zod v4, use `.issues` instead of `.errors` on ZodError")
    # Catch unused expectTypeOf import (TS6133 under Zod's noUnusedLocals)
    if re.search(r"\bexpectTypeOf\b", code) and "expectTypeOf(" not in code:
        issues.append("Remove unused `expectTypeOf` import from vitest (TS6133)")
    # Collect full import statements (including multi-line imports) for identifier checks
    import_statements = "\n".join(re.findall(r"\bimport\b[\s\S]*?from\s+[\"'][^\"']+[\"']", code))
    code_only = _mask_ts_noncode(code)
    # Catch bare $Zod* code references without core.$Zod* prefix or explicit import (ignores strings/comments)
    for m in re.finditer(r"(?<![.\w$])(\$Zod[A-Za-z0-9_]+)(?![\w$])", code_only):
        sym = m.group(1)
        if not re.search(rf"(?<![\w$]){re.escape(sym)}(?![\w$])", import_statements):
            issues.append(f"Use `z.core.{sym}` (since `z.core` is included on `z` from 'zod/v4') or real Zod schema errors instead of undeclared `{sym}`")
            break
    if required_symbols:
        bare_syms = [s.split(".")[-1].replace("()", "").strip() for s in required_symbols if s.strip()]
        if bare_syms and not any(sym in code for sym in bare_syms):
            issues.append(f"Test code must use at least one required new symbol: {bare_syms}")
        for sym in bare_syms:
            imported = re.search(rf"(?<![\w$]){re.escape(sym)}(?![\w$])", import_statements)
            declared = re.search(rf"\b(?:function|const|let|var|type|interface|class)\s+{re.escape(sym)}\b", code_only)
            if imported and declared:
                issues.append(f"Symbol `{sym}` is imported AND locally declared (TS2440); remove the local declaration of `{sym}`")
            # If used as bare call `sym(...)` (not `z.sym(` or `core.sym(` or `.sym(`), ensure it's imported or declared
            if re.search(rf"(?<![.\w$]){re.escape(sym)}\s*\(", code):
                if not imported and not declared:
                    issues.append(f"Symbol `{sym}` is called directly without being imported from \"zod/v4\" (add `{sym}` to import list or call `z.{sym}(...)`)")
    if non_nullable_symbols:
        for sym in non_nullable_symbols:
            bare = sym.split(".")[-1].replace("()", "").strip()
            if bare and re.search(rf"(?<![.\w$]){re.escape(bare)}\s*\(\s*(?:null|undefined)\s*(?:,|\))", code_only):
                issues.append(f"Do not pass literal `null`/`undefined` to non-nullable `{bare}(...)` (TS2345); pass `[]` or a valid schema/error instead")
    return issues


def apply_edits_in_memory(
    base_files: dict[str, str],
    edits: list[CodeEdit],
) -> tuple[dict[str, str], list[str]]:
    """Apply search/replace or append_eof edits deterministically in memory."""
    updated = dict(base_files)
    errors: list[str] = []
    for i, edit in enumerate(edits, start=1):
        rel = edit.path.replace("\\", "/").lstrip("/")
        if edit.mode == "create_file":
            updated[rel] = edit.replace.replace("\r\n", "\n")
            continue
        if rel not in updated:
            errors.append(f"Edit #{i}: target file {rel!r} does not exist at base commit")
            continue
        src = updated[rel]
        if edit.mode == "append_eof":
            addition = edit.replace.replace("\r\n", "\n").strip("\n")
            if addition:
                base_txt = src.replace("\r\n", "\n").rstrip("\n")
                # Strip accidental import lines from append_eof; hoist non-duplicate imports to top
                base_lines = base_txt.splitlines()
                existing_imports = {ln.strip() for ln in base_lines if ln.lstrip().startswith("import ")}
                extra_imports: list[str] = []
                body_lines: list[str] = []
                for ln in addition.splitlines():
                    stripped = ln.strip()
                    if stripped.startswith("import "):
                        # Never hoist circular self-imports from external.js or core/index.js inside core/
                        if "./external.js" in stripped or ("/core/" in rel and "core/index.js" in stripped):
                            continue
                        # Ensure NodeNext explicit .js extension on hoisted relative imports
                        ln = re.sub(
                            r'(from\s+["\'])(\.{1,2}/[^"\']+?)(?:\.ts)?(["\'])',
                            lambda m: m.group(1) + (m.group(2) if m.group(2).endswith((".js", ".mjs", ".cjs", ".json")) else m.group(2) + ".js") + m.group(3),
                            ln,
                        )
                        stripped = ln.strip()
                        if stripped not in existing_imports:
                            extra_imports.append(ln)
                            existing_imports.add(stripped)
                    else:
                        body_lines.append(ln)
                if extra_imports:
                    last_imp = max((idx for idx, l in enumerate(base_lines) if l.lstrip().startswith("import ")), default=-1)
                    base_lines = base_lines[: last_imp + 1] + extra_imports + base_lines[last_imp + 1 :]
                body_clean = "\n".join(body_lines).strip("\n")
                updated[rel] = "\n".join(base_lines) + ("\n\n" + body_clean if body_clean else "") + "\n"
            continue
        if not edit.search:
            errors.append(f"Edit #{i} ({rel}): search string is empty for replace_exact")
            continue
        count = src.count(edit.search)
        if count == 0:
            norm_src = src.replace("\r\n", "\n")
            norm_search = edit.search.replace("\r\n", "\n")
            if norm_src.count(norm_search) == 1:
                updated[rel] = norm_src.replace(norm_search, edit.replace.replace("\r\n", "\n"), 1)
                continue
            # Fallback: line-trimmed sequence match when LLM drops leading/trailing indentation
            src_lines = norm_src.splitlines()
            search_lines = [ln.strip() for ln in norm_search.splitlines() if ln.strip()]
            matched_spans: list[tuple[int, int]] = []
            if search_lines:
                for start_idx in range(len(src_lines)):
                    s_pos = 0
                    end_idx = start_idx
                    while end_idx < len(src_lines) and s_pos < len(search_lines):
                        cur = src_lines[end_idx].strip()
                        if not cur:
                            end_idx += 1
                            continue
                        if cur == search_lines[s_pos]:
                            s_pos += 1
                            end_idx += 1
                        else:
                            break
                    if s_pos == len(search_lines):
                        matched_spans.append((start_idx, end_idx))
            if len(matched_spans) == 1:
                s0, e0 = matched_spans[0]
                rep_lines = edit.replace.replace("\r\n", "\n").splitlines()
                new_lines = src_lines[:s0] + rep_lines + src_lines[e0:]
                updated[rel] = "\n".join(new_lines) + ("\n" if norm_src.endswith("\n") else "")
                continue
            errors.append(f"Edit #{i} ({rel}): search snippet not found verbatim in file")
        elif count > 1:
            errors.append(f"Edit #{i} ({rel}): search snippet matched {count} times (must be unique)")
        else:
            updated[rel] = src.replace(edit.search, edit.replace, 1)
    return updated, errors


def validate_edits_static(base_files: dict[str, str], updated: dict[str, str]) -> list[str]:
    """Static sanity checks on patched source files prior to Docker execution."""
    errs: list[str] = []
    for rel, content in updated.items():
        if rel not in base_files or base_files[rel] == content:
            continue
        star_exports = re.findall(r'^\s*export\s+\*\s+from\s+["\']([^"\']+)["\']\s*;', content, re.MULTILINE)
        if len(star_exports) != len(set(star_exports)):
            errs.append(f"{rel}: duplicate `export * from` statement")
        base_txt = base_files[rel]
        if rel.endswith(".ts") and ".forEach(" in content and ".forEach(" not in base_txt:
            errs.append(f"{rel}: replace `.forEach(...)` with `for (const ... of ...)` (Zod Biome enforces lint/complexity/noForEach)")
        base_set = set(base_txt.splitlines())
        added_lines = [ln for ln in content.splitlines() if ln not in base_set]
        added_txt = "\n".join(added_lines)

        export_pat = r"^\s*export\s+(?:async\s+)?(const|let|var|function|class|type|interface)\s+([A-Za-z_$][\w$]*)\b"
        added_decls = re.findall(export_pat, added_txt, re.MULTILINE)
        base_decls = re.findall(export_pat, base_txt, re.MULTILINE)
        added_syms = {sym for _, sym in added_decls}
        for sym in sorted(added_syms):
            kinds_added = [k for k, s in added_decls if s == sym]
            kinds_base = [k for k, s in base_decls if s == sym]
            val_count = sum(1 for k in (*kinds_base, *kinds_added) if k in ("const", "let", "var"))
            added_bodies = len(re.findall(rf"^\s*export\s+(?:async\s+)?function\s+{re.escape(sym)}\b[^\n{{;]*\{{", added_txt, re.MULTILINE))
            base_bodies = len(re.findall(rf"^\s*export\s+(?:async\s+)?function\s+{re.escape(sym)}\b[^\n{{;]*\{{", base_txt, re.MULTILINE))
            if val_count > 1 or (val_count >= 1 and ("function" in kinds_added or "function" in kinds_base)) or added_bodies > 1 or (added_bodies >= 1 and base_bodies >= 1):
                errs.append(f"{rel}: duplicate exported identifier {sym!r} (TS2323/TS2393)")
                break
        if re.search(r"^\s*(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*(?::[^=\n]+)?=\s*$", added_txt, re.MULTILINE):
            errs.append(f"{rel}: incomplete variable initialization ending with `=` (TS1109)")
        if re.search(r"\bRecord\s*<\s*\$ZodIssueCode\b", added_txt):
            errs.append(f"{rel}: use `Record<string, ...>` instead of `Record<$ZodIssueCode, ...>` (TS2740 when initializing `{{}}`)")
        if re.search(r"\bRecord\s*<\s*string\[\]", added_txt):
            errs.append(f"{rel}: use `Record<string, ...>` instead of `Record<string[], ...>` (TS2344)")
        if rel.endswith("core/errors.ts") and re.search(
            r"Array\.isArray\s*\(\s*([A-Za-z_$][\w$]*)\s*\)\s*\?[^;\n]*:\s*\1\.issues\b",
            added_txt,
        ):
            errs.append(
                f"{rel}: replace `Array.isArray(err) ? err : err.issues` with `\"issues\" in err ? err.issues : err` "
                "(TS2339: Array.isArray does not narrow readonly $ZodIssueBase[])"
            )
    return errs


def _build_targeted_file_view(
    profile: RepoProfile,
    paths: list[str],
    query_terms: list[str] | None = None,
    *,
    max_chars_per_file: int = 4500,
) -> str:
    blocks: list[str] = []
    terms = query_terms or []
    for p in paths:
        if p not in profile.all_files:
            continue
        content = profile.read(p)
        view = extract_anchored_view(content, terms, max_chars=max_chars_per_file)
        blocks.append(f'<<<FILE path="{p}">>>\n{view}\n<<<END FILE>>>')
    return "\n\n".join(blocks)


def _render_instruction_from_details(idea: PlannedTaskIdea, details: dict[str, Any] | None = None) -> str:
    d = details or {}
    modules = "\n".join(f"- `{p}`" for p in idea.target_files)
    symbols = "\n".join(f"- `{s}`" for s in idea.public_symbols)
    effective_rules = d.get("behavior_rules") if isinstance(d.get("behavior_rules"), list) and d.get("behavior_rules") else idea.behavior_rules
    rules = "\n".join(f"- {r}" for r in effective_rules)
    acs = "\n".join(f"- **AC-{i}**: {ac}" for i, ac in enumerate(idea.acceptance_criteria, start=1))
    sig = re.sub(r"(?<![.\w$])(\$Zod[A-Za-z0-9_]+)", r"z.core.\1", str(d.get("api_signature") or "").strip())
    edge_cases = d.get("edge_cases") or []
    example = str(d.get("usage_example") or "").strip()

    sections = [
        f"# {idea.title}\n",
        f"- **Category**: {idea.category}\n"
        f"- **Difficulty**: {idea.difficulty}\n"
        f"- **Repository**: colinhacks/zod (`v4.5.4`)\n"
        f"- **Language / Test Runner**: TypeScript / `vitest`\n",
        f"## Problem Description\n\n{idea.summary}\n",
        f"## Public API & Behavioral Specification\n\n### Public Exports / Entrypoints\n\n{symbols}\n",
    ]
    if sig:
        sections.append(f"### TypeScript Signature\n\n```ts\n{sig}\n```\n")
    sections.append(f"### Required Behavior Rules\n\n{rules}\n")
    if isinstance(edge_cases, list) and edge_cases:
        ec_lines = "\n".join(f"- {str(e).strip()}" for e in edge_cases if str(e).strip())
        if ec_lines:
            sections.append(f"### Edge Cases & Error Handling\n\n{ec_lines}\n")
    if example:
        sections.append(f"### Usage Example\n\n```ts\n{example}\n```\n")
    sections.extend([
        f"## Target Modules\n\n{modules}\n",
        f"## Acceptance Criteria\n\n{acs}\n",
        "## Constraints\n\n"
        "- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.\n"
        "- Do not break any existing tests in `packages/zod`.\n"
        "- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).\n",
    ])
    return "\n".join(sections)


def extract_public_declarations(patched_files: dict[str, str], symbols: list[str]) -> list[str]:
    """Extract only public TypeScript declaration signatures (never implementation bodies) for leak-free QA grounding."""
    decls: list[str] = []
    for sym in symbols:
        bare = sym.split(".")[-1].replace("()", "").strip()
        if not bare:
            continue
        pat = re.compile(
            rf"(?:^|\n)[ \t]*(?:export\s+(?:async\s+)?function\s+{re.escape(bare)}[^\n{{]*|"
            rf"export\s+const\s+{re.escape(bare)}[^\n=]*|"
            rf"{re.escape(bare)}\s*\([^)]*\)\s*:\s*[^\n{{;]+)",
            re.MULTILINE,
        )
        for content in patched_files.values():
            m = pat.search(content)
            if m:
                sig = m.group(0).strip().rstrip("{").strip()
                if sig and sig not in decls:
                    decls.append(sig)
                break
    return decls


def _wire_external_reexports(
    edits: list[CodeEdit],
    base_files: dict[str, str],
    public_symbols: list[str],
) -> list[CodeEdit]:
    """Ensure new top-level Zod v4 exports in core or classic helpers are re-exported from classic/external.ts."""
    ext_path = "packages/zod/src/v4/classic/external.ts"
    ext_txt = base_files.get(ext_path, "")
    if not ext_txt:
        return edits

    non_ext_edits = [e for e in edits if e.path != ext_path]
    updated_preview, errs = apply_edits_in_memory(base_files, non_ext_edits)
    if errs:
        return edits

    classic_star_files = {
        "packages/zod/src/v4/classic/schemas.ts",
        "packages/zod/src/v4/classic/checks.ts",
        "packages/zod/src/v4/classic/errors.ts",
        "packages/zod/src/v4/classic/parse.ts",
        "packages/zod/src/v4/classic/compat.ts",
    }
    core_star_files = {
        "packages/zod/src/v4/core/core.ts",
        "packages/zod/src/v4/core/parse.ts",
        "packages/zod/src/v4/core/errors.ts",
        "packages/zod/src/v4/core/schemas.ts",
        "packages/zod/src/v4/core/memoizer.ts",
        "packages/zod/src/v4/core/checks.ts",
        "packages/zod/src/v4/core/versions.ts",
        "packages/zod/src/v4/core/registries.ts",
        "packages/zod/src/v4/core/doc.ts",
        "packages/zod/src/v4/core/compile.ts",
        "packages/zod/src/v4/core/api.ts",
        "packages/zod/src/v4/core/to-json-schema.ts",
    }

    bare_syms = [
        s.replace("()", "").strip()
        for s in public_symbols
        if s.strip() and "." not in s
    ]

    core_index_syms: list[str] = []
    direct_reexports: dict[str, list[str]] = {}
    for sym in bare_syms:
        if re.search(rf"(?<![\w$]){re.escape(sym)}(?![\w$])", ext_txt):
            continue
        for e in non_ext_edits:
            if e.path in classic_star_files:
                continue
            txt = updated_preview.get(e.path, "")
            has_direct_export = re.search(rf"\bexport\s+(?:async\s+)?(?:function|const|class|type|interface)\s+{re.escape(sym)}\b", txt)
            has_braced_export = re.search(rf"\bexport\s*\{{[^}}]*\b{re.escape(sym)}\b[^}}]*\}}", txt)
            if not has_direct_export and not has_braced_export:
                continue
            if e.path in core_star_files:
                core_index_syms.append(sym)
            elif e.path.startswith("packages/zod/src/v4/core/"):
                mod = e.path.removeprefix("packages/zod/src/v4/core/").removesuffix(".ts")
                direct_reexports.setdefault(f"../core/{mod}.js", []).append(sym)
            elif e.path.startswith("packages/zod/src/v4/classic/"):
                mod = e.path.removeprefix("packages/zod/src/v4/classic/").removesuffix(".ts")
                direct_reexports.setdefault(f"./{mod}.js", []).append(sym)
            break

    result = list(non_ext_edits)
    if core_index_syms and "  flattenError,\n" in ext_txt:
        lines = "\n".join(f"  {sym}," for sym in dict.fromkeys(core_index_syms))
        result.append(
            CodeEdit(
                path=ext_path,
                mode="replace_exact",
                search="  flattenError,\n",
                replace=f"  flattenError,\n{lines}\n",
            )
        )
    if direct_reexports:
        stmt_lines = [
            f'export {{ {", ".join(dict.fromkeys(syms))} }} from "{spec}";'
            for spec, syms in direct_reexports.items()
        ]
        result.append(
            CodeEdit(
                path=ext_path,
                mode="append_eof",
                search="",
                replace="\n".join(stmt_lines),
            )
        )
    return result


def _file_specific_ts_hints(rel_path: str) -> str:
    """Return concise, high-signal TypeScript/Zod v4 rules scoped ONLY to the edited file."""
    if rel_path.endswith("core/errors.ts"):
        return (
            "- In `core/errors.ts`, NEVER use `core.$Zod*` (`core` is NOT imported here — write `$ZodError<any>`, `$ZodIssue`, `$ZodIssueBase` directly).\n"
            "- If a parameter accepts `$ZodError<any> | readonly $ZodIssueBase[]`, NEVER write `Array.isArray(error) ? error : error.issues` (TypeScript does NOT narrow `readonly` arrays with `Array.isArray`); ALWAYS write `const issues = \"issues\" in error ? error.issues : error;`!\n"
            "- ALWAYS call `toDotPath(issue.path ?? [])` (returns `string`, NEVER `.join()`). On `$ZodIssue` / `$ZodIssueBase`, ONLY `code`, `path`, `message`, and `input` exist without narrowing (NEVER access `.innerIssues`, `.expected`, or `.schema`).\n"
        )
    if rel_path.endswith("core/api.ts"):
        return (
            "- In `core/api.ts`, NEVER use `core.$Zod*` (`core` is `./core.js`). A new string rule must be a ZERO-ARGUMENT builder, e.g. `export function myRule(): checks.$ZodCheck<string> { return _superRefine<string>((input, ctx) => { if (!condition) ctx.addIssue({ code: 'custom', message: '...' }); }); }`; a transform builder returns `checks.$ZodCheckOverwrite<string>` via `_overwrite((input: string) => ...)`.\n"
            "- Callers attach builders with `z.string().check(myRule())`. NEVER accept a `schema` parameter, add an unused generic, create a new `$ZodCheck` class, or call `new checks.$ZodCheck(...)`. ALWAYS use `code: 'custom'` for custom issues (NEVER `code: 'too_small'`).\n"
        )
    if rel_path.endswith("classic/parse.ts"):
        return (
            "- In `classic/parse.ts`, validate schemas ONLY via `safeParse(schema, value)` or `parse(schema, value)` (NEVER `schema._parse(...)` or `core._...`). On TS1361 or any runtime use of `ZodError`, replace that value use with the already imported `ZodRealError`; keep `ZodError` only in type positions and do NOT remove its `type` modifier. `ZodRealError` is a constructor: use `new ZodRealError(issues)` when direct construction is required; it has no `.create()` method. NEVER redeclare `ZodSafeParseResult`.\n"
        )
    if rel_path.endswith("core/json-schema-processors.ts"):
        return (
            "- In `core/json-schema-processors.ts`, type schemas as `schemas.$ZodType` (NEVER `ZodSchema`) and call public `toJSONSchema(schema, params)` (NEVER internal `extractDefs`/`finalize`/`ToJSONSchemaContext`).\n"
        )
    if rel_path.endswith("classic/from-json-schema.ts"):
        return (
            "- In `classic/from-json-schema.ts`, use `schema: JSONSchema.JSONSchema`, `fromJSONSchema(schema, params)`, `ZodType`, and `z`.\n"
        )
    if rel_path.endswith("core/registries.ts"):
        return (
            "- In `core/registries.ts`, NEVER write `core.$Zod*` (`core` is `./core.js`) and NEVER read `schema._zod.id`; use `$ZodRegistry<any>`, `$ZodType`, `reg.get(schema)`, `reg.has(schema)`, `reg._idmap`.\n"
        )
    if rel_path.endswith("classic/deep-partial.ts"):
        return (
            "- In `classic/deep-partial.ts`, call `visit(schema, handlers) as unknown as core.SomeType` and cast node handlers like `(s as schemas.ZodObject)`.\n"
        )
    return ""


def generate_spec_and_source(
    *,
    client: LLMClient,
    profile: RepoProfile,
    idea: PlannedTaskIdea,
) -> tuple[str, list[CodeEdit], dict[str, str]]:
    """Phase 1: Generate initial leak-free spec from plan + reference SWE edits implementing the feature."""
    context_paths = list(dict.fromkeys([*idea.target_files]))
    ext_path = "packages/zod/src/v4/classic/external.ts"
    subsystem_obj = next((s for s in profile.subsystems if s.key == idea.subsystem_key), None)
    export_guide = subsystem_obj.export_guide if subsystem_obj and subsystem_obj.export_guide else ""
    anchor_terms = subsystem_obj.anchor_terms if subsystem_obj else []
    query_terms = [*anchor_terms, *re.findall(r"[A-Za-z0-9_]+", f"{idea.title} {' '.join(idea.public_symbols)} {idea.summary}")]
    file_view = _build_targeted_file_view(profile, [p for p in context_paths if p != ext_path][:3], query_terms=query_terms)

    instruction_md = sanitize_instruction_md(
        _render_instruction_from_details(idea, None),
        idea.test_file_path,
    )

    # 2. Generate Reference SWE edits against base_commit source files
    base_files = {p: profile.read(p) for p in [*context_paths, ext_path] if p in profile.all_files}
    swe_scoped_hints = "".join(_file_specific_ts_hints(p) for p in context_paths if p != ext_path)
    edit_feedback = ""
    edits: list[CodeEdit] = []
    for _ in range(3):
        raw_swe = client.complete_text(
            role=f"ref_swe_{idea.task_id}",
            system=(
                "You are a core maintainer of colinhacks/zod implementing a TypeScript feature.\n"
                "Output one or more edit blocks in this EXACT format (no prose outside blocks):\n"
                "1) To modify existing lines:\n"
                '<<<EDIT path="packages/zod/src/v4/..." mode="replace_exact">>>\n'
                "<<<SEARCH>>>\n"
                "exact verbatim lines from the file (must appear once)\n"
                "<<<REPLACE>>>\n"
                "updated lines implementing the feature\n"
                "<<<END EDIT>>>\n\n"
                "2) To append new exported functions/types to the end of a file:\n"
                '<<<EDIT path="packages/zod/src/v4/..." mode="append_eof">>>\n'
                "<<<REPLACE>>>\n"
                "new TypeScript code to append at the end of the file\n"
                "<<<END EDIT>>>\n\n"
                "Rules:\n"
                "- Implement the feature directly inside the EXISTING source file (`" + ", ".join(p for p in idea.target_files if p != ext_path) + "`). NEVER edit `classic/external.ts`.\n"
                "- Every required symbol (`" + ", ".join(idea.public_symbols) + "`) MUST be `export`ed and implemented in your edits.\n"
                "- Prefer mode=\"append_eof\" when adding brand-new helper functions (NEVER put `import` lines inside `append_eof`).\n"
                "- NEVER emit <<<EDIT>>> blocks for `.test.ts` files.\n"
                "- Keep TypeScript types strict (`noUnusedLocals`, `noUnusedParameters`, `noUncheckedIndexedAccess` are ON: never declare unused `<T>` or unused parameters; use `??` or `!` on indexed access).\n"
                + swe_scoped_hints
                + "- Keep implementations concise (< 40 lines), NEVER duplicate imports inside `append_eof` (use imports at top of file), and ALWAYS end every edit with `<<<END EDIT>>>`.\n"
                "- NEVER call `.forEach(...)` — Zod runs Biome (`lint/complexity/noForEach`); ALWAYS use `for (const item of items)` loops!\n"
                "- Do NOT stack consecutive `//` prose comments; use JSDoc `/** ... */` or a single `//` line."
            ),
            user=(
                f"Architecture & Export Guide:\n{export_guide}\n\n"
                f"Specification:\n{instruction_md}\n\n"
                f"Base files:\n{file_view}\n"
                f"{edit_feedback}\n\n"
                "Respond ONLY with <<<EDIT ...>>> blocks."
            ),
            temperature=0.05,
            max_tokens=2000,
        )
        raw_edits = extract_edit_blocks(raw_swe)
        parsed_edits = [
            CodeEdit(
                path=str(item["path"]).replace("\\", "/").lstrip("/"),
                mode=str(item.get("mode") or "replace_exact"),
                search=str(item.get("search") or ""),
                replace=str(item.get("replace") or ""),
            )
            for item in raw_edits
            if item.get("path")
            and "replace" in item
            and str(item["path"]).replace("\\", "/").lstrip("/") != ext_path
            and not str(item["path"]).replace("\\", "/").endswith(".test.ts")
        ]
        if not parsed_edits:
            print(f"      [retry] ref_swe_{idea.task_id}: 0 <<<EDIT>>> blocks parsed (raw={raw_swe[:160]!r})")
            edit_feedback = (
                "\nPrevious output had 0 valid <<<EDIT ...>>> blocks. "
                "Wrap every edit strictly with <<<EDIT path=\"...\" mode=\"append_eof\">>> ... <<<REPLACE>>> ... <<<END EDIT>>>."
            )
            continue
        updated_preview, apply_errs = apply_edits_in_memory(base_files, parsed_edits)
        apply_errs.extend(validate_edits_static(base_files, updated_preview))
        if apply_errs:
            print(f"      [retry] ref_swe_{idea.task_id}: apply errors: {apply_errs}")
            edit_feedback = (
                "\nPrevious edits failed to apply:\n"
                + "\n".join(apply_errs)
                + "\nUse mode=\"append_eof\" to add new exports/functions at EOF, or copy <<<SEARCH>>> verbatim from <<<FILE>>> above."
            )
            continue
        bare_syms = [s.split(".")[-1].replace("()", "").strip() for s in idea.public_symbols if s.strip()]
        combined_new = "\n".join(e.replace for e in parsed_edits)
        missing_impl = [sym for sym in bare_syms if not re.search(rf"\b{re.escape(sym)}\b\s*[(:=<]", combined_new)]
        not_exported = [
            sym
            for sym in bare_syms
            if not re.search(rf"\bexport\s+(?:async\s+)?(?:function|const|class|type|interface)\s+{re.escape(sym)}\b", combined_new)
            and not re.search(rf"\bexport\s*\{{[^}}]*\b{re.escape(sym)}\b[^}}]*\}}", combined_new)
        ]
        if missing_impl and not any(e.mode == "create_file" for e in parsed_edits):
            print(f"      [retry] ref_swe_{idea.task_id}: edits did not implement {missing_impl}")
            edit_feedback = (
                f"\nYour edits did NOT actually define/implement {missing_impl}. "
                "Do NOT only add a re-export line; write the full TypeScript function/method implementation inside the target source file."
            )
            continue
        if not_exported and not any(e.mode == "create_file" for e in parsed_edits):
            print(f"      [retry] ref_swe_{idea.task_id}: missing export keyword on {not_exported}")
            edit_feedback = (
                f"\nCRITICAL: You defined {not_exported} WITHOUT the `export` keyword! "
                "Prepend `export ` before `function`/`const` so `" + ", ".join(not_exported) + '` is exported from `"zod/v4"`!'
            )
            continue
        edits = _wire_external_reexports(parsed_edits, base_files, idea.public_symbols)
        break
    if not edits:
        raise RuntimeError(f"Reference SWE failed to produce applicable edits for {idea.task_id}")

    return instruction_md, edits, base_files


def refine_instruction_from_verified_source(
    *,
    client: LLMClient,
    idea: PlannedTaskIdea,
    patched_files: dict[str, str],
    base_files: dict[str, str],
) -> tuple[str, list[str]]:
    """Synthesize a leak-free black-box instruction.md aligned accurately with the verified public API."""
    decls = extract_public_declarations(patched_files, idea.public_symbols)
    decls_display = [re.sub(r"(?<![.\w$])(\$Zod[A-Za-z0-9_]+)", r"z.core.\1", d) for d in decls]
    added_snippets: list[str] = []
    for p, txt in patched_files.items():
        if p.endswith("external.ts"):
            continue
        base_txt = base_files.get(p, "")
        if txt != base_txt:
            # Show only the new trailing lines for black-box edge-case alignment
            tail = txt[len(base_txt):] if txt.startswith(base_txt.rstrip("\n")) else txt[-1200:]
            added_snippets.append(tail.strip()[:1200])

    details: dict[str, Any] = {}
    if decls_display:
        details["api_signature"] = "\n".join(decls_display)
    usage_rule = ""
    if idea.subsystem_key == "error_diagnostics":
        usage_rule = (
            "In `usage_example`, ALWAYS obtain a real error via `const res = z.object(...).safeParse(invalidInput); if (!res.success) { const out = ...(res.error); }` "
            "(or pass `[]` for zero issues) — NEVER pass a raw object like `{ name: 'a' }` or `res` directly!\n"
        )
    elif idea.subsystem_key == "string_validation_rules":
        usage_rule = (
            "In `usage_example`, ALWAYS attach the check via `z.string().check(...).safeParse('value')` — NEVER call `.safeParse(...)` on the check builder itself!\n"
        )
    try:
        llm_details = client.complete_json(
            role=f"architect_{idea.task_id}",
            system=(
                "Write concise, strictly black-box TypeScript specification rules, edge cases, and usage example "
                "matching the exact verified public API contract below (exact delimiters, object keys, empty-input behavior, and return structure). "
                + usage_rule
                + "In `edge_cases`, ONLY mention valid TypeScript inputs compatible with Exact Public Signature (e.g., `[]` for zero issues; NEVER claim `null` or `undefined` is accepted unless nullable in the signature!). "
                + "NEVER copy internal variable names, NEVER mention tests/patches/files."
            ),
            user=(
                f"Feature: {idea.title}\n"
                f"Exact Public Signature:\n```ts\n{details.get('api_signature', '')}\n```\n\n"
                f"Verified implementation reference (extract strictly black-box input/output rules):\n```ts\n"
                + "\n".join(added_snippets)[:1600]
                + "\n```\n\n"
                'Return compact JSON: {"behavior_rules": ["exact observable output rule 1", "rule 2", "rule 3"], "edge_cases": ["empty input behavior", "nested array/object behavior"], "usage_example": "const out = ..."}'
            ),
            temperature=0.05,
            max_tokens=700,
        )
        if isinstance(llm_details.get("behavior_rules"), list) and llm_details["behavior_rules"]:
            details["behavior_rules"] = [str(x).strip() for x in llm_details["behavior_rules"] if str(x).strip()]
        if isinstance(llm_details.get("edge_cases"), list):
            details["edge_cases"] = llm_details["edge_cases"]
        if llm_details.get("usage_example"):
            details["usage_example"] = llm_details["usage_example"]
    except LLMError:
        pass

    try:
        md = sanitize_instruction_md(
            _render_instruction_from_details(idea, details),
            idea.test_file_path,
        )
    except ValueError:
        md = sanitize_instruction_md(
            _render_instruction_from_details(idea, {"api_signature": details.get("api_signature", "")}),
            idea.test_file_path,
        )
    return md, decls


def repair_source_edits(
    *,
    client: LLMClient,
    profile: RepoProfile,
    idea: PlannedTaskIdea,
    instruction_md: str,
    edits: list[CodeEdit],
    base_files: dict[str, str],
    diagnostics: str,
) -> list[CodeEdit]:
    """Repair source edits when compilation, P2P, or feature tests fail."""
    diagnostics = strip_ansi(diagnostics)
    is_f2p_repair = "Failure stage: F2P_POSTPATCH_FAILED" in diagnostics
    subsystem_obj = next((s for s in profile.subsystems if s.key == idea.subsystem_key), None)
    export_guide = subsystem_obj.export_guide if subsystem_obj and subsystem_obj.export_guide else ""
    anchor_terms = subsystem_obj.anchor_terms if subsystem_obj else []
    query_terms = [*anchor_terms, *re.findall(r"[A-Za-z0-9_]+", f"{idea.title} {' '.join(idea.public_symbols)} {diagnostics[:400]}")]
    file_view = _build_targeted_file_view(profile, [p for p in base_files if not p.endswith("external.ts")][:3], query_terms=query_terms)

    patched_files, _ = apply_edits_in_memory(base_files, edits)
    error_context_blocks: list[str] = []
    for m in re.finditer(r"([A-Za-z0-9_./-]+\.ts):(\d+):\d+", diagnostics):
        err_path, err_line = m.group(1), int(m.group(2))
        content = patched_files.get(err_path)
        if not content:
            continue
        lines = content.splitlines()
        lo = max(0, err_line - 20)
        hi = min(len(lines), err_line + 15)
        numbered = "\n".join(f"{idx + 1:4d}: {lines[idx]}" for idx in range(lo, hi))
        error_context_blocks.append(f'<<<PATCHED_EXCERPT path="{err_path}" lines="{lo + 1}-{hi}">>>\n{numbered}\n<<<END EXCERPT>>>')
    patched_excerpt_txt = "\n\n".join(error_context_blocks[:3])

    prev_edits_txt = "\n\n".join(
        f'<<<EDIT path="{e.path}" mode="{e.mode}">>>\n<<<SEARCH>>>\n{e.search}\n<<<REPLACE>>>\n{e.replace}\n<<<END EDIT>>>'
        for e in edits
    )

    # Fast path: collapse single-target EOF additions (even across multiple edits) into one clean fenced ```ts``` repair loop.
    non_ext_edits = [e for e in edits if not e.path.endswith("external.ts")]
    non_ext_paths = {e.path for e in non_ext_edits}
    append_edits = [e for e in non_ext_edits if e.mode == "append_eof"]
    single_target_edit: CodeEdit | None = None
    if len(append_edits) == 1 and len(edits) <= 2:
        single_target_edit = append_edits[0]
    elif len(non_ext_paths) == 1:
        tpath = next(iter(non_ext_paths))
        b_norm = base_files.get(tpath, "").replace("\r\n", "\n").rstrip("\n")
        p_norm = patched_files.get(tpath, "").replace("\r\n", "\n").rstrip("\n")
        if b_norm and p_norm.startswith(b_norm):
            tail_added = p_norm[len(b_norm) :].strip()
            if tail_added:
                single_target_edit = CodeEdit(path=tpath, mode="append_eof", replace=tail_added)

    if single_target_edit is not None:
        target_edit = single_target_edit
        other_edits = [e for e in edits if e.path.endswith("external.ts")] if len(non_ext_paths) == 1 else []
        target_lines = base_files.get(target_edit.path, "").splitlines()
        target_head = "\n".join(target_lines[:22])
        target_tail = "\n".join(target_lines[-40:])
        scoped_hints = _file_specific_ts_hints(target_edit.path)
        ts_retry_note = ""
        for ts_try in range(2):
            raw_fix = client.complete_text(
                role=f"repair_source_ts_{idea.task_id}",
                system=(
                    (
                        "Fix the failing feature-test behavior in ONLY the newly added function(s) below. "
                        "Follow the specification and failing acceptance criteria; do NOT weaken or edit tests.\n"
                        if is_f2p_repair
                        else "Fix the TypeScript compiler/lint error in ONLY the newly added function(s) below.\n"
                    )
                    + "Rules:\n"
                    + "- ALWAYS keep `export` on every public function/const (" + ", ".join(idea.public_symbols) + ").\n"
                    + "- Do NOT write `import` statements; use ONLY identifiers already imported at top of file (see Existing header).\n"
                    + "- NEVER write `.forEach(...)` — Zod runs Biome (`lint/complexity/noForEach`); write `for (const item of items)` loops.\n"
                    + scoped_hints
                    + "- Zod sets `noUncheckedIndexedAccess: true`: on `TS2532` (`Object is possibly 'undefined'`), use `arr[i]!`, `arr[i]?.prop`, or a `??` fallback.\n"
                    "- On TS6133 (unused `<T>` or variable): REMOVE the unused `<T>` or parameter.\n"
                    "- On TS2588 (`Cannot assign to 'X' because it is a constant`): change `const X` to `let X`.\n"
                    "- On TS2740 (`Record<...>`): use `Record<string, ...>` (and NEVER `Record<string[], ...>` / TS2344!).\n"
                    "- On TS2538 (`Type 'undefined' cannot be used as an index type`): normalize with `const key = String(rawKey ?? 'unknown');` before `map[key]`.\n"
                    "- On TS2322: handle `undefined` cleanly (`?? ''` or `String(... ?? '')`).\n"
                    "- On TS2339 (`Property 'issues' does not exist on type '$ZodError<any> | readonly $ZodIssueBase[]'`): NEVER use `Array.isArray(error) ? error : error.issues` — ALWAYS replace it with `const issues = \"issues\" in error ? error.issues : error;`!\n"
                    "- On TS2339 (`Property 'X' does not exist on type '$ZodIssue'` / `'$ZodIssueBase'`): remove `.X` and use ONLY `code`, `path`, `message`, `input`.\n"
                    "- On TS2345 (`$ZodError<any> | readonly $ZodIssueBase[]`): extract `const issues = \"issues\" in error ? error.issues : error;` before iterating or passing to issue helpers.\n"
                    "- On `TS2323` / `TS2393` (Duplicate symbol/function): define each helper ONCE (do NOT copy functions from Existing tail or add duplicate `export`s).\n"
                    "- Output ONLY the corrected TypeScript code to append inside ```ts ... ```."
                ),
                user=(
                    f"Diagnostics:\n{diagnostics[:2600]}\n\n"
                    f"Existing file header (`{target_edit.path}` lines 1-22):\n```ts\n{target_head}\n```\n\n"
                    f"Existing file tail (`{target_edit.path}`):\n```ts\n{target_tail}\n```\n\n"
                    f"Broken appended code:\n```ts\n{target_edit.replace}\n```\n\n"
                    f"Broken excerpt with line numbers:\n{patched_excerpt_txt}\n\n"
                    + (f"Specification:\n{instruction_md[:2000]}\n\n" if is_f2p_repair else "")
                    + f"{ts_retry_note}"
                    + "Return ONLY the corrected TypeScript code inside ```ts ... ```."
                ),
                temperature=0.35 if ts_try == 0 else 0.55,
                max_tokens=1100,
            )
            fixed_ts = extract_code_block(raw_fix, lang_hint="ts")
            if not fixed_ts or fixed_ts.strip() == target_edit.replace.strip():
                ts_retry_note = "CRITICAL: Your previous output was identical to the broken code. Modify the exact failing line(s) in Diagnostics!\n\n"
                continue
            rebuilt = [
                CodeEdit(path=target_edit.path, mode="append_eof", replace=fixed_ts),
                *other_edits,
            ] if other_edits or len(non_ext_paths) == 1 else [
                CodeEdit(path=e.path, mode=e.mode, search=e.search, replace=fixed_ts if e is target_edit else e.replace)
                for e in edits
            ]
            rebuilt = _wire_external_reexports(rebuilt, base_files, idea.public_symbols)
            cand_preview, errs = apply_edits_in_memory(base_files, rebuilt)
            errs.extend(validate_edits_static(base_files, cand_preview))
            if not errs:
                return rebuilt
            ts_retry_note = f"Previous fix rejected ({errs}); fix cleanly.\n\n"
            print(f"      [repair-source-ts-rejected] {errs}")

    repair_note = ""
    for repair_attempt in range(2):
        if repair_attempt == 0:
            raw_repair = client.complete_text(
                role=f"repair_source_{idea.task_id}",
                system=(
                    "Fix source implementation errors in these Zod v4.5.4 edits. For failing feature tests, follow the specification and failing acceptance criteria; do NOT weaken or edit tests.\n"
                    "- On TS1361 (`X` cannot be used as a value because it was imported using `import type`), replace the runtime use with the correct already-imported runtime value; in `classic/parse.ts`, use `ZodRealError` and keep `ZodError` type-only. `ZodRealError` is constructible with `new ZodRealError(issues)` and has no `.create()` method.\n"
                    "Inspect <<<PATCHED_EXCERPT>>> showing the exact broken lines.\n"
                    "Output replacement <<<EDIT path=\"...\" mode=\"append_eof\">>> (preferred for new exports) or mode=\"replace_exact\" blocks "
                    "against the ORIGINAL base files. Never emit edits for .test.ts files."
                ),
                user=(
                    f"Architecture & Export Guide:\n{export_guide}\n\n"
                    f"Diagnostics:\n{diagnostics[:2500]}\n\n"
                    f"Current broken code:\n{patched_excerpt_txt}\n\n"
                    f"REQUIRED SYMBOLS: {', '.join(idea.public_symbols)}\n\n"
                    f"Specification:\n{instruction_md[:1500]}\n\n"
                    f"Previous edits (replace completely):\n{prev_edits_txt}\n\n"
                    f"Original base files:\n{file_view}"
                ),
                temperature=0.2,
                max_tokens=2000,
            )
            raw_edits = extract_edit_blocks(raw_repair)
        else:
            raw_json = client.complete_json(
                role=f"repair_source_json_{idea.task_id}",
                system=(
                    'Return JSON {"edits": [{"path": "...", "mode": "append_eof" | "replace_exact", '
                    '"search": "...", "replace": "..."}]} fixing the TypeScript errors against the original base files.'
                ),
                user=(
                    f"Architecture & Export Guide:\n{export_guide}\n\n"
                    f"Diagnostics:\n{diagnostics[:2000]}\n\n"
                    f"Broken code:\n{patched_excerpt_txt}\n\n"
                    f"Base files:\n{file_view}\n\n"
                    f"Previous issue: {repair_note}"
                ),
                temperature=0.3,
                max_tokens=1800,
            )
            raw_edits = extract_edit_blocks(json.dumps(raw_json))

        cand_edits = [
            CodeEdit(
                path=str(item["path"]).replace("\\", "/").lstrip("/"),
                mode=str(item.get("mode") or "replace_exact"),
                search=str(item.get("search") or ""),
                replace=str(item.get("replace") or ""),
            )
            for item in raw_edits[:6]
            if item.get("path")
            and "replace" in item
            and str(item["path"]).replace("\\", "/").lstrip("/") in base_files
            and not str(item["path"]).replace("\\", "/").endswith("external.ts")
            and not str(item["path"]).replace("\\", "/").endswith(".test.ts")
        ]
        if not cand_edits:
            repair_note = "0 valid edit blocks parsed"
            print(f"      [repair-source-retry] attempt {repair_attempt + 1}: {repair_note}")
            continue
        cand_edits = _wire_external_reexports(cand_edits, base_files, idea.public_symbols)
        cand_preview, errs = apply_edits_in_memory(base_files, cand_edits)
        errs.extend(validate_edits_static(base_files, cand_preview))
        if errs:
            repair_note = f"Apply errors: {errs}"
            print(f"      [repair-source-retry] attempt {repair_attempt + 1}: {repair_note}")
            continue
        return cand_edits
    return edits


def generate_tests_for_spec(
    *,
    client: LLMClient,
    profile: RepoProfile,
    idea: PlannedTaskIdea,
    instruction_md: str,
    public_declarations: list[str],
) -> str:
    """Phase 2: Generate Vitest F2P tests grounded strictly in leak-free spec + public TS signatures."""
    subsystem_obj = next((s for s in profile.subsystems if s.key == idea.subsystem_key), None)
    sub_examples = subsystem_obj.example_tests if subsystem_obj else []
    example_test_path = sub_examples[0] if sub_examples and sub_examples[0] in profile.all_files else "packages/zod/src/v4/classic/tests/apply.test.ts"
    example_test_text = (
        re.sub(
            r'import\s*\{[^}]*\}\s*from\s*["\']vitest["\']\s*;',
            'import { expect, test } from "vitest";',
            profile.read(example_test_path),
        )
        if example_test_path in profile.all_files
        else ""
    )
    decls_raw = "\n".join(public_declarations) if public_declarations else ", ".join(idea.public_symbols)
    decls_text = re.sub(r"(?<![.\w$])(\$Zod[A-Za-z0-9_]+)", r"z.core.\1", decls_raw)
    top_level_syms = [
        s.replace("()", "").strip()
        for s in idea.public_symbols
        if s.strip() and "." not in s
    ]
    z_named = ", ".join(["z", *top_level_syms])
    required_import_header = (
        'import { expect, test } from "vitest";\n'
        f'import {{ {z_named} }} from "zod/v4";'
    )
    how_to_block = (
        "HOW TO ATTACH CHECK BUILDERS IN TESTS (`string_validation_rules`):\n"
        "```ts\n"
        "const schema = z.string().check(myCheckName());\n"
        "expect(schema.safeParse('valid').success).toBe(true);\n"
        "expect(schema.safeParse('bad').success).toBe(false);\n"
        "```\n\n"
        if idea.subsystem_key == "string_validation_rules"
        else (
            "HOW TO OBTAIN REAL ZOD ERRORS/ISSUES IN TESTS:\n"
            "```ts\n"
            "const res = z.object({ name: z.string(), count: z.number() }).safeParse({ name: 123, count: 'x' });\n"
            "if (res.success) throw new Error('Expected failure');\n"
            "const err = res.error;           // pass when parameter is z.core.$ZodError\n"
            "const issues = res.error.issues; // pass when parameter is z.core.$ZodIssue[] or z.core.$ZodIssueBase[]\n"
            "// Note: toDotPath([\"user\", \"name\"]) === \"user.name\", toDotPath([\"items\", 0, \"name\"]) === \"items[0].name\" (brackets, NEVER \"items.0.name\"), toDotPath([]) === \"\".\n"
            "```\n"
            "To produce distinct real issue codes at one path without mocks, use `z.object({ value: z.string().min(5).regex(/^[A-Z]+$/) }).safeParse({ value: 'x' })`; pass `res.error.issues` from its failed result.\n\n"
        )
    )
    non_nullable_syms = [
        s
        for s in idea.public_symbols
        if s.strip() and not re.search(r"\|\s*(?:null|undefined)\b", decls_raw)
    ]
    sig_arg_hint = ""
    if "$ZodError" in decls_raw and "$ZodIssue" not in decls_raw:
        sig_arg_hint = "CRITICAL PARAMETER RULE: Parameter accepts ONLY `z.core.$ZodError` -> ALWAYS pass `res.error` (NEVER `res.error.issues`!).\n"
    elif "$ZodIssue" in decls_raw and "$ZodError" not in decls_raw:
        sig_arg_hint = "CRITICAL PARAMETER RULE: Parameter accepts ONLY `z.core.$ZodIssue[]` / `z.core.$ZodIssueBase[]` -> ALWAYS pass `res.error.issues` (NEVER `res.error`!).\n"
    test_feedback = ""
    for qa_idx in range(3):
        raw_test = client.complete_text(
            role=f"qa_author_{idea.task_id}",
            system=(
                "You are a senior TypeScript QA engineer writing Vitest tests for colinhacks/zod v4.\n"
                "Rules:\n"
                '1. Start your test file with the EXACT required imports provided in the user prompt.\n'
                "2. ALWAYS obtain real errors and issues by calling `.safeParse(...)` on real Zod schemas (`const res = z.object(...).safeParse(invalidInput); if (res.success) throw new Error('expected failure');`), then pass `res.error` or `res.error.issues` matching the exact parameter type (or `[]` when testing zero issues — NEVER pass `res`, `null`, `undefined`, raw `{ name: '...' }` objects, or any hand-crafted issue object, even partial `{ code: '...' }` mocks!).\n"
                + sig_arg_hint
                + "3. Let TypeScript infer types or use `z.ZodError` / `z.core.$ZodError` cleanly (NEVER reference undeclared bare `$Zod*` globals; Zod v4 uses `.issues`, NEVER `.errors`; NEVER hardcode guessed Zod v3 strings like `'name must be a string'` — compare against `res.error.issues[0]!.message` or assert `.toContain('string')` / `.code`!).\n"
                "4. Zod enables `noUncheckedIndexedAccess: true`: ALWAYS write `arr[0]?.prop` or `arr[0]!` (NEVER bare `arr[0].prop`). NEVER call console.log/warn/error/info/debug, and NEVER import `node:*` built-ins.\n"
                "5. Write 4-6 focused `test(...)` blocks (concise, under ~85 lines total) covering every acceptance criterion (AC-1..AC-n), edge cases, and empty input.\n"
                "6. Make sure every `test(..., () => { ... });` block closes cleanly, and output ONLY a single ```ts ... ``` fenced code block."
            ),
            user=(
                f"REQUIRED HEADER IMPORTS (START YOUR FILE WITH THESE EXACT LINES):\n```ts\n{required_import_header}\n```\n\n"
                f"REQUIRED NEW PUBLIC SYMBOLS: {', '.join(idea.public_symbols)}\n"
                f"EXACT COMPILED TYPESCRIPT SIGNATURES:\n```ts\n{decls_text}\n```\n\n"
                f"{how_to_block}"
                f"Specification:\n{instruction_md}\n\n"
                f"Reference Zod v4 test style (`{example_test_path}`, note the imports above supersede `* as z`):\n```ts\n{example_test_text[:1000]}\n```\n"
                f"{test_feedback}\n\n"
                "Write the complete Vitest test file inside ```ts ... ```."
            ),
            temperature=0.05 + (0.15 * qa_idx),
            max_tokens=2400,
        )
        candidate_test = _qualify_bare_zod_core_refs(extract_code_block(raw_test, lang_hint="ts"))
        issues = validate_test_code(
            candidate_test,
            required_symbols=idea.public_symbols,
            non_nullable_symbols=non_nullable_syms,
        )
        if not issues:
            return candidate_test + "\n"
        print(f"      [retry] qa_author_{idea.task_id}: {issues}")
        bad_lines = [
            f"L{ln_i + 1}: {ln.strip()}"
            for ln_i, ln in enumerate(candidate_test.splitlines())
            if "$Zod" in ln and "core.$Zod" not in ln and "import " not in ln
        ][:5]
        line_hint = ("\nOffending lines to remove/fix:\n" + "\n".join(bad_lines)) if bad_lines else ""
        mock_fix_hint = (
            "\nREPLACE every manual or partial issue object (including `{ code: '...' }`) with real issues from "
            "`const res = z.object({ a: z.string() }).safeParse({ a: 123 }); if (res.success) throw new Error('fail'); const issues = res.error.issues;`!"
            if any("issue-shaped" in i for i in issues)
            else ""
        )
        test_feedback = (
            f"\nPrevious test failed static validation: {issues}.{line_hint}{mock_fix_hint}\n"
            f"Broken output was:\n```ts\n{candidate_test[:1200]}\n```\n"
            "Fix every issue listed above strictly!"
        )
    raise RuntimeError(f"QA author failed to produce valid test code for {idea.task_id}")


def generate_task_draft(
    *,
    client: LLMClient,
    profile: RepoProfile,
    idea: PlannedTaskIdea,
) -> GeneratedTaskDraft:
    """Compatibility wrapper running Phase 1 + Phase 2 without intermediate Docker step."""
    instruction_md, edits, base_files = generate_spec_and_source(
        client=client, profile=profile, idea=idea
    )
    updated, _ = apply_edits_in_memory(base_files, edits)
    decls = extract_public_declarations(updated, idea.public_symbols)
    test_code = generate_tests_for_spec(
        client=client,
        profile=profile,
        idea=idea,
        instruction_md=instruction_md,
        public_declarations=decls,
    )
    return GeneratedTaskDraft(
        idea=idea,
        instruction_md=instruction_md,
        test_file_path=idea.test_file_path,
        test_code=test_code,
        edits=edits,
    )


def _extract_failing_test_block(test_code: str, diagnostics: str, diag_lines: list[int]) -> str:
    """Locate the failing top-level `test(...)` block in `test_code` for exact `<<<SEARCH>>>` edits."""
    lines = test_code.splitlines()
    blocks: list[tuple[int, int, str]] = []
    i = 0
    while i < len(lines):
        if re.match(r"^(?:test|it)\s*\(", lines[i].lstrip()):
            start = i
            depth = 0
            started = False
            j = i
            while j < len(lines):
                for ch in lines[j]:
                    if ch == "{":
                        depth += 1
                        started = True
                    elif ch == "}":
                        depth -= 1
                if started and depth <= 0:
                    blocks.append((start + 1, j + 1, "\n".join(lines[start : j + 1])))
                    i = j
                    break
                j += 1
        i += 1
    if not blocks:
        return ""
    matched: list[str] = []
    fail_names = [m.group(1).strip() for m in re.finditer(r"^FAIL\s+(.+?):$", diagnostics, re.MULTILINE)]
    for s_line, e_line, blk in blocks:
        if any(s_line <= ln <= e_line for ln in diag_lines) or any(fn and fn in blk for fn in fail_names):
            matched.append(blk)
    return "\n\n".join(matched[:2])


def repair_task_draft(
    *,
    client: LLMClient,
    profile: RepoProfile,
    draft: GeneratedTaskDraft,
    failure_stage: str,
    diagnostics: str,
) -> GeneratedTaskDraft:
    """Repair either implementation edits or feature tests using real Docker compiler/Vitest errors."""
    diagnostics = strip_ansi(diagnostics)
    target_paths = list(dict.fromkeys([
        *draft.idea.target_files,
        *(e.path for e in draft.edits),
        "packages/zod/src/v4/classic/external.ts",
    ]))
    base_files = {p: profile.read(p) for p in target_paths if p in profile.all_files}
    query_terms = re.findall(r"[A-Za-z0-9_]+", f"{draft.idea.title} {' '.join(draft.idea.public_symbols)} {diagnostics[:400]}")
    subsystem_obj = next((s for s in profile.subsystems if s.key == draft.idea.subsystem_key), None)
    export_guide = subsystem_obj.export_guide if subsystem_obj and subsystem_obj.export_guide else ""
    file_view = _build_targeted_file_view(profile, [p for p in base_files if not p.endswith("external.ts")][:3], query_terms=query_terms)

    if failure_stage == "F2P_PREPATCH_UNEXPECTED_PASS":
        raw_test = client.complete_text(
            role=f"repair_qa_{draft.idea.task_id}",
            system=(
                "The Vitest file unexpectedly PASSED before any patch was applied. "
                "Rewrite it inside ```ts ... ``` so it strictly tests the NEW behavior and FAILS on the unmodified base repo."
            ),
            user=(
                f"Specification:\n{draft.instruction_md}\n\n"
                f"Previous weak test:\n```ts\n{draft.test_code}\n```\n\n"
                f"Diagnostics:\n{diagnostics[:1800]}"
            ),
            temperature=0.05,
            max_tokens=1800,
        )
        new_test = _qualify_bare_zod_core_refs(extract_code_block(raw_test, lang_hint="ts"))
        if new_test and not validate_test_code(new_test):
            return GeneratedTaskDraft(
                idea=draft.idea,
                instruction_md=draft.instruction_md,
                test_file_path=draft.test_file_path,
                test_code=new_test + "\n",
                edits=draft.edits,
            )
        return draft

    test_leaf = draft.test_file_path.split("/")[-1]
    diag_error_files = set(re.findall(r"([^\s:()\"']+\.ts):\d+:\d+\s*-\s*error\b", diagnostics))
    bare_syms = [s.split(".")[-1].replace("()", "").strip() for s in draft.idea.public_symbols if s.strip()]
    missing_new_prop = (
        "does not exist on type" in diagnostics
        and any(f"'{sym}'" in diagnostics for sym in bare_syms)
    )
    only_test_local_err = (
        bool(diag_error_files)
        and all(ef.endswith(test_leaf) for ef in diag_error_files)
        and "has no exported member" not in diagnostics
        and not missing_new_prop
        and failure_stage != "F2P_POSTPATCH_FAILED"
    )
    source_in_diag = not only_test_local_err

    new_edits = draft.edits
    if "has no exported member" in diagnostics:
        diagnostics = (
            diagnostics
            + "\nHINT: Export the symbol cleanly from its target file so `classic/external.ts` can re-export it."
        )
    if source_in_diag:
        new_edits = repair_source_edits(
            client=client,
            profile=profile,
            idea=draft.idea,
            instruction_md=draft.instruction_md,
            edits=draft.edits,
            base_files=base_files,
            diagnostics=(
                f"Failure stage: {failure_stage}\n{diagnostics[:2200]}\n\n"
                f"Feature tests to satisfy:\n```ts\n{draft.test_code[:1200]}\n```"
            ),
        )

    # Repair test_code when diagnostics point to the test file or source repair left F2P failures unchanged
    next_test = draft.test_code
    if (test_leaf in diagnostics and only_test_local_err) or (failure_stage == "F2P_POSTPATCH_FAILED" and new_edits == draft.edits):
        rebuilt_files, _ = apply_edits_in_memory(base_files, new_edits)
        sig_decls = extract_public_declarations(rebuilt_files, draft.idea.public_symbols)
        sig_raw = "\n".join(sig_decls)
        sig_display = re.sub(r"(?<![.\w$])(\$Zod[A-Za-z0-9_]+)", r"z.core.\1", sig_raw) if sig_decls else ""
        non_nullable_syms = [
            s
            for s in draft.idea.public_symbols
            if s.strip() and not re.search(r"\|\s*(?:null|undefined)\b", sig_raw)
        ]
        test_lines = draft.test_code.splitlines()
        diag_line_nums = sorted({int(m.group(1)) for m in re.finditer(rf"{re.escape(test_leaf)}:(\d+):", diagnostics)})
        failing_blk = _extract_failing_test_block(draft.test_code, diagnostics, diag_line_nums)
        failing_focus = (
            (
                "SPECIFIC LINES WITH ERRORS:\n"
                + "\n".join(f"  {ln_no}: {test_lines[ln_no - 1]}" for ln_no in diag_line_nums if 1 <= ln_no <= len(test_lines))
                + "\n\n"
                if diag_line_nums
                else ""
            )
            + (
                f"FAILING TEST BLOCK (copy VERBATIM inside <<<SEARCH>>> when editing):\n```ts\n{failing_blk}\n```\n\n"
                if failing_blk
                else ""
            )
        )
        sig_arg_hint = ""
        if "$ZodError" in sig_raw and "$ZodIssue" not in sig_raw:
            sig_arg_hint = "- CRITICAL PARAMETER RULE: Parameter accepts ONLY `$ZodError` -> pass `res.error` (NEVER `res.error.issues`!).\n"
        elif "$ZodIssue" in sig_raw and "$ZodError" not in sig_raw:
            sig_arg_hint = "- CRITICAL PARAMETER RULE: Parameter accepts ONLY `$ZodIssue[]` / `$ZodIssueBase[]` -> pass `res.error.issues` (NEVER `res.error`!).\n"
        qa_retry_note = ""
        for qa_try in range(3):
            if qa_try == 0:
                raw_test_fix = client.complete_text(
                    role=f"repair_qa_ts_{draft.idea.task_id}",
                    system=(
                        "Fix ONLY the failing lines or broken assertions shown in Diagnostics using surgical `<<<EDIT>>>` blocks.\n"
                        "Output format (copy FAILING TEST BLOCK verbatim into <<<SEARCH>>>):\n"
                        f'<<<EDIT path="{draft.test_file_path}" mode="replace_exact">>>\n'
                        "<<<SEARCH>>>\n"
                        "exact verbatim lines from FAILING TEST BLOCK above\n"
                        "<<<REPLACE>>>\n"
                        "fixed lines / test(...) block\n"
                        "<<<END EDIT>>>\n\n"
                        "Rules:\n"
                        "- Keep all passing tests untouched! Change ONLY the failing test/lines from Diagnostics.\n"
                        "- NEVER repeat unchanged text.\n"
                        + sig_arg_hint
                        + "- On `TS2440` (`Import declaration conflicts with local declaration of X`): REMOVE local `const`/`function`/`type X`.\n"
                        "- On `TS2532`: write `arr[0]!.prop` or `arr[0]?.prop`.\n"
                        "- On `TS2339: Property 'safeParse' does not exist on '$ZodCheck'`: call `z.string().check(fn(...)).safeParse(val)`.\n"
                        "- On `TS2345` (`null`/`undefined`/`res`/`{ name }`/`$ZodIssue[]`): match EXACT SIGNATURES using `res.error` vs `res.error.issues` or `[]`.\n"
                        "- Zod v4 produces dynamic messages like `'Invalid input: expected string, received number'` — NEVER hardcode guessed strings like `'name must be a string'`; compare dynamically with `res.error.issues[0]!.message`!\n"
                        "- Note: `toDotPath(['items', 0, 'name'])` === `'items[0].name'` (brackets, not `.0`) and `toDotPath([])` === `''`."
                    ),
                    user=(
                        f"Diagnostics:\n{diagnostics[:2600]}\n\n"
                        + failing_focus
                        + (f"EXACT COMPILED SIGNATURES:\n```ts\n{sig_display}\n```\n\n" if sig_display else "")
                        + f"Required symbols: {', '.join(draft.idea.public_symbols)}\n\n"
                        + f"Current test file (`{draft.test_file_path}`):\n```ts\n{draft.test_code}\n```\n\n"
                        + qa_retry_note
                        + "Return one or more <<<EDIT ...>>> blocks fixing ONLY the failing lines."
                    ),
                    temperature=0.35,
                    max_tokens=1600,
                )
            else:
                # Fresh rewrite from specification + diagnostics when surgical edit failed/rejected
                top_syms = [s.replace("()", "").strip() for s in draft.idea.public_symbols if s.strip() and "." not in s]
                z_imp = ", ".join(["z", *top_syms])
                raw_test_fix = client.complete_text(
                    role=f"repair_qa_rewrite_{draft.idea.task_id}",
                    system=(
                        "Write a fresh, compiling Vitest test file for colinhacks/zod v4 from scratch (keep concise, 4-5 tests, under ~75 lines).\n"
                        "- Output only a complete TypeScript file in one ```ts``` block; do NOT output `<<<EDIT>>>` blocks.\n"
                        "- Obtain Zod errors/issues ONLY via `const res = z.object(...).safeParse(invalidInput); if (res.success) throw new Error('fail');` "
                        "and pass `res.error` or `res.error.issues` matching the signature (or `[]` for empty issues; NEVER `null`, NEVER `undefined`, NEVER `res` directly, NEVER raw `{ name: 'a' }`, NEVER any hand-crafted issue object, including partial `{ code: '...' }` mocks!).\n"
                        + sig_arg_hint
                        + "- NEVER hardcode guessed Zod v3 error strings like `'name must be a string'`; read `res.error.issues[0]!.message` dynamically!\n"
                        "- If the function returns a check builder (`$ZodCheck`), call `z.string().check(fn(...)).safeParse(val)`, NEVER `fn(...).safeParse(val)`!\n"
                        "- NEVER write bare `$ZodError` or `$ZodIssue`; let TypeScript infer types from `res.error`!\n"
                        "- Output ONLY a single complete ```ts ... ``` block with every brace/paren closed."
                    ),
                    user=(
                        f'Start with:\n```ts\nimport {{ expect, test }} from "vitest";\nimport {{ {z_imp} }} from "zod/v4";\n```\n\n'
                        f"Previous attempt failed with these errors/assertions (DO NOT repeat these failing calls/expectations!):\n{diagnostics[:1800]}\n\n"
                        + (f"EXACT SIGNATURES:\n```ts\n{sig_display}\n```\n\n" if sig_display else "")
                        + qa_retry_note
                        + f"Specification:\n{draft.instruction_md[:2000]}\n\n"
                        + "Write a clean, fixed Vitest test file in ```ts ... ``` whose assertions strictly match the Specification and Signatures above."
                    ),
                    temperature=0.4,
                    max_tokens=2400,
                )
            qa_edit_blocks = extract_edit_blocks(raw_test_fix)
            cand2 = ""
            q_errs: list[str] = []
            if qa_edit_blocks:
                qa_code_edits = [
                    CodeEdit(
                        path=draft.test_file_path,
                        mode=str(item.get("mode") or "replace_exact"),
                        search=str(item.get("search") or ""),
                        replace=str(item.get("replace") or ""),
                    )
                    for item in qa_edit_blocks
                    if "replace" in item
                ]
                if qa_code_edits:
                    patched_tests, q_errs = apply_edits_in_memory({draft.test_file_path: draft.test_code}, qa_code_edits)
                    if not q_errs:
                        cand2 = _qualify_bare_zod_core_refs(patched_tests[draft.test_file_path])
            if not cand2 and not qa_edit_blocks and "<<<EDIT" not in raw_test_fix:
                cand2 = _qualify_bare_zod_core_refs(extract_code_block(raw_test_fix, lang_hint="ts"))
            if not cand2 and qa_try > 0:
                cand2 = _qualify_bare_zod_core_refs(extract_code_block(raw_test_fix, lang_hint="ts"))
            val_errs = (
                validate_test_code(
                    cand2,
                    required_symbols=draft.idea.public_symbols,
                    non_nullable_symbols=non_nullable_syms,
                )
                if cand2
                else (q_errs or ["empty"])
            )
            if cand2 and not val_errs and cand2.strip() != draft.test_code.strip():
                next_test = cand2 + "\n"
                break
            mock_hint = (
                " REPLACE every manual or partial issue object (including `{ code: '...' }`) with real issues from "
                "`const res = z.object({ a: z.string() }).safeParse({ a: 123 });`!"
                if any("issue-shaped" in e for e in val_errs)
                else ""
            )
            qa_retry_note = (
                f"CRITICAL: Previous fix was rejected (errs={val_errs}, identical={cand2.strip() == draft.test_code.strip() if cand2 else True}).{mock_hint} "
                "You MUST modify the failing lines in Diagnostics!\n\n"
            )
            print(f"      [repair-qa-rejected] {val_errs} identical={cand2.strip() == draft.test_code.strip() if cand2 else True}")

    final_edits = _wire_external_reexports(new_edits, base_files, draft.idea.public_symbols)
    return GeneratedTaskDraft(
        idea=draft.idea,
        instruction_md=draft.instruction_md,
        test_file_path=draft.test_file_path,
        test_code=next_test,
        edits=final_edits,
    )
