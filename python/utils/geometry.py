"""Shared board coordinate and polygon helpers."""

import math
from typing import Any, Dict, Optional


def requested_position(params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The ``{x, y, unit}`` a move asks for, or None when it gives no position.

    The zod schema sends ``position: {x, y, unit}``; the JSON-RPC schema in
    ``tool_schemas.py`` declares flat ``x`` and ``y`` in millimetres. Accept
    both, and default the unit to mm.
    """
    position = params.get("position")
    if not isinstance(position, dict) or not position:
        position = params
    x, y = position.get("x"), position.get("y")
    if x is None or y is None:
        return None
    return {"x": x, "y": y, "unit": position.get("unit", "mm")}


def placement_position(params):
    """Accept either placement spelling, never a conflicting pair."""
    if (
        params.get("componentId")
        and params.get("footprint")
        and params["componentId"] != params["footprint"]
    ):
        raise ValueError("Conflicting componentId and footprint")
    if "position" in params and any(k in params for k in ("x", "y", "unit")):
        raise ValueError("Use position or flat x/y, not both")
    point = requested_position(params)
    if point and (
        point["unit"] not in ("mm", "mil", "inch")
        or any(type(point[k]) not in (int, float) for k in ("x", "y"))
    ):
        raise ValueError("Expected numeric coordinates in mm, mil or inch")
    return point


def validate_polygon(vertices: list[tuple[float, float]], label: str) -> None:
    """Require a simple polygon, after conversion to the backend's precision."""
    if len(vertices) < 3:
        raise ValueError(f"{label} needs at least three vertices")
    if len(set(vertices)) != len(vertices):
        raise ValueError(f"{label} vertices must be distinct; omit the closing vertex")
    area_twice = sum(
        x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(vertices, vertices[1:] + vertices[:1])
    )
    if abs(area_twice) < 1e-12:
        raise ValueError(f"{label} polygon has zero area")

    def crosses(
        a: tuple[float, float],
        b: tuple[float, float],
        c: tuple[float, float],
        d: tuple[float, float],
    ) -> bool:
        def orient(p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]) -> float:
            return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

        def on_segment(
            p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]
        ) -> bool:
            return min(p[0], q[0]) <= r[0] <= max(p[0], q[0]) and min(p[1], q[1]) <= r[1] <= max(
                p[1], q[1]
            )

        o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
        if o1 == 0 and on_segment(a, b, c) or o2 == 0 and on_segment(a, b, d):
            return True
        if o3 == 0 and on_segment(c, d, a) or o4 == 0 and on_segment(c, d, b):
            return True
        return (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0)

    count = len(vertices)
    for index in range(count):
        (ax, ay), (bx, by), (cx, cy) = (
            vertices[index - 1],
            vertices[index],
            vertices[(index + 1) % count],
        )
        if (ax - bx) * (cy - by) == (ay - by) * (cx - bx) and (ax - bx) * (cx - bx) + (ay - by) * (
            cy - by
        ) > 0:
            raise ValueError(f"{label} polygon must not double back")

        for other in range(index + 1, count):
            if other == index + 1 or (index == 0 and other == count - 1):
                continue
            if crosses(
                vertices[index],
                vertices[(index + 1) % count],
                vertices[other],
                vertices[(other + 1) % count],
            ):
                raise ValueError(f"{label} polygon must not cross itself")


def unit_scale(unit: str) -> int:
    if unit not in ("mm", "mil", "inch"):
        raise ValueError(f"Unknown unit {unit!r}, expected mm, mil or inch")
    return {"mm": 1_000_000, "mil": 25_400, "inch": 25_400_000}[unit]


def nm(value: float, scale: int, *, positive: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Expected a finite dimension or coordinate")
    result = round(value * scale)
    if abs(result) > 2_147_483_647 or (positive and result <= 0):
        raise ValueError(f"Dimension or coordinate out of range: {value}")
    return result


def point_nm(point: dict, scale: int) -> tuple[int, int]:
    return nm(point["x"], scale), nm(point["y"], scale)
