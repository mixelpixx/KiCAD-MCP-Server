"""Shared footprint anchor planning in nanometres and IPC application."""

import math


def _bounds(board, footprints):
    from kicad_api.ipc_backend import IPCBoardAPI
    from kipy.proto.board.board_types_pb2 import BoardLayer

    shapes = list(board.get_shapes())
    for fp in footprints:
        shapes.extend(fp.definition.shapes)
    boxes = [
        IPCBoardAPI._get_box2_extents(board.get_item_bounding_box(shape))
        for shape in shapes
        if shape.layer == BoardLayer.BL_Edge_Cuts
    ]
    if not boxes:
        raise ValueError("No live Edge.Cuts geometry")
    return tuple(op(values) for op, values in zip((min, min, max, max), zip(*boxes)))


def plan_alignment(points, params, get_bounds):
    mode, distribution, targets = _targets(points, params, get_bounds)
    if len(set(targets.values())) != len(targets):
        raise ValueError("Alignment would put multiple anchors at the same point")
    if any(max(abs(x), abs(y)) > 2147483647 for x, y in targets.values()):
        raise ValueError("Alignment coordinates out of range")
    return mode, distribution, targets


def _targets(points, params, get_bounds):
    modes = {params[key] for key in ("alignment", "alignmentType", "direction") if key in params}
    if len(modes) > 1:
        raise ValueError("Conflicting alignment directions")
    mode = next(iter(modes), "horizontal")
    spacing = params.get("spacing")
    distribution = params.get("distribution", "spacing" if spacing is not None else "none")
    if distribution not in ("none", "equal", "spacing"):
        raise ValueError("Invalid distribution")
    anchor = params.get("referenceComponent")
    if anchor is not None and anchor not in points:
        raise ValueError("referenceComponent must be one of the selected references")
    if mode == "edge":
        if distribution != "none" or spacing is not None:
            raise ValueError("Edge alignment does not support distribution or spacing")
        edge = params.get("edge")
        if edge not in ("left", "right", "top", "bottom") or anchor is not None:
            raise ValueError("Edge alignment requires left, right, top or bottom and no anchor")
        left, top, right, bottom = get_bounds()
        targets = {
            ref: {
                "left": (left + 2000000, y),
                "right": (right - 2000000, y),
                "top": (x, top + 2000000),
                "bottom": (x, bottom - 2000000),
            }[edge]
            for ref, (x, y) in points.items()
        }
        return mode, distribution, targets
    if mode not in ("horizontal", "vertical", "grid"):
        raise ValueError("Invalid alignment direction")
    if "edge" in params:
        raise ValueError("Set alignmentType to edge when specifying an edge")
    step = None
    if distribution == "spacing" or mode == "grid":
        if (
            isinstance(spacing, bool)
            or spacing is None
            or not math.isfinite(spacing)
            or spacing <= 0
        ):
            raise ValueError("A positive spacing in mm is required")
        step = int(spacing * 1000000)
        if not step:
            raise ValueError("Spacing is below one nanometre")
    if mode == "grid":
        if distribution != "spacing":
            raise ValueError("Grid requires fixed spacing")
        ox, oy = points[anchor] if anchor is not None else (0, 0)
        targets = {
            ref: (ox + round((x - ox) / step) * step, oy + round((y - oy) / step) * step)
            for ref, (x, y) in points.items()
        }
        return mode, distribution, targets

    axis = 0 if mode == "horizontal" else 1
    order = sorted(points, key=lambda ref: points[ref][axis])
    cross = (
        points[anchor][1 - axis]
        if anchor is not None
        else sum(p[1 - axis] for p in points.values()) // len(points)
    )
    first, last = points[order[0]][axis], points[order[-1]][axis]
    if distribution == "equal":
        step = (last - first) // (len(order) - 1)
    if anchor is not None and step is not None:
        first = points[anchor][axis] - order.index(anchor) * step
    targets = {}
    for index, ref in enumerate(order):
        along = points[ref][axis] if step is None else first + index * step
        if distribution == "equal" and anchor is None and index == len(order) - 1:
            along = last  # Keep the SWIG endpoints even with an integer remainder.
        targets[ref] = (along, cross) if axis == 0 else (cross, along)
    return mode, distribution, targets


def align_live(board, params):
    from kicad_api.ipc_backend import _same_angle
    from kipy.geometry import Vector2

    try:
        refs = params.get("references")
        if not isinstance(refs, list) or len(refs) < 2 or len(set(refs)) != len(refs):
            raise ValueError("At least two distinct component references are required")
        footprints = list(board.get_footprints())
        selected = {}
        for fp in footprints:
            ref = fp.reference_field.text.value
            if ref in refs:
                if ref in selected:
                    raise ValueError(f"Ambiguous component: {ref}")
                selected[ref] = fp
        for ref in refs:
            if ref not in selected:
                raise ValueError(f"Could not find component: {ref}")
        points = {ref: (selected[ref].position.x, selected[ref].position.y) for ref in refs}
        mode, distribution, targets = plan_alignment(
            points, params, lambda: _bounds(board, footprints)
        )
        rows = []
        updates = []
        expected = {}
        for ref, (x, y) in targets.items():
            fp = selected[ref]
            if points[ref] != (x, y):
                if fp.locked:
                    raise ValueError(f"Component is locked: {ref}")
                expected[fp.id.value] = (x, y, fp.layer, fp.orientation.degrees)
                fp.position = Vector2.from_xy(x, y)
                updates.append(fp)
            rows.append(
                {
                    "reference": ref,
                    "position": {"x": x / 1000000, "y": y / 1000000, "unit": "mm"},
                    "rotation": fp.orientation.degrees,
                }
            )
        if updates:
            commit = board.begin_commit()
            try:
                for item in board.update_items(updates):
                    x, y, layer, angle = expected.pop(item.id.value)
                    actual = (item.position.x, item.position.y, item.layer)
                    if actual != (x, y, layer) or not _same_angle(angle, item.orientation.degrees):
                        raise RuntimeError("KiCad altered a requested placement")
                if expected:
                    raise RuntimeError("KiCad did not apply all placements")
                board.push_commit(commit, f"Aligned {len(updates)} components")
            except Exception as exc:
                try:
                    board.drop_commit(commit)
                except Exception as rollback:
                    raise RuntimeError(f"{exc}; rollback unconfirmed: {rollback}") from exc
                raise
        return {
            "success": True,
            "message": f"Aligned {len(rows)} components",
            "alignment": mode,
            "distribution": distribution,
            "components": rows,
            "updatedReferences": [fp.reference_field.text.value for fp in updates],
        }
    except Exception as exc:
        return {"success": False, "message": "Failed to align components", "errorDetails": str(exc)}
