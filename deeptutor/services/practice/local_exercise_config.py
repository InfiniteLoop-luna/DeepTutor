"""Host-only settings for a direct, read-only family question source.

This is a deployment mount, not a setting any signed-in learner can change.
Nothing is discovered by scanning neighbouring repositories.
"""

from __future__ import annotations

import json
import os
from pathlib import Path


class LocalExerciseError(Exception):
    """The local source or its access policy cannot be trusted right now."""


def _settings() -> dict[str, str]:
    # Explicit env mounts are independent of any settings from a different home.
    if "DEEPTUTOR_LOCAL_EXERCISE_ROOT" in os.environ:
        return {
            key: os.environ.get(f"DEEPTUTOR_LOCAL_EXERCISE_{env}", "").strip()
            for key, env in (("root", "ROOT"), ("suppressions", "SUPPRESSIONS"), ("owner_id", "OWNER_ID"))
        }
    home = os.environ.get("DEEPTUTOR_HOME", "").strip()
    if not home:
        return {}
    path = Path(home) / "data" / "system" / "local-exercises.json"
    try:
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise LocalExerciseError("Invalid local exercise configuration") from exc
    if (
        not isinstance(settings, dict)
        or set(settings) != {"root", "suppressions", "owner_id"}
        or not all(isinstance(v, str) and v.strip() for v in settings.values())
    ):
        raise LocalExerciseError("Invalid local exercise configuration")
    return {key: value.strip() for key, value in settings.items()}


def local_exercise_paths() -> tuple[Path | None, Path | None]:
    settings = _settings()
    if not settings.get("root"):
        return None, None
    root, ledger = Path(settings["root"]), Path(settings.get("suppressions", ""))
    if not root.is_absolute() or not ledger.is_absolute():
        raise LocalExerciseError("Local exercises require an absolute root and suppression ledger")
    return root, ledger


def can_read_local_exercises(*, user_id: str, role: str) -> bool:
    settings = _settings()
    if not settings.get("root"):
        return role == "admin"  # The only permitted result is the unconfigured empty state.
    return bool(user_id and user_id == settings.get("owner_id"))
