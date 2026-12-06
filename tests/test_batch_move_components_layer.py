"""batch_move_components flips by layer ID, so it works on boards with renamed copper layers.

The handler used to compare ``board.GetLayerName(fp.GetLayer())`` with the strings
"F.Cu" and "B.Cu", the bug #658 fixed in ``move_component``. On a board whose
copper layers are renamed (KiCad's ``pic_programmer`` demo calls them
``top_layer`` and ``bottom_layer``), ``layer: "F.Cu"`` flipped a front part to
the back, a second ``layer: "B.Cu"`` flipped it back, and any other layer,
including the board's own names, was silently ignored.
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


def _footprint(flipped: bool):
    footprint = MagicMock()
    state = {"flipped": flipped}
    footprint.IsFlipped.side_effect = lambda: state["flipped"]
    footprint.GetLayer.side_effect = lambda: B_CU if state["flipped"] else F_CU

    def flip(*_args):
        state["flipped"] = not state["flipped"]

    footprint.Flip.side_effect = flip
    return footprint


def _commands(**footprints):
    board = MagicMock()
    board.FindFootprintByReference.side_effect = footprints.get
    board.GetLayerID.side_effect = lambda name: LAYER_IDS.get(name, -1)
    board.GetLayerName.side_effect = lambda lid: "bottom_layer" if lid == B_CU else "top_layer"
    return ComponentCommands(board=board)


def _batch(commands, moves, **extra):
    return commands.batch_move_components({"moves": moves, "save": False, **extra})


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
    footprint = _footprint(flipped)
    commands = _commands(R1=footprint)

    result = _batch(commands, {"R1": {"x": 1, "y": 2, "layer": layer}})

    assert result["success"] is True, result
    assert footprint.Flip.called is flips
    assert footprint.IsFlipped() is (LAYER_IDS[layer] == B_CU)


def test_moving_to_the_back_twice_flips_once():
    footprint = _footprint(False)
    commands = _commands(R1=footprint)

    for _ in range(2):
        assert _batch(commands, {"R1": {"x": 1, "y": 2, "layer": "B.Cu"}})["success"] is True

    assert footprint.Flip.call_count == 1
    assert footprint.IsFlipped() is True


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("layer", ["F.SilkS", "In1.Cu", "nonsense"])
def test_an_invalid_layer_refuses_the_whole_batch(layer, dry_run):
    good, bad = _footprint(False), _footprint(False)
    commands = _commands(R1=good, R2=bad)

    result = _batch(
        commands,
        {"R1": {"x": 1, "y": 2, "layer": "B.Cu"}, "R2": {"x": 3, "y": 4, "layer": layer}},
        dryRun=dry_run,
    )

    assert result["success"] is False
    assert "R2" in result["errorDetails"] and layer in result["errorDetails"]
    for footprint in (good, bad):
        footprint.SetPosition.assert_not_called()
        footprint.Flip.assert_not_called()


def test_no_layer_leaves_the_side_alone():
    footprint = _footprint(True)
    commands = _commands(R1=footprint)

    result = _batch(commands, {"R1": {"x": 1, "y": 2}})

    assert result["success"] is True, result
    footprint.Flip.assert_not_called()


def test_a_failed_batch_flips_a_part_back_before_restoring_its_rotation():
    """Flip() changes the rotation, so the rollback must flip first, then restore it."""
    footprint = _footprint(False)
    old_position, old_orientation = object(), object()
    footprint.GetPosition.return_value = old_position
    footprint.GetOrientation.return_value = old_orientation
    commands = _commands(R1=footprint)
    commands.board.GetFileName.return_value = ""  # saving fails, so the batch rolls back

    result = commands.batch_move_components(
        {"moves": {"R1": {"x": 1, "y": 2, "rotation": 45, "layer": "B.Cu"}}}
    )

    assert result["success"] is False
    assert footprint.IsFlipped() is False
    assert footprint.Flip.call_count == 2
    calls = [c[0] for c in footprint.method_calls if c[0] in ("Flip", "SetOrientation")]
    assert calls[-2:] == ["Flip", "SetOrientation"]
    footprint.SetOrientation.assert_called_with(old_orientation)
    footprint.SetPosition.assert_called_with(old_position)
