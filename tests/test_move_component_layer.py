"""move_component flips by layer ID, so it works on boards with renamed copper layers.

The handler used to compare ``board.GetLayerName(fp.GetLayer())`` with the strings
"F.Cu" and "B.Cu". On a board whose copper layers are renamed (KiCad's
``pic_programmer`` demo calls them ``top_layer`` and ``bottom_layer``), the
current layer never matched, so ``layer: "F.Cu"`` flipped a top part to the
bottom, a second ``layer: "B.Cu"`` flipped it back to the top, and the board's
own name (``bottom_layer``) did nothing.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

import commands.component as component_module  # noqa: E402
from commands.component import ComponentCommands  # noqa: E402

F_CU, B_CU, F_SILKS = 0, 2, 5
LAYER_IDS = {
    "F.Cu": F_CU,
    "B.Cu": B_CU,
    "top_layer": F_CU,
    "bottom_layer": B_CU,
    "F.SilkS": F_SILKS,
}


@pytest.fixture(autouse=True)
def layer_constants(monkeypatch):
    monkeypatch.setattr(component_module.pcbnew, "F_Cu", F_CU, raising=False)
    monkeypatch.setattr(component_module.pcbnew, "B_Cu", B_CU, raising=False)


def _commands(flipped: bool):
    footprint = MagicMock()
    footprint.IsFlipped.return_value = flipped
    footprint.GetLayer.return_value = B_CU if flipped else F_CU
    board = MagicMock()
    board.FindFootprintByReference.side_effect = lambda ref: footprint if ref == "R1" else None
    board.GetLayerID.side_effect = lambda name: LAYER_IDS.get(name, -1)
    board.GetLayerName.side_effect = lambda lid: "bottom_layer" if lid == B_CU else "top_layer"
    return ComponentCommands(board=board), footprint


def _move(commands, layer):
    return commands.move_component(
        {"reference": "R1", "position": {"x": 1, "y": 2, "unit": "mm"}, "layer": layer}
    )


@pytest.mark.parametrize(
    "flipped, layer, flips",
    [
        (False, "F.Cu", False),
        (False, "top_layer", False),
        (False, "B.Cu", True),
        (False, "bottom_layer", True),
        (True, "B.Cu", False),
        (True, "bottom_layer", False),
        (True, "F.Cu", True),
        (True, "top_layer", True),
    ],
)
def test_flips_only_when_the_part_is_on_the_other_side(flipped, layer, flips):
    commands, footprint = _commands(flipped)

    result = _move(commands, layer)

    assert result["success"] is True, result
    assert footprint.Flip.called is flips


@pytest.mark.parametrize("layer", ["F.SilkS", "In1.Cu", "nonsense"])
def test_a_layer_a_footprint_cannot_be_on_is_refused_before_moving(layer):
    commands, footprint = _commands(False)

    result = _move(commands, layer)

    assert result["success"] is False
    assert layer in result["errorDetails"]
    footprint.SetPosition.assert_not_called()
    footprint.Flip.assert_not_called()


def test_no_layer_leaves_the_side_alone():
    commands, footprint = _commands(True)

    result = commands.move_component({"reference": "R1", "x": 1, "y": 2})

    assert result["success"] is True, result
    footprint.Flip.assert_not_called()
