"""Live minimum spanning tree estimates and file fallback."""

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
    obj.command_routes = {
        key: lambda params: dict(success=True, source="file")
        for key in ("get_ratsnest", "estimate_airwire_lengths")
    }
    return obj


def test_live_estimates(iface):
    def pad(net, x, y):
        return NS(net=NS(name=net), number="1", position=NS(x=x * 1000000, y=y * 1000000))

    def fp(*pads):
        return NS(reference_field=NS(text=NS(value="R?")), definition=NS(pads=pads))

    board = iface.ipc_board_api._board
    board.get_footprints.return_value = [
        fp(pad("A", 0, 0), pad("", 1, 0)),
        fp(pad("A", 3, 4), pad("B", 2, 0)),
    ]
    result = iface.handle_command("get_ratsnest", {})
    assert result["success"] and result["_realtime"], result
    board.get_footprints.assert_called_once_with()
    assert result["netCount"] == 2 and result["segmentCount"] == 1
    assert result["estimatedLengthMm"] == 5
    seg = result["nets"][0]["segments"][0]
    assert seg["from"] == {"reference": "R?", "pad": "1"}
    assert seg["end"] == {"x": 3, "y": 4, "unit": "mm"} and seg["angle_deg"] == 53.13
    assert result["nets"][1]["segments"] == []
    alias = iface.handle_command("estimate_airwire_lengths", {"nets": ["A"], "maxPadsPerNet": 1})
    assert alias["_realtime"] and alias["netCount"] == 1 and alias["nets"][0]["skipped"]
    assert alias["estimatedLengthMm"] == 0
    assert iface.handle_command("get_ratsnest", {"nets": []})["nets"] == []


@pytest.mark.parametrize("command", ["get_ratsnest", "estimate_airwire_lengths"])
@pytest.mark.parametrize("mode", ["closed", "lost", "changed", "error"])
def test_routing(iface, mode, command):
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
        board.get_footprints.side_effect = RuntimeError("read failed")
    result = iface.handle_command(command, {})
    if mode in ("closed", "lost"):
        assert result["source"] == "file" and not result["_realtime"]
    else:
        assert not result["success"]
    if mode != "error":
        board.get_footprints.assert_not_called()
