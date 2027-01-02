"""route_pad_to_pad and get_component_pads over IPC (live KiCad GUI), issue #597.

Neither command was IPC-capable, so with IPC live they read pad positions from
the server's SWIG copy of the board: get_component_pads returned positions from
before a move_component, and route_pad_to_pad drew its track from them on that
copy only, where KiCad never showed it, while reporting success.
"""

import sys
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = pytest.mark.unit


def _pad(number: str, x: float, y: float, net: str = "") -> Dict[str, Any]:
    return {
        "name": number,
        "number": number,
        "position": {"x": x, "y": y, "unit": "mm"},
        "net": net,
        "netCode": None,
        "shape": "roundrect",
        "type": "smd",
        "size": {"x": 1.0, "y": 0.6, "unit": "mm"},
        "drillSize": None,
    }


# Live positions after move_component R1 -> (20, 20) and C3 -> (25, 20).
LIVE = {
    "R1": {
        "componentPosition": {"x": 20.0, "y": 20.0, "unit": "mm"},
        "layer": "F.Cu",
        "pads": [_pad("1", 19.5, 20.0, "VCC"), _pad("2", 20.5, 20.0, "N1")],
    },
    "C3": {
        "componentPosition": {"x": 25.0, "y": 20.0, "unit": "mm"},
        "layer": "F.Cu",
        "pads": [_pad("1", 24.5, 20.0, "VCC"), _pad("2", 25.5, 20.0, "GND")],
    },
}


def _ipc_api(components: Dict[str, Any]) -> MagicMock:
    api = MagicMock()
    api.get_component_pads.side_effect = lambda ref: components.get(ref)
    api.add_track.return_value = True
    api.add_via.return_value = True
    return api


class _FakeIPCBackend:
    def __init__(self, open_board_path: Optional[str]) -> None:
        self._open_board_path = open_board_path

    def get_open_board_path(self) -> Optional[str]:
        return self._open_board_path

    def is_connected(self) -> bool:
        return True


def _make_iface(components: Dict[str, Any], open_board_path: Optional[str] = "/p/b.kicad_pcb"):
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = True
    iface.ipc_backend = _FakeIPCBackend(open_board_path)
    iface.ipc_board_api = _ipc_api(components)
    iface.session_backend = "ipc"
    iface.board = MagicMock(name="stale SWIG board")
    iface.routing_commands = MagicMock()
    iface.component_commands = MagicMock()
    iface.command_routes = {
        "route_pad_to_pad": iface.routing_commands.route_pad_to_pad,
        "get_component_pads": iface.component_commands.get_component_pads,
    }
    iface._board_disk_signature = None
    iface._current_project_path = None
    iface._last_auto_save_status = None
    iface._try_enable_ipc_backend = lambda *a, **k: None
    iface._ipc_session_alive = lambda: True
    iface._auto_save_board = MagicMock(side_effect=AssertionError("no SWIG auto-save"))
    return iface


def _route(iface: Any, **params: Any) -> Dict[str, Any]:
    call = {"fromRef": "R1", "fromPad": "1", "toRef": "C3", "toPad": 1}
    call.update(params)
    return iface.handle_command("route_pad_to_pad", call)


# --- get_component_pads -----------------------------------------------------


def test_get_component_pads_reads_the_live_board():
    iface = _make_iface(LIVE)

    result = iface.handle_command("get_component_pads", {"reference": "R1", "unit": "mm"})

    assert result["success"] is True
    assert result["_backend"] == "ipc"
    assert result["_realtime"] is True
    assert result["reference"] == "R1"
    assert result["componentPosition"] == {"x": 20.0, "y": 20.0, "unit": "mm"}
    assert result["padCount"] == 2
    assert result["pads"][0]["position"] == {"x": 19.5, "y": 20.0, "unit": "mm"}
    assert result["pads"][0]["net"] == "VCC"
    assert "layer" not in result
    iface.component_commands.get_component_pads.assert_not_called()


def test_get_component_pads_converts_to_the_requested_unit():
    drilled = {**_pad("1", 25.4, 50.8, "VCC"), "drillSize": 0.508}
    iface = _make_iface({"J1": {**LIVE["R1"], "pads": [drilled]}})

    result = iface.handle_command("get_component_pads", {"reference": "J1", "unit": "inch"})

    assert result["componentPosition"]["unit"] == "inch"
    pad = result["pads"][0]
    assert pad["position"] == {"x": pytest.approx(1.0), "y": pytest.approx(2.0), "unit": "inch"}
    assert pad["size"]["unit"] == "inch"
    assert pad["drillSize"] == pytest.approx(0.02)

    result = iface.handle_command("get_component_pads", {"reference": "J1", "unit": "um"})
    assert result["message"] == "Invalid unit"


def test_get_component_pads_unknown_reference_is_not_answered_from_the_swig_copy():
    iface = _make_iface(LIVE)

    result = iface.handle_command("get_component_pads", {"reference": "U9"})

    assert result["success"] is False
    assert result["message"] == "Component not found"
    assert result["_backend"] == "ipc"
    iface.component_commands.get_component_pads.assert_not_called()


def test_get_component_pads_falls_back_to_the_file_when_kicad_has_no_board():
    iface = _make_iface({}, open_board_path=None)
    iface.component_commands.get_component_pads.return_value = {"success": True, "pads": []}

    result = iface.handle_command("get_component_pads", {"reference": "R1"})

    assert result["success"] is True
    assert result["_backend"] == "swig"
    assert "no open document" in result["_backend_note"]
    iface.component_commands.get_component_pads.assert_called_once()


# --- route_pad_to_pad -------------------------------------------------------


def test_route_pad_to_pad_draws_from_the_live_pad_positions():
    iface = _make_iface(LIVE)

    result = _route(iface)

    assert result["success"] is True
    assert result["_backend"] == "ipc"
    assert result["_realtime"] is True
    iface.ipc_board_api.add_track.assert_called_once_with(
        start_x=19.5,
        start_y=20.0,
        end_x=24.5,
        end_y=20.0,
        width=0.25,
        layer="F.Cu",
        net_name="VCC",
    )
    iface.ipc_board_api.add_via.assert_not_called()
    assert result["fromPad"] == {"ref": "R1", "pad": "1", "x": 19.5, "y": 20.0}
    assert result["toPad"] == {"ref": "C3", "pad": "1", "x": 24.5, "y": 20.0}
    assert result["trace"]["net"] == "VCC"
    iface.routing_commands.route_pad_to_pad.assert_not_called()


def test_route_pad_to_pad_passes_width_layer_and_net_override():
    iface = _make_iface(LIVE)

    result = _route(iface, toPad="2", width=0.4, layer="B.Cu", net="N1")

    assert result["success"] is True
    _, kwargs = iface.ipc_board_api.add_track.call_args
    assert kwargs["width"] == 0.4
    assert kwargs["layer"] == "B.Cu"
    assert kwargs["net_name"] == "N1"
    assert (kwargs["end_x"], kwargs["end_y"]) == (25.5, 20.0)


def test_route_pad_to_pad_takes_the_net_from_the_end_pad_when_the_start_has_none():
    components = {
        "R1": {**LIVE["R1"], "pads": [_pad("1", 19.5, 20.0, "")]},
        "C3": LIVE["C3"],
    }
    iface = _make_iface(components)

    _route(iface)

    _, kwargs = iface.ipc_board_api.add_track.call_args
    assert kwargs["net_name"] == "VCC"


def test_route_pad_to_pad_across_layers_adds_a_via_over_ipc():
    components = {"R1": LIVE["R1"], "C3": {**LIVE["C3"], "layer": "B.Cu"}}
    iface = _make_iface(components)

    result = _route(iface)

    assert result["success"] is True
    assert result["_backend"] == "ipc"
    assert result["via_added"] is True
    assert result["via_position"] == {"x": 19.5, "y": 20.0}
    first, second = iface.ipc_board_api.add_track.call_args_list
    assert first.kwargs["layer"] == "F.Cu"
    assert (first.kwargs["start_x"], first.kwargs["end_x"]) == (19.5, 19.5)
    assert second.kwargs["layer"] == "B.Cu"
    assert (second.kwargs["end_x"], second.kwargs["end_y"]) == (24.5, 20.0)
    _, via = iface.ipc_board_api.add_via.call_args
    assert (via["x"], via["y"], via["net_name"]) == (19.5, 20.0, "VCC")


def test_route_pad_to_pad_is_not_a_success_when_the_via_fails():
    components = {"R1": LIVE["R1"], "C3": {**LIVE["C3"], "layer": "B.Cu"}}
    iface = _make_iface(components)
    iface.ipc_board_api.add_via.return_value = False

    result = _route(iface)

    assert result["success"] is False
    assert result["via_added"] is False
    assert "via" in result["errorDetails"]


def test_route_pad_to_pad_missing_component_or_pad_is_an_error():
    iface = _make_iface(LIVE)

    missing_ref = _route(iface, toRef="U9")
    missing_pad = _route(iface, fromPad="9")
    missing_param = _route(iface, toPad="")

    assert missing_ref["success"] is False
    assert missing_ref["message"] == "Component not found: U9"
    assert missing_pad["success"] is False
    assert missing_pad["message"] == "Pad not found: R1 pad 9"
    assert missing_param["success"] is False
    assert missing_param["message"] == "Missing parameters"
    iface.ipc_board_api.add_track.assert_not_called()
    iface.routing_commands.route_pad_to_pad.assert_not_called()


# --- backend-level: IPCBoardAPI.get_component_pads on kipy objects ----------

bt = pytest.importorskip("kipy.board_types", reason="kipy (kicad-python) not installed")

from kicad_api.ipc_backend import IPCBoardAPI  # noqa: E402


def _kipy_pad(number: str, x: float, y: float, net: str, pad_type: str, drill: float = 0.0):
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import PadStackShape, PadType
    from kipy.util.units import from_mm

    pad = bt.Pad()
    pad.number = number
    pad.position = Vector2.from_xy(from_mm(x), from_mm(y))
    pad.net = bt.Net(name=net) if net else bt.Net()
    pad.pad_type = PadType.Value(pad_type)
    copper = pad.padstack.copper_layers[0]
    copper.shape = PadStackShape.PSS_RECTANGLE if drill else PadStackShape.PSS_ROUNDRECT
    copper.size = Vector2.from_xy(from_mm(1.2), from_mm(0.8))
    if drill:
        pad.padstack.drill.diameter = Vector2.from_xy(from_mm(drill), from_mm(drill))
    return pad


def _kipy_footprint(reference: str, x: float, y: float, layer: str, pads: list):
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer
    from kipy.util.units import from_mm

    fp = bt.FootprintInstance()
    fp.reference_field.text.value = reference
    fp.position = Vector2.from_xy(from_mm(x), from_mm(y))
    fp.layer = BoardLayer.Value("BL_" + layer.replace(".", "_"))
    for pad in pads:
        fp.definition.add_item(pad)
    return fp


def test_ipc_board_api_reads_pads_of_the_live_footprint(monkeypatch):
    board = MagicMock()
    board.get_footprints.return_value = [
        _kipy_footprint("C3", 0, 0, "F.Cu", [_kipy_pad("1", 0, 0, "GND", "PT_SMD")]),
        _kipy_footprint(
            "J1",
            30,
            10,
            "B.Cu",
            [
                _kipy_pad("1", 30, 10, "VCC", "PT_PTH", drill=0.9),
                _kipy_pad("2", 32.54, 10, "", "PT_SMD"),
            ],
        ),
    ]
    api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)

    component = api.get_component_pads("J1")

    assert component["componentPosition"] == {"x": 30.0, "y": 10.0, "unit": "mm"}
    assert component["layer"] == "B.Cu"
    first, second = component["pads"]
    assert first["number"] == first["name"] == "1"
    assert first["position"] == {"x": 30.0, "y": 10.0, "unit": "mm"}
    assert first["net"] == "VCC"
    assert first["type"] == "through_hole"
    assert first["shape"] == "rect"
    assert first["size"] == {"x": 1.2, "y": 0.8, "unit": "mm"}
    assert first["drillSize"] == pytest.approx(0.9)
    assert second["position"]["x"] == pytest.approx(32.54)
    assert second["net"] == ""
    assert second["type"] == "smd"
    assert second["shape"] == "roundrect"
    assert second["drillSize"] is None
    assert api.get_component_pads("U9") is None


@pytest.mark.parametrize("include", [True, False])
def test_component_list_uses_live_pad_centres(monkeypatch, include):
    board = MagicMock()
    board.get_item_bounding_box.return_value = None
    board.get_footprints.return_value = [
        _kipy_footprint(
            "J?",
            30,
            10,
            "B.Cu",
            [
                _kipy_pad("10", 31, 10, "", "PT_SMD"),
                _kipy_pad("2", 32.54, 10, "GND", "PT_SMD"),
            ],
        ),
        _kipy_footprint("J?", 40, 10, "B.Cu", []),
    ]
    iface = _make_iface({})
    if include:
        iface.board = None
    iface.ipc_board_api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    result = iface._ipc_get_component_list(
        {
            "boundingBox": {"x1": 32, "x2": 33, "y1": 9, "y2": 11},
            "matchPadCenter": True,
            "includePads": include,
            "layer": "B.Cu",
        }
    )
    assert result["success"], result
    (row,) = result["components"]
    assert row["position"]["x"] == 30
    if include:
        assert row["pads"] == [
            {"number": "2", "net": "GND", "x": 32.54, "y": 10},
            {"number": "10", "net": "", "x": 31, "y": 10},
        ]
    else:
        assert "pads" not in row
    board.get_footprints.assert_called_once_with()
    iface.component_commands.get_component_list.assert_not_called()


def test_component_list_pad_read_failure_is_not_an_empty_board(monkeypatch):
    board = MagicMock()
    board.get_footprints.side_effect = RuntimeError("IPC disconnected")
    iface = _make_iface({})
    iface.ipc_board_api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    result = iface._ipc_get_component_list({"includePads": True})
    assert not result["success"]
    assert "IPC disconnected" in result["message"]
