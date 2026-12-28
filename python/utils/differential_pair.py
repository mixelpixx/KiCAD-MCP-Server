"""Straight differential pair geometry in KiCad's integer nanometres."""

import math
from typing import Tuple


def pair_offset(dx: int, dy: int, width: int, gap: int) -> Tuple[int, int, float]:
    """Return the positive trace's offset and the common length (board Y points down)."""
    length = math.hypot(dx, dy)
    if not length:
        raise ValueError("Start and end points must be different")
    if width <= 0 or gap <= 0:
        raise ValueError("Width and gap must each be at least 1 nm")
    distance = (gap + width) / 2
    return round(-dy * distance / length), round(dx * distance / length), length
