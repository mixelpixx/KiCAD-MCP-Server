"""Geometry of a single live footprint, without a SWIG board."""

from unittest.mock import MagicMock

import pytest

bt = pytest.importorskip("kipy.board_types")
from kicad_api.ipc_backend import IPCBoardAPI  # noqa: E402
from kipy.geometry import Box2, Vector2  # noqa: E402


def _interface(monkeypatch, fp):
    from kicad_interface import KiCADInterface

    board = MagicMock()
    board.get_footprints.return_value = [bt.FootprintInstance(), fp]
    board.get_item_bounding_box.return_value = Box2.from_xywh(-1000000, 2000000, 4000000, 5000000)
    iface = KiCADInterface.__new__(KiCADInterface)
    iface.board = MagicMock()
    iface.component_commands = MagicMock()
    iface.ipc_board_api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    iface._ipc_has_open_board = lambda: True
    return iface, board


def test_live_properties_read_only_requested_box(monkeypatch):
    fp = bt.FootprintInstance()
    fp.reference_field.text.value = "U1"
    iface, board = _interface(monkeypatch, fp)
    result = iface._ipc_get_component_properties({"componentId": "U1"})
    comp = result["component"]
    assert comp["boundingBox"] == {
        "min_x": -1,
        "min_y": 2,
        "max_x": 3,
        "max_y": 7,
        "width": 4,
        "height": 5,
        "unit": "mm",
    }
    assert comp["courtyard"] is None
    board.get_item_bounding_box.assert_called_once_with(fp, include_text=True)
    iface.component_commands.get_component_properties.assert_not_called()


@pytest.mark.parametrize("front", [False, True])
def test_live_courtyard_uses_first_side_and_all_shapes(monkeypatch, front):
    fp = bt.FootprintInstance()
    fp.reference_field.text.value = "R1"
    for layer, x in [(bt.BoardLayer.BL_B_CrtYd, 10), (bt.BoardLayer.BL_F_CrtYd, 20)]:
        if not front and x == 20:
            continue
        for offset in (0, 3):
            rect = bt.BoardRectangle()
            rect.layer = layer
            rect.attributes.stroke.width = 50000
            rect.top_left = Vector2.from_xy_mm(x + offset, 1)
            rect.bottom_right = Vector2.from_xy_mm(x + offset + 2, 4)
            fp.definition.add_item(rect)
    iface, board = _interface(monkeypatch, fp)
    result = iface._ipc_get_component_properties({"reference": "R1"})
    court = result["component"]["courtyard"]
    assert court["min_x"] == (19.955 if front else 9.955)
    assert court["width"] == 5.09
    assert court["height"] == 3.09
    assert result["component"]["courtyardApproximate"] is True


def test_live_failure_does_not_trigger_stale_file_read(monkeypatch):
    fp = bt.FootprintInstance()
    fp.reference_field.text.value = "R1"
    iface, board = _interface(monkeypatch, fp)
    board.get_footprints.side_effect = RuntimeError("read failed")
    result = iface._ipc_get_component_properties({"reference": "R1"})
    assert not result["success"] and "read failed" in result["message"]
    assert not result.get("_no_open_document")
