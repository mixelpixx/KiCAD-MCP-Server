"""place_component picks the side by layer ID, so it works on boards with renamed copper layers.

The handler flipped only for the literal "B.Cu" and otherwise called
``SetLayer(GetLayerID(layer))``. On a board whose copper layers are renamed
(KiCad's ``pic_programmer`` demo calls them ``top_layer`` and ``bottom_layer``),
``layer: "bottom_layer"`` marked the footprint as on the back while its pads
stayed on the front copper. A non-copper layer such as ``F.SilkS`` put the
footprint on the silkscreen and reported success.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = [pytest.mark.unit, pytest.mark.stub_pcbnew]

import pcbnew as _pcbnew_stub  # noqa: E402

F_CU, B_CU, F_SILKS = 0, 2, 5
LAYER_IDS = {
    "F.Cu": F_CU,
    "B.Cu": B_CU,
    "top_layer": F_CU,
    "bottom_layer": B_CU,
    "F.SilkS": F_SILKS,
}


def _place(layer, monkeypatch):
    from commands.component import ComponentCommands

    board = MagicMock(name="board")
    board.GetLayerID.side_effect = lambda name: LAYER_IDS.get(name, -1)
    library_manager = MagicMock(name="library_manager")
    library_manager.find_footprint.return_value = ("/libs/Resistor_SMD.pretty", "R_0805_2012Metric")
    library_manager.libraries = {"Resistor_SMD": "/libs/Resistor_SMD.pretty"}
    module = MagicMock(name="footprint")
    module.IsFlipped.return_value = False
    monkeypatch.setattr(_pcbnew_stub, "FootprintLoad", MagicMock(return_value=module))
    monkeypatch.setattr(_pcbnew_stub, "VECTOR2I", MagicMock(name="VECTOR2I"))
    monkeypatch.setattr(_pcbnew_stub, "F_Cu", F_CU, raising=False)
    monkeypatch.setattr(_pcbnew_stub, "B_Cu", B_CU, raising=False)
    commands = ComponentCommands(board=board, library_manager=library_manager)
    params = {"componentId": "Resistor_SMD:R_0805_2012Metric", "x": 1, "y": 2}
    if layer is not None:
        params["layer"] = layer
    return commands.place_component(params), board, module


@pytest.mark.parametrize(
    "layer, flips",
    [(None, False), ("F.Cu", False), ("top_layer", False), ("B.Cu", True), ("bottom_layer", True)],
)
def test_back_side_is_reached_by_flipping_under_either_name(layer, flips, monkeypatch):
    result, board, module = _place(layer, monkeypatch)

    assert result["success"] is True, result
    assert module.Flip.called is flips
    # A library footprint is on the front; SetLayer alone would not move its pads.
    module.SetLayer.assert_not_called()
    board.Add.assert_called_once_with(module)


@pytest.mark.parametrize("layer", ["F.SilkS", "In1.Cu", "nonsense"])
def test_a_layer_a_footprint_cannot_be_on_is_refused_before_placing(layer, monkeypatch):
    result, board, module = _place(layer, monkeypatch)

    assert result["success"] is False
    assert layer in result["errorDetails"]
    board.Add.assert_not_called()
