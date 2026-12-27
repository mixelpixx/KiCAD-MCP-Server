"""Real kipy objects with a mock board and commit boundary."""

from unittest.mock import MagicMock

import pytest
from kicad_api.ipc_backend import IPCBoardAPI
from kicad_interface import KiCADInterface
from kipy.board_types import BoardLayer, Net

pytestmark = pytest.mark.unit


@pytest.fixture
def pair():
    board = MagicMock()
    board.get_enabled_layers.return_value = [BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu]
    board.get_layer_by_name.return_value = BoardLayer.BL_UNDEFINED
    dp, dn = Net(), Net()
    dp.name, dn.name = "DP", "DN"
    board.get_nets.return_value = [dp, dn]

    def create(items):
        for i, item in enumerate(items):
            item.id.value = str(i)
        board.get_items_by_id.return_value = list(reversed(items))
        return items

    board.create_items.side_effect = create
    client = MagicMock()
    client.get_board.return_value = board
    iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = IPCBoardAPI(client, MagicMock())
    params = dict(
        positiveNet="DP", negativeNet="DN", startPos=dict(x=0, y=0), endPos=dict(x=5, y=0)
    )
    return iface, board, params


@pytest.mark.parametrize("dx,dy", [(5, 0), (0, 5), (-3, 4), (1, 1)])
def test_pair_geometry(pair, dx, dy):
    iface, board, params = pair
    params.update(endPos=dict(x=dx, y=dy), width=0.2, gap=0.15, layer="B.Cu")
    result = iface._ipc_route_differential_pair(params)
    length = (dx**2 + dy**2) ** 0.5
    assert result == dict(
        success=True,
        message="Added differential pair traces",
        diffPair=dict(
            posNet="DP",
            negNet="DN",
            width=0.2,
            gap=0.15,
            layer="B.Cu",
            length=pytest.approx(length),
        ),
    )
    board.begin_commit.assert_called_once_with()
    board.push_commit.assert_called_once_with(
        board.begin_commit.return_value, "Added differential pair traces"
    )
    board.drop_commit.assert_not_called()
    board.create_items.assert_called_once()
    pos, neg = board.create_items.call_args.args[0]
    assert (pos.net.name, neg.net.name) == ("DP", "DN")
    for t in (pos, neg):
        assert t.layer == BoardLayer.BL_B_Cu and t.width == 200000
        assert (t.end.x - t.start.x, t.end.y - t.start.y) == (dx * 1000000, dy * 1000000)
        assert (t.start.x * dx + t.start.y * dy) / length == pytest.approx(0, abs=1)
    separation = ((pos.start.y - neg.start.y) * dx - (pos.start.x - neg.start.x) * dy) / length
    assert separation - pos.width == pytest.approx(150000, abs=1.5)
    assert (pos.start.x, pos.start.y) == (-neg.start.x, -neg.start.y)


def test_legacy_defaults_and_units(pair):
    iface, board, _ = pair
    result = iface._ipc_route_differential_pair(
        dict(
            netPos="DP",
            netNeg="DN",
            startPos=dict(x=1, y=0, unit="inch"),
            endPos=dict(x=2000, y=0, unit="mil"),
        )
    )
    assert result["diffPair"] == dict(
        posNet="DP", negNet="DN", layer="F.Cu", gap=0.2, width=0.25, length=25.4
    )
    pos, neg = board.create_items.call_args.args[0]
    assert (pos.start.x, pos.end.x) == (25400000, 50800000)
    assert (pos.start.y, neg.start.y) == (225000, -225000)


@pytest.mark.parametrize(
    "invalid",
    [
        dict(positiveNet=""),
        dict(negativeNet="unknown"),
        dict(negativeNet="DP"),
        dict(positiveNet=42),
        dict(layer="F.SilkS"),
        dict(layer="In1.Cu"),
        dict(layer="unknown"),
        dict(width=0),
        dict(width=-1),
        dict(width=float("nan")),
        dict(width=True),
        dict(gap=0),
        dict(gap=-1),
        dict(gap=float("inf")),
        dict(gap="0.2"),
        dict(startPos=None),
        dict(endPos=dict(x=0, y=0)),
        dict(startPos=dict(x=1)),
        dict(endPos=dict(x=1, y=2, unit="cm")),
        dict(endPos=dict(x=1, y=float("nan"))),
    ],
)
def test_invalid_pair_never_begins_commit(pair, invalid):
    iface, board, params = pair
    result = iface._ipc_route_differential_pair({**params, **invalid})
    assert not result["success"] and result["errorDetails"]
    board.begin_commit.assert_not_called()
    board.create_items.assert_not_called()


@pytest.mark.parametrize("failure", ["partial", "create", "push", "net", "endpoint"])
def test_rollback(pair, failure):
    iface, board, params = pair
    if failure == "partial":
        board.create_items.side_effect = lambda tracks: tracks[:1]
    elif failure == "net":
        board.create_items.side_effect = lambda tracks: [tracks[0], tracks[0]]
    elif failure == "endpoint":

        def wrap_endpoint(tracks):
            tracks[1].end = tracks[0].start
            return tracks

        board.create_items.side_effect = wrap_endpoint
    elif failure == "create":
        board.create_items.side_effect = RuntimeError("creation failed")
    else:
        board.push_commit.side_effect = RuntimeError("push failed")
    result = iface._ipc_route_differential_pair(params)
    assert not result["success"]
    board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    if failure != "push":
        board.push_commit.assert_not_called()


def test_pad_endpoint_and_net_alias_precedence(pair):
    iface, board, params = pair
    fp = MagicMock()
    fp.reference_field.text.value = "J1"
    pad = MagicMock()
    pad.number = "2"
    pad.position.x, pad.position.y = 1000000, 0
    fp.definition.pads = [pad]
    board.get_footprints.return_value = [fp]
    params.update(startPos={"componentRef": "J1", "pad": 2}, netPos="old", netNeg="old")
    result = iface._ipc_route_differential_pair(params)
    assert result["diffPair"]["length"] == 4
    assert board.create_items.call_args.args[0][0].start.x == 1000000


def test_cannot_verify_enabled_layers(pair):
    iface, board, params = pair
    board.get_enabled_layers.side_effect = RuntimeError("layers unavailable")
    result = iface._ipc_route_differential_pair(params)
    assert not result["success"]
    board.begin_commit.assert_not_called()


@pytest.mark.parametrize("x,y", [(2200, 0), (-2200, 0), (0, 2200), (0, -2200)])
def test_out_of_range_endpoint(pair, x, y):
    iface, board, params = pair
    params.update(startPos=dict(x=-100, y=0), endPos=dict(x=x, y=y))
    result = iface._ipc_route_differential_pair(params)
    assert not result["success"] and "range" in result["errorDetails"]
    board.begin_commit.assert_not_called()


@pytest.mark.parametrize("sign", [1, -1])
def test_offset_at_coordinate_limit(pair, sign):
    iface, board, params = pair
    # The default offset is 225000 nm. Only one track is out of range.
    for extra in (1, 0):
        y = sign * (2_147_483_647 - 225000 + extra) / 1_000_000
        params.update(startPos=dict(x=0, y=y), endPos=dict(x=1, y=y))
        result = iface._ipc_route_differential_pair(params)
        if extra:
            assert not result["success"] and "range" in result["errorDetails"]
            board.begin_commit.assert_not_called()
        else:
            assert result["success"], result


def test_warn_if_kicad_reassigns_a_net_at_commit(pair):
    iface, board, params = pair

    def reassign(*args):
        net = Net()
        net.name = "GND"
        board.get_items_by_id.return_value[0].net = net

    board.push_commit.side_effect = reassign
    result = iface._ipc_route_differential_pair(params)
    assert result["success"]
    assert "DN" in result["warnings"][0] and "GND" in result["warnings"][0]
    board.drop_commit.assert_not_called()


def test_failed_readback_does_not_report_a_failed_write(pair):
    iface, board, params = pair
    board.get_items_by_id.side_effect = RuntimeError("busy")
    result = iface._ipc_route_differential_pair(params)
    assert result["success"] and result["warnings"]
    board.push_commit.assert_called_once()
    board.drop_commit.assert_not_called()
