"""Live board drawings. All writes use a single KiCad undo transaction."""

from contextlib import contextmanager

from commands.board.outline_geometry import Edge, mounting_hole, next_reference, outline_geometry
from kicad_api.ipc_backend import _lookup_board_layer
from kipy.board import KiCadObjectType
from kipy.board_types import (
    BoardArc,
    BoardCircle,
    BoardLayer,
    BoardPolygon,
    BoardRectangle,
    BoardSegment,
    BoardShape,
    BoardText,
    BoardTextBox,
    Dimension,
    FootprintInstance,
    Pad,
    PadStackShape,
    PadType,
)
from kipy.geometry import Vector2
from kipy.proto.board.board_types_pb2 import DrillShape
from kipy.proto.common.commands.editor_commands_pb2 import (
    DeleteItems,
    DeleteItemsResponse,
    ItemDeletionStatus,
)
from kipy.proto.common.types import ItemRequestStatus
from utils.geometry import nm, point_nm, unit_scale

MM = 1_000_000
EDGE = BoardLayer.BL_Edge_Cuts
COPPER_LAYERS = [BoardLayer.Value(n) for n in BoardLayer.keys() if n.endswith("_Cu")]
# list_graphics historically returns str(SHAPE_T), including on KiCad 10.
SHAPE_CODES = {
    "segment": "0",
    "rectangle": "1",
    "arc": "2",
    "circle": "3",
    "polygon": "4",
    "bezier": "5",
}


@contextmanager
def transaction(board, label):
    commit = board.begin_commit()
    try:
        yield
        board.push_commit(commit, label)
    except Exception as error:
        try:
            board.drop_commit(commit)
        except Exception as rollback:
            raise RuntimeError(
                f"{error}. Rollback unconfirmed, inspect the live board: {rollback}"
            ) from error
        raise


def _delete(board, items):
    # Board.remove_items discards the individual deletion statuses. Reading
    # during a commit returns the pre-commit state, so check the response here.
    request = DeleteItems()
    request.header.document.CopyFrom(board.document)
    request.item_ids.extend(item.id for item in items)
    result = board.client.send(request, DeleteItemsResponse)
    removed = {i.id.value for i in result.deleted_items if i.status == ItemDeletionStatus.IDS_OK}
    if result.status != ItemRequestStatus.IRS_OK or removed != {item.id.value for item in items}:
        raise RuntimeError("KiCad did not delete every requested graphic")


def _drawings(board):
    t = KiCadObjectType
    types = [
        t.KOT_PCB_SHAPE,
        t.KOT_PCB_TEXT,
        t.KOT_PCB_TEXTBOX,
        t.KOT_PCB_DIMENSION,
        t.KOT_PCB_TABLE,
        t.KOT_PCB_REFERENCE_IMAGE,
    ]
    if hasattr(t, "KOT_PCB_BARCODE"):  # kipy 0.7+
        types.append(t.KOT_PCB_BARCODE)
    return board.get_items(types)


def _layer_name(board, layer):
    if hasattr(board, "get_layer_name"):
        return board.get_layer_name(layer)
    return BoardLayer.Name(layer)[3:].replace("_", ".")


def _shape(edge: Edge):
    item: BoardShape
    start, end = Vector2.from_xy(*edge.start), Vector2.from_xy(*edge.end)
    if edge.kind == "circle":
        item = BoardCircle()
        item.center, item.radius_point = start, end
    elif edge.mid is not None:
        item = BoardArc()
        item.start, item.mid, item.end = start, Vector2.from_xy(*edge.mid), end
    else:
        item = BoardSegment()
        item.start, item.end = start, end
    item.layer = EDGE
    item.attributes.stroke.width = 0
    return item


def change_outline(board, params, *, replace):
    new = []
    if params is not None:
        edges, outline = outline_geometry(params)
        new = [_shape(edge) for edge in edges]
    old = [item for item in _drawings(board) if item.layer == EDGE] if replace else []
    if new or old:
        with transaction(board, "Change board outline"):
            if new:
                created = board.create_items(new)
                ids = {i.id.value for i in created if i.id.value}
                if len(ids) != len(new) or len(created) != len(new):
                    raise RuntimeError("Incomplete board outline creation")
                for item, expected in zip(created, new):
                    kind = expected.proto.shape.WhichOneof("geometry")
                    if item.layer != EDGE or getattr(item.proto.shape, kind) != getattr(
                        expected.proto.shape, kind
                    ):
                        raise RuntimeError("KiCad returned different outline geometry")
            if old:
                _delete(board, old)
    if params is None:
        return {
            "success": True,
            "removed": len(old),
            "message": f"Removed {len(old)} Edge.Cuts item(s)",
        }
    result = {
        "success": True,
        "message": f"Added board outline: {outline['shape']}",
        "outline": outline,
        "segments": len(new),
    }
    if replace:
        result.update(
            cleared=len(old), message=f"Replaced board outline; removed {len(old)} old item(s)"
        )
    return result


def add_mounting_hole(board, params):
    center, drill, size, hole = mounting_hole(params)
    fp = FootprintInstance()
    fp.reference_field.text.value = next_reference(
        {f.reference_field.text.value for f in board.get_footprints()}
    )
    fp.value_field.text.value = f"MountingHole_{hole['diameter']}mm"
    fp.layer = BoardLayer.BL_F_Cu
    fp.definition.id.library, fp.definition.id.name = hole["footprintLibId"].split(":", 1)
    fp.attributes.exclude_from_bill_of_materials = True
    fp.attributes.exclude_from_position_files = True
    pad = Pad()
    pad.number = "1"
    pad.pad_type = PadType.PT_PTH if hole["plated"] else PadType.PT_NPTH
    stack = pad.padstack
    layers = [BoardLayer.BL_F_Mask, BoardLayer.BL_B_Mask]
    if hole["plated"]:
        layers.extend(COPPER_LAYERS)
    stack.layers = layers
    stack.drill.start_layer = BoardLayer.BL_F_Cu
    stack.drill.end_layer = BoardLayer.BL_B_Cu
    stack.drill.shape = DrillShape.DS_CIRCLE
    stack.drill.diameter = Vector2.from_xy(drill, drill)
    stack.copper_layers[0].shape = PadStackShape.PSS_CIRCLE
    stack.copper_layers[0].size = Vector2.from_xy(size, size)
    fp.definition.add_item(pad)
    fp.position = Vector2.from_xy(*center)
    with transaction(board, "Add mounting hole"):
        (created,) = board.create_items(fp)
        (actual,) = created.definition.pads
        if (
            not created.id.value
            or actual.pad_type != pad.pad_type
            or actual.position != fp.position
            or actual.padstack.drill.diameter != stack.drill.diameter
            or actual.padstack.copper_layers[0].size != stack.copper_layers[0].size
            or set(actual.padstack.layers) != set(layers)
        ):
            raise RuntimeError("KiCad returned a different mounting hole")
    return {
        "success": True,
        "message": "Added mounting hole",
        "mountingHole": hole,
        "hole": {
            "position": {"x": center[0] / MM, "y": center[1] / MM},
            "diameter": hole["diameter"],
        },
    }


def enabled_layer(board, name):
    layer = _lookup_board_layer(board, name)
    if layer not in board.get_enabled_layers():
        raise ValueError(f"Unknown or disabled layer: {name}")
    return layer


def _points(item):
    if isinstance(item, BoardPolygon):
        # KiCad anchors a polygon at the first vertex of its outer contour.
        if not item.polygons or not item.polygons[0].outline:
            return {}
        node = item.polygons[0].outline[0]
        return {"position": node.arc.start if node.has_arc else node.point}
    if isinstance(item, BoardCircle):
        return {
            "start": item.center,
            "end": item.radius_point,
            "center": item.center,
            "position": item.center,
        }
    if isinstance(item, (BoardRectangle, BoardTextBox)):
        start, end = item.top_left, item.bottom_right
    elif hasattr(item, "start") and hasattr(item, "end"):
        start, end = item.start, item.end
    elif hasattr(item, "position"):
        return {"position": item.position}
    else:
        return {}
    if isinstance(item, BoardArc):
        center = item.center()
        return {
            "start": start,
            "mid": item.mid,
            "end": end,
            "center": center,
            "position": center,
        }
    return {
        "start": start,
        "end": end,
        "position": start,
        "center": Vector2.from_xy((start.x + end.x) // 2, (start.y + end.y) // 2),
    }


def _payload(item, layer, box):
    result = {"uuid": item.id.value, "layer": layer, "type": type(item).__name__}
    if isinstance(item, BoardShape):
        result.update(
            type="PCB_SHAPE",
            shape=SHAPE_CODES[item.proto.shape.WhichOneof("geometry")],
            width=item.attributes.stroke.width / MM,
        )
    elif isinstance(item, (BoardText, BoardTextBox)):
        result.update(
            type="PCB_TEXT" if isinstance(item, BoardText) else "PCB_TEXTBOX", text=item.value
        )
    elif isinstance(item, Dimension):
        result.update(width=item.line_thickness / MM, text=item.text.value)
    for key, p in _points(item).items():
        if p is not None:
            result[key] = {"x": p.x / MM, "y": p.y / MM, "unit": "mm"}
    if box is not None:
        result["boundingBox"] = {
            "min_x": box.pos.x / MM,
            "min_y": box.pos.y / MM,
            "max_x": (box.pos.x + box.size.x) / MM,
            "max_y": (box.pos.y + box.size.y) / MM,
            "unit": "mm",
        }
    return result


def list_graphics(board, params):
    layer = enabled_layer(board, params["layer"]) if params.get("layer") else None
    items = [i for i in _drawings(board) if layer is None or i.layer == layer]
    names = {key: _layer_name(board, key) for key in {i.layer for i in items}}
    boxes = board.get_item_bounding_box(items) if items else []
    if len(boxes) != len(items):
        raise RuntimeError("KiCad returned incomplete graphic bounding boxes")
    graphics = [_payload(i, names[i.layer], box) for i, box in zip(items, boxes)]
    return {"success": True, "count": len(items), "graphics": graphics}


def _graphic(board, params):
    uuid = params.get("uuid")
    if not uuid:
        raise ValueError("uuid is required")
    for item in _drawings(board):
        if item.id.value == uuid:
            return item
    raise ValueError(f"Graphic not found: {uuid}")


def delete_graphic(board, params):
    item = _graphic(board, params)
    with transaction(board, "Delete graphic"):
        _delete(board, [item])
    return {"success": True, "uuid": item.id.value, "message": f"Deleted graphic {item.id.value}"}


def _edit(board, item, params):
    if not any(
        params.get(k) is not None
        for k in ("layer", "width", "text", "start", "end", "center", "position")
    ):
        raise ValueError("Specify a graphic property to update")
    scale = unit_scale(params.get("unit", "mm"))
    if params.get("layer") is not None:
        item.layer = enabled_layer(board, params["layer"])
    if params.get("width") is not None:
        width = nm(params["width"], scale)
        if width < 0:
            raise ValueError("Negative graphic width")
        if isinstance(item, BoardShape):
            item.attributes.stroke.width = width
        elif isinstance(item, Dimension):
            item.line_thickness = width
        else:
            raise ValueError("This graphic does not support width")
    if params.get("text") is not None:
        if isinstance(item, (BoardText, BoardTextBox)):
            item.value = params["text"]
        elif isinstance(item, Dimension):
            item.override_text = params["text"]
            item.override_text_enabled = True
        else:
            raise ValueError("This graphic does not support text")
    for key in ("start", "end", "center", "position"):
        if params.get(key) is None:
            continue
        target = Vector2.from_xy(*point_nm(params[key], scale))
        if isinstance(item, BoardCircle) and key in ("start", "center"):
            item.center = target
        elif isinstance(item, BoardCircle) and key == "end":
            item.radius_point = target
        elif key in ("start", "end") and isinstance(item, (BoardRectangle, BoardTextBox)):
            setattr(item, "top_left" if key == "start" else "bottom_right", target)
        elif key in ("start", "end") and hasattr(item, key):
            setattr(item, key, target)
        elif key == "position" and hasattr(item, "position"):
            item.position = target
        elif isinstance(item, BoardShape) and key in _points(item):
            item.move(target - _points(item)[key])
        else:
            raise ValueError(f"This graphic does not support {key}")
    if isinstance(item, BoardShape):
        points = _points(item)
        if "start" in points and points["start"] == points["end"]:
            raise ValueError("Degenerate graphic")
        if isinstance(item, BoardArc) and item.center() is None:
            raise ValueError("Degenerate arc")
        if isinstance(item, BoardRectangle) and (
            item.top_left.x >= item.bottom_right.x or item.top_left.y >= item.bottom_right.y
        ):
            raise ValueError("Invalid rectangle")


def update_graphic(board, params):
    original = _graphic(board, params)
    # clone() resets the UUID. Edit an independent copy of the full protobuf.
    item = type(original)(proto=original.proto)
    _edit(board, item, params)
    with transaction(board, "Update graphic"):
        (updated,) = board.update_items(item)
        if isinstance(item, Dimension) and isinstance(updated, Dimension):
            # KiCad regenerates the measured label and its placement. The
            # requested override and geometry live outside the rendered text.
            item.proto.text.CopyFrom(updated.proto.text)
        if updated.proto != item.proto:
            if (
                params.get("position") is not None
                and isinstance(updated, type(item))
                and _points(updated).get("position") != _points(item).get("position")
            ):
                raise RuntimeError(
                    f"KiCad did not apply the {type(item).__name__} position over IPC"
                )
            raise RuntimeError("KiCad returned a different graphic")
    actual = _graphic(board, params)
    if actual.proto != item.proto:
        raise RuntimeError("Graphic readback differs after commit, inspect the live board")
    return {
        "success": True,
        "message": f"Updated graphic {item.id.value}",
        "graphic": _payload(
            actual, _layer_name(board, actual.layer), board.get_item_bounding_box(actual)
        ),
    }
