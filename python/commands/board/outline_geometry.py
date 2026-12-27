"""Closed board outlines and mounting-hole dimensions in integer nanometres."""

import math
from typing import NamedTuple, Optional

from utils.geometry import nm, point_nm, requested_position, unit_scale, validate_polygon

Point = tuple[int, int]


class Edge(NamedTuple):
    """A segment, three-point arc, or circle (center and radius point)."""

    kind: str
    start: Point
    end: Point
    mid: Optional[Point] = None


def _rectangle(x: int, y: int, w: int, h: int, r: int) -> list[Edge]:
    right, bottom = nm(x + w, 1), nm(y + h, 1)
    if not 0 <= r <= min(w, h) // 2:
        raise ValueError("Corner radius must fit within both dimensions")
    # Each corner has two exact tangent points. Only its 45-degree point
    # needs rounding to KiCad's nanometre grid.
    d = r - round(r / math.sqrt(2))
    if r and not d:
        raise ValueError("Corner radius is below board precision")
    corners = [
        Edge("arc", (right - r, y), (right, y + r), (right - d, y + d)),
        Edge("arc", (right, bottom - r), (right - r, bottom), (right - d, bottom - d)),
        Edge("arc", (x + r, bottom), (x, bottom - r), (x + d, bottom - d)),
        Edge("arc", (x, y + r), (x + r, y), (x + d, y + d)),
    ]
    edges = []
    for i, corner in enumerate(corners):
        previous = corners[i - 1].end
        if previous != corner.start:
            edges.append(Edge("segment", previous, corner.start))
        if r:
            edges.append(corner)
    return edges


def outline_geometry(params: dict) -> tuple[list[Edge], dict]:
    p = params.get("params", params)
    shape = params.get("shape", "rectangle")
    unit = p.get("unit", "mm")
    scale = unit_scale(unit)
    width, height = p.get("width"), p.get("height")
    radius = p.get("radius")
    corner = p.get("cornerRadius", p.get("radius", 0))
    points = p.get("points", [])
    centered = not ("x" in p or "y" in p) and ("centerX" in p or "centerY" in p)
    x = nm(p.get("centerX" if centered else "x", 0), scale)
    y = nm(p.get("centerY" if centered else "y", 0), scale)
    cx, cy = x / scale, y / scale
    if shape in ("rectangle", "rounded_rectangle"):
        w, h = nm(width, scale, positive=True), nm(height, scale, positive=True)
        if centered:
            x, y = nm(x - w // 2, 1), nm(y - h // 2, 1)
        else:
            cx, cy = (x + w / 2) / scale, (y + h / 2) / scale
        r = nm(corner, scale, positive=corner != 0)
        if r:
            shape = "rounded_rectangle"
        edges = _rectangle(x, y, w, h, r)
    elif shape == "circle":
        r = nm(radius, scale, positive=True)
        for coord in (x - r, x + r, y - r, y + r):
            nm(coord, 1)
        edges = [Edge("circle", (x, y), (x + r, y))]
    elif shape == "polygon":
        vertices = [point_nm(point, scale) for point in points]
        if len(vertices) > 1 and vertices[0] == vertices[-1]:
            vertices.pop()
        validate_polygon(vertices, "Outline")
        edges = [Edge("segment", a, b) for a, b in zip(vertices, vertices[1:] + vertices[:1])]
    else:
        raise ValueError(f"Unsupported outline shape: {shape}")
    return edges, {
        "shape": shape,
        "width": width,
        "height": height,
        "center": {"x": cx, "y": cy, "unit": unit},
        "radius": radius,
        "cornerRadius": corner,
        "points": points,
    }


def mounting_hole(params: dict) -> tuple[Point, int, int, dict]:
    position = requested_position(params)
    if not position:
        raise ValueError("position (x, y) is required")
    center = point_nm(position, unit_scale(position["unit"]))
    # Drill and pad diameters are in mm, independently of the position unit.
    diameter = params.get("diameter", 3.2)
    drill = nm(diameter, 1_000_000, positive=True)
    pad = params.get("padDiameter", diameter + 1)
    size = nm(pad, 1_000_000, positive=True)
    plated = params.get("plated", False)
    if not isinstance(plated, bool) or size < drill or (plated and size == drill):
        raise ValueError("Check plating and pad diameter against drill diameter")
    lib_id = params.get("footprintLibId") or f"MountingHole:MountingHole_{diameter:g}mm"
    if ":" not in lib_id:
        lib_id = "MountingHole:" + lib_id
    if not all(lib_id.split(":")):
        raise ValueError("Expected footprintLibId library:name")
    return (
        center,
        drill,
        size,
        {
            "position": position,
            "diameter": diameter,
            "padDiameter": pad,
            "plated": plated,
            "footprintLibId": lib_id,
        },
    )


def next_reference(references: set[str]) -> str:
    number = 1
    while f"MH{number}" in references:
        number += 1
    return f"MH{number}"
