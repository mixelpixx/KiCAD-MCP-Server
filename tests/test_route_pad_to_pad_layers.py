"""route_pad_to_pad adds a via between sides by layer ID, so renamed copper layers work.

The handler compared ``board.GetLayerName(fp.GetLayer())`` with "F.Cu" and
"B.Cu". On a board whose copper layers are renamed (KiCad's ``pic_programmer``
demo calls them ``top_layer`` and ``bottom_layer``), neither name matched, so a
front pad and a back pad were joined by one trace on a single layer with no via,
and the tool reported success.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = [pytest.mark.unit, pytest.mark.stub_pcbnew]

import commands.routing as routing_module  # noqa: E402
from commands.routing import RoutingCommands  # noqa: E402

F_CU, B_CU = 0, 2
NAMES = {F_CU: "top_layer", B_CU: "bottom_layer"}


@pytest.fixture(autouse=True)
def layer_constants(monkeypatch):
    monkeypatch.setattr(routing_module.pcbnew, "F_Cu", F_CU, raising=False)
    monkeypatch.setattr(routing_module.pcbnew, "B_Cu", B_CU, raising=False)


def _footprint(ref, layer_id, x_nm):
    pad = MagicMock(name=f"{ref}.1")
    pad.GetNumber.return_value = "1"
    pad.GetPosition.return_value = MagicMock(x=x_nm, y=10_000_000)
    pad.GetNetname.return_value = "SIG"
    fp = MagicMock(name=ref)
    fp.GetReference.return_value = ref
    fp.GetLayer.return_value = layer_id
    fp.Pads.return_value = [pad]
    return fp


def _route(start_side, end_side):
    board = MagicMock(name="board")
    board.GetFootprints.return_value = [
        _footprint("R1", start_side, 10_000_000),
        _footprint("R2", end_side, 20_000_000),
    ]
    board.GetLayerName.side_effect = NAMES.get
    commands = RoutingCommands(board=board)
    commands.route_trace = MagicMock(return_value={"success": True})
    commands.add_via = MagicMock(return_value={"success": True})
    result = commands.route_pad_to_pad(
        {"fromRef": "R1", "fromPad": "1", "toRef": "R2", "toPad": "1"}
    )
    return result, commands


@pytest.mark.parametrize("start_side, end_side", [(F_CU, B_CU), (B_CU, F_CU)])
def test_pads_on_opposite_sides_get_a_via_under_renamed_layers(start_side, end_side):
    result, commands = _route(start_side, end_side)

    assert result["success"] is True, result
    assert result.get("via_added") is True
    via = commands.add_via.call_args.args[0]
    assert (via["from_layer"], via["to_layer"]) == (NAMES[start_side], NAMES[end_side])
    layers = [call.args[0]["layer"] for call in commands.route_trace.call_args_list]
    assert layers == [NAMES[start_side], NAMES[end_side]]


@pytest.mark.parametrize("side", [F_CU, B_CU])
def test_pads_on_the_same_side_get_one_trace(side):
    result, commands = _route(side, side)

    assert result["success"] is True, result
    commands.add_via.assert_not_called()
    commands.route_trace.assert_called_once()
