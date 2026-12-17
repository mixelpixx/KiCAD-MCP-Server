"""Pairwise AABB clearance against the open project's minimum, not a DRC."""

import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict

from kicad_api.ipc_backend import IPCBoardAPI


def _minimum(board: Any) -> float:
    with TemporaryDirectory(prefix="kicad-gap-") as folder:
        copy = Path(folder) / "snapshot.kicad_pcb"
        board.save_as(str(copy), include_project=True)
        project = json.loads(copy.with_suffix(".kicad_pro").read_text(encoding="utf-8-sig"))
    value = project["board"]["design_settings"]["rules"]["min_clearance"]
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError("Invalid min_clearance in project snapshot")
    return float(value)


def _zone_bounds(zone: Any):
    # The IPC box cache can lag behind unsaved zone moves.
    polygons = zone.proto.outline.polygons
    if not polygons or any(not p.outline.nodes for p in polygons):
        raise ValueError("Missing live zone outline")
    from kipy.geometry import PolygonWithHoles

    boxes = [
        IPCBoardAPI._get_box2_extents(PolygonWithHoles(proto_ref=p).bounding_box())
        for p in polygons
    ]
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def live_check_clearance(board: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    specs = params.get("item1"), params.get("item2")
    if not all(specs):
        return dict(
            success=False,
            message="Missing parameters",
            errorDetails="item1 and item2 are both required",
        )
    cache: Dict[str, Any] = {}

    def items(kind: str):
        if kind not in cache:
            if kind == "pad":
                cache[kind] = [pad for fp in items("component") for pad in fp.definition.pads]
            else:
                getter = {
                    "component": "get_footprints",
                    "track": "get_tracks",
                    "via": "get_vias",
                    "zone": "get_zones",
                }[kind]
                cache[kind] = getattr(board, getter)()
        return cache[kind]

    boxes = []
    for i, spec in enumerate(specs, 1):
        if not isinstance(spec, dict):
            raise ValueError(f"Expected an object for item{i}")
        kind = spec.get("type")
        ref = spec.get("reference") if kind == "component" else None
        uid = spec.get("id")
        if kind not in ("component", "pad", "track", "via", "zone"):
            return dict(
                success=False,
                message=f"Could not resolve item{i}",
                errorDetails=f"unknown item type: {kind!r}",
            )
        if not ref and not uid:
            key = (
                "'reference' or 'id'"
                if kind == "component"
                else "'id' (position lookup is not supported)"
            )
            return dict(
                success=False,
                message=f"Could not resolve item{i}",
                errorDetails=f"{kind} requires {key}",
            )
        if uid is not None:
            item = next((x for x in items(kind) if x.id.value == uid), None)
            if item is not None and ref is not None and item.reference_field.text.value != ref:
                return dict(
                    success=False,
                    message=f"Could not resolve item{i}",
                    errorDetails=f"Component id '{uid}' does not match reference '{ref}'",
                )
        else:
            matches = [x for x in items(kind) if x.reference_field.text.value == ref]
            if len(matches) > 1:
                return dict(
                    success=False,
                    message=f"Could not resolve item{i}",
                    errorDetails=f"Component reference '{ref}' is ambiguous; provide an id",
                )
            item = matches[0] if matches else None
        if item is None:
            return dict(
                success=False,
                message=f"Could not resolve item{i}",
                errorDetails=f"{kind} '{uid if uid is not None else ref}' not found",
            )
        if kind == "zone":
            boxes.append(_zone_bounds(item))
            continue
        box = board.get_item_bounding_box(item, include_text=kind == "component")
        if box is None:
            raise ValueError(f"Missing live bounding box for item{i}")
        boxes.append(IPCBoardAPI._get_box2_extents(box))
    a, b = boxes
    gap = math.hypot(max(0, a[0] - b[2], b[0] - a[2]), max(0, a[1] - b[3], b[1] - a[3])) / 1_000_000
    required = _minimum(board)
    return dict(
        success=True,
        actualClearance=round(gap, 6),
        requiredClearance=round(required, 6),
        meetsRequirement=gap >= required,
        unit="mm",
    )
