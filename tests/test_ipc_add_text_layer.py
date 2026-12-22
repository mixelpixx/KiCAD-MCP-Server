"""IPC add_text: the text goes on the layer it names, or the call is refused.

``IPCBoardAPI.add_text`` looked the layer up in a table of F.SilkS, B.SilkS,
F.Cu and B.Cu and put any other name on F.SilkS: KiCad's current name
"F.Silkscreen", "F.Fab", "Edge.Cuts", "User.Drawings", "In1.Cu", the board's
own name for a copper layer or a typo all became front silkscreen, and the
call still reported success. The SWIG path accepts any enabled layer and
refuses the rest with "Invalid layer"; the IPC path now does the same.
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
# What KiCad 10.0.8's get_layer_by_name answers, besides the kipy enum names:
# the current canonical names and the board's own names.
ALIASES = {
    "F.Silkscreen": BoardLayer.BL_F_SilkS,
    "B.Silkscreen": BoardLayer.BL_B_SilkS,
    "User.Drawings": BoardLayer.BL_Dwgs_User,
    "top_layer": BoardLayer.BL_F_Cu,
}
ENABLED = [
    BoardLayer.BL_F_Cu,
    BoardLayer.BL_B_Cu,
    BoardLayer.BL_In1_Cu,
    BoardLayer.BL_In2_Cu,
    BoardLayer.BL_F_SilkS,
    BoardLayer.BL_B_SilkS,
    BoardLayer.BL_F_Fab,
    BoardLayer.BL_Edge_Cuts,
    BoardLayer.BL_Dwgs_User,
]


def _layer_by_name(name: str) -> int:
    if name in ALIASES:
        return ALIASES[name]
    enum_name = "BL_" + name.replace(".", "_")
    return (
        BoardLayer.Value(enum_name) if enum_name in BoardLayer.keys() else BoardLayer.BL_UNDEFINED
    )


def _api(monkeypatch: Any) -> tuple:
    board = MagicMock()
    board.get_layer_by_name.side_effect = _layer_by_name
    board.get_enabled_layers.return_value = ENABLED
    api = IPCBoardAPI.__new__(IPCBoardAPI)
    monkeypatch.setattr(IPCBoardAPI, "_get_board", lambda self: board)
    monkeypatch.setattr(IPCBoardAPI, "_notify", lambda self, *a, **k: None, raising=False)
    return api, board


@pytest.mark.parametrize(
    "layer, expected",
    [
        ("F.SilkS", BoardLayer.BL_F_SilkS),
        ("F.Silkscreen", BoardLayer.BL_F_SilkS),
        ("B.Silkscreen", BoardLayer.BL_B_SilkS),
        ("F.Fab", BoardLayer.BL_F_Fab),
        ("Edge.Cuts", BoardLayer.BL_Edge_Cuts),
        ("User.Drawings", BoardLayer.BL_Dwgs_User),
        ("In2.Cu", BoardLayer.BL_In2_Cu),
        ("top_layer", BoardLayer.BL_F_Cu),
    ],
)
def test_text_goes_on_the_named_layer(monkeypatch: Any, layer: str, expected: int) -> None:
    api, board = _api(monkeypatch)

    assert api.add_text(text="REV A", x=1, y=2, layer=layer) is True

    (text,) = board.create_items.call_args.args
    assert text.layer == expected


@pytest.mark.parametrize(
    "layer, expected",
    [
        ("F.SilkS", BoardLayer.BL_F_SilkS),
        ("F.Silkscreen", BoardLayer.BL_F_SilkS),
        ("B.Silkscreen", BoardLayer.BL_B_SilkS),
        ("F.Courtyard", BoardLayer.BL_F_CrtYd),
        ("B.Courtyard", BoardLayer.BL_B_CrtYd),
        ("F.Adhesive", BoardLayer.BL_F_Adhes),
        ("B.Adhesive", BoardLayer.BL_B_Adhes),
        ("User.Drawings", BoardLayer.BL_Dwgs_User),
        ("User.Comments", BoardLayer.BL_Cmts_User),
        ("User.Eco1", BoardLayer.BL_Eco1_User),
        ("User.Eco2", BoardLayer.BL_Eco2_User),
        ("In2.Cu", BoardLayer.BL_In2_Cu),
    ],
)
def test_layer_names_resolve_without_get_layer_by_name(
    monkeypatch: Any, layer: str, expected: int
) -> None:
    """KiCad before 10.0.6 has no get_layer_by_name request, so it raises."""
    api, board = _api(monkeypatch)
    board.get_layer_by_name.side_effect = RuntimeError("no handler available for request")
    board.get_enabled_layers.return_value = [*ENABLED, expected]

    assert api.add_text(text="REV A", x=1, y=2, layer=layer) is True

    (text,) = board.create_items.call_args.args
    assert text.layer == expected


def test_a_typo_is_refused_without_get_layer_by_name(monkeypatch: Any) -> None:
    api, board = _api(monkeypatch)
    board.get_layer_by_name.side_effect = RuntimeError("no handler available for request")

    with pytest.raises(InvalidLayerError):
        api.add_text(text="REV A", x=1, y=2, layer="F.SilkScreen")
    board.create_items.assert_not_called()


@pytest.mark.parametrize("layer", ["F.SilkS.typo", "B.Fab", "In3.Cu"])
def test_an_unknown_or_disabled_layer_is_refused(monkeypatch: Any, layer: str) -> None:
    api, board = _api(monkeypatch)

    with pytest.raises(InvalidLayerError):
        api.add_text(text="REV A", x=1, y=2, layer=layer)
    board.create_items.assert_not_called()


def test_handler_reports_an_invalid_layer() -> None:
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = True
    iface.board = None
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api.add_text.side_effect = InvalidLayerError("Layer 'B.Fab' is not enabled")

    result = iface._ipc_add_text({"text": "REV A", "x": 1, "y": 2, "layer": "B.Fab"})

    assert result["success"] is False
    assert result["message"] == "Invalid layer"
    assert "B.Fab" in result["errorDetails"]
