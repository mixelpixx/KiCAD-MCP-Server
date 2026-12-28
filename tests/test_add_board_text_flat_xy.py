"""add_board_text accepts the flat x/y that the JSON-RPC schema declares.

``python/schemas/tool_schemas.py`` declares ``add_board_text`` with flat ``x``
and ``y`` in millimetres, but both handlers read only ``position``. The SWIG
handler answered "text and position are required"; the IPC handler put the
text at (0, 0), and it also passed ``position`` values in mil or inch on to
the backend as if they were mm.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = [pytest.mark.unit, pytest.mark.stub_pcbnew]

import pcbnew as _pcbnew_stub  # noqa: E402


def _swig_add(params):
    from commands.board.outline import BoardOutlineCommands

    board = MagicMock(name="board")
    board.GetLayerID.return_value = 37
    commands = BoardOutlineCommands.__new__(BoardOutlineCommands)
    commands.board = board
    _pcbnew_stub.reset_mock()
    text = MagicMock(name="pcb_text")
    _pcbnew_stub.PCB_TEXT.side_effect = None
    _pcbnew_stub.PCB_TEXT.return_value = text
    return commands.add_text(params), board


def _ipc_iface():
    from kicad_interface import KiCADInterface

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = MagicMock(name="ipc_board_api")
    iface.ipc_board_api.add_text.return_value = True
    return iface


def test_swig_reads_flat_xy() -> None:
    result, board = _swig_add({"text": "REV A", "x": 10, "y": 20})

    assert result["success"] is True, result
    _pcbnew_stub.VECTOR2I.assert_any_call(10_000_000, 20_000_000)
    board.Add.assert_called_once()


def test_swig_without_position_is_refused() -> None:
    result, board = _swig_add({"text": "REV A"})

    assert result["success"] is False
    board.Add.assert_not_called()


def test_ipc_reads_flat_xy() -> None:
    iface = _ipc_iface()

    result = iface._ipc_add_text({"text": "REV A", "x": 10, "y": 20})

    assert result["success"] is True, result
    _, kwargs = iface.ipc_board_api.add_text.call_args
    assert (kwargs["x"], kwargs["y"]) == (10, 20)


@pytest.mark.parametrize(
    "unit, expected",
    [("mm", (10, 20)), ("mil", (0.254, 0.508)), ("inch", (254, 508))],
)
def test_ipc_converts_the_position_unit_to_mm(unit, expected) -> None:
    iface = _ipc_iface()

    iface._ipc_add_text({"text": "REV A", "position": {"x": 10, "y": 20, "unit": unit}})

    _, kwargs = iface.ipc_board_api.add_text.call_args
    assert (kwargs["x"], kwargs["y"]) == pytest.approx(expected)


@pytest.mark.parametrize(
    "params",
    [
        {"text": "REV A"},
        {"text": "", "x": 10, "y": 20},
        {"text": "REV A", "position": {"x": 1, "y": 2, "unit": "furlong"}},
    ],
)
def test_ipc_refuses_without_text_position_or_known_unit(params) -> None:
    iface = _ipc_iface()

    result = iface._ipc_add_text(params)

    assert result["success"] is False
    iface.ipc_board_api.add_text.assert_not_called()


@pytest.mark.parametrize("handler", ["_ipc_add_text", "_handle_ipc_add_text"])
def test_ipc_text_dimensions_follow_position_units(handler):
    iface = _ipc_iface()
    iface.use_ipc = True
    result = getattr(iface, handler)(
        {
            "text": "REV A",
            "position": {"x": 1, "y": 2, "unit": "inch"},
            "size": 0.05,
            "thickness": 0.008,
            "rotation": 30,
            "style": "italic",
            "mirror": True,
            "layer": "B.SilkS",
        }
    )
    assert result["success"], result
    iface.ipc_board_api.add_text.assert_called_once_with(
        text="REV A",
        x=25.4,
        y=50.8,
        size=1.27,
        thickness=0.2032,
        rotation=30,
        bold=False,
        italic=True,
        mirror=True,
        layer="B.SilkS",
    )
