"""Footprint child updates, without a running editor."""

from copy import deepcopy
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.unit


@pytest.fixture
def live(tmp_path):
    from kicad_interface import KiCADInterface

    types = pytest.importorskip("kipy.board_types")
    if not hasattr(types.FootprintInstance, "texts_and_fields"):
        pytest.skip("requires kipy footprint fields")
    from kipy.board import UpdateItemsResponse
    from kipy.proto.common.commands.editor_commands_pb2 import ItemStatusCode

    iface = KiCADInterface.__new__(KiCADInterface)
    path = tmp_path / "test.kicad_pcb"
    path.write_bytes(b"saved")
    iface.board = None
    iface.use_ipc = True
    iface.session_backend = "ipc"
    iface.session_board_path = str(path)
    iface._try_enable_ipc_backend = MagicMock()
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.get_open_board_path.return_value = str(path)
    iface.ipc_board_api = MagicMock()
    board = iface.ipc_board_api._kicad.get_board.return_value
    doc = pytest.importorskip("kipy.proto.common.types").DocumentSpecifier()
    doc.project.path = str(tmp_path)
    doc.board_filename = path.name
    board.document = doc
    iface.command_routes = {"move_footprint_text": MagicMock(return_value={"success": True})}
    fp = types.FootprintInstance()
    fp.id.value = "footprint"
    for key, value in [("reference", "R1"), ("value", "10k")]:
        f = getattr(fp, key + "_field")
        f.text.id.value = key
        f.text.value = value
        f.text.attributes.angle = 90
        f.visible = True
        f.layer = types.BoardLayer.BL_F_SilkS
    board.get_footprints.return_value = [fp]
    board.get_items_by_id.return_value = [fp]
    board.get_enabled_layers.return_value = [types.BoardLayer.BL_F_SilkS, types.BoardLayer.BL_F_Fab]
    board.get_layer_by_name.return_value = types.BoardLayer.BL_F_Fab
    board.get_layer_name.return_value = "F.Fab"

    def send(command, response):
        assert response is UpdateItemsResponse and command.header.document == doc
        assert command.header.container.value == fp.id.value and len(command.items) == 1
        board.pending = types.Field()
        assert command.items[0].Unpack(board.pending.proto)
        reply = response()
        item = reply.updated_items.add()
        item.status.code = ItemStatusCode.ISC_OK
        item.item.CopyFrom(command.items[0])
        return reply

    def apply(*args):
        target = getattr(fp, board.pending.text.id.value + "_field")
        target.proto.CopyFrom(board.pending.proto)

    board._kicad.send.side_effect = send
    board.push_commit.side_effect = apply
    yield iface, board, fp
    board.update_items.assert_not_called()
    board.save.assert_not_called()
    iface.command_routes["move_footprint_text"].assert_not_called()
    assert path.read_bytes() == b"saved"


def test_changed_field_is_not_overwritten(live):
    _, board, fp = live
    changed = deepcopy(fp)
    changed.reference_field.text.attributes.bold = True
    board.get_items_by_id.return_value = [changed]
    result = call(live, visible=False)
    assert not result["success"]
    board.begin_commit.assert_not_called()


def call(live, **params):
    return live[0].handle_command("move_footprint_text", {"ref": "R1", **params})


@pytest.mark.parametrize("field", ["ref", "Value", "val"])
@pytest.mark.parametrize("unit,x", [("mm", 25.4), ("inch", 1), ("mil", 1000)])
def test_field_only(live, field, unit, x):
    _, board, fp = live
    result = call(live, field=field, x=x, y=-x, unit=unit, layer="F.Fab", visible=False)
    assert result["success"] and result["_realtime"], result
    assert result["text"]["position"] == {"x": 25.4, "y": -25.4, "unit": "mm"}
    assert result["text"]["layer"] == "F.Fab"
    assert not board.pending.visible and board.pending.text.attributes.angle == 90
    assert board.pending.text.value == ("R1" if field == "ref" else "10k")
    board.push_commit.assert_called_once()
    board.drop_commit.assert_not_called()


@pytest.mark.parametrize(
    "invalid",
    [
        dict(x=1),
        dict(y=1),
        dict(x=1, y=2, unit="cm"),
        dict(x=3000, y=0),
        dict(x=float("inf"), y=1),
        dict(x=0, y=float("nan")),
        dict(rotation=30, x=1, y=2),
        dict(visible="false"),
        dict(field="Other"),
        dict(reference="U2"),
        dict(boardPath="other"),
        dict(pcbPath="other"),
    ],
)
def test_invalid(live, invalid):
    assert not call(live, **invalid)["success"]
    live[1].begin_commit.assert_not_called()


@pytest.mark.parametrize(
    "mode", ["duplicate", "disabled", "switch", "other", "offline", "missing_api"]
)
def test_refuses_uncertain_target(live, mode):
    iface, board, fp = live
    if mode == "duplicate":
        board.get_footprints.return_value.append(deepcopy(fp))
    if mode == "disabled":
        board.get_enabled_layers.return_value = []
    if mode == "switch":
        iface.ipc_backend.get_open_board_path.side_effect = [iface.session_board_path, "other"]
    if mode == "other":
        board.document.board_filename = "other.kicad_pcb"
    if mode == "offline":
        board.get_footprints.side_effect = TimeoutError()
    if mode == "missing_api":
        iface.session_backend = None
        iface.ipc_board_api = None
    assert not call(live, layer="F.Fab")["success"]
    board.begin_commit.assert_not_called()


@pytest.mark.parametrize("mode", ["timeout", "empty", "rejected", "clamped"])
def test_drop(live, mode):
    _, board, fp = live
    original = board._kicad.send.side_effect

    def send(*args):
        if mode == "timeout":
            raise TimeoutError()
        reply = original(*args)
        if mode == "empty":
            reply.ClearField("updated_items")
        if mode == "rejected":
            reply.updated_items[0].status.code = 0
        if mode == "clamped":
            reply.updated_items[0].item.Pack(fp.reference_field.proto)
        return reply

    board._kicad.send.side_effect = send
    result = call(live, visible=False)
    assert not result["success"] and result["committed"] is False, result
    board.drop_commit.assert_called_once()
    board.push_commit.assert_not_called()
    assert fp.reference_field.visible


@pytest.mark.parametrize("mode", ["lost", "unreadable", "unsent"])
def test_failed_push_never_infers_commit_from_visible_text(live, mode):
    _, board, fp = live
    send = board._kicad.send.side_effect

    def update(*args):
        reply = send(*args)
        # UpdateItems can expose the new text before EndCommit reaches KiCad.
        fp.reference_field.proto.CopyFrom(board.pending.proto)
        return reply

    def drop(commit):
        if mode == "lost":
            raise RuntimeError("commit already closed")
        if mode == "unreadable":
            raise TimeoutError("offline")
        fp.reference_field.visible = True

    board._kicad.send.side_effect = update
    board.push_commit.side_effect = TimeoutError("lost reply")
    board.drop_commit.side_effect = drop
    result = call(live, visible=False)
    assert not result["success"], result
    board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    if mode == "unsent":
        assert result["committed"] is False and fp.reference_field.visible
    else:
        assert result["committed"] is None and "Inspect" in result["message"]


def test_confirmed_push_with_failed_readback_never_rolls_back(live):
    _, board, fp = live
    board.get_items_by_id.side_effect = [[fp], TimeoutError("offline")]
    result = call(live, visible=False)
    assert not result["success"] and result["committed"] is True
    board.drop_commit.assert_not_called()
