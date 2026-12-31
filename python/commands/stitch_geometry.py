"""Snapshot all-layer IPC obstacles for through-via stitching (integer nm)."""

import math
from collections import defaultdict


def _near_segment(x, y, ax, ay, bx, by, distance):
    # Twice the required distance avoids truncating odd diameters.
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    dot = (x - ax) * dx + (y - ay) * dy
    if dot <= 0:
        return 4 * ((x - ax) ** 2 + (y - ay) ** 2) < distance**2
    if dot >= length2:
        return 4 * ((x - bx) ** 2 + (y - by) ** 2) < distance**2
    return 4 * ((x - ax) * dy - (y - ay) * dx) ** 2 < distance**2 * length2


def _hole_size(stack, required):
    for field in (
        "secondary_drill",
        "tertiary_drill",
        "front_post_machining",
        "back_post_machining",
    ):
        if stack.proto.HasField(field):
            raise ValueError("Unsupported extra drill or post-machining")
    size = stack.drill.diameter
    if min(size.x, size.y) <= 0 and (required or size.x or size.y):
        raise ValueError("Missing or invalid drill dimensions")
    # The long axis encloses a rotated slot in any orientation.
    return max(size.x, size.y)


def _via_size(stack):
    from kipy.board_types import PadStackShape

    widths = []
    for layer in stack.copper_layers:
        if (
            layer.shape != PadStackShape.PSS_CIRCLE
            or layer.offset.x
            or layer.offset.y
            or layer.size.x != layer.size.y
            or layer.size.x <= 0
        ):
            raise ValueError("Unsupported via copper geometry")
        widths.append(layer.size.x)
    if not widths:
        raise ValueError("Missing via copper geometry")
    return max(widths)


def _forbids_vias(zone):
    if not zone.is_rule_area():
        return False
    if not hasattr(type(zone), "rule_area_settings"):
        raise ValueError("Via keepouts require kicad-python with Zone.rule_area_settings (0.9.3+)")
    if not zone.proto.HasField("rule_area_settings"):
        raise ValueError("Missing rule area settings")
    return zone.rule_area_settings.keepout_vias


def _keepouts(zones, radius, fp=None):
    # Use live vertices: IPC zone bounding boxes can lag unsaved moves.
    # Each outer box also covers any concavities and cutouts.
    for zone in zones:
        if not _forbids_vias(zone):
            continue
        polygons = zone.proto.outline.polygons
        if not polygons:
            raise ValueError("Missing via keepout outline")
        for polygon in polygons:
            nodes = polygon.outline.nodes
            if len(nodes) < 3 or not all(n.HasField("point") for n in nodes):
                raise ValueError("Unsupported via keepout outline")
            xs = [n.point.x_nm for n in nodes]
            ys = [n.point.y_nm for n in nodes]
            if fp is not None:
                # KiCad 11 returns footprint zone vertices in local coordinates.
                angle = fp.orientation.to_radians()
                c, s = math.cos(angle), math.sin(angle)
                points = list(zip(xs, ys))
                xs = [fp.position.x + round(x * c + y * s) for x, y in points]
                ys = [fp.position.y + round(y * c - x * s) for x, y in points]
            yield min(xs) - radius, min(ys) - radius, max(xs) + radius, max(ys) + radius


def _graphics(board, footprints, net_name):
    from kipy.board_types import BoardLayer, Field

    def copper(items):
        for item in items:
            if isinstance(item, Field) and not item.visible:
                continue
            if BoardLayer.BL_F_Cu <= item.layer <= BoardLayer.BL_B_Cu:
                if getattr(getattr(item, "net", None), "name", None) != net_name:
                    yield item

    yield from copper(board.get_shapes())
    yield from copper(board.get_text())
    for fp in footprints:
        yield from copper(fp.definition.shapes)
        yield from copper(fp.texts_and_fields)


def _index(boxes, circles, segments):
    # Index expanded obstacles, not just their centres. Bound memory for long
    # diagonals and board-sized graphics by testing those in every cell.
    step = 2_000_000
    cells = defaultdict(lambda: ([], [], []))
    large = ([], [], [])

    def add(kind, item, left, top, right, bottom):
        xs = range(left // step, right // step + 1)
        ys = range(top // step, bottom // step + 1)
        if len(xs) * len(ys) > 256:
            large[kind].append(item)
            return
        for i in xs:
            for j in ys:
                cells[i, j][kind].append(item)

    for box in boxes:
        add(0, box, *box)
    for circle in circles:
        x, y, limit = circle
        r = (math.isqrt(limit) + 1) // 2
        add(1, circle, x - r, y - r, x + r, y + r)
    for segment in segments:
        x, y, u, v, diameter = segment
        r = (diameter + 1) // 2
        add(2, segment, min(x, u) - r, min(y, v) - r, max(x, u) + r, max(y, v) + r)

    def hit(x, y, boxes, circles, segments):
        if any(left < x < right and top < y < bottom for left, top, right, bottom in boxes):
            return True
        if any(4 * ((x - cx) ** 2 + (y - cy) ** 2) < limit for cx, cy, limit in circles):
            return True
        return any(_near_segment(x, y, *segment) for segment in segments)

    def blocked(x, y):
        local = cells.get((x // step, y // step))
        return (local is not None and hit(x, y, *local)) or hit(x, y, *large)

    return blocked


def obstacles(board, footprints, net_name, radius, drill, clearance, hole_gap, hole_clearance=0):
    """Return blocked(x, y) for existing items; drill is the new hole diameter."""
    # Foreign copper must clear both the new annulus and the new drill.
    margin = max(radius + clearance, (drill + 1) // 2 + hole_clearance)
    # Conversely, the new annulus must clear every foreign drill.
    drill_margin = radius + hole_clearance
    segments = []
    bounded = list(_graphics(board, footprints, net_name))
    for track in board.get_tracks():
        if track.net.name == net_name:
            continue
        if track.width <= 0:
            raise ValueError("Invalid track width")
        if hasattr(track, "mid"):
            # KiCad includes the arc sweep and stroke, unlike the endpoint chord.
            bounded.append(track)
            continue
        start, end = track.start, track.end
        segments.append((start.x, start.y, end.x, end.y, 2 * margin + track.width))

    # Compare squared distances in doubled units for drills and copper alike.
    circles = []
    for via in board.get_vias():
        stack = via.padstack
        hole = _hole_size(stack, True)
        distance = drill + hole + 2 * hole_gap
        if via.net.name != net_name:
            distance = max(
                distance, 2 * margin + max(hole, _via_size(stack)), 2 * drill_margin + hole
            )
        circles.append((via.position.x, via.position.y, distance**2))

    if footprints:
        from kipy.board_types import PadType, Zone

    boxes = list(_keepouts(board.get_zones(), radius))
    footprint_zones = []
    for fp in footprints:
        for item in fp.definition.items:
            if isinstance(item, Zone) and _forbids_vias(item):
                boxes.extend(_keepouts([item], radius, fp))
                footprint_zones.append(item)
        for pad in fp.definition.pads:
            hole = _hole_size(
                pad.padstack, pad.pad_type not in (PadType.PT_SMD, PadType.PT_EDGE_CONNECTOR)
            )
            foreign = pad.net.name != net_name
            # Do not drill through solder lands even when DRC allows the net.
            if foreign or pad.pad_type in (PadType.PT_SMD, PadType.PT_EDGE_CONNECTOR):
                bounded.append(pad)
            if hole:
                distance = drill + hole + 2 * hole_gap
                if foreign:
                    distance = max(distance, 2 * max(margin, drill_margin) + hole)
                circles.append((pad.position.x, pad.position.y, distance**2))

    # Also retain KiCad's native board-space extent for flipped footprints.
    copper_count = len(bounded)
    bounded.extend(footprint_zones)
    if bounded:
        # kipy drops missing boxes from the batch response.
        bounds = board.get_item_bounding_box(bounded)
        if not bounds or len(bounds) != len(bounded):
            raise ValueError("Incomplete IPC obstacle bounds")
        for index, box in enumerate(bounds):
            if box is None or min(box.size.x, box.size.y) <= 0:
                raise ValueError("Invalid IPC obstacle bounds")
            x, y = box.pos.x, box.pos.y
            pad_by = margin if index < copper_count else radius
            boxes.append((x - pad_by, y - pad_by, x + box.size.x + pad_by, y + box.size.y + pad_by))

    return _index(boxes, circles, segments)
