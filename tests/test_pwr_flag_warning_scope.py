"""batch_connect's PWR_FLAG warning: which nets are rails, and where a flag counts.

Two false warnings, seen building a board in batches of eight parts:
  * a rail flagged in an earlier batch ("+12V") was reported again by every later
    batch, because only the labels of the current batch were matched to the flag;
  * signals containing a rail word ("LED_PWR") were treated as rails.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.schematic_batch import SchematicBatchCommands  # noqa: E402

is_rail = SchematicBatchCommands._is_power_net_name


@pytest.mark.unit
@pytest.mark.parametrize(
    "name",
    [
        "+12V",
        "/+12V",
        "+3V3",
        "+3.3V",
        "+12V_IN",
        "-12V",
        "GND",
        "/GND",
        "GND_ISO",
        "AGND",
        "VDD",
        "VDD_IO",
        "VCCA",
        "VIN",
        "VBUS",
        "PWR",
        "+5VA",
        "+3V3A",
        "3V3",
        "+1V8_IO",
    ],
)
def test_rail_names(name):
    assert is_rail(name)


@pytest.mark.unit
@pytest.mark.parametrize(
    "name",
    [
        "LED_PWR",
        "PWR_GOOD",
        "VIN_SENSE",
        "VBUS_DET",
        "UHP_12VAUX",
        "CAN_TERM",
        "SW_A",
        "GND_SENSE",
        "VCC_EN",
        "+5V_PG",
        "VDD_OK",
        "/GND_SNS",
    ],
)
def test_signal_names(name):
    assert not is_rail(name)


SHEET = """(kicad_sch (version 20250114) (generator "eeschema")
  (wire (pts (xy 100 50) (xy 102.54 50)) (stroke (width 0)) (uuid "w1"))
  (wire (pts (xy 102.54 50) (xy 105.08 50)) (stroke (width 0)) (uuid "w2"))
  (label "+12V" (at 105.08 50 0) (effects (font (size 1.27 1.27))) (uuid "l1"))
  (label "GND" (at 120 60 0) (effects (font (size 1.27 1.27))) (uuid "l2"))
  (label "SPARE" (at 130 70 0) (effects (font (size 1.27 1.27))) (uuid "l3"))
)
"""


@pytest.mark.unit
def test_flag_on_a_stub_wire_finds_its_label(tmp_path):
    sch = tmp_path / "s.kicad_sch"
    sch.write_text(SHEET, encoding="utf-8")
    nets = SchematicBatchCommands._sheet_label_nets_at(str(sch), [(100.0, 50.0)])
    assert nets == {"+12V"}


@pytest.mark.unit
def test_flag_on_a_label_directly(tmp_path):
    sch = tmp_path / "s.kicad_sch"
    sch.write_text(SHEET, encoding="utf-8")
    assert SchematicBatchCommands._sheet_label_nets_at(str(sch), [(120.0, 60.0)]) == {"GND"}
    assert SchematicBatchCommands._sheet_label_nets_at(str(sch), [(10.0, 10.0)]) == set()


TEE_SHEET = """(kicad_sch (version 20250114) (generator "eeschema")
  (wire (pts (xy 100 50) (xy 120 50)) (stroke (width 0)) (uuid "w1"))
  (wire (pts (xy 110 50) (xy 110 40)) (stroke (width 0)) (uuid "w2"))
  (junction (at 110 50) (diameter 0) (color 0 0 0 0) (uuid "j1"))
  (label "+12V" (at 115 50 0) (effects (font (size 1.27 1.27))) (uuid "l1"))
  (label "SPARE" (at 130 50 0) (effects (font (size 1.27 1.27))) (uuid "l2"))
)
"""


@pytest.mark.unit
def test_flag_joined_through_a_t_junction(tmp_path):
    """The flag's stub ends in the middle of the rail wire; the label sits mid-wire too."""
    sch = tmp_path / "s.kicad_sch"
    sch.write_text(TEE_SHEET, encoding="utf-8")
    assert SchematicBatchCommands._sheet_label_nets_at(str(sch), [(110.0, 40.0)]) == {"+12V"}


@pytest.mark.unit
def test_flag_on_the_through_wire_reaches_the_branch(tmp_path):
    sheet = TEE_SHEET.replace("(at 115 50 0)", "(at 110 45 0)")
    sch = tmp_path / "s.kicad_sch"
    sch.write_text(sheet, encoding="utf-8")
    assert SchematicBatchCommands._sheet_label_nets_at(str(sch), [(100.0, 50.0)]) == {"+12V"}
