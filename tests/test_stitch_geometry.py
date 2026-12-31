"""Stitching collision predicates use board coordinates in nanometres."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from commands.stitch_geometry import obstacles

pytestmark = pytest.mark.unit


def board(tracks=(), vias=(), zones=(), boxes=()):
    return SimpleNamespace(
        get_tracks=lambda: tracks,
        get_vias=lambda: vias,
        get_zones=lambda: zones,
        get_item_bounding_box=Mock(return_value=boxes),
        get_shapes=Mock(return_value=[]),
        get_text=Mock(return_value=[]),
    )


def blocked_by(b, footprints=()):
    return obstacles(b, footprints, "GND", radius=100, drill=61, clearance=25, hole_gap=15)


def point(x, y):
    return SimpleNamespace(x=x, y=y)


def box(x, y, w, h):
    return SimpleNamespace(pos=point(x, y), size=point(w, h))


def test_hole_to_foreign_copper_both_directions():
    bt = pytest.importorskip("kipy.board_types")
    track = SimpleNamespace(
        start=point(-1000000, 0),
        end=point(1000000, 0),
        width=200000,
        net=SimpleNamespace(name="CLK"),
    )
    args = ([], "GND", 300000, 300000, 200000, 250000, 500000)
    blocked = obstacles(board([track]), *args)
    assert blocked(0, 610000) and not blocked(0, 750000)
    via = bt.Via()
    via.diameter = 800000
    via.padstack.proto.copper_layers[0].shape = bt.PadStackShape.PSS_CIRCLE
    via.drill_diameter = 600000
    blocked = obstacles(board(vias=[via]), *args)
    assert blocked(1099999, 0) and not blocked(1100000, 0)
    pad = bt.Pad()
    pad.pad_type = bt.PadType.PT_PTH
    pad.padstack.drill.diameter = bt.Vector2.from_xy(600000, 600000)
    fp = bt.FootprintInstance()
    fp.definition.add_item(pad)
    blocked = obstacles(board(boxes=[box(-400000, -400000, 800000, 800000)]), [fp], *args[1:])
    assert blocked(1099999, 0) and not blocked(1100000, 0)


def test_track_clearance_and_same_net():
    track = SimpleNamespace(
        start=point(-1000, -1000), end=point(1000, 1000), width=51, net=SimpleNamespace(name="CLK")
    )
    blocked = blocked_by(board([track]))
    assert blocked(0, 212) and not blocked(0, 213)
    assert blocked(1150, 1000) and not blocked(1151, 1000)
    track.net.name = "GND"
    assert not blocked_by(board([track]))(0, 0)


def test_arc_uses_full_ipc_bounds_and_missing_bounds_abort():
    bt = pytest.importorskip("kipy.board_types")
    arc = bt.ArcTrack()
    arc.start = bt.Vector2.from_xy(-1000, 0)
    arc.mid = bt.Vector2.from_xy(0, 1000)
    arc.end = bt.Vector2.from_xy(1000, 0)
    arc.width = 100
    b = board([arc], boxes=[box(-1050, -50, 2100, 1100)])
    blocked = blocked_by(b)
    assert blocked(0, 1174) and not blocked(0, 1176)
    with pytest.raises(ValueError, match="bounds"):
        blocked_by(board([arc]))


def test_drills_from_both_nets_and_widest_via_layer():
    bt = pytest.importorskip("kipy.board_types")
    via = bt.Via()
    net = bt.Net()
    net.name = "GND"
    via.net = net
    via.drill_diameter = 101
    via.padstack.proto.ClearField("copper_layers")
    for diameter in (200, 400):
        layer = via.padstack.proto.copper_layers.add()
        layer.shape = bt.PadStackShape.PSS_CIRCLE
        layer.size.CopyFrom(bt.Vector2.from_xy(diameter, diameter).proto)
    b = board(vias=[via])
    blocked = blocked_by(b)
    assert blocked(95, 0) and not blocked(96, 0)
    net.name = "CLK"
    via.net = net
    blocked = blocked_by(b)
    assert blocked(324, 0) and not blocked(325, 0)
    via.drill_diameter = 0
    with pytest.raises(ValueError, match="drill"):
        blocked_by(b)


def test_pad_batch_bounds_and_same_net_slot():
    bt = pytest.importorskip("kipy.board_types")
    fp = bt.FootprintInstance()
    slot = bt.Pad()
    slot.pad_type = bt.PadType.PT_PTH
    slot.padstack.drill.diameter = bt.Vector2.from_xy(100, 300)
    net = bt.Net()
    net.name = "GND"
    slot.net = net
    fp.definition.add_item(slot)
    for _ in range(2):
        pad = bt.Pad()
        pad.pad_type = bt.PadType.PT_SMD
        fp.definition.add_item(pad)
    b = board(boxes=[box(1000, 1000, 300, 200), box(-5000, 0, 100, 100)])
    blocked = blocked_by(b, [fp])
    assert blocked(195, 0) and not blocked(196, 0)
    assert blocked(1400, 1200) and blocked(-5000, 0)
    b.get_item_bounding_box.assert_called_once()
    with pytest.raises(ValueError, match="bounds"):
        blocked_by(board(boxes=[box(1, 1, 1, 1)]), [fp])
    slot.padstack.drill.diameter = bt.Vector2.from_xy(0, 0)
    with pytest.raises(ValueError, match="drill"):
        blocked_by(b, [fp])


def test_board_and_footprint_keepouts_cover_every_outline_and_via_rim():
    bt = pytest.importorskip("kipy.board_types")
    if not hasattr(bt.Zone, "rule_area_settings"):
        pytest.skip("needs kicad-python with rule area settings")

    def rule(*offsets):
        zone = bt.Zone()
        zone.type = bt.ZoneType.ZT_RULE_AREA
        zone.rule_area_settings.keepout_vias = True
        for offset in offsets:
            chain = zone.proto.outline.polygons.add().outline
            for x, y in [(0, 0), (500, 0), (500, 500), (0, 500)]:
                pt = chain.nodes.add().point
                pt.x_nm = x + offset
                pt.y_nm = y
        return zone

    fp = bt.FootprintInstance()
    fp.position = bt.Vector2.from_xy(10000, 0)
    fp.definition.add_item(rule(2000, 4000))
    allowed = rule(6000)
    allowed.rule_area_settings.keepout_vias = False
    # Footprint vertices are local; KiCad supplies the board-space box.
    blocked = blocked_by(
        board(zones=[rule(0), allowed, bt.Zone()], boxes=[box(12000, 0, 500, 500)]), [fp]
    )
    assert blocked(-99, 250) and not blocked(-101, 250)
    assert blocked(12250, 250) and blocked(14250, 250)
    assert not blocked(2250, 250)
    assert not blocked(6250, 250)
    with pytest.raises(ValueError, match="keepout"):
        blocked_by(board(zones=[rule()]))
    curved = rule(0)
    curved.proto.outline.polygons[0].outline.nodes.add().arc.SetInParent()
    with pytest.raises(ValueError, match="keepout"):
        blocked_by(board(zones=[curved]))


def test_unsupported_secondary_drill_is_not_ignored():
    bt = pytest.importorskip("kipy.board_types")
    via = bt.Via()
    via.drill_diameter = 50
    via.padstack.proto.secondary_drill.SetInParent()
    with pytest.raises(ValueError, match="extra drill"):
        blocked_by(board(vias=[via]))


def test_missing_rule_area_settings_are_not_permission():
    bt = pytest.importorskip("kipy.board_types")
    zone = bt.Zone()
    zone.type = bt.ZoneType.ZT_RULE_AREA
    with pytest.raises(ValueError, match="settings"):
        blocked_by(board(zones=[zone]))
