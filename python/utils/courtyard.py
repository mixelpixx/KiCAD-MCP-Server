"""Shared courtyard AABB checks for saved boards and live IPC geometry."""

from typing import Any, Dict


def check_courtyards(params: Dict[str, Any], load_entries, load_outline) -> Dict[str, Any]:
    ref_filter = params.get("refs")
    if ref_filter is not None:
        ref_filter = set(ref_filter)

    margin_mm = float(params.get("margin", 0.0))
    include_boundary = bool(params.get("include_boundary", True))

    virtual = {}
    for ref, spec in (params.get("positions") or {}).items():
        if not isinstance(spec, (list, tuple)) or len(spec) not in (2, 3):
            return {
                "success": False,
                "message": "Bad position spec",
                "errorDetails": f"positions['{ref}'] must be [x, y] or [x, y, rot]; "
                f"got {spec!r}",
            }
        virtual[ref] = spec
    override = params.get("board_outline")
    if override:
        scale = 1.0 if override.get("unit", "mm") == "mm" else 25.4
        outline_bbox = (
            override["x1"] * scale,
            override["y1"] * scale,
            override["x2"] * scale,
            override["y2"] * scale,
        )
    else:
        outline_bbox = load_outline()
    entries = []
    for ref, bbox, boxes in load_entries(ref_filter, virtual):
        # Expand by margin
        if margin_mm:
            bbox = _expand_box(bbox, margin_mm)
            boxes = [_expand_box(b, margin_mm) for b in boxes]
        entries.append((ref, bbox, boxes))

    # Compare individual outline boxes, not the empty space between them.
    overlaps = []
    entries_sorted = sorted(entries, key=lambda e: e[0])
    for i in range(len(entries_sorted)):
        a_ref, _, a_boxes = entries_sorted[i]
        for j in range(i + 1, len(entries_sorted)):
            b_ref, _, b_boxes = entries_sorted[j]
            hit = None
            for a in a_boxes:
                for b in b_boxes:
                    if a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]:
                        ox = min(a[2], b[2]) - max(a[0], b[0])
                        oy = min(a[3], b[3]) - max(a[1], b[1])
                        if hit is None or ox * oy > hit[2] * hit[3]:
                            hit = (a, b, ox, oy)
            if hit is not None:
                a, b, ox, oy = hit
                overlaps.append(
                    {
                        "a": a_ref,
                        "b": b_ref,
                        "overlap_x_mm": round(ox, 3),
                        "overlap_y_mm": round(oy, 3),
                        "overlap_area_mm2": round(ox * oy, 4),
                        "bbox": {
                            "x1": round(max(a[0], b[0]), 3),
                            "y1": round(max(a[1], b[1]), 3),
                            "x2": round(min(a[2], b[2]), 3),
                            "y2": round(min(a[3], b[3]), 3),
                            "unit": "mm",
                        },
                    }
                )

    # Boundary violations
    boundary_violations = []
    if include_boundary and outline_bbox is not None:
        ox1, oy1, ox2, oy2 = outline_bbox
        for ref, bbox, _ in entries_sorted:
            x1, y1, x2, y2 = bbox
            exceeds = {}
            if x1 < ox1 - 1e-6:
                exceeds["left"] = round(ox1 - x1, 3)
            if x2 > ox2 + 1e-6:
                exceeds["right"] = round(x2 - ox2, 3)
            if y1 < oy1 - 1e-6:
                exceeds["top"] = round(oy1 - y1, 3)
            if y2 > oy2 + 1e-6:
                exceeds["bottom"] = round(y2 - oy2, 3)
            if exceeds:
                boundary_violations.append(
                    {
                        "ref": ref,
                        "bbox": {
                            "x1": round(x1, 3),
                            "y1": round(y1, 3),
                            "x2": round(x2, 3),
                            "y2": round(y2, 3),
                            "unit": "mm",
                        },
                        "exceeds": exceeds,
                    }
                )

    return {
        "success": True,
        "overlaps": overlaps,
        "boundary_violations": boundary_violations,
        "summary": {
            "checked": len(entries_sorted),
            "overlap_count": len(overlaps),
            "boundary_violation_count": len(boundary_violations),
            "margin_mm": margin_mm,
            "virtual_placements": len(virtual),
            "board_outline_mm": (
                None
                if outline_bbox is None
                else {
                    "x1": round(outline_bbox[0], 3),
                    "y1": round(outline_bbox[1], 3),
                    "x2": round(outline_bbox[2], 3),
                    "y2": round(outline_bbox[3], 3),
                    "unit": "mm",
                }
            ),
        },
    }


def _expand_box(box, margin):
    x1, y1, x2, y2 = box
    return (x1 - margin, y1 - margin, x2 + margin, y2 + margin)


def reanchor_box(box_mm, override_pos, cur, cur_rot):
    """Move a box (mm) with its footprint to a virtual [x, y[, rot]]."""
    x1, y1, x2, y2 = box_mm

    if override_pos is None:
        return (x1, y1, x2, y2)

    # Re-anchor at the virtual position. We do this by translating the
    # bbox by (new_pos - current_pos). Rotation override is honoured by
    # rotating the *local* bbox (relative to the current anchor) by the
    # delta between the override rotation and the current rotation, then
    # re-anchoring. This is conservative for non-square parts: the AABB
    # of a rotated bbox is larger than the rotated polygon, but never
    # smaller — so an overlap report is still correct (never false-negative).
    cur_x_mm = cur.x / 1e6
    cur_y_mm = cur.y / 1e6
    new_x = float(override_pos[0])
    new_y = float(override_pos[1])
    new_rot = float(override_pos[2]) if len(override_pos) == 3 else None

    # Local bbox (relative to current anchor)
    lx1, ly1, lx2, ly2 = x1 - cur_x_mm, y1 - cur_y_mm, x2 - cur_x_mm, y2 - cur_y_mm

    if new_rot is not None:
        delta = new_rot - cur_rot
        if abs(delta) > 0.01:
            lx1, ly1, lx2, ly2 = _rotate_aabb(lx1, ly1, lx2, ly2, delta)

    return (new_x + lx1, new_y + ly1, new_x + lx2, new_y + ly2)


def _rotate_aabb(x1, y1, x2, y2, angle_deg):
    """Rotate the four AABB corners around origin and return the new
    axis-aligned bounding box. KiCad uses Y-down screen coords."""
    import math

    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    # KiCad orientations turn counter-clockwise on screen. With Y down
    # that is x' = x*c + y*s, y' = -x*s + y*c (a pad at +x goes to -y at
    # 90 degrees). The direction matters: a courtyard that is not centred
    # on the anchor (connectors with pin 1 at the origin, fuse clips,
    # axial parts) lands on the other side of the anchor otherwise.
    corners = [(x1, y1), (x2, y1), (x1, y2), (x2, y2)]
    rotated = [(x * c + y * s, -x * s + y * c) for x, y in corners]
    xs = [p[0] for p in rotated]
    ys = [p[1] for p in rotated]
    return min(xs), min(ys), max(xs), max(ys)
