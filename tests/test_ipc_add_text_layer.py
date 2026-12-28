"""IPC layer names resolve on KiCad versions without get_layer_by_name.

KiCad before 10.0.6 can't look a layer name up over IPC, so
``_lookup_board_layer`` maps the name itself. KiCad's default display names
(F.Courtyard, User.Drawings) differ from the canonical names (F.CrtYd,
Dwgs.User) that kipy's enum follows, and only the two silkscreen names were
translated. The others were refused as unknown layers.
"""

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = pytest.mark.unit

pytest.importorskip("kipy.board_types", reason="kipy (kicad-python) not installed")
pb = pytest.importorskip("kipy.proto.board.board_types_pb2")

from kicad_api.ipc_backend import IPCBoardAPI  # noqa: E402

BoardLayer = pb.BoardLayer


def _api(monkeypatch: Any, *enabled: int) -> tuple:
    board = MagicMock()
    board.get_layer_by_name.side_effect = RuntimeError("no handler available for request")
    board.get_enabled_layers.return_value = [BoardLayer.BL_F_Cu, BoardLayer.BL_F_SilkS, *enabled]

    def create_items(item: Any) -> list:
        item.id.value = "created"
        return [item]

    board.create_items.side_effect = create_items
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
    api, board = _api(monkeypatch, expected)

    assert api.add_text(text="REV A", x=1, y=2, layer=layer) is True

    (text,) = board.create_items.call_args.args
    assert text.layer == expected


@pytest.mark.parametrize("layer", ["F.SilkScreen", "User.Eco2"])
def test_a_typo_or_disabled_layer_is_refused(monkeypatch: Any, layer: str) -> None:
    api, board = _api(monkeypatch)

    with pytest.raises(ValueError):
        api.add_text(text="REV A", x=1, y=2, layer=layer)
    board.create_items.assert_not_called()
