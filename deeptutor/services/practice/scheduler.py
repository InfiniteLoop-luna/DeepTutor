"""FSRS-5 memory transitions for practice. Times are UTC Unix seconds.

Parameters and equations: https://github.com/open-spaced-repetition/py-fsrs/blob/v5.1.3/fsrs/fsrs.py
The local policy keeps the ten-minute relearning step and one-year horizon.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
import math
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAY = 86400
Rating = Literal["again", "hard", "good", "easy"]
RATINGS = ("again", "hard", "good", "easy")
DEFAULT_RETENTION = 0.90
MAX_DAYS = 365
_FACTOR = 0.9**-2 - 1
_W = (
    0.40255,
    1.18385,
    3.173,
    15.69105,
    7.1949,
    0.5345,
    1.4604,
    0.0046,
    1.54575,
    0.1192,
    1.01925,
    1.9395,
    0.11,
    0.29605,
    2.2698,
    0.2315,
    2.9898,
    0.51655,
    0.6621,
)


def day_bounds(timezone: str, now: float) -> tuple[float, float]:
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Unknown timezone") from exc
    today = datetime.fromtimestamp(now, zone).date()
    # Construct both midnights: a local day is not necessarily 24 hours (DST).
    return (
        datetime.combine(today, time.min, zone).timestamp(),
        datetime.combine(today + timedelta(days=1), time.min, zone).timestamp(),
    )


def retrievability(
    stability: float | None, last_review_at: float | None, now: float
) -> float | None:
    """Estimate current recall on demand. Unseen questions have no probability."""
    if not stability or stability <= 0 or last_review_at is None:
        return None
    elapsed = max(0.0, now - last_review_at) / DAY
    return (1 + _FACTOR * elapsed / stability) ** -0.5


def interval_for(stability: float, desired_retention: float) -> int:
    if not 0.70 <= desired_retention <= 0.99:
        raise ValueError("Target retention must be between 70% and 99%")
    days = stability * (desired_retention**-2 - 1) / _FACTOR
    return min(MAX_DAYS, max(1, round(days)))


def _initial_difficulty(grade: int) -> float:
    return _W[4] + 1 - math.exp(_W[5] * (grade - 1))


def _transition(state: dict, grade: int, now: float) -> tuple[float, float]:
    stability = state.get("stability")
    difficulty = state.get("memory_difficulty")
    last = state.get("last_review_at")
    if not stability or not difficulty or last is None:
        return _W[grade - 1], _initial_difficulty(grade)

    # The reference model uses whole elapsed days for transitions. The UI
    # estimates continuous recall separately, so opening it never trains a card.
    days = max(0, int((now - last) / DAY))
    if days == 0:
        updated = stability * math.exp(_W[17] * (grade - 3 + _W[18]))
    else:
        forgotten = 1 - (1 + _FACTOR * days / stability) ** -0.5
        if grade == 1:
            updated = min(
                stability * math.exp(-_W[17] * _W[18]),
                _W[11]
                * difficulty ** -_W[12]
                * ((stability + 1) ** _W[13] - 1)
                * math.exp(_W[14] * forgotten),
            )
        else:
            multiplier = {2: _W[15], 3: 1.0, 4: _W[16]}[grade]
            growth = (
                math.exp(_W[8])
                * (11 - difficulty)
                * stability ** -_W[9]
                * math.expm1(_W[10] * forgotten)
                * multiplier
            )
            updated = stability * (1 + growth)

    adjusted = difficulty - _W[6] * (grade - 3) * (10 - difficulty) / 9
    reverted = adjusted + _W[7] * (_initial_difficulty(4) - adjusted)
    return max(0.001, updated), min(10.0, max(1.0, reverted))


def schedule(
    state: dict, rating: Rating, now: float, desired_retention: float = DEFAULT_RETENTION
) -> dict:
    if rating not in RATINGS:
        raise ValueError("Unknown review rating")
    stability, difficulty = _transition(state, RATINGS.index(rating) + 1, now)
    days = interval_for(stability, desired_retention)
    interval = 600 / DAY if rating == "again" else days
    return {
        "scheduler": "fsrs-5",
        "stability": stability,
        "memory_difficulty": difficulty,
        "desired_retention": desired_retention,
        "interval_days": interval,
        "due_reason": "relearning" if rating == "again" else "fsrs",
        # Ease remains readable by pre-FSRS clients and is never used as difficulty.
        "ease": float(state.get("ease", 2.5)),
        "streak": int(state.get("streak", 0)) + 1 if rating in ("good", "easy") else 0,
        "lapses": int(state.get("lapses", 0)) + int(rating == "again"),
        "due_at": now + interval * DAY,
        "last_review_at": now,
        "review_count": int(state.get("review_count", 0)) + 1,
        "version": int(state.get("version", 0)) + 1,
    }
