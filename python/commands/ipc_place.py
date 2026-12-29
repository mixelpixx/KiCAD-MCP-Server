"""Single library placement without saving or reverting the live board."""

import math
from pathlib import Path

from commands.array_template import library_item
from commands.ipc_component_copies import verify_footprint


class PlacementUncertain(RuntimeError):
    def __init__(self, message, committed=None):
        self.committed = committed
        super().__init__(message)


def _check_unconnected(fp):
    for pad in fp.definition.pads:
        net = pad.net
        if net.name or getattr(getattr(net.proto, "code", None), "value", 0):
            raise ValueError("Unexpected board-specific pad net in library placement")


def _create(board, fp, used):
    commit = board.begin_commit()
    try:
        created = list(board.create_items([fp]))
        if len(created) != 1:
            raise RuntimeError("Incomplete footprint creation")
        placed = created[0]
        _check_unconnected(placed)
        verify_footprint(placed, fp, used.copy())
        uid = placed.id.value
        pads = {p.id.value for p in placed.definition.pads}
    except Exception as exc:
        try:
            board.drop_commit(commit)
        except Exception as rollback:
            raise PlacementUncertain(f"{exc}; rollback unconfirmed: {rollback}") from exc
        raise

    push_error = None
    try:
        board.push_commit(commit, f"Place {fp.reference_field.text.value}")
    except Exception as exc:
        push_error = exc
    # A timeout does not imply the commit failed. Never recreate the item.
    try:
        found = [item for item in board.get_footprints() if item.id.value == uid]
        if not found and push_error is not None:
            board.drop_commit(commit)
        else:
            (actual,) = found
            _check_unconnected(actual)
            verify_footprint(actual, fp, used)
            if {p.id.value for p in actual.definition.pads} != pads:
                raise RuntimeError("Pad identities changed after placement")
            return actual
    except Exception as exc:
        raise PlacementUncertain(
            f"Cannot verify placement. Inspect KiCad before retrying: {exc}",
            True if push_error is None else None,
        ) from exc
    raise RuntimeError(f"Placement cancelled: {push_error}")


def _qualified(project, name):
    if ":" in name:
        return name
    from commands.library import LibraryManager

    if not name or any(ch in name for ch in "/\\"):
        raise ValueError("Invalid footprint name")
    matches = [
        nick
        for nick, root in LibraryManager(Path(project)).libraries.items()
        if root and (Path(root) / (name + ".kicad_mod")).is_file()
    ]
    if len(matches) != 1:
        raise ValueError(f"Missing or ambiguous footprint: {name}; use Library:Footprint")
    return f"{matches[0]}:{name}"


def place_live(client, board, name, reference, value, x, y, rotation, back):
    from kicad_api.ipc_backend import _set_orientation_keep_models
    from kipy.geometry import Angle, Vector2

    if not all(math.isfinite(v) and not isinstance(v, bool) for v in (x, y, rotation)):
        raise ValueError("Invalid position or rotation")
    if max(abs(x), abs(y)) * 1e6 > 2147483647:
        raise ValueError("Position exceeds KiCad coordinate range")
    doc = board.document
    if not doc.board_filename or client.get_board().document != doc:
        raise ValueError("The active PCB differs from the bound document")
    name = _qualified(doc.project.path, name)
    source = library_item(board, name, back)
    fp = source.clone()
    for key in ("symbol_path", "symbol_sheet_name", "symbol_sheet_filename", "parent"):
        fp.proto.ClearField(key)
    if reference:
        if not reference.strip():
            raise ValueError("Invalid reference")
        fp.reference_field.text.value = reference
    if value:
        fp.value_field.text.value = value
    fp.position = Vector2.from_xy(int(x * 1e6), int(y * 1e6))
    angle = 180 - rotation if back else rotation
    _set_orientation_keep_models(fp, Angle.from_degrees(angle % 360))
    if len(fp.definition.items) != len(source.definition.items):
        raise ValueError("Placement would drop footprint items")
    _check_unconnected(fp)
    current = client.get_board()
    if current.document != doc:
        raise ValueError("Active PCB changed while loading the footprint")
    footprints = list(current.get_footprints())
    if reference and any(i.reference_field.text.value == reference for i in footprints):
        raise ValueError(f"Occupied reference: {reference}")
    used = {item.id.value for item_fp in footprints for item in [item_fp, *item_fp.definition.pads]}
    return _create(current, fp, used)
