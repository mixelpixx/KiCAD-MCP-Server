"""move_component accepts the flat x/y that the JSON-RPC schema declares.

``python/schemas/tool_schemas.py`` declares ``move_component`` with flat ``x``
and ``y`` in millimetres, but both handlers read only ``position``. The SWIG
handler answered "reference and position are required"; the IPC handler
defaulted the missing position to (0, 0) and moved the part there.
"""

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.component import ComponentCommands, requested_position  # noqa: E402


def _swig_commands():
    footprint = MagicMock()
    footprint.GetReference.return_value = "R1"
    footprint.GetLayer.return_value = 0
    board = MagicMock()
    board.FindFootprintByReference.side_effect = lambda ref: footprint if ref == "R1" else None
    board.GetLayerName.return_value = "F.Cu"
    return ComponentCommands(board=board), footprint


def _ipc_iface() -> Any:
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = True
    iface.board = None
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api.move_component.return_value = True
    return iface


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"position": {"x": 1, "y": 2, "unit": "mil"}}, {"x": 1, "y": 2, "unit": "mil"}),
        ({"position": {"x": 1, "y": 2}}, {"x": 1, "y": 2, "unit": "mm"}),
        ({"x": 1, "y": 2}, {"x": 1, "y": 2, "unit": "mm"}),
        ({"position": {}, "x": 0, "y": 2}, {"x": 0, "y": 2, "unit": "mm"}),
        ({"x": 1}, None),
        ({}, None),
    ],
)
def test_requested_position(params, expected):
    assert requested_position(params) == expected


def test_swig_move_reads_flat_xy():
    commands, footprint = _swig_commands()

    result = commands.move_component({"reference": "R1", "x": 10, "y": 20})

    assert result["success"] is True, result
    assert result["component"]["position"] == {"x": 10, "y": 20, "unit": "mm"}
    footprint.SetPosition.assert_called_once()


def test_swig_move_position_without_unit_is_mm():
    commands, footprint = _swig_commands()

    result = commands.move_component({"reference": "R1", "position": {"x": 10, "y": 20}})

    assert result["success"] is True, result
    footprint.SetPosition.assert_called_once()


def test_swig_move_without_position_is_refused():
    commands, footprint = _swig_commands()

    result = commands.move_component({"reference": "R1"})

    assert result["success"] is False
    footprint.SetPosition.assert_not_called()


def test_ipc_move_reads_flat_xy():
    iface = _ipc_iface()

    result = iface._ipc_move_component({"reference": "R1", "x": 10, "y": 20})

    assert result["success"] is True
    _, kwargs = iface.ipc_board_api.move_component.call_args
    assert (kwargs["x"], kwargs["y"]) == (10, 20)


def test_ipc_move_without_position_does_not_move_to_origin():
    iface = _ipc_iface()

    result = iface._ipc_move_component({"reference": "R1"})

    assert result["success"] is False
    iface.ipc_board_api.move_component.assert_not_called()
