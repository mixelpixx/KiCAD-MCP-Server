"""set_active_layer on both backends (#633).

pcbnew's BOARD has no SetActiveLayer: the active layer is PCB editor state.
The SWIG path used to fail with a Python AttributeError; it now says why.
With a live KiCad the call goes over IPC, which has SetActiveLayer.
"""

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

BoardLayer = pytest.importorskip("kipy.proto.board.board_types_pb2").BoardLayer

from commands.board.layers import BoardLayerCommands  # noqa: E402
from kicad_api.ipc_backend import IPCBoardAPI  # noqa: E402


class _SwigBoard:
    """Stands in for pcbnew.BOARD, which has no SetActiveLayer."""

    def __init__(self, enabled: dict) -> None:
        self._enabled = enabled

    def GetLayerID(self, name: str) -> int:
        return {"F.Cu": 0, "B.Cu": 2, "In1.Cu": 4}.get(name, -1)

    def IsLayerEnabled(self, layer_id: int) -> bool:
        return self._enabled.get(layer_id, False)


def _swig(enabled: dict) -> BoardLayerCommands:
    cmds = BoardLayerCommands.__new__(BoardLayerCommands)
    cmds.board = _SwigBoard(enabled)
    return cmds


def test_swig_explains_instead_of_attribute_error():
    result = _swig({0: True, 2: True}).set_active_layer({"layer": "B.Cu"})

    assert result["success"] is False
    assert "PCB editor" in result["message"]
    assert "attribute" not in result["errorDetails"].lower()
    assert result["layer"] == {"name": "B.Cu", "id": 2}


def test_swig_still_rejects_a_layer_the_board_lacks():
    result = _swig({0: True, 2: True}).set_active_layer({"layer": "In1.Cu"})

    assert result["success"] is False
    assert "not enabled" in result["errorDetails"]


def _ipc_api(enabled, by_name=None) -> Any:
    board = MagicMock()
    board.get_enabled_layers.return_value = enabled
    if by_name is None:
        board.get_layer_by_name.side_effect = Exception("not supported")
    else:
        board.get_layer_by_name.return_value = by_name
    board.get_active_layer.side_effect = lambda: board.set_active_layer.call_args[0][0]
    api = IPCBoardAPI.__new__(IPCBoardAPI)
    api._board = board
    return api, board


def test_ipc_sets_the_editor_active_layer():
    api, board = _ipc_api([BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu], by_name=BoardLayer.BL_B_Cu)

    result = api.set_active_layer("B.Cu")

    assert result["success"] is True
    board.set_active_layer.assert_called_once_with(BoardLayer.BL_B_Cu)
    assert result["layer"]["id"] == BoardLayer.BL_B_Cu


def test_ipc_falls_back_to_canonical_names_on_older_kicad():
    api, board = _ipc_api([BoardLayer.BL_F_Cu, BoardLayer.BL_In1_Cu])

    assert api.set_active_layer("In1.Cu")["success"] is True
    board.set_active_layer.assert_called_once_with(BoardLayer.BL_In1_Cu)


@pytest.mark.parametrize(
    "name, by_name, detail",
    [
        ("Nope.Cu", BoardLayer.BL_UNDEFINED, "does not exist"),
        ("In1.Cu", BoardLayer.BL_In1_Cu, "not enabled"),
    ],
)
def test_ipc_refuses_unknown_or_disabled_layers(name, by_name, detail):
    api, board = _ipc_api([BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu], by_name=by_name)

    result = api.set_active_layer(name)

    assert result["success"] is False
    assert detail in result["errorDetails"]
    board.set_active_layer.assert_not_called()


def test_set_active_layer_is_routed_over_ipc():
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

    assert KiCADInterface.IPC_CAPABLE_COMMANDS["set_active_layer"] == "_ipc_set_active_layer"
    assert "set_active_layer" not in KiCADInterface._BOARD_EDITS_WITHOUT_IPC

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api.set_active_layer.return_value = {"success": True}
    assert iface._ipc_set_active_layer({"layer": "B.Cu"}) == {"success": True}
    iface.ipc_board_api.set_active_layer.assert_called_once_with("B.Cu")
    assert iface._ipc_set_active_layer({})["success"] is False
