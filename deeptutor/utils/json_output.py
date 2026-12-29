"""Parsing helpers shared by agents and services that consume structured model output."""

from __future__ import annotations

import json
import re
from typing import Any


def extract_json_object(text: str, *, repair: bool = False) -> dict[str, Any]:
    """Extract the first usable JSON object from raw model output."""
    raw = (text or "").strip()
    if not raw:
        return {}

    while match := re.match(r"<think\b[^>]*>.*?</think>\s*", raw, re.DOTALL | re.IGNORECASE):
        raw = raw[match.end() :]
    if re.match(r"<think\b[^>]*>", raw, re.IGNORECASE):
        raise json.JSONDecodeError("No JSON object found: unfinished reasoning block", raw, 0)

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

    pos = 0
    while (start := stripped.find("{", pos)) != -1:
        try:
            parsed, _end = decoder.raw_decode(stripped[start:])
        except json.JSONDecodeError:
            pos = _after_brace_group(stripped, start)
            continue
        if isinstance(parsed, dict):
            return parsed
        pos = start + 1
    return None


def _repair_json_object(text: str) -> dict[str, Any] | None:
    """Best-effort repair of one malformed answer object."""
    try:
        from json_repair import loads as repair_loads
    except ImportError:
        return None
    try:
        repaired = repair_loads(text)
    except Exception:
        return None
    return repaired if isinstance(repaired, dict) and repaired else None


def _after_brace_group(text: str, start: int) -> int:
    """The index just past the brace matching the `{` at `start` (or len(text))."""
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return len(text)


__all__ = ["extract_json_object"]
