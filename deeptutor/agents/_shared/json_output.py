"""Parsing helpers shared by agents that consume structured model output."""

from __future__ import annotations

import json
import re
from typing import Any


def extract_json_object(text: str, *, repair: bool = False) -> dict[str, Any]:
    """Extract the first usable JSON object from raw model output.

    ``repair`` opts into ``json-repair`` as a last resort. A provider without a
    JSON mode regularly emits an almost-valid answer: an unescaped LaTeX
    backslash (``"\frac"`` is not a JSON escape), a literal newline inside a
    string, or a trailing comma. Those are formatting slips in an answer the
    model did produce, not a different answer, so callers that need the payload
    (solutions, diagrams) opt in. Repair runs on the text that is left after
    the reasoning prelude is removed, never on the reasoning itself.
    """
    raw = (text or "").strip()
    if not raw:
        return {}

    # Only strip complete leading reasoning blocks; tags inside JSON strings
    # are payload data. Never fall back to JSON drafts from stripped reasoning.
    while match := re.match(r"<think\b[^>]*>.*?</think>\s*", raw, re.DOTALL | re.IGNORECASE):
        raw = raw[match.end() :]
    if re.match(r"<think\b[^>]*>", raw, re.IGNORECASE):
        raise json.JSONDecodeError("No JSON object found: unfinished reasoning block", raw, 0)

    # Preserve a complete object before looking for fenced examples in its
    # string values, including after a reasoning prelude has been removed.
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    fenced = re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", raw)
    for candidate in [*fenced, raw]:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            parsed = _decode_first_json_object(candidate)
            if parsed is not None:
                return parsed

    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        snippet = raw[start : end + 1]
        try:
            return json.loads(snippet)
        except json.JSONDecodeError:
            parsed = _decode_first_json_object(snippet)
            if parsed is not None:
                return parsed

    if repair:
        repaired = _repair_json_object(raw)
        if repaired is not None:
            return repaired

    raise json.JSONDecodeError("No JSON object found", raw, 0)


def _decode_first_json_object(text: str) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    stripped = (text or "").lstrip()
    if not stripped:
        return None

    starts = [0]
    brace_index = stripped.find("{")
    if brace_index > 0:
        starts.append(brace_index)

    for start in starts:
        try:
            parsed, _end = decoder.raw_decode(stripped[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _repair_json_object(text: str) -> dict[str, Any] | None:
    """Best-effort repair of one malformed answer object.

    ``json_repair`` fixes invalid escapes, unescaped newlines and omissions in
    an object that is otherwise the answer. It must not be handed reasoning
    text: two objects in one response come back as a list, which is rejected
    here instead of guessing which one the model meant.
    """
    try:
        from json_repair import loads as repair_loads
    except ImportError:
        return None
    try:
        repaired = repair_loads(text)
    except Exception:
        return None
    return repaired if isinstance(repaired, dict) and repaired else None


__all__ = ["extract_json_object"]
