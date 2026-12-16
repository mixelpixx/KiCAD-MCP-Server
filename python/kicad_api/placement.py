"""Live board adapter for suggest_placement. All kipy geometry is in board nm."""

from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from commands.placement_optimizer import Bounds, Footprint, Pad, PlacementOptimizer, Proposals
from kicad_api.ipc_backend import MM_TO_NM, IPCBoardAPI, _same_angle, _set_orientation_keep_models
from kipy.board import Board
from kipy.board_types import (
    BoardShape,
    BoardText,
    Field,
    Footprint3DModel,
    FootprintInstance,
)
from kipy.board_types import Pad as KiPad
from kipy.board_types import Zone
from kipy.geometry import Angle, Vector2
from kipy.proto.board.board_types_pb2 import BoardLayer


def _bounds(boxes, description: str) -> Bounds:
    # Rotated rectangles can have a negative width or height in kipy.
    xs, ys = [], []
    for box in boxes:
        if box is None:
            raise ValueError(f"Missing geometry for {description}")
        pos, size = box.pos, box.size
        xs.extend((pos.x, pos.x + size.x))
        ys.extend((pos.y, pos.y + size.y))
    if not xs or min(xs) == max(xs) or min(ys) == max(ys):
        raise ValueError(f"Missing or degenerate geometry for {description}")
    return (min(xs) / MM_TO_NM, min(ys) / MM_TO_NM, max(xs) / MM_TO_NM, max(ys) / MM_TO_NM)


def _shape_bounds(shapes, description: str) -> Bounds:
    try:
        return _bounds((shape.bounding_box() for shape in shapes), description)
    except (AttributeError, NotImplementedError) as exc:
        raise ValueError(f"kipy cannot bound a shape on {description}") from exc


def _footprint(board: Board, fp: FootprintInstance) -> Footprint:
    ref = fp.reference_field.text.value
    # Match the existing combined front-first courtyard policy. Only fall
    # back to KiCad's own item box when there really is no courtyard.
    shapes = fp.definition.shapes
    for layer in (BoardLayer.BL_F_CrtYd, BoardLayer.BL_B_CrtYd):
        courtyard = [s for s in shapes if s.layer == layer]
        if courtyard:
            box = _shape_bounds(courtyard, f"{ref} courtyard")
            break
    else:
        box = _bounds([board.get_item_bounding_box(fp)], ref)

    # KiCad already positioned, rotated and mirrored the children. The
    # solver undoes the current angle once, on either side of the board.
    pos = fp.position
    pads = tuple(
        Pad(p.net.name, p.position.x / MM_TO_NM, p.position.y / MM_TO_NM)
        for p in fp.definition.pads
    )
    return Footprint(
        ref, pos.x / MM_TO_NM, pos.y / MM_TO_NM, fp.orientation.degrees, box, pads, fp.locked
    )


def _outline(board: Board, items: Sequence[FootprintInstance]) -> Bounds:
    shapes = list(board.get_shapes())
    for fp in items:
        shapes.extend(fp.definition.shapes)
    return _shape_bounds(
        (s for s in shapes if s.layer == BoardLayer.BL_Edge_Cuts),
        "Edge.Cuts (supply board_outline to override)",
    )


def _check_target(api: IPCBoardAPI, path: Path) -> None:
    live = api.get_open_board_path()
    if not live or Path(live).resolve() != path:
        raise ValueError(f"KiCad does not have the expected board open: {path}")


def _state(fp: FootprintInstance):
    """Compare the update and readback without relying on order or net codes."""
    return (
        fp.reference_field.text.value,
        fp.value_field.text.value,
        fp.layer,
        fp.locked,
        fp.position.x,
        fp.position.y,
        fp.definition.id.proto,
        fp.attributes.proto,
        fp.datasheet_field.text.value,
        fp.description_field.text.value,
        len(fp.definition.items),
        {shape.id.value: shape.layer for shape in fp.definition.shapes},
        {
            p.id.value: (p.number, p.net.name, p.position.x, p.position.y)
            for p in fp.definition.pads
        },
        [(f.name, f.text.value) for f in fp.definition.items if isinstance(f, Field)],
        [model.proto for model in fp.definition.models],
    )


def _verify(expected: Sequence[FootprintInstance], actual: Sequence[FootprintInstance]) -> None:
    by_id = {fp.id.value: fp for fp in actual}
    if len(actual) != len(expected) or len(by_id) != len(expected):
        raise ValueError("Incomplete footprint update")
    for fp in expected:
        other = by_id.get(fp.id.value)
        if (
            other is None
            or not _same_angle(other.orientation.degrees, fp.orientation.degrees)
            or _state(other) != _state(fp)
        ):
            raise ValueError(f"Footprint mismatch for {fp.reference_field.text.value}")


def _apply(
    api: IPCBoardAPI,
    path: Path,
    board: Board,
    items: Sequence[FootprintInstance],
    outline: Optional[Bounds],
    proposals: Proposals,
) -> None:
    for method in ("begin_commit", "update_items", "push_commit", "drop_commit"):
        if not callable(getattr(board, method, None)):
            raise ValueError(f"IPC placement requires {method} support")
    changes = []
    for original in items:
        ref = original.reference_field.text.value
        if ref not in proposals:
            continue
        x, y, angle = proposals[ref]
        # kipy setters update absolute child coordinates, but skip or drop
        # unsupported children. Never send a partially transformed footprint.
        for child in original.definition.items:
            if not isinstance(child, (Field, KiPad, BoardText, BoardShape, Zone, Footprint3DModel)):
                raise ValueError(f"Cannot safely transform {type(child).__name__} on {ref}")
        fp = FootprintInstance(original.proto)
        fp.position = Vector2.from_xy(round(x * MM_TO_NM), round(y * MM_TO_NM))
        _set_orientation_keep_models(fp, Angle.from_degrees(angle))
        if len(fp.definition.items) != len(original.definition.items):
            raise ValueError(f"kipy lost child items on {ref}")
        changes.append(fp)

    _check_target(api, path)
    commit = board.begin_commit()
    if commit is None:
        raise RuntimeError("KiCad did not open an IPC commit")
    try:
        # The solve can take seconds. Do not overwrite concurrent edits with
        # the full footprint messages read before it started.
        current = board.get_footprints()
        if {f.id.value: f.proto for f in items} != {f.id.value: f.proto for f in current} or (
            outline and _outline(board, current) != outline
        ):
            raise ValueError("Board changed during placement. Run suggest_placement again.")
        _verify(changes, board.update_items(changes))
        board.push_commit(commit, "Optimize footprint placement")
    except Exception as exc:
        try:
            board.drop_commit(commit)
        except Exception as rollback:
            raise RuntimeError(
                f"{exc}. IPC rollback failed: {rollback}. Check the live board."
            ) from exc
        raise

    # GetItems still sees the old board until push_commit succeeds.
    try:
        _check_target(api, path)
        expected = changes + [fp for fp in items if fp.reference_field.text.value not in proposals]
        _verify(expected, board.get_footprints())
    except Exception as exc:
        raise RuntimeError(
            f"Placement committed but readback failed: {exc}. Check the live board and undo if necessary."
        ) from exc


def suggest_placement(
    api: IPCBoardAPI, params: Dict[str, Any], session_path: Optional[str]
) -> Dict[str, Any]:
    board = api._get_board()
    bound = api._board_file_path()
    if not bound or not Path(bound).is_absolute():
        raise ValueError("Cannot identify the live KiCad board")
    path = Path(bound).resolve()
    for target in (session_path, params.get("boardPath"), params.get("pcbPath")):
        if target and Path(target).resolve() != path:
            raise ValueError(f"Requested board {target} does not match live board {path}")
    _check_target(api, path)
    items = board.get_footprints()
    ids = {fp.id.value for fp in items}
    if len(ids) != len(items) or "" in ids:
        raise ValueError("Missing or duplicate footprint UUID")
    outline = None if params.get("board_outline") else _outline(board, items)
    footprints = [_footprint(board, fp) for fp in items]
    return PlacementOptimizer().optimize_placement(
        params,
        footprints,
        outline,
        lambda proposals: _apply(api, path, board, items, outline, proposals),
    )
