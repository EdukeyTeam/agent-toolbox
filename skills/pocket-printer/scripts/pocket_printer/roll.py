"""Estimate how much paper is left, because the printer only reports an empty roll.

Every computer counts its own prints, so the estimate is too high when several of them print.
"""

import os
from pathlib import Path

DOTS_PER_METRE = 8000
LOW_METRES = 1.5
MAX_METRES = 100


def state_file() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "pocket-printer" / "roll-metres"


def left() -> float | None:
    """Metres left, or None if nobody has set the roll length."""
    try:
        metres = float(state_file().read_text())
    except (OSError, ValueError):
        return None
    return metres if 0 <= metres <= MAX_METRES else None


def set_left(metres: float) -> None:
    if not 0 <= metres <= MAX_METRES:
        raise ValueError(f"The roll length must be 0-{MAX_METRES} metres")
    path = state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{metres:.3f}\n")


def use(dots: int) -> None:
    metres = left()
    if metres is None:
        return
    try:
        set_left(max(0.0, metres - dots / DOTS_PER_METRE))
    except OSError:
        pass  # a wrong estimate must not fail a print


def reminder() -> str:
    metres = left()
    if metres is None or metres > LOW_METRES:
        return ""
    return f". Only about {metres:.1f} m of paper is left: remind the user to buy a roll"
