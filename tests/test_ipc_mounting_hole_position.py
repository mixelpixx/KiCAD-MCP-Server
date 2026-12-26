"""The IPC add_mounting_hole handler reads position {x, y, unit}.

Both the zod schema (``src/tools/board.ts``) and ``tool_schemas.py`` send the
hole's location as ``position: {x, y, unit}``. ``_ipc_add_mounting_hole`` read
only top-level ``x`` and ``y``, so with KiCad running every hole was drawn at
(0, 0), and the unit was never applied.
"""

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = [pytest.mark.unit]

from kipy.util.units import from_mm  # noqa: E402


def _iface() -> Any:
    from kicad_interface import KiCADInterface

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = MagicMock(name="ipc_board_api")
    board = iface.ipc_board_api._get_board.return_value

    def create(fp):
        fp.proto.id.value = "new-hole"
        return [fp]

    board.create_items.side_effect = create
    return iface


def _footprint(iface):
    board = iface.ipc_board_api._get_board.return_value
    (fp,), _ = board.create_items.call_args
    return fp


@pytest.mark.parametrize(
    "position, expected_mm",
    [
        ({"x": 10, "y": 20, "unit": "mm"}, (10, 20)),
        ({"x": 10, "y": 20}, (10, 20)),
        ({"x": 1000, "y": 500, "unit": "mil"}, (25.4, 12.7)),
        ({"x": 1, "y": 2, "unit": "inch"}, (25.4, 50.8)),
    ],
)
def test_hole_is_drawn_at_the_requested_position(position, expected_mm) -> None:
    iface = _iface()

    result = iface._ipc_add_mounting_hole({"position": position, "diameter": 3.2})

    assert result["success"] is True, result
    center = _footprint(iface).position
    assert (center.x, center.y) == (from_mm(expected_mm[0]), from_mm(expected_mm[1]))
    (pad,) = _footprint(iface).definition.pads
    assert pad.position == center
    assert pad.padstack.drill.diameter.x == 3_200_000
    assert result["hole"]["position"] == pytest.approx({"x": expected_mm[0], "y": expected_mm[1]})


def test_flat_xy_still_works() -> None:
    iface = _iface()

    iface._ipc_add_mounting_hole({"x": 10, "y": 20, "diameter": 3.2})

    center = _footprint(iface).position
    assert (center.x, center.y) == (from_mm(10), from_mm(20))


@pytest.mark.parametrize(
    "params",
    [
        {"diameter": 3.2},
        {"position": {"x": 10}, "diameter": 3.2},
        {"position": {"x": 1, "y": 2, "unit": "furlong"}, "diameter": 3.2},
    ],
)
def test_missing_position_or_unknown_unit_is_refused(params) -> None:
    iface = _iface()

    result = iface._ipc_add_mounting_hole(params)

    assert result["success"] is False
    iface.ipc_board_api._get_board.return_value.create_items.assert_not_called()
