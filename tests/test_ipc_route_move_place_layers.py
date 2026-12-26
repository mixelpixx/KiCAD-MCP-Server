"""IPC route_trace, move_component and place_component: units and layers.

Three IPC paths behaved differently from their SWIG counterparts:

- ``_ipc_route_trace`` read every point as mm and filled a missing point with
  0, and ``IPCBoardAPI.add_track`` drew any layer other than F.Cu, B.Cu, In1.Cu
  and In2.Cu on F.Cu.
- ``_ipc_move_component`` ignored ``layer``: no flip, and the reply still said
  success.
- ``IPCBoardAPI.place_component`` compared the layer with the literal "B.Cu",
  so the board's own name for the back copper (``bottom_layer`` on KiCad's
  pic_programmer demo) placed the part on the front.
"""

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = pytest.mark.unit

bt = pytest.importorskip("kipy.board_types", reason="kipy (kicad-python) not installed")
geometry = pytest.importorskip("kipy.geometry")
pb = pytest.importorskip("kipy.proto.board.board_types_pb2")

from kicad_api.ipc_backend import (  # noqa: E402
    InvalidLayerError,
    IPCBoardAPI,
    IPCRequestError,
)

BoardLayer = pb.BoardLayer
F_CU, B_CU = BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu

# The board's own names, as on KiCad's pic_programmer demo.
BOARD_NAMES = {"top_layer": F_CU, "bottom_layer": B_CU}


def _layer_by_name(name: str) -> int:
    if name in BOARD_NAMES:
        return BOARD_NAMES[name]
    enum_name = "BL_" + name.replace(".", "_")
    return (
        BoardLayer.Value(enum_name) if enum_name in BoardLayer.keys() else BoardLayer.BL_UNDEFINED
    )


def _board(enabled: Any = None) -> MagicMock:
    board = MagicMock()
    board.get_layer_by_name.side_effect = _layer_by_name
    board.get_enabled_layers.return_value = (
        enabled
        if enabled is not None
        else [F_CU, B_CU] + [BoardLayer.Value(f"BL_In{i}_Cu") for i in range(1, 7)]
    )
    return board


def _api(monkeypatch: Any, board: MagicMock) -> IPCBoardAPI:
    api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    monkeypatch.setattr(IPCBoardAPI, "_notify", lambda self, *a, **k: None, raising=False)
    return api


def _iface() -> Any:
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = True
    iface.board = None
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api.add_track.return_value = True
    iface.ipc_board_api.move_component.return_value = True
    iface.ipc_board_api.place_component.return_value = True
    return iface


# --- route_trace handler: units and missing points --------------------------


def _trace(unit: Any = None, **overrides: Any) -> dict:
    def point(x: float, y: float) -> dict:
        p: dict = {"x": x, "y": y}
        if unit is not None:
            p["unit"] = unit
        return p

    params = {"start": point(10, 20), "end": point(100, 50), "layer": "F.Cu", "width": 0.25}
    params.update(overrides)
    return params


@pytest.mark.parametrize("unit, scale", [(None, 1.0), ("mm", 1.0), ("mil", 0.0254), ("inch", 25.4)])
def test_route_trace_converts_each_point_unit(unit: Any, scale: float) -> None:
    iface = _iface()

    result = iface._ipc_route_trace(_trace(unit))

    assert result["success"] is True, result
    kwargs = iface.ipc_board_api.add_track.call_args.kwargs
    assert (kwargs["start_x"], kwargs["start_y"]) == pytest.approx((10 * scale, 20 * scale))
    assert (kwargs["end_x"], kwargs["end_y"]) == pytest.approx((100 * scale, 50 * scale))
    assert result["trace"]["end"] == {
        "x": pytest.approx(100 * scale),
        "y": pytest.approx(50 * scale),
        "unit": "mm",
    }


def test_route_trace_adds_all_waypoints_in_one_commit(monkeypatch: Any) -> None:
    board = _board()
    board.get_nets.return_value = [bt.Net(name="GND"), bt.Net(name="SENSE")]
    iface = _iface()
    iface.ipc_board_api = _api(monkeypatch, board)

    result = iface._ipc_route_trace(
        {"points": [[2, 3], [4.5, 3], [5, 3.5]], "width": 0.3, "layer": "B.Cu", "netName": "SENSE"}
    )

    assert result["success"] is True, result
    assert result["trace"]["start"] == {"x": 2, "y": 3, "unit": "mm"}
    assert result["trace"]["end"] == {"x": 5, "y": 3.5, "unit": "mm"}
    board.create_items.assert_called_once()
    first, second = board.create_items.call_args.args[0]
    assert (first.start.x, first.start.y) == (2_000_000, 3_000_000)
    assert (first.end.x, first.end.y) == (4_500_000, 3_000_000)
    assert (second.start.x, second.start.y) == (4_500_000, 3_000_000)
    assert (second.end.x, second.end.y) == (5_000_000, 3_500_000)
    for track in (first, second):
        assert track.layer == B_CU
        assert track.width == 300_000
        assert track.net.name == "SENSE"
    board.begin_commit.assert_called_once()
    board.push_commit.assert_called_once()


@pytest.mark.parametrize(
    "params",
    [
        {"points": [[1, 2]], "width": 0.25},
        {"points": [[1, 2], [3, 4], [5]], "width": 0.25},
        {"points": [[1, 2], [3, "4"]], "width": 0.25},
        {"points": [[1, 2], [3, 4]], "width": 0},
        {"points": [[1, 2], [3, 4]]},
    ],
)
def test_route_trace_refuses_bad_waypoints_before_drawing(monkeypatch: Any, params: dict) -> None:
    board = _board()
    iface = _iface()
    iface.ipc_board_api = _api(monkeypatch, board)
    result = iface._ipc_route_trace(params)

    assert result["success"] is False
    board.begin_commit.assert_not_called()


@pytest.mark.parametrize(
    "last, reason",
    [
        ([1e9, 4], "out of range"),
        ([3, -2147.483649], "out of range"),
        ([2147.483648, 4], "out of range"),
        ([3, 4], "zero-length"),
        ([3.0000009, 4], "zero-length"),
    ],
)
def test_route_trace_rejects_the_whole_path_for_a_bad_last_point(
    monkeypatch: Any, last: list, reason: str
) -> None:
    board = _board()
    iface = _iface()
    iface.ipc_board_api = _api(monkeypatch, board)
    result = iface._ipc_route_trace(_trace(points=[[1, 2], [3, 4], last]))

    assert result["success"] is False
    assert "points[2]" in result["message"] and reason in result["message"]
    board.begin_commit.assert_not_called()
    board.create_items.assert_not_called()


def test_route_trace_allows_a_closed_path_at_the_coordinate_limits(monkeypatch: Any) -> None:
    board = _board()
    iface = _iface()
    iface.ipc_board_api = _api(monkeypatch, board)
    corner = [-2147.483648, 2147.483647]
    # The path takes precedence over the start and end supplied by _trace.
    result = iface._ipc_route_trace(
        _trace(points=[corner, [-2147.483647, 2147.483647], [-2147.48, 2147.47], corner])
    )

    assert result["success"] is True, result
    first, _, last = board.create_items.call_args.args[0]
    assert (first.start.x, first.start.y) == (-2_147_483_648, 2_147_483_647)
    assert (last.end.x, last.end.y) == (first.start.x, first.start.y)


@pytest.mark.parametrize(
    "params",
    [
        _trace(end={"x": 85, "y": 2, "unit": "inch"}),
        {"startX": 0, "startY": -1e9, "endX": 1, "endY": 2},
    ],
)
def test_route_trace_checks_endpoint_range_after_unit_conversion(
    monkeypatch: Any, params: dict
) -> None:
    board = _board()
    iface = _iface()
    iface.ipc_board_api = _api(monkeypatch, board)
    result = iface._ipc_route_trace(params)

    assert result["success"] is False
    assert "out of range" in result["message"]
    board.begin_commit.assert_not_called()


def test_route_trace_refuses_a_missing_net_before_drawing(monkeypatch: Any) -> None:
    board = _board()
    board.get_nets.return_value = [bt.Net(name="GND")]
    iface = _iface()
    iface.ipc_board_api = _api(monkeypatch, board)

    result = iface._ipc_route_trace(
        {"points": [[1, 2], [3, 4]], "width": 0.25, "netName": "missing"}
    )

    assert result["success"] is False
    assert "missing" in result["message"]
    board.begin_commit.assert_not_called()


def test_route_trace_discards_a_failed_commit(monkeypatch: Any) -> None:
    board = _board()
    board.create_items.side_effect = RuntimeError("KiCad refused the route")
    iface = _iface()
    iface.ipc_board_api = _api(monkeypatch, board)

    result = iface._ipc_route_trace({"points": [[1, 2], [3, 4], [5, 4]], "width": 0.25})

    assert result["success"] is False
    board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    board.push_commit.assert_not_called()


def test_route_trace_points_may_use_different_units() -> None:
    iface = _iface()

    iface._ipc_route_trace(
        _trace(start={"x": 1, "y": 2, "unit": "mm"}, end={"x": 1000, "y": 2000, "unit": "mil"})
    )

    kwargs = iface.ipc_board_api.add_track.call_args.kwargs
    assert (kwargs["start_x"], kwargs["start_y"]) == pytest.approx((1, 2))
    assert (kwargs["end_x"], kwargs["end_y"]) == pytest.approx((25.4, 50.8))


def test_route_trace_flat_form_uses_the_top_level_unit() -> None:
    iface = _iface()

    result = iface._ipc_route_trace(
        {"startX": 0, "startY": 0, "endX": 1, "endY": 2, "unit": "inch", "layer": "B.Cu"}
    )

    assert result["success"] is True, result
    kwargs = iface.ipc_board_api.add_track.call_args.kwargs
    assert (kwargs["end_x"], kwargs["end_y"]) == pytest.approx((25.4, 50.8))


@pytest.mark.parametrize(
    "overrides",
    [
        {"start": None},
        {"end": None},
        {"end": {"x": 5}},
        {"start": {"y": 5}},
        {"start": {}},
    ],
)
def test_route_trace_refuses_a_missing_point(overrides: dict) -> None:
    iface = _iface()
    params = _trace(**overrides)
    for name, value in overrides.items():
        if value is None:
            del params[name]

    result = iface._ipc_route_trace(params)

    assert result["success"] is False
    assert result["message"] == "Missing parameters"
    iface.ipc_board_api.add_track.assert_not_called()


@pytest.mark.parametrize("unit", ["mils", "cm"])
def test_route_trace_refuses_an_unknown_unit(unit: str) -> None:
    iface = _iface()

    result = iface._ipc_route_trace(_trace(unit))

    assert result["success"] is False
    assert result["message"] == "Invalid unit"
    assert unit in result["errorDetails"]
    iface.ipc_board_api.add_track.assert_not_called()


def test_route_trace_reports_an_invalid_layer() -> None:
    iface = _iface()
    iface.ipc_board_api.add_track.side_effect = InvalidLayerError("'F.SilkS' is not a copper layer")

    result = iface._ipc_route_trace(_trace(layer="F.SilkS"))

    assert result["success"] is False
    assert result["message"] == "Invalid layer"
    assert "F.SilkS" in result["errorDetails"]


# --- add_track backend: the layer kipy gets --------------------------------


def _add_track(api: IPCBoardAPI, layer: str) -> bool:
    return api.add_track(start_x=0, start_y=0, end_x=1, end_y=0, layer=layer)


@pytest.mark.parametrize(
    "layer, expected",
    [
        ("F.Cu", F_CU),
        ("B.Cu", B_CU),
        ("In2.Cu", BoardLayer.BL_In2_Cu),
        ("In5.Cu", BoardLayer.BL_In5_Cu),
        ("top_layer", F_CU),
        ("bottom_layer", B_CU),
    ],
)
def test_add_track_uses_the_named_copper_layer(monkeypatch: Any, layer: str, expected: int) -> None:
    board = _board()
    api = _api(monkeypatch, board)

    assert _add_track(api, layer) is True
    assert board.create_items.call_args.args[0].layer == expected


@pytest.mark.parametrize("layer", ["F.SilkS", "Edge.Cuts", "In31.Cu", "nonsense", ""])
def test_add_track_refuses_a_non_copper_layer(monkeypatch: Any, layer: str) -> None:
    board = _board()
    api = _api(monkeypatch, board)

    with pytest.raises(InvalidLayerError):
        _add_track(api, layer)
    board.create_items.assert_not_called()


def test_add_track_refuses_a_copper_layer_the_board_does_not_have(monkeypatch: Any) -> None:
    board = _board(enabled=[F_CU, B_CU])
    api = _api(monkeypatch, board)

    with pytest.raises(InvalidLayerError, match="not enabled"):
        _add_track(api, "In1.Cu")
    board.create_items.assert_not_called()


def test_add_track_falls_back_to_canonical_names_before_kicad_10_0_6(monkeypatch: Any) -> None:
    """get_layer_by_name is a KiCad 10.0.6 command; older KiCad answers with an error."""
    board = _board()
    board.get_layer_by_name.side_effect = RuntimeError("unhandled command")
    api = _api(monkeypatch, board)

    assert _add_track(api, "In3.Cu") is True
    assert board.create_items.call_args.args[0].layer == BoardLayer.BL_In3_Cu
    with pytest.raises(InvalidLayerError):
        _add_track(api, "bottom_layer")


# --- place_component backend: the side by layer ID ---------------------------


@pytest.mark.parametrize(
    "layer, canonical",
    [("F.Cu", "F.Cu"), ("top_layer", "F.Cu"), ("B.Cu", "B.Cu"), ("bottom_layer", "B.Cu")],
)
def test_place_passes_the_canonical_side_on(monkeypatch: Any, layer: str, canonical: str) -> None:
    api = _api(monkeypatch, _board())
    loaded = object()
    monkeypatch.setattr(IPCBoardAPI, "_load_footprint_from_library", lambda self, fp: loaded)
    placed = MagicMock(return_value=True)
    monkeypatch.setattr(IPCBoardAPI, "_place_loaded_footprint", placed)

    assert api.place_component("R1", "Lib:R", 1, 2, 0, layer, "") is True
    assert placed.call_args.args[5] == canonical


def test_placeholder_on_the_boards_back_name_goes_on_the_back(monkeypatch: Any) -> None:
    board = _board()
    api = _api(monkeypatch, board)
    monkeypatch.setattr(IPCBoardAPI, "_load_footprint_from_library", lambda self, fp: None)

    assert api.place_component("R1", "Lib:R", 1, 2, 0, "bottom_layer", "") is True
    assert board.create_items.call_args.args[0].layer == B_CU


@pytest.mark.parametrize("layer", ["F.SilkS", "In1.Cu", "nonsense"])
def test_place_refuses_a_layer_a_footprint_cannot_be_on(monkeypatch: Any, layer: str) -> None:
    board = _board()
    api = _api(monkeypatch, board)
    load = MagicMock()
    monkeypatch.setattr(IPCBoardAPI, "_load_footprint_from_library", load)

    with pytest.raises(InvalidLayerError, match=layer):
        api.place_component("R1", "Lib:R", 1, 2, 0, layer, "")
    load.assert_not_called()
    board.create_items.assert_not_called()


def test_place_handler_reports_an_invalid_layer() -> None:
    iface = _iface()
    iface.ipc_board_api.place_component.side_effect = InvalidLayerError("not F.SilkS")

    result = iface._ipc_place_component(
        {"componentId": "Lib:R", "position": {"x": 1, "y": 2}, "layer": "F.SilkS"}
    )

    assert result["success"] is False
    assert result["message"] == "Invalid layer"


# --- move_component backend: flips with flip_items ---------------------------


def _footprint(back: bool, x_mm: float = 10, rotation: float = 30) -> "bt.FootprintInstance":
    fp = bt.FootprintInstance()
    fp.reference_field.text.value = "R1"
    fp.layer = B_CU if back else F_CU
    fp.position = geometry.Vector2.from_xy(int(x_mm * 1e6), int(10e6))
    fp.orientation = geometry.Angle.from_degrees(rotation)
    return fp


def _flip_in_place(fp: Any) -> Any:
    def flip(item: Any) -> list:
        item.layer = F_CU if item.layer == B_CU else B_CU
        return [item]

    return flip


def _move_board(fp: Any) -> MagicMock:
    board = _board()
    board.get_footprints.return_value = [fp]
    board.flip_items.side_effect = _flip_in_place(fp)
    return board


@pytest.mark.parametrize(
    "back, layer, flips",
    [
        (False, "F.Cu", False),
        (False, "top_layer", False),
        (False, "B.Cu", True),
        (False, "bottom_layer", True),
        (True, "B.Cu", False),
        (True, "bottom_layer", False),
        (True, "F.Cu", True),
        (True, "top_layer", True),
        (False, None, False),
        (True, None, False),
    ],
)
def test_move_flips_only_when_the_part_is_on_the_other_side(
    monkeypatch: Any, back: bool, layer: Any, flips: bool
) -> None:
    fp = _footprint(back)
    board = _move_board(fp)
    api = _api(monkeypatch, board)

    assert api.move_component("R1", 20, 30, layer=layer) is True
    assert board.flip_items.called is flips
    expected_back = back if layer is None else BOARD_NAMES.get(layer, _layer_by_name(layer)) == B_CU
    assert (fp.layer == B_CU) is expected_back
    assert (fp.position.x, fp.position.y) == (int(20e6), int(30e6))


def test_move_flips_after_setting_the_rotation(monkeypatch: Any) -> None:
    """As in SWIG, the rotation is set first and KiCad's flip then mirrors it."""
    fp = _footprint(False)
    board = _move_board(fp)
    seen = []
    board.flip_items.side_effect = lambda item: seen.append(item.orientation.degrees) or [item]
    api = _api(monkeypatch, board)

    assert api.move_component("R1", 20, 30, rotation=45, layer="B.Cu") is True
    assert seen == [pytest.approx(45)]


@pytest.mark.parametrize("layer", ["F.SilkS", "In1.Cu", "nonsense"])
def test_move_refuses_an_invalid_layer_before_moving(monkeypatch: Any, layer: str) -> None:
    fp = _footprint(False)
    board = _move_board(fp)
    api = _api(monkeypatch, board)

    with pytest.raises(InvalidLayerError, match=layer):
        api.move_component("R1", 20, 30, layer=layer)
    board.update_items.assert_not_called()
    assert fp.position.x == int(10e6)


@pytest.mark.parametrize("failure", ["raises", "empty"])
def test_a_failed_flip_undoes_the_move(monkeypatch: Any, failure: str) -> None:
    fp = _footprint(False)
    board = _move_board(fp)
    if failure == "raises":
        board.flip_items.side_effect = RuntimeError("unhandled command")
    else:
        board.flip_items.side_effect = lambda item: []
    api = _api(monkeypatch, board)

    with pytest.raises(IPCRequestError, match="10.0.6"):
        api.move_component("R1", 20, 30, rotation=90, layer="B.Cu")
    assert fp.layer == F_CU
    assert (fp.position.x, fp.position.y) == (int(10e6), int(10e6))
    assert fp.orientation.degrees == pytest.approx(30)
    assert board.update_items.call_count == 2  # the move, then the undo


def test_move_without_flip_support_is_refused_before_moving(monkeypatch: Any) -> None:
    fp = _footprint(False)
    board = _move_board(fp)
    del board.flip_items  # kicad-python older than 0.8.0
    api = _api(monkeypatch, board)

    with pytest.raises(IPCRequestError, match="0.8.0"):
        api.move_component("R1", 20, 30, layer="B.Cu")
    board.update_items.assert_not_called()


def test_move_keeps_the_requested_position_after_the_flip(monkeypatch: Any) -> None:
    fp = _footprint(False)
    board = _move_board(fp)

    def flip_elsewhere(item: Any) -> list:
        item.layer = B_CU
        item.position = geometry.Vector2.from_xy(-item.position.x, item.position.y)
        return [item]

    board.flip_items.side_effect = flip_elsewhere
    api = _api(monkeypatch, board)

    assert api.move_component("R1", 20, 30, layer="B.Cu") is True
    assert (fp.position.x, fp.position.y) == (int(20e6), int(30e6))


# --- move_component handler ------------------------------------------------


def test_move_handler_passes_the_layer_on() -> None:
    iface = _iface()

    result = iface._ipc_move_component({"reference": "R1", "x": 1, "y": 2, "layer": "bottom_layer"})

    assert result["success"] is True
    assert iface.ipc_board_api.move_component.call_args.kwargs["layer"] == "bottom_layer"


@pytest.mark.parametrize(
    "error, message",
    [
        (InvalidLayerError("not F.SilkS"), "Invalid layer"),
        (IPCRequestError("needs KiCad 10.0.6"), "Failed to move component"),
    ],
)
def test_move_handler_reports_refusals(error: Exception, message: str) -> None:
    iface = _iface()
    iface.ipc_board_api.move_component.side_effect = error

    result = iface._ipc_move_component({"reference": "R1", "x": 1, "y": 2, "layer": "B.Cu"})

    assert result["success"] is False
    assert result["message"] == message
    assert str(error) in result["errorDetails"]
