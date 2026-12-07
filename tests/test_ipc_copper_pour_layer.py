"""IPC add_copper_pour: the zone goes on the layer it names, or the call is refused.

``IPCBoardAPI.add_zone`` looked the layer up in a table of F.Cu, B.Cu and
In1.Cu..In4.Cu and put any other name on F.Cu: In5.Cu, the board's own name
for a copper layer (``bottom_layer`` on KiCad's pic_programmer demo) or a typo
all poured copper on the front, and the reply still named the requested layer.
It now resolves the layer like ``add_track`` (``_copper_layer``), and the
handler reports an invalid layer as the SWIG path does.
"""

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = pytest.mark.unit

pytest.importorskip("kipy.board_types", reason="kipy (kicad-python) not installed")
pb = pytest.importorskip("kipy.proto.board.board_types_pb2")

from kicad_api.ipc_backend import InvalidLayerError, IPCBoardAPI  # noqa: E402

BoardLayer = pb.BoardLayer
F_CU, B_CU = BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu
IN = {i: BoardLayer.Value(f"BL_In{i}_Cu") for i in range(1, 31)}
BOARD_NAMES = {"top_layer": F_CU, "bottom_layer": B_CU}
SQUARE = [{"x": 0, "y": 0}, {"x": 10, "y": 0}, {"x": 10, "y": 10}, {"x": 0, "y": 10}]


def _layer_by_name(name: str) -> int:
    if name in BOARD_NAMES:
        return BOARD_NAMES[name]
    enum_name = "BL_" + name.replace(".", "_")
    return (
        BoardLayer.Value(enum_name) if enum_name in BoardLayer.keys() else BoardLayer.BL_UNDEFINED
    )


def _api(monkeypatch: Any, enabled: Any) -> tuple:
    board = MagicMock()
    board.get_layer_by_name.side_effect = _layer_by_name
    board.get_enabled_layers.return_value = enabled
    board.get_nets.return_value = []
    api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    monkeypatch.setattr(IPCBoardAPI, "_notify", lambda self, *a, **k: None, raising=False)
    return api, board


SIX_LAYERS = [F_CU, B_CU, IN[1], IN[2], IN[3], IN[4], IN[5], IN[6]]


@pytest.mark.parametrize(
    "layer, expected",
    [
        ("F.Cu", F_CU),
        ("B.Cu", B_CU),
        ("In2.Cu", IN[2]),
        ("In5.Cu", IN[5]),
        ("In6.Cu", IN[6]),
        ("bottom_layer", B_CU),
    ],
)
def test_zone_is_poured_on_the_named_layer(monkeypatch: Any, layer: str, expected: int) -> None:
    api, board = _api(monkeypatch, SIX_LAYERS)

    assert api.add_zone(points=SQUARE, layer=layer) is True

    (zone,) = board.create_items.call_args.args
    assert list(zone.layers) == [expected]


@pytest.mark.parametrize("layer", ["In7.Cu", "F.SilkS", "F.Cu.typo", "Edge.Cuts"])
def test_a_layer_that_is_not_enabled_copper_is_refused(monkeypatch: Any, layer: str) -> None:
    api, board = _api(monkeypatch, SIX_LAYERS)

    with pytest.raises(InvalidLayerError):
        api.add_zone(points=SQUARE, layer=layer)
    board.create_items.assert_not_called()


def _iface() -> Any:
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = True
    iface.board = None
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api.get_nets.return_value = [{"name": "GND", "code": 1}]
    return iface


def test_handler_reports_an_invalid_layer() -> None:
    iface = _iface()
    iface.ipc_board_api.add_zone.side_effect = InvalidLayerError("'In7.Cu' is not enabled")

    result = iface._ipc_add_copper_pour({"layer": "In7.Cu", "net": "GND", "outline": SQUARE})

    assert result["success"] is False
    assert result["message"] == "Invalid layer"
    assert "In7.Cu" in result["errorDetails"]
