"""Read footprint bounds from a running KiCad without loading the saved PCB."""

from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from kicad_api.ipc_backend import IPCBoardAPI, ipc_layer_name

Bounds = Tuple[float, float, float, float]


def _merge(boxes: List[Bounds]) -> Optional[Dict[str, Any]]:
    if not boxes:
        return None
    left = min(b[0] for b in boxes) / 1_000_000
    top = min(b[1] for b in boxes) / 1_000_000
    right = max(b[2] for b in boxes) / 1_000_000
    bottom = max(b[3] for b in boxes) / 1_000_000
    return {
        "min_x": left,
        "min_y": top,
        "max_x": right,
        "max_y": bottom,
        "width": right - left,
        "height": bottom - top,
        "unit": "mm",
    }


def _boxes(board: Any, items: List[Any], include_text: bool) -> List[Bounds]:
    if not items:
        return []
    boxes = board.get_item_bounding_box(items, include_text=include_text)
    # kipy can omit missing IDs rather than inserting a placeholder.
    if boxes is None or len(boxes) != len(items) or any(box is None for box in boxes):
        raise ValueError("Incomplete geometry from KiCad; retry the query")
    return [IPCBoardAPI._get_box2_extents(box) for box in boxes]


def component_geometry(board: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    reference = params.get("reference") or params.get("ref")
    refs = {reference} if reference else set(params.get("refs") or [])
    footprints = []
    for fp in board.get_footprints():
        if not refs or fp.reference_field.text.value in refs:
            footprints.append(fp)
            if reference:
                break
    if reference and not footprints:
        return {
            "success": False,
            "message": "Component not found",
            "errorDetails": f"Could not find component: {reference}",
        }
    if not footprints:
        return {"success": True, "geometries": [], "count": 0}

    from kipy.board_types import BoardLayer, BoardShape, BoardText, BoardTextBox, Pad, Zone

    lookup = getattr(board, "get_layer_name", ipc_layer_name)
    names: Dict[int, str] = {}

    def layer_name(layer: int) -> str:
        if layer not in names:
            names[layer] = lookup(layer)
        return names[layer]

    # Keep the owning footprint index: unannotated references need not be unique.
    children = []
    owners = []
    for index, fp in enumerate(footprints):
        for field in (fp.reference_field, fp.value_field):
            if field is not None:
                children.append(field.text)
                owners.append((index, ["text"], 0.0))
        for item in fp.definition.items:
            domains = []
            margin = 0.0
            if isinstance(item, Pad):
                domains.append("pads")
            elif isinstance(item, Zone):
                domains.append("keepout")
            elif isinstance(item, (BoardShape, BoardText, BoardTextBox)):
                if isinstance(item, (BoardText, BoardTextBox)):
                    domains.append("text")
                if item.layer in (BoardLayer.BL_F_Fab, BoardLayer.BL_B_Fab):
                    domains.append("fab")
                if item.layer in (BoardLayer.BL_F_SilkS, BoardLayer.BL_B_SilkS):
                    domains.append("silk")
                if "keepout" in layer_name(item.layer).lower():
                    domains.append("keepout")
                if isinstance(item, BoardShape) and item.layer in (
                    BoardLayer.BL_F_CrtYd,
                    BoardLayer.BL_B_CrtYd,
                ):
                    domains.append("courtyard")
                    # IPC boxes include half the stroke. Approximate the cached polygon
                    # (full width less KiCad's 5 um inset) on both sides of the board.
                    width = item.attributes.stroke.width
                    margin = (width or 50000) - 5000 - width / 2
            if domains:
                children.append(item)
                owners.append((index, domains, margin))

    raw = _boxes(board, footprints, True)
    groups: List[Dict[str, List[Bounds]]] = [defaultdict(list) for _ in footprints]
    for (index, domains, margin), box in zip(owners, _boxes(board, children, False)):
        for domain in domains:
            if domain == "courtyard":
                x, y, r, b = box
                groups[index][domain].append((x - margin, y - margin, r + margin, b + margin))
            else:
                groups[index][domain].append(box)
    rows = []
    for fp, bounds, group in zip(footprints, raw, groups):
        definition = fp.definition
        link = getattr(definition, "library_link", None) or getattr(definition, "id", "")
        raw_box = _merge([bounds])
        fab = _merge(group["fab"])
        pads = _merge(group["pads"])
        rows.append(
            {
                "reference": fp.reference_field.text.value,
                "value": fp.value_field.text.value if fp.value_field else "",
                "footprint": str(link),
                "position": {
                    "x": fp.position.x / 1_000_000,
                    "y": fp.position.y / 1_000_000,
                    "unit": "mm",
                },
                "rotation": fp.orientation.degrees if fp.orientation else 0,
                "layer": layer_name(fp.layer),
                "raw_bbox": raw_box,
                "body_bbox": fab or pads or raw_box,
                "pads_bbox": pads,
                "courtyard_bbox": _merge(group["courtyard"]),
                "courtyardApproximate": bool(group["courtyard"]),
                "keepout_bbox": _merge(group["keepout"]),
                "fab_bbox": fab,
                "silk_bbox": _merge(group["silk"]),
                "text_bbox": _merge(group["text"]),
            }
        )
    if reference:
        return {"success": True, "geometry": rows[0]}
    return {"success": True, "count": len(rows), "geometries": rows}
