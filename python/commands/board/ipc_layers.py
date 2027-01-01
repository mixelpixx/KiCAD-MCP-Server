"""Expand a live copper stack without removing any enabled layer."""

from typing import Any, Dict

from commands.stackup import _find_list
from utils.ipc_snapshot import board_snapshot


def _request(params):
    position = params.get("position")
    ordinal = params.get("number")
    if position == "inner":
        if type(ordinal) is not int or not 1 <= ordinal <= 30:
            raise ValueError("number must be an integer from 1 to 30 (1 = In1.Cu)")
        canonical = f"In{ordinal}.Cu"
        native_id = 2 + 2 * ordinal
    elif position in ("top", "bottom"):
        canonical, native_id = ("F.Cu", 0) if position == "top" else ("B.Cu", 2)
    else:
        raise ValueError("position must be top, bottom or inner")
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("A layer name is required")
    if str(params.get("type")).lower() not in ("signal", "copper"):
        raise ValueError(
            "Live add_layer supports signal copper only. Use Board Setup for other types."
        )
    return dict(
        name=name,
        canonicalName=canonical,
        id=native_id,
        type=params["type"],
        position=position,
        number=ordinal,
    )


def _state(board):
    from kipy.board_types import BoardLayer as L

    layers = list(board.get_enabled_layers())
    count = board.get_copper_layer_count()
    if count not in range(2, 33, 2) or len(layers) != len(set(layers)):
        raise ValueError("Invalid enabled layer list or copper count")
    expected = {L.BL_F_Cu, L.BL_B_Cu, *range(L.BL_In1_Cu, L.BL_In1_Cu + count - 2)}
    if {n for n in layers if n <= L.BL_B_Cu} != expected:
        raise ValueError("Inconsistent enabled copper layers")
    return count, {L.Name(n)[3:].replace("_", "."): n for n in layers}


def _verify(board, expected, count):
    from kipy.board_types import BoardLayer as L

    current, names = _state(board)
    if current != count or names != expected:
        raise ValueError("Enabled layers differ from the requested set")
    copper = [
        row.layer for row in board.get_stackup().layers if L.BL_F_Cu <= row.layer <= L.BL_B_Cu
    ]
    if copper != [L.BL_F_Cu, *range(L.BL_In1_Cu, L.BL_In1_Cu + count - 2), L.BL_B_Cu]:
        raise ValueError("Physical stackup differs from the enabled layers")


def enable_copper(board: Any, params: Dict[str, Any], check_target) -> Dict[str, Any]:
    import sexpdata
    from kipy.board_types import BoardLayer as L

    layer = _request(params)
    canonical = layer["canonicalName"]
    count, enabled = _state(board)
    # The setter replaces the entire layer set. Compare the independent live
    # snapshot, including technical and numbered user layers, before calling it.
    with board_snapshot(board, include_project=False) as path:
        text = path.read_text(encoding="utf-8")
    span = _find_list(text, "layers")
    if not span:
        raise ValueError("Missing layer table in live snapshot")
    rows = sexpdata.loads(text[span[0] : span[1] + 1])[1:]
    table = {row[1]: row for row in rows}
    if len(table) != len(rows) or table.keys() != enabled.keys():
        raise ValueError("Enabled layers do not match the live snapshot")
    check_target()
    if canonical in enabled:
        row = table[canonical]
        if str(row[2]) != "signal" or board.get_layer_name(enabled[canonical]) != layer["name"]:
            raise ValueError("IPC cannot rename or retype an existing layer. Use Board Setup.")
        return dict(
            success=True,
            changed=False,
            message=f"{canonical} is already enabled",
            layer=layer,
            copperLayerCount=count,
        )
    if layer["name"] != canonical:
        raise ValueError(
            f"IPC cannot name new layers. Request {canonical} and rename it in Board Setup."
        )
    # SetBoardEnabledLayers leaves an explicit physical stackup stale on RC1.
    # UpdateBoardStackup exists in the protobuf but has no handler.
    if _find_list(text, "stackup"):
        raise ValueError("Explicit physical stackup: add the layer in Board Setup instead")
    number = layer["number"]
    needed = 2 + number + number % 2
    if needed <= count:
        raise ValueError("Inconsistent inner layer ordinal")
    expected = dict(enabled)
    for i in range(count - 1, needed - 1):
        expected[f"In{i}.Cu"] = L.BL_In1_Cu + i - 1
    added = {key.casefold() for key in expected.keys() - enabled.keys()}
    if any(len(row) > 3 and str(row[3]).casefold() in added for row in rows):
        raise ValueError("An existing layer name conflicts with the new copper layers")
    other = [n for n in enabled.values() if n > L.BL_B_Cu]
    check_target()
    if _state(board) != (count, enabled):
        raise ValueError("Layer configuration changed during preflight")
    # Not undoable. Never retry or shrink the board after an uncertain reply.
    error = None
    try:
        board.set_enabled_layers(needed, other)
    except Exception as exc:
        error = str(exc)
    try:
        check_target()
        _verify(board, expected, needed)
        if board.get_layer_name(expected[canonical]) != canonical:
            raise ValueError("Unexpected layer name")
    except Exception as exc:
        return dict(
            success=False,
            changed=None,
            message="Could not verify the layer change. Inspect Board Setup before saving or retrying.",
            errorDetails=f"{error}; {exc}" if error else str(exc),
        )
    result = dict(
        success=True,
        changed=True,
        message=f"Enabled {canonical}. Check Board Setup and use save_project to persist the change.",
        layer=layer,
        copperLayerCount=needed,
    )
    if number % 2:
        result["note"] = (
            "KiCad needs an even copper count, so the next inner layer was enabled as well"
        )
    return result
