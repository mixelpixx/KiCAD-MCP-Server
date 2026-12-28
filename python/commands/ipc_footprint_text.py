"""Edit one footprint child, never the entire footprint (#569)."""

import math
from copy import deepcopy
from typing import Any, Dict


def _find(fp, field):
    from kipy.board_types import BoardText, Field

    if field.lower() in ("reference", "ref"):
        return fp.reference_field
    if field.lower() in ("value", "val"):
        return fp.value_field
    items = fp.texts_and_fields
    matches = [item for item in items if isinstance(item, Field) and item.name == field]
    if not matches:
        matches = [item for item in items if isinstance(item, BoardText) and item.value == field]
    if len(matches) != 1:
        raise ValueError(f"Footprint text '{field}' is missing or ambiguous")
    return matches[0]


def _nm(value, scale):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Coordinates must be numbers")
    nm = int(value * scale)
    if not -(2**31) <= nm < 2**31:
        raise ValueError("Coordinates must fit signed 32-bit nanometres")
    return nm


def _prepare(item, board, params):
    from kicad_api.ipc_backend import _lookup_board_layer, _same_angle
    from kipy.board_types import Field
    from kipy.geometry import Vector2

    text = item.text if isinstance(item, Field) else item
    if not text.id.value:
        raise ValueError("Missing footprint text UUID")
    if ("x" in params) != ("y" in params):
        raise ValueError("Provide x and y together")
    if "x" in params:
        scale = {"mm": 1000000, "mil": 25400, "inch": 25400000, "in": 25400000}.get(
            str(params.get("unit", "mm")).lower()
        )
        if scale is None:
            raise ValueError("Expected mm, mil or inch")
        text.position = Vector2.from_xy(_nm(params["x"], scale), _nm(params["y"], scale))
    if params.get("rotation") is not None:
        if isinstance(params["rotation"], bool):
            raise ValueError("Expected a rotation in degrees")
        angle = float(params["rotation"])
        # RC1 echoes the requested angle but restores the old one on reload.
        if not math.isfinite(angle) or not _same_angle(text.attributes.angle, angle):
            raise ValueError("KiCad IPC does not persist text rotation. Use file mode instead.")
    if params.get("layer") is not None:
        layer = _lookup_board_layer(board, params["layer"])
        if layer not in board.get_enabled_layers():
            raise ValueError("Unknown or disabled text layer")
        text.layer = layer
    visible = params.get("visible")
    if visible is not None:
        if not isinstance(item, Field) or not isinstance(visible, bool):
            raise ValueError("Only named fields support boolean visibility")
        item.visible = visible
    return text


def _send(board, fp, item):
    from kipy.board import UpdateItems, UpdateItemsResponse, pack_any
    from kipy.proto.common.commands.editor_commands_pb2 import ItemStatusCode

    # Board.update_items omits the container and discards per-item status.
    # A Field must be sent as a Field, not as the BoardText nested inside it.
    request = UpdateItems()
    request.header.document.CopyFrom(board.document)
    request.header.container.CopyFrom(fp.id)
    request.items.append(pack_any(item.proto))
    response = board._kicad.send(request, UpdateItemsResponse)
    (reply,) = response.updated_items
    if reply.status.code != ItemStatusCode.ISC_OK:
        raise RuntimeError(reply.status.error_message or "KiCad rejected the child update")
    returned = type(item)()
    if not reply.item.Unpack(returned.proto) or returned.proto != item.proto:
        raise RuntimeError("KiCad returned a different footprint text update")


def _cancel(board, commit, error):
    try:
        board.drop_commit(commit)
    except Exception as rollback:
        return {
            "success": False,
            "committed": None,
            "message": "Rollback unconfirmed. Inspect KiCad before retrying.",
            "errorDetails": f"{error}; {rollback}",
        }
    return {
        "success": False,
        "committed": False,
        "message": "Footprint text update cancelled",
        "errorDetails": str(error),
    }


def move_live_text(board: Any, params: Dict[str, Any], check_target) -> Dict[str, Any]:
    ref = params.get("reference") or params.get("ref")
    field = params.get("field") or "reference"
    if not isinstance(ref, str) or not ref.strip() or not isinstance(field, str):
        raise ValueError("A reference and a valid field name are required")
    matches = [fp for fp in board.get_footprints() if fp.reference_field.text.value == ref]
    if len(matches) != 1 or not matches[0].id.value:
        raise ValueError(f"Component '{ref}' is missing or ambiguous")
    fp = matches[0]
    original = deepcopy(_find(fp, field))
    item = deepcopy(original)
    text = _prepare(item, board, params)
    pos = text.position
    result = {
        "success": True,
        "committed": False,
        "message": "Footprint text unchanged",
        "text": {
            "reference": ref,
            "field": field,
            "position": {"x": pos.x / 1e6, "y": pos.y / 1e6, "unit": "mm"},
            "layer": board.get_layer_name(text.layer),
        },
    }

    def readback():
        (current,) = board.get_items_by_id([fp.id])
        if current.id.value != fp.id.value or current.reference_field.text.value != ref:
            raise ValueError("Footprint changed during update")
        return _find(current, field)

    if readback().proto != original.proto:
        raise ValueError("Footprint text changed before update; retry")
    check_target()
    if original.proto == item.proto:
        return result
    commit = board.begin_commit()
    try:
        _send(board, fp, item)
        # A modified field may already be visible before EndCommit. A matching
        # readback cannot distinguish a lost reply from an open transaction.
        board.push_commit(commit, "Move footprint text")
    except Exception as exc:
        return _cancel(board, commit, exc)
    try:
        check_target()
        actual = readback()
        if actual.proto != item.proto:
            raise ValueError("Footprint text differs from the requested state")
    except Exception as exc:
        return {
            "success": False,
            "committed": True,
            "message": "Could not verify the edit. Inspect KiCad before retrying.",
            "errorDetails": str(exc),
        }
    result.update(
        committed=True,
        message=f"Updated {ref} {field} text. Use save_project to persist the change.",
    )
    return result
