"""Exercise live PCB group creation through the dispatcher."""

from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.unit
PARAMS = {"references": ["R2", "R1", "R2"], "groupName": "Input filter"}


@pytest.fixture
def live(tmp_path):
    from kicad_interface import KiCADInterface

    types = pytest.importorskip("kipy.board_types")
    if not hasattr(types, "Group"):
        pytest.skip("PCB groups require kicad-python 0.7+")
    path = tmp_path / "test.kicad_pcb"
    path.write_bytes(b"saved")
    iface = KiCADInterface.__new__(KiCADInterface)
    iface.board = None
    iface.use_ipc = True
    iface.session_backend = "ipc"
    iface.session_board_path = str(path)
    iface._try_enable_ipc_backend = MagicMock()
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.get_open_board_path.return_value = str(path)
    iface.ipc_board_api = MagicMock()
    board = iface.ipc_board_api._kicad.get_board.return_value
    board.document = NS(project=NS(path=str(tmp_path)), board_filename=path.name)
    iface.command_routes = {"group_components": MagicMock(return_value={"success": True})}
    footprints = []
    for i, ref in enumerate(["R1", "R2", "C1"]):
        fp = types.FootprintInstance()
        fp.proto.id.value = f"id{i}"
        fp.reference_field.text.value = ref
        footprints.append(fp)
    board.get_footprints.return_value = footprints
    board.get_items.return_value = []

    def create(items):
        (group,) = items
        group.proto.id.value = "new"
        board.pending = group
        return [group]

    def push(*args):
        board.get_items.return_value.append(board.pending)

    board.create_items.side_effect = create
    board.push_commit.side_effect = push
    yield iface, board
    assert path.read_bytes() == b"saved"
    board.save.assert_not_called()
    board.update_items.assert_not_called()
    iface.command_routes["group_components"].assert_not_called()


def test_missing_api_never_edits_open_board(live):
    iface, board = live
    iface.session_backend = None
    iface.ipc_board_api = None
    result = iface.handle_command("group_components", PARAMS)
    assert not result["success"]
    board.begin_commit.assert_not_called()


def test_group(live):
    iface, board = live
    result = iface.handle_command("group_components", PARAMS)
    assert result["success"] and result["_realtime"] and result["committed"], result
    assert result["references"] == ["R2", "R1"] and result["uuid"] == "new"
    assert board.pending.name == result["groupName"] == "Input filter"
    assert {i.value for i in board.pending.proto.items} == {"id0", "id1"}
    board.begin_commit.assert_called_once()
    board.push_commit.assert_called_once()
    board.drop_commit.assert_not_called()
    rejected = iface.handle_command(
        "group_components", dict(references=["R1", "C1"], groupName="Other")
    )
    assert not rejected["success"] and "Input filter" in rejected["message"]
    board.create_items.assert_called_once()


@pytest.mark.parametrize(
    "mode",
    [
        "missing",
        "ambiguous",
        "unnamed",
        "wrong_board",
        "switch",
        "boardPath",
        "pcbPath",
        "empty",
        "blank",
        "read",
        "no_id",
    ],
)
def test_refuse_before_commit(live, mode):
    iface, board = live
    params = PARAMS.copy()
    fps = board.get_footprints.return_value
    if mode == "missing":
        params["references"] = ["R1", "U1", "R7"]
    elif mode == "ambiguous":
        fps[2].reference_field.text.value = "R1"
    elif mode == "unnamed":
        from kipy.board_types import Group

        group = Group()
        group.proto.id.value = "old-group"
        group.items = [fps[1]]
        board.get_items.return_value = [group]
    elif mode == "wrong_board":
        board.document.board_filename = "other.kicad_pcb"
    elif mode == "switch":
        iface.ipc_backend.get_open_board_path.side_effect = [
            iface.session_board_path,
            "other.kicad_pcb",
        ]
    elif mode in ("boardPath", "pcbPath"):
        params[mode] = "other.kicad_pcb"
    elif mode == "empty":
        params["references"] = []
    elif mode == "blank":
        params["groupName"] = "  "
    elif mode == "read":
        board.get_items.side_effect = TimeoutError("busy")
    else:
        fps[0].proto.id.value = ""
    result = iface.handle_command("group_components", params)
    assert not result["success"], result
    if mode == "missing":
        assert result["missing"] == ["U1", "R7"]
    if mode == "unnamed":
        assert "old-group" in result["message"]
    board.begin_commit.assert_not_called()
    board.create_items.assert_not_called()


@pytest.mark.parametrize("mode", ["empty", "partial", "exception", "rollback"])
def test_bad_create_drops_commit(live, mode):
    iface, board = live

    def create(items):
        if mode == "empty":
            return []
        if mode == "partial":
            group = items[0]
            group.proto.id.value = "partial"
            del group.proto.items[-1]
            return [group]
        raise TimeoutError("create failed")

    board.create_items.side_effect = create
    if mode == "rollback":
        board.drop_commit.side_effect = TimeoutError("rollback failed")
    result = iface.handle_command("group_components", PARAMS)
    assert not result["success"]
    board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    board.push_commit.assert_not_called()
    if mode == "rollback":
        assert result["committed"] is None


@pytest.mark.parametrize("mode", ["lost", "unsent", "busy", "wrong_members"])
def test_commit_readback(live, mode):
    iface, board = live

    def push(*args):
        if mode == "busy":
            board.get_items.side_effect = TimeoutError("offline")
        elif mode != "unsent":
            group = board.pending
            if mode == "wrong_members":
                del group.proto.items[-1]
            board.get_items.return_value.append(group)
        if mode != "wrong_members":
            raise TimeoutError("lost reply")

    board.push_commit.side_effect = push
    result = iface.handle_command("group_components", PARAMS)
    assert result["success"] == (mode == "lost"), result
    if mode == "unsent":
        assert result["committed"] is False
        board.drop_commit.assert_called_once()
    else:
        board.drop_commit.assert_not_called()
        assert result["committed"] is (None if mode == "busy" else True)
