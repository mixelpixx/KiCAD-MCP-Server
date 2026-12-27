"""add_text / add_board_text over IPC (live KiCad GUI) must set the text size.

IPCBoardAPI.add_text built a kipy BoardText and set its value, position,
angle, layer and style, but never its size or stroke. A new BoardText has a
0 x 0 size and a 0 stroke, so KiCad accepted the item and drew nothing: the
tool reported "Added text ... (visible in KiCAD UI)" while the text was
invisible. The SWIG path (commands/board/outline.py) sets both, with size and
thickness in the position's unit and a 0.15 default thickness; the IPC path
now does the same.
"""

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = pytest.mark.unit

pytest.importorskip("kipy.board_types", reason="kipy (kicad-python) not installed")
pytest.importorskip("kipy.proto.board.board_types_pb2")

from kicad_api.ipc_backend import IPCBoardAPI  # noqa: E402

# --- backend-level: the kipy BoardText built by IPCBoardAPI.add_text --------


def _api_with_board(monkeypatch, board: Any) -> IPCBoardAPI:
    api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    monkeypatch.setattr(IPCBoardAPI, "_notify", lambda self, *a, **k: None, raising=False)
    return api


def _live_board() -> MagicMock:
    """A board that returns the created item with an ID, as KiCad does."""
    from kipy.proto.board.board_types_pb2 import BoardLayer

    board = MagicMock()
    board.get_layer_by_name.return_value = BoardLayer.BL_F_SilkS
    board.get_enabled_layers.return_value = [BoardLayer.BL_F_SilkS]

    def create(item):
        item.proto.id.value = "new-text"
        return [item]

    board.create_items.side_effect = create
    return board


def _created_text(board: MagicMock) -> Any:
    (created,), _ = board.create_items.call_args
    return created


def test_add_text_sets_size_and_stroke(monkeypatch):
    from kipy.util.units import from_mm

    board = _live_board()
    api = _api_with_board(monkeypatch, board)

    assert api.add_text("LIVE TEST", 15.0, 4.0, layer="F.SilkS", size=1.5, thickness=0.2)

    text = _created_text(board)
    assert text.value == "LIVE TEST"
    assert text.attributes.size.x == from_mm(1.5)
    assert text.attributes.size.y == from_mm(1.5)
    assert text.attributes.stroke_width == from_mm(0.2)
    board.begin_commit.assert_called_once()
    board.push_commit.assert_called_once()


def test_add_text_defaults_are_visible(monkeypatch):
    from kipy.util.units import from_mm

    board = _live_board()
    api = _api_with_board(monkeypatch, board)

    assert api.add_text("DEFAULTS", 1.0, 1.0)

    text = _created_text(board)
    assert text.attributes.size.x == from_mm(1.0)
    assert text.attributes.size.y == from_mm(1.0)
    assert text.attributes.stroke_width == from_mm(0.15)


# --- handler-level: units in kicad_interface._ipc_add_text -------------------


def _make_iface() -> Any:
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)

    iface.use_ipc = True
    iface.board = None
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api.add_text.return_value = True
    return iface


def test_handler_passes_size_and_thickness_in_mm():
    iface = _make_iface()
    result = iface._ipc_add_text(
        {
            "text": "T",
            "position": {"x": 10, "y": 20, "unit": "mm"},
            "size": 1.5,
            "thickness": 0.2,
        }
    )
    assert result["success"], result
    _, kwargs = iface.ipc_board_api.add_text.call_args
    assert kwargs["size"] == pytest.approx(1.5)
    assert kwargs["thickness"] == pytest.approx(0.2)


def test_handler_converts_size_and_thickness_from_mil():
    iface = _make_iface()
    iface._ipc_add_text(
        {
            "text": "T",
            "position": {"x": 100, "y": 200, "unit": "mil"},
            "size": 50,
            "thickness": 10,
        }
    )
    _, kwargs = iface.ipc_board_api.add_text.call_args
    assert kwargs["x"] == pytest.approx(2.54)
    assert kwargs["size"] == pytest.approx(1.27)
    assert kwargs["thickness"] == pytest.approx(0.254)


def test_handler_default_thickness_matches_swig_path():
    iface = _make_iface()
    iface._ipc_add_text({"text": "T", "position": {"x": 1, "y": 1, "unit": "mm"}})
    _, kwargs = iface.ipc_board_api.add_text.call_args
    assert kwargs["size"] == pytest.approx(1.0)
    assert kwargs["thickness"] == pytest.approx(0.15)
