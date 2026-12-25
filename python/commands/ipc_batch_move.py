"""Transactional placement of live footprints without a SWIG board copy."""

import math
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict

from kicad_api.ipc_backend import (
    _footprint_side_is_back,
    _same_angle,
    _set_orientation_keep_models,
    ipc_layer_name,
)


def _prepare(board, moves):
    from kipy.proto.board.board_types_pb2 import BoardLayer

    found = {}
    for fp in board.get_footprints():
        ref = fp.reference_field.text.value
        if ref not in moves:
            continue
        if ref in found:
            raise ValueError(f"Ambiguous component reference: {ref}")
        found[ref] = fp
    missing = sorted(set(moves) - found.keys())
    if missing:
        raise ValueError("Could not find component(s): " + ", ".join(missing))

    layers = {}
    prepared = []
    for ref, spec in moves.items():
        fp = found[ref]
        if not isinstance(spec, dict):
            raise ValueError(f"moves['{ref}'] must be an object")
        pos = spec.get("position", spec)
        if not isinstance(pos, dict) or "x" not in pos or "y" not in pos:
            raise ValueError(f"moves['{ref}'] requires x and y")
        unit = pos.get("unit", spec.get("unit", "mm"))
        scale = {"mm": 1000000, "mil": 25400, "in": 25400000, "inch": 25400000}.get(unit.lower())
        if not scale:
            raise ValueError(f"Unsupported unit: {unit}")
        x, y = (int(float(pos[key]) * scale) for key in ("x", "y"))
        if max(abs(x), abs(y)) > 2147483647:
            raise ValueError(f"Coordinates out of range for {ref}")
        angle = spec.get("rotation", spec.get("rot"))
        angle = fp.orientation.degrees if angle is None else float(angle)
        if not math.isfinite(angle):
            raise ValueError(f"Invalid rotation for {ref}")
        layer = fp.layer
        if spec.get("layer"):
            back = _footprint_side_is_back(board, spec["layer"])
            layer = BoardLayer.BL_B_Cu if back else BoardLayer.BL_F_Cu
        if layer != fp.layer:
            if not callable(getattr(board, "flip_items", None)):
                raise ValueError("Changing sides requires kicad-python 0.8 and KiCad 10.0.6+")
            # SWIG rotates first and then mirrors about the vertical axis.
            angle = 180 - angle
        if layer not in layers:
            layers[layer] = getattr(board, "get_layer_name", ipc_layer_name)(layer)
        prepared.append((fp, x, y, angle % 360, layer, layers[layer], unit, scale))
    return prepared


def _preview_flips(board, prepared):
    # On KiCad 11 rc1, dropping a commit containing FlipItems followed by
    # UpdateItems on the same ID can leave the part flipped. Obtain KiCad's
    # mirrored geometry in a discarded commit, then write each ID only once.
    targets = [fp for fp, _, _, _, layer, *_ in prepared if fp.layer != layer]
    if not targets:
        return {}
    preview = board.begin_commit()
    mirrored = {}
    try:
        for fp in targets:
            key = fp.id.value
            flipped = board.flip_items(fp)
            if len(flipped) != 1 or flipped[0].id.value != key:
                raise RuntimeError("KiCad did not flip the requested footprint")
            mirrored[key] = flipped[0]
    finally:
        try:
            board.drop_commit(preview)
        except Exception as exc:
            raise RuntimeError(f"Flip preview rollback unconfirmed: {exc}") from exc
    return mirrored


def _apply(board, prepared):
    from kipy.geometry import Angle, Vector2

    mirrored = _preview_flips(board, prepared)
    commit = board.begin_commit()
    try:
        updates = []
        for fp, x, y, angle, layer, *_ in prepared:
            fp = mirrored.get(fp.id.value, fp)
            if fp.layer != layer:
                raise RuntimeError("KiCad did not change the footprint side")
            children = len(fp.definition.items)
            fp.position = Vector2.from_xy(x, y)
            _set_orientation_keep_models(fp, Angle.from_degrees(angle))
            if len(fp.definition.items) != children:
                raise RuntimeError("Rotation would lose footprint items; no batch applied")
            updates.append(fp)
        changed = {fp.id.value: fp for fp in board.update_items(updates)}
        moved = []
        for original, x, y, angle, layer, name, unit, scale in prepared:
            ref = original.reference_field.text.value
            fp = changed.get(original.id.value)
            if (
                fp is None
                or fp.layer != layer
                or (fp.position.x, fp.position.y) != (x, y)
                or not _same_angle(fp.orientation.degrees, angle)
            ):
                raise RuntimeError(f"KiCad did not apply the requested move for {ref}")
            moved.append(
                {
                    "reference": ref,
                    "position": {"x": x / scale, "y": y / scale, "unit": unit},
                    "rotation": fp.orientation.degrees,
                    "layer": name,
                }
            )
        board.push_commit(commit, f"Moved {len(moved)} components")
        return moved
    except Exception as exc:
        try:
            board.drop_commit(commit)
        except Exception as rollback:
            raise RuntimeError(f"{exc}; rollback unconfirmed: {rollback}") from exc
        raise


def _save_verified(board):
    # SaveDocument replies with Empty even on some write failures. Compare
    # the actual file with an independent, disposable copy of the live PCB.
    doc = board.document
    path = Path(doc.project.path) / doc.board_filename
    if not path.is_absolute() or path.suffix != ".kicad_pcb" or not path.is_file():
        raise RuntimeError("Cannot verify the open board path")
    with TemporaryDirectory() as directory:
        copy = Path(directory) / path.name
        board.save_as(str(copy), include_project=False)
        if not copy.is_file() or not copy.stat().st_size:
            raise RuntimeError("No verification snapshot")
        if board.save() is False or path.read_bytes() != copy.read_bytes():
            raise RuntimeError("Board file does not match the live PCB snapshot")


def batch_move(board: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    moves = params.get("moves") or params.get("placements")
    if not isinstance(moves, dict) or not moves:
        return {"success": False, "message": "Missing moves", "errorDetails": "Expected a move map"}
    try:
        prepared = _prepare(board, moves)
        if params.get("dryRun"):
            return {
                "success": True,
                "message": f"Validated {len(prepared)} component moves",
                "dryRun": True,
                "moved": [],
            }
        moved = _apply(board, prepared)
    except Exception as exc:
        return {
            "success": False,
            "message": "Failed to batch move components",
            "errorDetails": str(exc),
        }
    result = {
        "success": True,
        "message": f"Moved {len(moved)} component(s)",
        "moved": moved,
        "saved": False,
    }
    if params.get("save") is True:
        # Save is outside the undo transaction. Do not retry a committed edit.
        try:
            _save_verified(board)
            result["saved"] = True
            result["autoSave"] = {"saved": True}
        except Exception as exc:
            result["autoSave"] = {"saved": False, "error": str(exc)}
            result["warnings"] = [f"Components moved in KiCad but save not confirmed: {exc}"]
    elif "save" not in params:
        result["warnings"] = ["Live batch not saved. Inspect the footprints before saving (#569)."]
    return result
