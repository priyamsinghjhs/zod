"""LLM client supporting local Ollama and OpenAI/Gemini/Anthropic APIs via env vars."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

try:
    from .config import LLMConfig
except ImportError:
    # Support running this module as a standalone script (e.g., for local testing or CLI usage) where config is a sibling module.
    from config import LLMConfig

THINK_BLOCK_RE = re.compile(r"<think(?:ing)?>[\s\S]*?</think(?:ing)?>", re.IGNORECASE)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


def _response_error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text.strip()[:500]
    if isinstance(body, dict):
        detail = body.get("error") or body.get("message") or ""
        if isinstance(detail, dict):
            detail = detail.get("message") or detail.get("detail") or ""
        return str(detail).strip()[:500]
    return str(body).strip()[:500]


class LLMError(RuntimeError):
    """Raised when an LLM request or JSON extraction fails."""


class LLMRequestError(LLMError):
    """Raised for request failures that must not be retried by the caller."""


@dataclass
class LLMCallMetric:
    role: str
    provider: str
    model: str
    latency_ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    ok: bool = True
    error: str = ""


@dataclass
class LLMTelemetry:
    calls: list[LLMCallMetric] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "total_calls": len(self.calls),
            "successful_calls": sum(1 for c in self.calls if c.ok),
            "failed_calls": sum(1 for c in self.calls if not c.ok),
            "total_latency_ms": sum(c.latency_ms for c in self.calls),
            "total_prompt_tokens": sum(c.prompt_tokens for c in self.calls),
            "total_completion_tokens": sum(c.completion_tokens for c in self.calls),
            "models_used": sorted({f"{c.provider}:{c.model}" for c in self.calls}),
        }


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract the first balanced JSON object from an LLM response."""
    cleaned = THINK_BLOCK_RE.sub("", raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if fence:
        cleaned = fence.group(1).strip()

    start = cleaned.find("{")
    if start == -1:
        raise LLMError(f"No JSON object found in LLM output: {cleaned[:240]!r}")

    depth = 0
    in_string = False
    escaped = False
    for idx in range(start, len(cleaned)):
        ch = cleaned[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = cleaned[start : idx + 1]
                    try:
                        parsed = json.loads(candidate)
                    except json.JSONDecodeError as exc:
                        # Retry once stripping trailing commas before } or ]
                        repaired = re.sub(r",(\s*[}\]])", r"\1", candidate)
                        try:
                            parsed = json.loads(repaired)
                        except json.JSONDecodeError:
                            raise LLMError(f"Malformed JSON from LLM: {exc}") from exc
                    if not isinstance(parsed, dict):
                        raise LLMError("Expected top-level JSON object")
                    return parsed

    raise LLMError("Unterminated JSON object in LLM output")


def extract_code_block(raw_text: str, lang_hint: str = "ts") -> str:
    """Extract TypeScript/code block from markdown fences or raw code output."""
    cleaned = THINK_BLOCK_RE.sub("", raw_text or "").strip()
    matches = re.findall(rf"```(?:{lang_hint}|typescript|javascript|js)?\s*\r?\n([\s\S]*?)```", cleaned, re.IGNORECASE)
    if matches:
        # Prefer the longest code block (avoids short recap header fences preceding the full file)
        return max((m.strip() for m in matches), key=len)
    unclosed = re.search(rf"```(?:{lang_hint}|typescript|javascript|js)?\s*\r?\n([\s\S]+)$", cleaned, re.IGNORECASE)
    if unclosed:
        return re.sub(r"\n\s*```\s*$", "", unclosed.group(1)).strip()
    # Fallback: if the model wrote raw code without fences, drop leading prose if imports exist
    for marker in ("import ", "export ", "describe(", "test("):
        idx = cleaned.find(marker)
        if idx != -1 and idx < 200:
            body = cleaned[idx:].strip()
            return re.sub(r"\n\s*```\s*$", "", body).strip()
    return _strip_inner_fence(cleaned).strip()


def _strip_inner_fence(text: str) -> str:
    lines = (text or "").replace("\r\n", "\n").strip("\n").splitlines()
    while lines and re.match(r"^\s*```[A-Za-z0-9_-]*\s*$", lines[0]):
        lines.pop(0)
    while lines and re.match(r"^\s*```\s*$", lines[-1]):
        lines.pop()
    return "\n".join(lines)


EDIT_BLOCK_RE = re.compile(
    r'<<<EDIT\s+path=["\']?([^"\'\s>]+)["\']?(?:\s+mode=["\']?([^"\'\s>]+)["\']?)?\s*>>>\s*\r?\n'
    r"<<<SEARCH>>>\s*\r?\n([\s\S]*?)\r?\n<<<REPLACE>>>\s*\r?\n([\s\S]*?)\r?\n<<<END EDIT>>>",
    re.MULTILINE,
)

APPEND_BLOCK_RE = re.compile(
    r'<<<EDIT\s+path=["\']?([^"\'\s>]+)["\']?\s+mode=["\']?append_eof["\']?\s*>>>\s*\r?\n'
    r"(?:<<<SEARCH>>>[\s\S]*?\r?\n)?<<<REPLACE>>>\s*\r?\n([\s\S]*?)\r?\n<<<END EDIT>>>",
    re.MULTILINE,
)

APPEND_FENCED_RE = re.compile(
    r'<<<EDIT\s+path=["\']?([^"\'\s>]+)["\']?\s+mode=["\']?append_eof["\']?\s*>>>\s*\r?\n'
    r"```(?:ts|typescript|js)?\s*\r?\n([\s\S]*?)\r?\n```\s*(?:\r?\n<<<END EDIT>>>)?",
    re.MULTILINE | re.IGNORECASE,
)

APPEND_BARE_RE = re.compile(
    r'<<<EDIT\s+path=["\']?([^"\'\s>]+)["\']?\s+mode=["\']?append_eof["\']?\s*>>>\s*\r?\n'
    r"([\s\S]*?)\r?\n<<<END EDIT>>>",
    re.MULTILINE,
)


def extract_edit_blocks(raw_text: str) -> list[dict[str, str]]:
    """Parse structured <<<EDIT ...>>> blocks, falling back to JSON edits if present."""
    cleaned = THINK_BLOCK_RE.sub("", raw_text or "").strip()
    blocks: list[dict[str, str]] = []
    seen_spans: set[tuple[int, int]] = set()
    for pattern in (APPEND_BLOCK_RE, APPEND_FENCED_RE, APPEND_BARE_RE):
        for match in pattern.finditer(cleaned):
            if any(s <= match.start() and match.end() <= e for s, e in seen_spans):
                continue
            body = match.group(2)
            if "<<<SEARCH>>>" in body or "<<<REPLACE>>>" in body:
                continue
            seen_spans.add(match.span())
            blocks.append({
                "path": match.group(1).strip(),
                "mode": "append_eof",
                "search": "",
                "replace": _strip_inner_fence(body),
            })
    for match in EDIT_BLOCK_RE.finditer(cleaned):
        if any(s <= match.start() and match.end() <= e for s, e in seen_spans):
            continue
        blocks.append({
            "path": match.group(1).strip(),
            "mode": (match.group(2) or "replace_exact").strip(),
            "search": _strip_inner_fence(match.group(3)),
            "replace": _strip_inner_fence(match.group(4)),
        })
    if blocks:
        return blocks
    # Salvage unclosed append_eof when the model forgot <<<END EDIT>>> after balanced braces
    unclosed_append = re.search(
        r'<<<EDIT\s+path=["\']?([^"\'\s>]+)["\']?\s+mode=["\']?append_eof["\']?\s*>>>\s*\r?\n'
        r"(?:<<<REPLACE>>>\s*\r?\n)?([\s\S]+)$",
        cleaned,
    )
    if unclosed_append:
        body = _strip_inner_fence(unclosed_append.group(2)).strip()
        if body and body.count("{") > 0 and body.count("{") == body.count("}"):
            return [{
                "path": unclosed_append.group(1).strip(),
                "mode": "append_eof",
                "search": "",
                "replace": body,
            }]
    try:
        parsed = extract_json_object(cleaned)
        if "path" in parsed and "replace" in parsed:
            return [parsed]
        for key in ("edits", "changes", "files"):
            val = parsed.get(key)
            if isinstance(val, list):
                return [e for e in val if isinstance(e, dict)]
            if isinstance(val, dict) and "path" in val and "replace" in val:
                return [val]
    except LLMError:
        pass
    # Also try bare JSON array [{...}]
    arr_match = re.search(r"\[\s*\{[\s\S]*\}\s*\]", cleaned)
    if arr_match:
        try:
            arr = json.loads(arr_match.group(0))
            if isinstance(arr, list):
                return [e for e in arr if isinstance(e, dict)]
        except Exception:
            pass
    return []


class LLMClient:
    """Multi-provider JSON-structured and code-fenced chat client for the automated task factory."""

    def __init__(self, config: LLMConfig, telemetry: LLMTelemetry | None = None) -> None:
        self.config = config
        self.telemetry = telemetry or LLMTelemetry()

    def complete_text(
        self,
        *,
        role: str,
        system: str,
        user: str,
        temperature: float | None = None,
        max_tokens: int = 2400,
    ) -> str:
        """Execute a plain-text / code-fenced completion without JSON-mode escaping overhead."""
        temp = self.config.temperature_author if temperature is None else temperature
        provider = self.config.provider.lower().strip()
        started = time.perf_counter()
        try:
            raw, in_tok, out_tok = self._dispatch(
                provider=provider,
                system=system,
                user=user,
                temperature=temp,
                max_tokens=max_tokens,
                json_mode=False,
            )
            self.telemetry.calls.append(
                LLMCallMetric(
                    role=role,
                    provider=provider,
                    model=self.config.model,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    prompt_tokens=in_tok,
                    completion_tokens=out_tok,
                    ok=True,
                )
            )
            return raw
        except LLMRequestError as exc:
            self.telemetry.calls.append(
                LLMCallMetric(
                    role=role,
                    provider=provider,
                    model=self.config.model,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    ok=False,
                    error=str(exc)[:300],
                )
            )
            raise LLMError(f"LLM role={role} failed: {exc}") from exc
        except Exception as exc:
            self.telemetry.calls.append(
                LLMCallMetric(
                    role=role,
                    provider=provider,
                    model=self.config.model,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    ok=False,
                    error=str(exc)[:300],
                )
            )
            if isinstance(exc, httpx.TimeoutException):
                raise LLMError(
                    f"LLM text call role={role} timed out after {self.config.timeout_sec:g}s. "
                    "Increase the limit with --llm-timeout-sec or ZOD_FACTORY_TIMEOUT_SEC."
                ) from exc
            raise LLMError(f"LLM text call role={role} failed: {exc}") from exc

    def complete_json(
        self,
        *,
        role: str,
        system: str,
        user: str,
        temperature: float | None = None,
        max_tokens: int = 4096,
    ) -> dict[str, Any]:
        """Execute a structured JSON chat completion with telemetry and retries."""
        temp = self.config.temperature_author if temperature is None else temperature
        provider = self.config.provider.lower().strip()
        last_err: Exception | None = None

        for attempt in range(2):
            started = time.perf_counter()
            prompt = user if attempt == 0 else (
                f"{user}\n\nPrevious response could not be parsed as valid JSON ({last_err}). "
                "Reply ONLY with one valid JSON object matching the requested schema."
            )
            try:
                raw, in_tok, out_tok = self._dispatch(
                    provider=provider,
                    system=system,
                    user=prompt,
                    temperature=temp,
                    max_tokens=max_tokens,
                )
                parsed = extract_json_object(raw)
                self.telemetry.calls.append(
                    LLMCallMetric(
                        role=role,
                        provider=provider,
                        model=self.config.model,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        prompt_tokens=in_tok,
                        completion_tokens=out_tok,
                        ok=True,
                    )
                )
                return parsed
            except LLMRequestError as exc:
                self.telemetry.calls.append(
                    LLMCallMetric(
                        role=role,
                        provider=provider,
                        model=self.config.model,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        ok=False,
                        error=str(exc)[:300],
                    )
                )
                raise LLMError(f"LLM role={role} failed: {exc}") from exc
            except Exception as exc:
                last_err = exc
                self.telemetry.calls.append(
                    LLMCallMetric(
                        role=role,
                        provider=provider,
                        model=self.config.model,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        ok=False,
                        error=str(exc)[:300],
                    )
                )
        raise LLMError(f"LLM role={role} failed after retries: {last_err}")

    def _dispatch(
        self,
        *,
        provider: str,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        json_mode: bool = True,
    ) -> tuple[str, int, int]:
        if provider == "ollama":
            return self._call_ollama(
                system=system, user=user, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode
            )
        if provider in ("openai", "openai-compatible"):
            return self._call_openai_compat(
                base_url=os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"),
                api_key=os.environ.get(self.config.api_key_env or "OPENAI_API_KEY") or os.environ.get("LLM_API_KEY", ""),
                system=system,
                user=user,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
            )
        if provider == "gemini":
            return self._call_openai_compat(
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                api_key=os.environ.get(self.config.api_key_env or "GEMINI_API_KEY", ""),
                system=system,
                user=user,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
            )
        if provider == "anthropic":
            return self._call_anthropic(system=system, user=user, temperature=temperature, max_tokens=max_tokens)
        raise LLMError(f"Unsupported LLM provider: {provider!r}")

    def _call_ollama(
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        json_mode: bool = True,
    ) -> tuple[str, int, int]:
        url = f"{self.config.base_url.rstrip('/')}/api/chat"
        payload: dict[str, Any] = {
            "model": self.config.model,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_ctx": self.config.num_ctx,
                "num_predict": max_tokens,
            },
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if self.config.model.lower().startswith("gemma4"):
            payload["think"] = False
        if json_mode:
            payload["format"] = "json"
        with httpx.Client(timeout=self.config.timeout_sec) as client:
            resp = client.post(url, json=payload)
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError:
                detail = _response_error_detail(resp)
                if detail:
                    raise LLMRequestError(f"Ollama HTTP {resp.status_code}: {str(detail)[:500]}")
                raise
            data = resp.json()
        content = data.get("message", {}).get("content", "")
        return content, int(data.get("prompt_eval_count") or 0), int(data.get("eval_count") or 0)

    def _call_openai_compat(
        self,
        *,
        base_url: str,
        api_key: str,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        json_mode: bool = True,
    ) -> tuple[str, int, int]:
        if not api_key:
            raise LLMRequestError("Missing API key in environment variables for OpenAI-compatible provider")
        url = f"{base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.config.model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {api_key}"}
        data: dict[str, Any] = {}
        with httpx.Client(timeout=self.config.timeout_sec) as client:
            for attempt in range(4):
                try:
                    resp = client.post(url, json=payload, headers=headers)
                    resp.raise_for_status()
                    data = resp.json()
                    break
                except httpx.HTTPStatusError as exc:
                    status = exc.response.status_code
                    error_data: dict[str, Any] = {}
                    try:
                        body = exc.response.json()
                        if isinstance(body, dict) and isinstance(body.get("error"), dict):
                            error_data = body["error"]
                    except ValueError:
                        pass
                    error_code = str(error_data.get("code") or error_data.get("type") or "")
                    error_message = str(error_data.get("message") or "").strip()
                    details = f" ({error_code})" if error_code else ""
                    if error_message:
                        details += f": {error_message[:400]}"
                    if status == 429 and error_code in {
                        "insufficient_quota",
                        "billing_hard_limit_reached",
                    }:
                        raise LLMRequestError(
                            f"LLM API quota/billing limit reached{details}. "
                            "Check the API account's billing and project limits."
                        ) from exc
                    if status != 429 and status < 500:
                        raise LLMRequestError(
                            f"LLM API rejected the request (HTTP {status}){details}"
                        ) from exc
                    if attempt == 3:
                        if status == 429:
                            raise LLMRequestError(
                                f"LLM API rate limit persisted after 4 attempts{details}. "
                                "Wait for the rate-limit window to reset or check the account quota."
                            ) from exc
                        raise LLMRequestError(
                            f"LLM API request failed after 4 attempts (HTTP {status}){details}"
                        ) from exc
                    retry_after = exc.response.headers.get("retry-after")
                    try:
                        delay = float(retry_after) if retry_after is not None else (2.0 ** attempt)
                    except (TypeError, ValueError):
                        delay = 2.0 ** attempt
                    time.sleep(min(delay, 30.0))
                except httpx.TransportError as exc:
                    if attempt == 3:
                        raise LLMRequestError(
                            f"LLM API transport failed after 4 attempts: {exc}"
                        ) from exc
                    time.sleep(min(2.0 ** attempt, 30.0))
            data = resp.json() # type: ignore
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        return content, int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)

    def _call_anthropic(
        self,
        *,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple[str, int, int]:
        api_key = os.environ.get(self.config.api_key_env or "ANTHROPIC_API_KEY", "")
        if not api_key:
            raise LLMRequestError("Missing ANTHROPIC_API_KEY environment variable")
        url = "https://api.anthropic.com/v1/messages"
        payload = {
            "model": self.config.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        with httpx.Client(timeout=self.config.timeout_sec) as client:
            resp = client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        blocks = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
        usage = data.get("usage") or {}
        return "\n".join(blocks), int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
