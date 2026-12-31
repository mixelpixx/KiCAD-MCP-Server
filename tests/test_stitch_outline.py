"""Live stitching geometry using real kipy shapes and fill messages."""

from types import SimpleNamespace

import pytest

bt = pytest.importorskip("kipy.board_types")


def shape(cls, **points):
    item = cls()
    item.layer = bt.BoardLayer.BL_Edge_Cuts
    for name, xy in points.items():
        setattr(item, name, bt.Vector2.from_xy(*xy))
    return item


def board(*edges, zones=()):
    return SimpleNamespace(get_shapes=lambda: edges, get_zones=lambda: zones)


def test_footprint_segment_and_concave_contour():
    from commands.stitch_outline import outline

    points = [(0, 0), (100, 0), (100, 40), (40, 40), (40, 100), (0, 100), (0, 0)]
    edges = [shape(bt.BoardSegment, start=a, end=b) for a, b in zip(points, points[1:])]
    fp = SimpleNamespace(definition=SimpleNamespace(shapes=[edges.pop()]))
    silk = bt.BoardSegment()
    bounds, inside = outline(board(*edges, silk), [fp], 5)
    assert bounds == (0, 0, 100, 100)
    assert inside(5, 70) and not inside(4, 70)
    assert not inside(80, 80)
    assert inside(37, 36) and not inside(37, 37)


def test_circle_cutout_in_footprint_rectangle():
    from commands.stitch_outline import outline

    rect = shape(bt.BoardRectangle, top_left=(-50, -50), bottom_right=(50, 50))
    hole = shape(bt.BoardCircle, center=(0, 0), radius_point=(6, 8))
    fp = SimpleNamespace(definition=SimpleNamespace(shapes=[rect, hole]))
    bounds, inside = outline(board(), [fp], 5)
    assert bounds == (-50, -50, 50, 50)
    assert not inside(0, 0) and not inside(14, 0)
    assert inside(9, 12) and inside(-45, 10)
    assert not inside(46, 0)


@pytest.mark.parametrize("reverse", [True, False])
def test_major_arc_extrema_and_clearance(reverse):
    from commands.stitch_outline import outline

    a, b = (30, 40), (30, -40)
    if reverse:
        a, b = b, a
    arc = shape(bt.BoardArc, start=a, mid=(-50, 0), end=b)
    line = shape(bt.BoardSegment, start=a, end=b)
    bounds, inside = outline(board(line, arc), [], 5)
    assert bounds == (-50, -50, 30, 50)
    assert all(type(v) is int for v in bounds)
    assert inside(25, 0) and not inside(26, 0)
    assert inside(0, -45) and not inside(0, -46)
    assert inside(0, 40) and not inside(-45, 40)
    assert not inside(-55, 0)


def zone(name="GND"):
    item = bt.Zone()
    net = bt.Net()
    net.name = name
    item.net = net
    item.layers = [bt.BoardLayer.BL_B_Cu]
    item.proto.filled = True
    layer = item.proto.filled_polygons.add(layer=bt.BoardLayer.BL_B_Cu)
    poly = layer.shapes.polygons.add()
    for ring, points in [
        (poly.outline, [(0, 0), (100, 0), (0, 100)]),
        (poly.holes.add(), [(10, 10), (30, 10), (30, 30), (10, 30)]),
    ]:
        ring.closed = True
        for x, y in points:
            ring.nodes.add().point.CopyFrom(bt.Vector2.from_xy(x, y).proto)
    return item


def test_filled_uses_copper_not_box_and_unions_polygons():
    from commands.stitch_outline import filled

    item = zone()
    other = zone("VCC")
    other.proto.filled = False
    contains = filled(board(zones=[item, other]), "GND")
    assert contains(5, 20) and contains(40, 40)
    assert not contains(20, 20) and not contains(80, 80)
    assert not contains(-1, 10) and not contains(20, 10)
    extra = zone()
    extra.proto.filled_polygons[0].shapes.polygons[0].ClearField("holes")
    assert filled(board(zones=[item, extra]), "GND")(20, 20)


@pytest.mark.parametrize(
    "missing", ["zone", "filled", "filled_polygons", "nodes", "point", "closed", "layer"]
)
def test_unknown_fill_is_not_usable(missing):
    from commands.stitch_outline import filled

    item = zone()
    layer = item.proto.filled_polygons[0]
    ring = layer.shapes.polygons[0].outline
    if missing == "zone":
        item = zone("VCC")
    elif missing == "point":
        ring.nodes[0].ClearField("point")
    elif missing in ("closed", "nodes"):
        ring.ClearField(missing)
    elif missing == "layer":
        layer.ClearField("layer")
    else:
        item.proto.ClearField(missing)
    with pytest.raises(ValueError):
        filled(board(zones=[item]), "GND")


@pytest.mark.parametrize("gap", [1, 33, 904, 3500, 10000, 10001])
def test_small_unique_gap_only(gap):
    from commands.stitch_outline import outline

    points = [(gap, 0), (1000000, 0), (1000000, 1000000), (0, 1000000), (0, 0)]
    edges = [shape(bt.BoardSegment, start=a, end=b) for a, b in zip(points, points[1:])]
    if gap > 10000:
        with pytest.raises(ValueError, match="open"):
            outline(board(*edges), [], 500)
    else:
        _, inside = outline(board(*edges), [], 500)
        assert inside(500000, 500000) and not inside(2000, 100)


def test_rounded_rectangle_corners():
    from commands.stitch_outline import outline

    rect = shape(bt.BoardRectangle, top_left=(0, 0), bottom_right=(100, 100))
    rect.proto.shape.rectangle.corner_radius.value_nm = 20
    bounds, inside = outline(board(rect), [], 2)
    assert bounds == (0, 0, 100, 100)
    assert inside(50, 50) and inside(10, 10)
    for x in (3, 97):
        for y in (3, 97):
            assert not inside(x, y)


def test_reject_invalid_geometry_before_sampling():
    from commands.stitch_outline import outline

    segment = shape(bt.BoardSegment, start=(0, 0), end=(100, 100))
    points = [(0, 0), (100, 100), (0, 100), (100, 0), (0, 0)]
    bow = [shape(bt.BoardSegment, start=a, end=b) for a, b in zip(points, points[1:])]
    rect = shape(bt.BoardRectangle, top_left=(0, 0), bottom_right=(100, 100))
    circle = shape(bt.BoardCircle, center=(50, 50), radius_point=(50, 100))
    overlap = shape(bt.BoardCircle, center=(25, 50), radius_point=(25, 100))
    arc = shape(bt.BoardArc, start=(0, 0), mid=(50, 50), end=(100, 100))
    for items in [
        [],
        [segment],
        [shape(bt.BoardBezier)],
        [segment, arc],
        [segment, segment],
        bow,
        [circle, rect],
        [circle, overlap],
    ]:
        with pytest.raises(ValueError, match="Edge.Cuts"):
            outline(board(*items), [], 0)


def test_two_complementary_arcs_and_chord_ties():
    from commands.stitch_outline import outline

    a, b = (0, -50), (0, 50)
    arcs = [shape(bt.BoardArc, start=a, mid=(x, 0), end=b) for x in (-50, 50)]
    _, inside = outline(board(*arcs), [], 1)
    assert inside(0, 0) and inside(0, 49) and not inside(0, 50)


def test_missing_point_is_not_the_origin():
    from commands.stitch_outline import outline

    rect = shape(bt.BoardRectangle, bottom_right=(100, 100))
    with pytest.raises(ValueError, match="Edge.Cuts"):
        outline(board(rect), [], 0)


def test_circle_contact_away_from_artificial_start():
    from commands.stitch_outline import outline

    circle = shape(bt.BoardCircle, center=(0, 0), radius_point=(0, 50))
    other = shape(bt.BoardCircle, center=(100, 0), radius_point=(100, 50))
    with pytest.raises(ValueError, match="Edge.Cuts"):
        outline(board(circle, other), [], 0)


def test_fractured_fill_bridge_is_not_a_copper_gap():
    from commands.stitch_outline import filled

    item = zone()
    poly = item.proto.filled_polygons[0].shapes.polygons[0]
    poly.ClearField("holes")
    poly.outline.ClearField("nodes")
    for x, y in [
        (0, 0),
        (100, 0),
        (100, 100),
        (0, 100),
        (0, 10),
        (10, 10),
        (10, 30),
        (30, 30),
        (30, 10),
        (10, 10),
        (0, 10),
    ]:
        poly.outline.nodes.add().point.CopyFrom(bt.Vector2.from_xy(x, y).proto)
    contains = filled(board(zones=[item]), "GND")
    assert contains(5, 10) and not contains(20, 20)
