"""Derive live courtyard outlines without modifying the board or loading pcbnew."""

from typing import Any, Dict

from kicad_api.ipc_backend import IPCBoardAPI
from utils.courtyard import check_courtyards, reanchor_box


def _bounds(box):
    return tuple(v / 1e6 for v in IPCBoardAPI._get_box2_extents(box))


def _union(boxes):
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _batch(board, items, include_text=False):
    if not items:
        return []
    boxes = board.get_item_bounding_box(items, include_text=include_text)
    if boxes is None or len(boxes) != len(items) or any(b is None for b in boxes):
        raise ValueError("Incomplete geometry from KiCad; retry the query")
    return [_bounds(b) for b in boxes]


def _outlines(fp):
    from kipy.board_types import (
        BoardArc,
        BoardLayer,
        BoardPolygon,
        BoardSegment,
        BoardShape,
        to_concrete_board_shape,
    )

    shapes = [s for s in fp.definition.items if isinstance(s, BoardShape)]
    for layer in (BoardLayer.BL_F_CrtYd, BoardLayer.BL_B_CrtYd):
        closed = []
        chains = []
        unmatched = set()
        for item in shapes:
            if item.layer != layer:
                continue
            shape = to_concrete_board_shape(item)
            if isinstance(shape, BoardPolygon):
                closed.extend(_bounds(p.bounding_box()) for p in shape.polygons)
                continue
            box = _bounds(shape.bounding_box())
            if not isinstance(shape, (BoardSegment, BoardArc)):
                closed.append(box)
                continue
            # Join connected strokes, keeping distinct header rows separate.
            points = {(p.x, p.y) for p in (shape.start, shape.end)}
            unmatched.symmetric_difference_update(points)
            for index in reversed(range(len(chains))):
                other, other_box = chains[index]
                if points & other:
                    points.update(other)
                    box = _union([box, other_box])
                    chains.pop(index)
            chains.append((points, box))
        closed.extend(box for _, box in chains)
        # A tiny break can split a single outline. Do not infer free space there.
        if closed:
            return [_union(closed)] if unmatched else closed
    return []


def live_courtyards(board: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    from kipy.board_types import BoardLayer

    footprints = list(board.get_footprints())

    def outline():
        shapes = list(board.get_shapes())
        for fp in footprints:
            shapes.extend(fp.definition.shapes)
        edges = [s for s in shapes if s.layer == BoardLayer.BL_Edge_Cuts]
        return _union(_batch(board, edges)) if edges else None

    def entries(refs, virtual):
        rows = []
        missing = []
        for fp in footprints:
            ref = fp.reference_field.text.value
            if refs is not None and ref not in refs:
                continue
            boxes = _outlines(fp)
            if not boxes:
                missing.append(fp)
            rows.append((ref, fp, boxes))
        fallback = iter(_batch(board, missing, include_text=True))
        for ref, fp, boxes in rows:
            if not boxes:
                boxes = [next(fallback)]
            combined = _union(boxes)
            if ref in virtual:
                args = (virtual[ref], fp.position, fp.orientation.degrees)
                combined = reanchor_box(combined, *args)
                boxes = [reanchor_box(b, *args) for b in boxes]
            yield ref, combined, boxes

    result = check_courtyards(params, entries, outline)
    if result["success"]:
        # IPC exposes the drawings, not KiCad's cached DRC polygons.
        result["courtyardApproximate"] = True
    return result
