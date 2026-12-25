"""Length units and route_trace inputs shared by IPC and file-based routing."""

import math
from typing import Any, Dict, List, Optional, Tuple

# Millimetres per unit.
LENGTH_UNITS_MM = {"mm": 1.0, "mil": 0.0254, "inch": 25.4}


def length_unit_error(unit: Any) -> Optional[Dict[str, Any]]:
    """Error payload for an unsupported unit, or None when the unit is valid."""
    if unit in LENGTH_UNITS_MM:
        return None
    return {
        "success": False,
        "message": "Invalid unit",
        "errorDetails": f"unit must be one of {sorted(LENGTH_UNITS_MM)}, got {unit!r}",
    }


def trace_waypoints(params: Dict[str, Any]) -> List[Tuple[float, float]]:
    """Validate the standalone JSON-RPC route before adding any copper (#407)."""

    def number(value: Any) -> bool:
        return type(value) in (int, float) and math.isfinite(value)

    width = params.get("width", 0)
    if not number(width) or width < 0.1:
        raise ValueError("width must be at least 0.1 mm")
    points = params.get("points")
    if not isinstance(points, list) or len(points) < 2:
        raise ValueError("points must contain at least two [x, y] pairs in mm")
    path = []
    for i, point in enumerate(points):
        if not isinstance(point, list) or len(point) != 2 or not all(number(v) for v in point):
            raise ValueError(f"points[{i}] must be an [x, y] pair in mm")
        path.append((point[0], point[1]))
    return path
