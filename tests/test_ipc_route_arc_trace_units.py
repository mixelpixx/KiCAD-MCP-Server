"""route_arc_trace over IPC: point units, missing points and copper layers.

The SWIG handler converts each point with its own ``unit`` (_get_point) and
refuses a call without start, mid and end. The IPC handler read only x/y as
mm and filled a missing point with (0, 0). IPCBoardAPI.add_arc_track also
mapped any layer other than F.Cu, B.Cu, In1.Cu and In2.Cu to F.Cu.
"""

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = pytest.mark.unit


def _make_iface() -> Any:
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)

    iface.use_ipc = True
    iface.board = None
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api.add_arc_track.return_value = True
    return iface


def _arc(unit: Any = None, **overrides: Any) -> dict:
    def point(x: float, y: float) -> dict:
        p = {"x": x, "y": y}
        if unit is not None:
            p["unit"] = unit
        return p

    params = {
        "start": point(0, 0),
        "mid": point(100, 50),
        "end": point(200, 0),
        "layer": "F.Cu",
        "width": 0.25,
    }
    params.update(overrides)
    return params


@pytest.mark.parametrize(
    "unit, scale",
    [(None, 1.0), ("mm", 1.0), ("mil", 0.0254), ("inch", 25.4)],
)
def test_point_units_are_converted_to_mm(unit: Any, scale: float) -> None:
    iface = _make_iface()

    result = iface._ipc_route_arc_trace(_arc(unit))

    assert result["success"] is True
    kwargs = iface.ipc_board_api.add_arc_track.call_args.kwargs
    assert kwargs["start_x"] == pytest.approx(0)
    assert kwargs["mid_x"] == pytest.approx(100 * scale)
    assert kwargs["mid_y"] == pytest.approx(50 * scale)
    assert kwargs["end_x"] == pytest.approx(200 * scale)


def test_unknown_unit_is_refused() -> None:
    iface = _make_iface()

    result = iface._ipc_route_arc_trace(_arc("cm"))

    assert result["success"] is False
    assert "cm" in result["errorDetails"]
    iface.ipc_board_api.add_arc_track.assert_not_called()


@pytest.mark.parametrize("missing", ["start", "mid", "end"])
def test_missing_point_is_refused(missing: str) -> None:
    iface = _make_iface()
    params = _arc()
    del params[missing]

    result = iface._ipc_route_arc_trace(params)

    assert result["success"] is False
    iface.ipc_board_api.add_arc_track.assert_not_called()


def test_point_without_y_is_refused() -> None:
    iface = _make_iface()

    result = iface._ipc_route_arc_trace(_arc(mid={"x": 1}))

    assert result["success"] is False
    iface.ipc_board_api.add_arc_track.assert_not_called()


@pytest.mark.parametrize("layer", ["F.SilkS", "In31.Cu", "Edge.Cuts"])
def test_non_copper_layer_is_refused(layer: str) -> None:
    iface = _make_iface()

    result = iface._ipc_route_arc_trace(_arc(layer=layer))

    assert result["success"] is False
    assert result["message"] == "Invalid layer"
    iface.ipc_board_api.add_arc_track.assert_not_called()


def test_inner_layer_beyond_in2_is_passed_through() -> None:
    iface = _make_iface()

    result = iface._ipc_route_arc_trace(_arc(layer="In5.Cu"))

    assert result["success"] is True
    assert iface.ipc_board_api.add_arc_track.call_args.kwargs["layer"] == "In5.Cu"


# --- backend-level: the layer kipy gets in IPCBoardAPI.add_arc_track -------

pytest.importorskip("kipy.board_types", reason="kipy (kicad-python) not installed")
pytest.importorskip("kipy.proto.board.board_types_pb2")

from kicad_api.ipc_backend import IPCBoardAPI  # noqa: E402


def _api_with_board(monkeypatch: Any) -> tuple:
    board = MagicMock()
    api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    monkeypatch.setattr(IPCBoardAPI, "_notify", lambda self, *a, **k: None, raising=False)
    return api, board


def _add(api: IPCBoardAPI, layer: str) -> bool:
    return api.add_arc_track(
        start_x=0, start_y=0, mid_x=1, mid_y=0.5, end_x=2, end_y=0, layer=layer
    )


@pytest.mark.parametrize("layer, enum", [("In5.Cu", "BL_In5_Cu"), ("B.Cu", "BL_B_Cu")])
def test_backend_uses_the_named_copper_layer(monkeypatch: Any, layer: str, enum: str) -> None:
    from kipy.proto.board.board_types_pb2 import BoardLayer

    api, board = _api_with_board(monkeypatch)

    assert _add(api, layer) is True
    arc = board.create_items.call_args.args[0]
    assert arc.layer == BoardLayer.Value(enum)


def test_backend_refuses_a_non_copper_layer(monkeypatch: Any) -> None:
    api, board = _api_with_board(monkeypatch)

    assert _add(api, "F.SilkS") is False
    board.create_items.assert_not_called()
