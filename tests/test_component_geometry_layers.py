"""get_component_geometry finds a footprint's silkscreen and fab drawings by layer ID.

``_items_bbox_on_layers`` compared ``board.GetLayerName(item.GetLayer())`` with
{"F.SilkS", "B.SilkS"}. KiCad (10.0.8 here) names F_SilkS
"F.Silkscreen", so ``silk_bbox`` was always None and ``check_placement_clearance``
never reported ``silk_overlap``.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = [pytest.mark.unit, pytest.mark.stub_pcbnew]

import commands.component as component_module  # noqa: E402
from commands.component import ComponentCommands  # noqa: E402

IDS = {"F_Fab": 30, "B_Fab": 31, "F_SilkS": 40, "B_SilkS": 41, "F_CrtYd": 50, "B_CrtYd": 51}
NAMES = {30: "F.Fab", 31: "B.Fab", 40: "F.Silkscreen", 41: "B.Silkscreen"}


@pytest.fixture(autouse=True)
def layer_constants(monkeypatch):
    for name, value in IDS.items():
        monkeypatch.setattr(component_module.pcbnew, name, value, raising=False)


def _box(x0, y0, x1, y1):
    box = MagicMock()
    box.GetLeft.return_value, box.GetTop.return_value = x0, y0
    box.GetRight.return_value, box.GetBottom.return_value = x1, y1
    box.GetX.return_value, box.GetY.return_value = x0, y0
    box.GetWidth.return_value, box.GetHeight.return_value = x1 - x0, y1 - y0
    return box


def _drawing(layer_id, box):
    item = MagicMock(spec=["GetLayer", "GetBoundingBox"])
    item.GetLayer.return_value = layer_id
    item.GetBoundingBox.return_value = box
    return item


def test_silk_and_fab_drawings_are_found_by_layer_id():
    commands = ComponentCommands(board=MagicMock())
    commands.board.GetLayerName.side_effect = NAMES.get
    silk = _drawing(IDS["F_SilkS"], _box(1_000_000, 1_000_000, 2_000_000, 2_000_000))
    fab = _drawing(IDS["B_Fab"], _box(0, 0, 3_000_000, 3_000_000))
    other = _drawing(99, _box(0, 0, 9_000_000, 9_000_000))

    silk_bbox = commands._items_bbox_on_layers([silk, fab, other], ("F_SilkS", "B_SilkS"))
    fab_bbox = commands._items_bbox_on_layers([silk, fab, other], ("F_Fab", "B_Fab"))

    assert silk_bbox is not None and silk_bbox["width"] == pytest.approx(1.0)
    assert fab_bbox is not None and fab_bbox["width"] == pytest.approx(3.0)


def test_no_drawing_on_the_layers_gives_none():
    commands = ComponentCommands(board=MagicMock())
    other = _drawing(99, _box(0, 0, 1_000_000, 1_000_000))

    assert commands._items_bbox_on_layers([other], ("F_SilkS", "B_SilkS")) is None
