"""Read the live stackup without touching the original board."""

from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from kicad_api.ipc_backend import IPCBoardAPI


@pytest.fixture
def iface():
    from kicad_interface import KiCADInterface

    obj = KiCADInterface.__new__(KiCADInterface)
    obj.ipc_backend = MagicMock()
    obj.ipc_backend.get_open_board_path.return_value = "/board.kicad_pcb"
    obj.ipc_board_api = IPCBoardAPI(None, lambda *_: None)
    board = MagicMock()
    board.document = NS(project=NS(path="/"), board_filename="board.kicad_pcb")
    obj.ipc_board_api._board = board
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
