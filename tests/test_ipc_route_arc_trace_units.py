"""route_arc_trace over IPC: point units, missing points and copper layers.

The SWIG handler converts each point with its own ``unit`` (_get_point) and
refuses a call without start, mid and end. The IPC handler read only x/y as
mm and filled a missing point with (0, 0). IPCBoardAPI.add_arc_track also
mapped any layer other than F.Cu, B.Cu, In1.Cu and In2.Cu to F.Cu.

The layer is checked against the board, as for route_trace: the board's own
name for a copper layer works, and an inner layer the board does not have is
refused. The handler used to match KiCad's names with a regex, so it refused
"top_layer" on a board that calls F.Cu that, and let In5.Cu through on a
2-layer board.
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


def test_invalid_layer_from_the_backend_is_reported() -> None:
    from kicad_api.ipc_backend import InvalidLayerError

    iface = _make_iface()
    iface.ipc_board_api.add_arc_track.side_effect = InvalidLayerError(
        "'F.SilkS' is not a copper layer"
    )

    result = iface._ipc_route_arc_trace(_arc(layer="F.SilkS"))

    assert result["success"] is False
    assert result["message"] == "Invalid layer"
    assert "F.SilkS" in result["errorDetails"]


@pytest.mark.parametrize("layer", ["In5.Cu", "top_layer"])
def test_layer_is_passed_to_the_backend_as_given(layer: str) -> None:
    iface = _make_iface()

    result = iface._ipc_route_arc_trace(_arc(layer=layer))

    assert result["success"] is True
    assert iface.ipc_board_api.add_arc_track.call_args.kwargs["layer"] == layer


# --- backend-level: the layer kipy gets in IPCBoardAPI.add_arc_track -------

pytest.importorskip("kipy.board_types", reason="kipy (kicad-python) not installed")
pb = pytest.importorskip("kipy.proto.board.board_types_pb2")

from kicad_api.ipc_backend import InvalidLayerError, IPCBoardAPI  # noqa: E402

BoardLayer = pb.BoardLayer
# The board's own names, as on KiCad's pic_programmer demo.
BOARD_NAMES = {"top_layer": BoardLayer.BL_F_Cu, "bottom_layer": BoardLayer.BL_B_Cu}
FOUR_LAYERS = [BoardLayer.BL_F_Cu, BoardLayer.BL_In1_Cu, BoardLayer.BL_In2_Cu, BoardLayer.BL_B_Cu]


def _layer_by_name(name: str) -> int:
    if name in BOARD_NAMES:
        return BOARD_NAMES[name]
    enum_name = "BL_" + name.replace(".", "_")
    return (
        BoardLayer.Value(enum_name) if enum_name in BoardLayer.keys() else BoardLayer.BL_UNDEFINED
    )


def _api_with_board(monkeypatch: Any, enabled: Any = None) -> tuple:
    board = MagicMock()
    board.get_layer_by_name.side_effect = _layer_by_name
    board.get_enabled_layers.return_value = FOUR_LAYERS if enabled is None else enabled
    api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    monkeypatch.setattr(IPCBoardAPI, "_notify", lambda self, *a, **k: None, raising=False)
    return api, board


def _add(api: IPCBoardAPI, layer: str) -> bool:
    return api.add_arc_track(
        start_x=0, start_y=0, mid_x=1, mid_y=0.5, end_x=2, end_y=0, layer=layer
    )


@pytest.mark.parametrize(
    "layer, expected",
    [
        ("F.Cu", BoardLayer.BL_F_Cu),
        ("B.Cu", BoardLayer.BL_B_Cu),
        ("In2.Cu", BoardLayer.BL_In2_Cu),
        ("top_layer", BoardLayer.BL_F_Cu),
        ("bottom_layer", BoardLayer.BL_B_Cu),
    ],
)
def test_backend_uses_the_named_copper_layer(monkeypatch: Any, layer: str, expected: int) -> None:
    api, board = _api_with_board(monkeypatch)

    assert _add(api, layer) is True
    assert board.create_items.call_args.args[0].layer == expected


def test_backend_uses_a_deep_inner_layer_the_board_has(monkeypatch: Any) -> None:
    api, board = _api_with_board(monkeypatch, enabled=FOUR_LAYERS + [BoardLayer.BL_In5_Cu])

    assert _add(api, "In5.Cu") is True
    assert board.create_items.call_args.args[0].layer == BoardLayer.BL_In5_Cu


@pytest.mark.parametrize("layer", ["F.SilkS", "Edge.Cuts", "In31.Cu", "nonsense", ""])
def test_backend_refuses_a_non_copper_layer(monkeypatch: Any, layer: str) -> None:
    api, board = _api_with_board(monkeypatch)

    with pytest.raises(InvalidLayerError):
        _add(api, layer)
    board.create_items.assert_not_called()


def test_backend_refuses_a_copper_layer_the_board_does_not_have(monkeypatch: Any) -> None:
    api, board = _api_with_board(monkeypatch, enabled=[BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu])

    with pytest.raises(InvalidLayerError, match="not enabled"):
        _add(api, "In5.Cu")
    board.create_items.assert_not_called()


def test_backend_falls_back_to_canonical_names_before_kicad_10_0_6(monkeypatch: Any) -> None:
    """get_layer_by_name is a KiCad 10.0.6 command; older KiCad answers with an error."""
    api, board = _api_with_board(monkeypatch)
    board.get_layer_by_name.side_effect = RuntimeError("unhandled command")

    assert _add(api, "In1.Cu") is True
    assert board.create_items.call_args.args[0].layer == BoardLayer.BL_In1_Cu
    with pytest.raises(InvalidLayerError):
        _add(api, "top_layer")
