"""Component region and pad filters shared by IPC and file reads."""

import re
from typing import Any, Dict, List, Optional, Tuple

_BOX_UNIT_TO_MM = {"mm": 1.0, "mil": 0.0254, "inch": 25.4}


def _query_box(bbox: Any) -> Tuple[Optional[Tuple[float, float, float, float]], Optional[str]]:
    """Inclusive millimetre rectangle from a ``boundingBox`` argument."""
    if not isinstance(bbox, dict):
        return None, "boundingBox must be an object with x1, y1, x2, y2"
    unit = bbox.get("unit") or "mm"
    scale = _BOX_UNIT_TO_MM.get(unit)
    if scale is None:
        return None, f"Unsupported boundingBox unit '{unit}'"
    try:
        x1 = float(bbox["x1"]) * scale
        y1 = float(bbox["y1"]) * scale
        x2 = float(bbox["x2"]) * scale
        y2 = float(bbox["y2"]) * scale
    except (KeyError, TypeError, ValueError):
        return None, "boundingBox requires numeric x1, y1, x2, y2"
    return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)), None


def _point_inside(x: float, y: float, box: Tuple[float, float, float, float]) -> bool:
    x1, y1, x2, y2 = box
    return x1 <= x <= x2 and y1 <= y <= y2


def _pad_number_key(number: str) -> Tuple:
    """Sort pad 2 before pad 10. A plain string sort does the opposite."""
    pieces = re.split(r"(\d+)", number or "")
    key: List = []
    for piece in pieces:
        if piece.isdigit():
            key.append((0, int(piece)))
        elif piece:
            key.append((1, piece))
    return tuple(key)


def row_inside_query(
    row: Dict[str, Any],
    box: Optional[Tuple[float, float, float, float]],
    layer: Optional[str],
    match_pads: bool,
    pads: Optional[List[Dict[str, Any]]],
) -> bool:
    """Keep a live footprint row whose anchor, or a pad centre, is in the query.

    ``layer`` is compared with the layer string on the row. Pad centres are
    supplied by the caller; the live list does not carry them.
    """
    if isinstance(layer, str) and layer and row.get("layer") != layer:
        return False
    if box is None:
        return True
    position = row.get("position") or {}
    try:
        anchor = _point_inside(float(position["x"]), float(position["y"]), box)
    except (KeyError, TypeError, ValueError):
        anchor = False
    if anchor:
        return True
    if not match_pads or not pads:
        return False
    return any(
        pad.get("x") is not None
        and pad.get("y") is not None
        and _point_inside(float(pad["x"]), float(pad["y"]), box)
        for pad in pads
    )
