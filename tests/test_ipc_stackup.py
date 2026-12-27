"""Read the live stackup without touching the original board."""

import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from kicad_api.ipc_backend import IPCBoardAPI


@pytest.fixture
def iface(monkeypatch):
    from kicad_interface import KiCADInterface

    obj = KiCADInterface.__new__(KiCADInterface)
    obj.ipc_backend = MagicMock()
    obj.ipc_backend.get_open_board_path.return_value = "/board.kicad_pcb"
    obj.ipc_board_api = IPCBoardAPI(None, lambda *_: None)
    board = MagicMock()
    board.document = NS(project=NS(path="/"), board_filename="board.kicad_pcb")
    obj.ipc_board_api._board = board
    board._kicad = NS(_socket_path="ipc://active", _kicad_token="session", _timeout_ms=2000)
    board.snapshot_client = MagicMock()
    board.snapshot_board = MagicMock(return_value=board)
    monkeypatch.setitem(sys.modules, "kipy.board", NS(Board=board.snapshot_board))
    monkeypatch.setitem(sys.modules, "kipy.client", NS(KiCadClient=board.snapshot_client))
    obj.use_ipc = True
    obj.board = None
    obj._try_enable_ipc_backend = lambda force=False: False
    obj.command_routes = {"get_stackup": lambda params: dict(success=True, source="file")}
    board.save_as.side_effect = lambda path, include_project: Path(path).write_text(
        SNAPSHOT, encoding="utf-8"
    )
    return obj


SNAPSHOT = """(kicad_pcb (general (thickness 1.6))
(layers (0 "F.Cu" signal "Top Side") (2 "B.Cu" signal) (5 "F.SilkS" user "Legend"))
(setup (stackup (layer "F.SilkS" (type "Top Silk Screen"))
(layer "F.Cu" (type "copper") (thickness 0.035))
(layer "dielectric 1" (type "core") (thickness 1.51 locked) (epsilon_r 4.5))
(layer "B.Cu" (type "copper") (thickness 0.035)))))"""


def test_live_recipe(iface):
    board = iface.ipc_board_api._board
    result = iface.handle_command(
        "get_stackup",
        {"expected": [{"layer": "Top Side", "thicknessMm": 0.035}, {"index": 2, "epsilonR": 4.5}]},
    )
    assert result["success"] and result["_realtime"] and result["ok"], result
    silk, top, core, bottom = result["layers"]
    assert silk["canonical"] == "F.Silkscreen" and silk["name"] == "Legend"
    assert top["layerId"] == 0 and bottom["name"] == "B.Cu"
    assert core["thicknessLocked"] and result["boardThicknessMm"] == 1.6
    call = board.save_as.call_args
    assert call.kwargs["include_project"] is False and not Path(call.args[0]).exists()
    assert not iface._ipc_get_stackup({"expected": [{"layer": "B.Cu", "thicknessMm": 0.07}]})["ok"]


def test_snapshot_client_is_isolated(iface):
    board = iface.ipc_board_api._board
    assert iface._ipc_get_stackup({})["success"]
    board.snapshot_client.assert_called_once_with(
        socket_path="ipc://active",
        client_name="kicad-mcp-snapshot",
        kicad_token="session",
        timeout_ms=60000,
    )
    board.snapshot_board.assert_called_once_with(board.snapshot_client.return_value, board.document)
    board.snapshot_client.return_value._conn.close.assert_called_once_with()
    assert board._kicad._timeout_ms == 2000


@pytest.mark.parametrize("token", ["F.SilkS", "B.Mask", "F.Paste"])
def test_disabled_layer(iface, token):
    text = SNAPSHOT.replace('(5 "F.SilkS" user "Legend")', "").replace("F.SilkS", token)
    iface.ipc_board_api._board.save_as.side_effect = lambda path, include_project: Path(
        path
    ).write_bytes(text.encode())
    result = iface._ipc_get_stackup({})
    assert result["success"], result
    row, top, core, bottom = result["layers"]
    assert row["canonical"] == token and "name" not in row and "layerId" not in row
    assert top["layerId"] == 0 and core["epsilonR"] == 4.5 and bottom["layerId"] == 2


def test_timeout_survives_cleanup(iface, monkeypatch):
    import shutil

    board = iface.ipc_board_api._board
    board.save_as.side_effect = TimeoutError("IPC timed out")
    original = shutil.rmtree

    def cleanup(path, **kwargs):
        original(path)
        if not kwargs.get("ignore_errors"):
            raise OSError("cleanup failed")

    monkeypatch.setattr(shutil, "rmtree", cleanup)
    result = iface._ipc_get_stackup({})
    assert not result["success"] and result["errorDetails"] == "IPC timed out"


def test_stale_stackup_after_layer_change(iface):
    board = iface.ipc_board_api._board
    board.save_as.side_effect = lambda path, include_project: Path(path).write_text(
        SNAPSHOT.replace('(0 "F.Cu"', '(4 "In1.Cu" signal) (6 "In2.Cu" signal) (0 "F.Cu"')
    )
    result = iface.handle_command("get_stackup", {})
    assert not result["success"] and "copper" in str(result).lower()


@pytest.mark.parametrize("mode", ["closed", "lost", "changed", "error"])
def test_routing(iface, mode):
    from kicad_api.base import ConnectionError as IPCConnectionError

    api = iface.ipc_board_api
    board = api._board
    if mode == "closed":
        iface.ipc_backend.get_open_board_path.return_value = None
    elif mode == "lost":
        api._get_board = MagicMock(side_effect=IPCConnectionError("closed"))
    elif mode == "changed":
        board.document.board_filename = "other.kicad_pcb"
    else:
        board.save_as.side_effect = RuntimeError("snapshot failed")
    result = iface.handle_command("get_stackup", {})
    if mode in ("closed", "lost"):
        assert result["source"] == "file" and not result["_realtime"]
    else:
        assert not result["success"]
    if mode != "error":
        board.save_as.assert_not_called()
