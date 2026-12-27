"""Read board zones without refilling them or consulting the saved PCB."""

from typing import Any, Dict, Optional

from kicad_api.ipc_backend import IPCBoardAPI, ipc_layer_name


def _twice_area(ring: Any) -> Optional[int]:
    """Integer shoelace sum in nm squared. Never replace arcs with chords."""
    if len(ring.nodes) < 3:
        return None
    prev = ring.nodes[-1].point
    total = 0
    for node in ring.nodes:
        if not node.HasField("point"):
            return None
        point = node.point
        total += prev.x_nm * point.y_nm - prev.y_nm * point.x_nm
        prev = point
    return abs(total)


def _filled_area(zone: Any) -> Optional[float]:
    if not zone.filled:
        return 0.0
    total = 0
    seen = False
    for layer in zone.proto.filled_polygons:
        for poly in layer.shapes.polygons:
            outer = _twice_area(poly.outline)
            if outer is None:
                return None
            total += outer
            seen = True
            for hole in poly.holes:
                area = _twice_area(hole)
                if area is None:
                    return None
                total -= area
    return total / 2_000_000_000_000 if seen else None


def query_zones(board: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    from kipy.geometry import PolygonWithHoles

    net_name = params.get("net")
    layer = params.get("layer")
    box = params.get("boundingBox")
    if box:
        scale = {"mm": 1_000_000, "mil": 25400, "inch": 25400000}[box.get("unit", "mm")]
        left, top, right, bottom = (int(box.get(k, 0) * scale) for k in ("x1", "y1", "x2", "y2"))
    names: Dict[int, str] = {}
    lookup = getattr(board, "get_layer_name", ipc_layer_name)
    rows = []
    for zone in board.get_zones():
        net = zone.net
        name = net.name if net is not None else ""
        if net_name and name != net_name:
            continue
        # Match the file reader's CuStack order, including multi-layer zones.
        ids = sorted(i for i in zone.layers if ipc_layer_name(i).endswith(".Cu"))
        for i in ids:
            if i not in names:
                names[i] = lookup(i)
        if layer and not any(layer in (names[i], ipc_layer_name(i)) for i in ids):
            continue
        layers = [names[i] for i in ids]
        # KiCad can return a cached pre-move box. Use the same live geometry
        # as the other zone fields, including every outline in the snapshot.
        polygons = zone.proto.outline.polygons
        if not polygons or any(not p.outline.nodes for p in polygons):
            raise ValueError("Missing live zone outline")
        boxes = [
            IPCBoardAPI._get_box2_extents(PolygonWithHoles(proto_ref=p).bounding_box())
            for p in polygons
        ]
        x1 = min(b[0] for b in boxes)
        y1 = min(b[1] for b in boxes)
        x2 = max(b[2] for b in boxes)
        y2 = max(b[3] for b in boxes)
        if box and (x2 < left or x1 > right or y2 < top or y1 > bottom):
            continue
        code = net.proto.code.value if net is not None and net.proto.HasField("code") else None
        thickness = zone.min_thickness
        row = {
            "uuid": zone.id.value,
            "net": name,
            "netCode": code,
            "layers": layers,
            "priority": zone.priority,
            "isFilled": zone.filled,
            "minThickness": thickness / 1_000_000 if thickness is not None else None,
            "boundingBox": {
                "x1": x1 / 1_000_000,
                "y1": y1 / 1_000_000,
                "x2": x2 / 1_000_000,
                "y2": y2 / 1_000_000,
                "unit": "mm",
            },
        }
        area = _filled_area(zone)
        if area is not None:
            row["filledArea"] = area
        rows.append(row)
    return {"success": True, "zoneCount": len(rows), "zones": rows}
