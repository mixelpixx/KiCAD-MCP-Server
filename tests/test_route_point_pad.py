"""Pad-based points ({componentRef, pad}) for route_trace and route_arc_trace.

_get_point looked the pad up with FOOTPRINT.FindPadByName, which KiCad's
pcbnew does not have (the method is FindPadByNumber), so every pad-based
point failed with an AttributeError.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.routing import RoutingCommands  # noqa: E402


class _Footprint:
    """Has only what pcbnew's FOOTPRINT has: FindPadByNumber, no FindPadByName."""

    def __init__(self, pads: dict) -> None:
        self._pads = pads

    def FindPadByNumber(self, number: str):
        return self._pads.get(number)


def _routing(footprints: dict) -> RoutingCommands:
    board = MagicMock(name="board")
    board.FindFootprintByReference.side_effect = footprints.get
    return RoutingCommands(board)


@pytest.mark.unit
def test_pad_point_resolves_to_the_pad_position() -> None:
    pad = MagicMock()
    pad.GetPosition.return_value = "pos-of-R1.2"
    routing = _routing({"R1": _Footprint({"2": pad})})

    assert routing._get_point({"componentRef": "R1", "pad": "2"}) == "pos-of-R1.2"


@pytest.mark.unit
def test_numeric_pad_is_looked_up_as_text() -> None:
    pad = MagicMock()
    routing = _routing({"R1": _Footprint({"1": pad})})

    assert routing._get_point({"componentRef": "R1", "pad": 1}) is pad.GetPosition.return_value


@pytest.mark.unit
@pytest.mark.parametrize(
    "spec, message",
    [
        ({"componentRef": "R9", "pad": "1"}, "Component R9 not found"),
        ({"componentRef": "R1", "pad": "7"}, "Pad 7 not found on R1"),
    ],
)
def test_missing_component_or_pad_is_named(spec, message) -> None:
    routing = _routing({"R1": _Footprint({"1": MagicMock()})})

    with pytest.raises(ValueError, match=message):
        routing._get_point(spec)
