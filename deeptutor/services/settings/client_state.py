"""Persist account-scoped browser and desktop preferences for remote clients."""

from __future__ import annotations

from collections.abc import Mapping
import json
import math
from pathlib import Path
from typing import Any

from deeptutor.services.path_service import get_path_service
from deeptutor.services.settings.interface_settings import (
    atomic_update,
    resolve_display_settings,
    resolve_languages,
)

# Keep this list in sync with web/context/client-state-sync.ts. Drafts, credentials
# and recovery data are stored by their own feature.
CLIENT_STATE_KEYS = frozenset(
    {
        "deeptutor.sidebar.navLayout",
        "deeptutor.sidebar.moreExpanded",
        "deeptutor.sidebar.sessionOrder",
        "deeptutor.sidebar.collapsedGroups",
        "deeptutor.sidebarCollapsed",
        "deeptutor.navigation.learning.open",
        "deeptutor.navigation.learning.sort",
        "deeptutor.navigation.chats.sort",
        "deeptutor.navigation.partners.sort",
        "deeptutor.ui-layout",
        "deeptutor:workspace",
        "deeptutor.co_writer.split_ratio.v2",
        "deeptutor.co_writer.sync_scroll.v2",
        "dt.reader.textPreferences",
        "dt.reader.pdfZoom",
        "dt.reader.autoJump",
    }
)
MAX_CLIENT_VALUE_LENGTH = 65_536


def _read_mapping(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _state_entries(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    entries: dict[str, str] = {}
    for key in CLIENT_STATE_KEYS:
        value = raw.get(key)
        if isinstance(value, Mapping):
            value = value.get("value")
        if isinstance(value, str) and len(value) <= MAX_CLIENT_VALUE_LENGTH:
            entries[key] = value
    return entries


def _desktop_preferences(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    desktop: dict[str, Any] = {}
    zoom = raw.get("zoom_level")
    if type(zoom) in (int, float) and -3 <= zoom <= 5 and math.isfinite(zoom):
        desktop["zoom_level"] = round(zoom, 2)

    bounds = raw.get("window_bounds")
    if isinstance(bounds, Mapping):
        valid_bounds: dict[str, Any] = {}
        for name, minimum, maximum in (("width", 900, 7680), ("height", 620, 4320)):
            value = bounds.get(name)
            if type(value) is int and minimum <= value <= maximum:
                valid_bounds[name] = value
        if isinstance(bounds.get("maximized"), bool):
            valid_bounds["maximized"] = bounds["maximized"]
        if valid_bounds:
            desktop["window_bounds"] = valid_bounds
    return desktop


def _ui_entries(settings: Mapping[str, Any]) -> dict[str, str]:
    """Project persisted interface settings into the browser's storage keys."""
    result: dict[str, str] = {}
    theme = settings.get("theme")
    if isinstance(theme, str) and theme in {"system", "light", "dark", "glass", "snow"}:
        result["deeptutor-theme"] = theme

    languages = resolve_languages(settings)
    if settings.get("language"):
        result["deeptutor-language"] = languages["language"]
    if settings.get("response_language") or settings.get("language"):
        result["deeptutor-response-language"] = languages["response_language"]

    code_theme = settings.get("code_block_theme")
    if isinstance(code_theme, str) and code_theme.strip():
        result["deeptutor.code-block-theme"] = code_theme
    for field in ("code_block_show_line_numbers", "code_block_wrap_long_lines"):
        value = settings.get(field)
        if isinstance(value, bool):
            result["deeptutor." + field.replace("_", "-")] = json.dumps(value)

    timeout = settings.get("chat_response_timeout")
    if type(timeout) is int and 30 <= timeout <= 1800:
        result["deeptutor.chatResponseTimeout"] = str(timeout)
    return result


def _snapshot(stored: Mapping[str, Any], settings_file: Path) -> dict[str, Any]:
    settings = _read_mapping(settings_file)
    return {
        "version": 1,
        "entries": {**_state_entries(stored.get("entries")), **_ui_entries(settings)},
        "desktop": _desktop_preferences(stored.get("desktop")),
        "display": resolve_display_settings(settings),
    }


def get_client_state() -> dict[str, Any]:
    paths = get_path_service()
    return _snapshot(
        _read_mapping(paths.get_settings_file("client_state")),
        paths.get_settings_file("interface"),
    )


def patch_client_state(
    entries: Mapping[str, str | None], desktop: Mapping[str, Any]
) -> dict[str, Any]:
    paths = get_path_service()
    changed_entries = _state_entries(entries)
    removed_entries = {key for key in CLIENT_STATE_KEYS if key in entries and entries[key] is None}
    changed_desktop = _desktop_preferences(desktop)
    if not (changed_entries or removed_entries or changed_desktop):
        return get_client_state()

    def merge(stored: dict[str, Any]) -> dict[str, Any]:
        saved_entries = _state_entries(stored.get("entries"))
        for key in removed_entries:
            saved_entries.pop(key, None)
        saved_entries.update(changed_entries)

        saved_desktop = _desktop_preferences(stored.get("desktop"))
        for key, value in changed_desktop.items():
            if key == "window_bounds":
                saved_desktop[key] = {**saved_desktop.get(key, {}), **value}
            else:
                saved_desktop[key] = value
        return {"version": 1, "entries": saved_entries, "desktop": saved_desktop}

    stored = atomic_update(paths.get_settings_file("client_state"), merge)
    return _snapshot(stored, paths.get_settings_file("interface"))
