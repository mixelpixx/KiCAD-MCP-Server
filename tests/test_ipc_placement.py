"""IPC contracts using kipy messages and a mock editor. No socket or SWIG."""

from unittest.mock import MagicMock

import pytest

pytest.importorskip("kipy")

from kicad_api.placement import _footprint, _outline, suggest_placement
from kipy.board_types import (
    BoardBezier,
    BoardRectangle,
    BoardSegment,
    BoardTextBox,
    Footprint3DModel,
    FootprintInstance,
    Net,
    Pad,
)
from kipy.geometry import Angle, Box2, Vector2
from kipy.proto.board.board_types_pb2 import BoardLayer

pytestmark = pytest.mark.unit


def xy(x, y):
    return Vector2.from_xy(round(x * 1e6), round(y * 1e6))


def rectangle(layer, a, b):
    rect = BoardRectangle()
    rect.layer = layer
    rect.top_left, rect.bottom_right = xy(*a), xy(*b)
    return rect


def footprint(ref, x, back=False):
    fp = FootprintInstance()
    fp.id.value = ref
    fp.layer = BoardLayer.BL_B_Cu if back else BoardLayer.BL_F_Cu
    fp.reference_field.text.value = ref
    fp.value_field.text.value = "1k"
    fp.position = xy(x, 10)
    fp.orientation = Angle.from_degrees(-90 if back else 90)
    layer = BoardLayer.BL_B_CrtYd if back else BoardLayer.BL_F_CrtYd
    fp.definition.add_item(rectangle(layer, (x + 1, 12), (x - 1, 8)))
    pad = Pad()
    pad.id.value = ref + "-1"
    pad.net = Net(name="/SIG")
    pad.position = xy(x + 0.5, 11 if back else 9)
    fp.definition.add_item(pad)
    model = Footprint3DModel()
    model.filename = "resistor.step"
    fp.definition.add_item(model)
    return fp


@pytest.fixture
def api(tmp_path):
    api = MagicMock()
    path = str(tmp_path / "test.kicad_pcb")
    api._board_file_path.return_value = api.get_open_board_path.return_value = path
    board = api._get_board.return_value
    board.get_shapes.return_value = [rectangle(BoardLayer.BL_Edge_Cuts, (5, 4), (65, 44))]
    board.get_footprints.return_value = [footprint("R1", 10), footprint("R2", 50, True)]
    board.update_items.side_effect = lambda items: items
    return api


def test_board_space_geometry_and_net_names(api):
    board = api._get_board()
    front, back = board.get_footprints()
    assert _outline(board, [front, back]) == (5, 4, 65, 44)
    assert _footprint(board, front).pads == (("/SIG", 10.5, 9),)
    assert _footprint(board, back).pads == (("/SIG", 50.5, 11),)
    assert _footprint(board, back).courtyard == (49, 8, 51, 12)
    segment = BoardSegment()
    segment.layer = BoardLayer.BL_B_CrtYd
    segment.start, segment.end = xy(48, 11), xy(47, 11)
    back.definition.add_item(segment)
    assert _footprint(board, back).courtyard == (47, 8, 51, 12)
    board.get_item_bounding_box.assert_not_called()


def test_real_item_box_only_when_no_courtyard(api):
    board = api._get_board()
    fp = board.get_footprints()[0]
    fp.definition.items = []
    board.get_item_bounding_box.return_value = Box2.from_xywh(1100000, 2000000, 3000000, 4000000)
    assert _footprint(board, fp).courtyard == (1.1, 2, 4.1, 6)
    board.get_item_bounding_box.return_value = None
    with pytest.raises(ValueError, match="geometry"):
        _footprint(board, fp)
    curve = BoardBezier()
    curve.layer = BoardLayer.BL_F_CrtYd
    fp.definition.add_item(curve)
    with pytest.raises(ValueError, match="courtyard"):
        _footprint(board, fp)


def test_missing_edges_require_explicit_outline(api):
    board = api._get_board()
    board.get_shapes.return_value = []
    with pytest.raises(ValueError, match="Edge.Cuts"):
        suggest_placement(api, {}, None)
    result = suggest_placement(api, {"board_outline": dict(x1=0, y1=0, x2=60, y2=40)}, None)
    assert result["success"] and not result["applied"]
    board.begin_commit.assert_not_called()


@pytest.mark.parametrize("target", ["session", "boardPath", "pcbPath", "live"])
def test_wrong_board_refused_before_read_or_commit(api, tmp_path, target):
    wrong = str(tmp_path / "other.kicad_pcb")
    if target == "live":
        api.get_open_board_path.return_value = wrong
    with pytest.raises(ValueError, match="board"):
        suggest_placement(
            api, {target: wrong, "apply": True}, wrong if target == "session" else None
        )
    api._get_board().begin_commit.assert_not_called()
    api._get_board().get_footprints.assert_not_called()


def test_dry_run_then_one_verified_commit(api):
    board = api._get_board()
    original = board.get_footprints()
    before = [f.proto.SerializeToString() for f in original]
    params = {"rotation_steps": [90]}
    preview = suggest_placement(api, params, None)
    assert preview["success"] and not preview["applied"]
    assert preview["score"]["hpwl_before_mm"] == 42
    board.begin_commit.assert_not_called()
    board.update_items.assert_not_called()

    def push(*_):
        board.get_footprints.return_value = board.update_items.call_args.args[0]

    board.push_commit.side_effect = push
    result = suggest_placement(api, dict(params, apply=True), None)
    assert result["success"] and result["applied"]
    assert result["proposals"] == preview["proposals"]
    assert [f.proto.SerializeToString() for f in original] == before
    assert [f.orientation.degrees for f in board.get_footprints()] == [180, 0]
    for fp in board.get_footprints():
        assert fp.definition.models[0].filename == "resistor.step"
        assert fp.definition.pads[0].net.name == "/SIG"
    board.begin_commit.assert_called_once()
    board.update_items.assert_called_once()
    board.push_commit.assert_called_once()
    board.drop_commit.assert_not_called()
    board.save.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [
        "begin",
        "update",
        "partial",
        "wrong",
        "push",
        "drop",
        "readback",
        "concurrent",
        "unsupported",
    ],
)
def test_failed_apply_is_explicit(api, failure):
    board = api._get_board()
    items = board.get_footprints()
    if failure == "begin":
        board.begin_commit.side_effect = RuntimeError("commit unavailable")
    elif failure in ("update", "drop"):
        board.update_items.side_effect = RuntimeError("update failed")
        if failure == "drop":
            board.drop_commit.side_effect = RuntimeError("drop failed")
    elif failure == "partial":
        board.update_items.side_effect = lambda items: items[:1]
    elif failure == "wrong":
        board.update_items.side_effect = lambda changes: items
    elif failure == "push":
        board.push_commit.side_effect = RuntimeError("push failed")
    elif failure == "concurrent":
        board.get_footprints.side_effect = [items, items[:1]]
    elif failure == "unsupported":
        items[0].definition.add_item(BoardTextBox())
    result = suggest_placement(api, {"apply": True}, None)
    assert not result["success"]
    if failure == "readback":
        assert "committed but readback failed" in result["errorDetails"]
    elif failure == "drop":
        assert "rollback failed" in result["errorDetails"]
    if failure in ("begin", "unsupported", "readback"):
        board.drop_commit.assert_not_called()
    else:
        board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    if failure not in ("push", "readback"):
        board.push_commit.assert_not_called()
    if failure in ("concurrent", "unsupported"):
        board.update_items.assert_not_called()
    board.save.assert_not_called()


def test_missing_commit_support_cannot_mutate(api):
    board = api._get_board()
    board.drop_commit = None
    result = suggest_placement(api, {"apply": True}, None)
    assert not result["success"] and "drop_commit" in result["errorDetails"]
    board.begin_commit.assert_not_called()
    board.update_items.assert_not_called()


def test_duplicate_reference_cannot_mutate(api):
    board = api._get_board()
    board.get_footprints()[1].reference_field.text.value = "R1"
    result = suggest_placement(api, {"apply": True, "refs": ["R1"]}, None)
    assert not result["success"] and "Duplicate" in result["errorDetails"]
    board.begin_commit.assert_not_called()


@pytest.mark.parametrize("ref", ["REF**", ""])
def test_parts_without_a_unique_reference_stay_in_place(api, ref):
    board = api._get_board()
    extra = [footprint("a", 20), footprint("b", 30)]
    for fp in extra:
        fp.reference_field.text.value = ref
    items = board.get_footprints() + extra
    after = {}

    def update(changes):
        after.update({fp.id.value: fp for fp in changes})
        return changes

    board.update_items.side_effect = update
    board.push_commit.side_effect = lambda *_: setattr(
        board.get_footprints, "return_value", [after.get(fp.id.value, fp) for fp in items]
    )
    board.get_footprints.return_value = items
    result = suggest_placement(api, {"apply": True}, None)
    assert result["success"] and result["applied"], result
    assert set(result["proposals"]) == set(after) == {"R1", "R2"}


def test_board_switch_during_solve_cannot_mutate(api):
    api.get_open_board_path.side_effect = [api._board_file_path(), None]
    result = suggest_placement(api, {"apply": True}, None)
    assert not result["success"] and "board" in result["errorDetails"]
    api._get_board().begin_commit.assert_not_called()
