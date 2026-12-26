"""Length units and route_trace inputs shared by IPC and file-based routing."""

import math
from typing import Any, Dict, List, Optional, Tuple

# Millimetres per unit.
LENGTH_UNITS_MM = {"mm": 1.0, "mil": 0.0254, "inch": 25.4}

# IPC carries 64-bit nanometres, but board coordinates are signed 32-bit.
_MIN_MM = -(2**31) / 1_000_000
_MAX_MM = (2**31 - 1) / 1_000_000


def length_unit_error(unit: Any) -> Optional[Dict[str, Any]]:
    """Error payload for an unsupported unit, or None when the unit is valid."""
    if unit in LENGTH_UNITS_MM:
        return None
    return {
        "success": False,
        "message": "Invalid unit",
        "errorDetails": f"unit must be one of {sorted(LENGTH_UNITS_MM)}, got {unit!r}",
    }


def check_trace_point(x: float, y: float, label: str) -> None:
    """Reject coordinates that would wrap when KiCad puts the track on the board."""
    if not (_MIN_MM <= x <= _MAX_MM and _MIN_MM <= y <= _MAX_MM):
        raise ValueError(
            f"{label} out of range: x and y must be between {_MIN_MM} and {_MAX_MM} mm"
        )


def trace_waypoints(params: Dict[str, Any]) -> List[Tuple[float, float]]:
    """Validate the standalone JSON-RPC route before adding any copper (#407)."""

    def number(value: Any) -> bool:
        return type(value) is int or (type(value) is float and math.isfinite(value))

    width = params.get("width", 0)
    if not number(width) or width < 0.1:
        raise ValueError("width must be at least 0.1 mm")
    points = params.get("points")
    if not isinstance(points, list) or len(points) < 2:
        raise ValueError("points must contain at least two [x, y] pairs in mm")
    path = []
    previous_nm = None
    for i, point in enumerate(points):
        if not isinstance(point, list) or len(point) != 2 or not all(number(v) for v in point):
            raise ValueError(f"points[{i}] must be an [x, y] pair in mm")
        x, y = point
        check_trace_point(x, y, f"points[{i}]")
        # Match _get_point and kipy's from_mm: both truncate to whole nanometres.
        current_nm = (int(x * 1_000_000), int(y * 1_000_000))
        if current_nm == previous_nm:
            raise ValueError(f"points[{i - 1}] and points[{i}] would create a zero-length track")
        previous_nm = current_nm
        path.append((x, y))
    return path
