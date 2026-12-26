"""Regression: replace_schematic_component corrupted power-symbol text.

Swapping a placed power:GND for power:+3V3 restores the OLD symbol's field
values onto the new one (commands/schematic_batch.py's replace_schematic_component).
Both library Descriptions contain an escaped quote —
``Power symbol creates a global label with name \\"GND\\" , ground`` and
``Power symbol creates a global label with name \\"+3V3\\"`` — and the
property-value regex that applied the restore (kicad_interface.py's
_set_property_in_block, and the sibling Footprint/Value/Reference/
fieldPositions regexes in schematic_handlers.py's edit_schematic_component)
used a naive ``"[^"]*"`` match. That stops at the escaped quote's own ``"``
character, so the new value lands spliced into the middle of the old one and
the file no longer parses:

    (property "Description" "...name \\"GND\\" , ground"+3V3\\""

Every later schematic tool call on the file then fails the same way.

Also covers the behavioural half: a power symbol's Value/Description come
from its own library definition (the net name it creates), not from the
symbol it replaced, so they must never be carried over for a power swap
regardless of the quoting.
"""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

import sexpdata  # noqa: E402

_REAL_POWER_LIB = Path("/usr/share/kicad/symbols/power.kicad_sym")

# Real text from the stock KiCad power library (both contain an escaped
# quote; GND's also has the exact "fused" shape that exposed the bug).
GND_DESCRIPTION = 'Power symbol creates a global label with name "GND" , ground'
V3V3_DESCRIPTION = 'Power symbol creates a global label with name "+3V3"'

_SCH = """(kicad_sch (version 20250114) (generator "test")
  (uuid "aaaaaaaa-0000-0000-0000-000000000001")
  (paper "A4")
  (lib_symbols
    (symbol "power:GND"
      (power global)
      (pin_names (offset 0) (hide yes))
      (in_bom yes) (on_board yes)
      (property "Reference" "#PWR" (at 0 -6.35 0) (effects (font (size 1.27 1.27)) (hide yes)))
      (property "Value" "GND" (at 0 -3.81 0) (effects (font (size 1.27 1.27))))
      (property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))
      (property "Datasheet" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))
      (property "Description" "Power symbol creates a global label with name \\"GND\\" , ground"
        (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes))
      )
      (symbol "GND_0_1"
        (pin power_in line (at 0 0 90) (length 0)
          (name "GND" (effects (font (size 1.27 1.27))))
          (number "1" (effects (font (size 1.27 1.27))))
        )
      )
    )
  )
  (symbol (lib_id "power:GND") (at 100 100 0) (unit 1)
    (in_bom yes) (on_board yes) (dnp no)
    (uuid "bbbbbbbb-0000-0000-0000-000000000002")
    (property "Reference" "#PWR01" (at 100 93.65 0) (effects (font (size 1.27 1.27)) (hide yes)))
    (property "Value" "GND" (at 100 103.81 0) (effects (font (size 1.27 1.27))))
    (property "Footprint" "" (at 100 100 0) (effects (font (size 1.27 1.27)) (hide yes)))
    (property "Datasheet" "" (at 100 100 0) (effects (font (size 1.27 1.27)) (hide yes)))
    (property "Description" "Power symbol creates a global label with name \\"GND\\" , ground"
      (at 100 100 0) (effects (font (size 1.27 1.27)) (hide yes))
    )
    (pin "1" (uuid "cccccccc-0000-0000-0000-000000000003"))
    (instances
      (project "test"
        (path "/" (reference "#PWR01") (unit 1))
      )
    )
  )
  (sheet_instances (path "/" (page "1")))
)
"""


@pytest.mark.skipif(
    not _REAL_POWER_LIB.exists(), reason="needs the real KiCad power symbol library"
)
class TestReplacePowerSymbolDescriptionAndValue:
    def _swap(self, tmp_path, monkeypatch):
        import kicad_interface

        # Pin the backend: the repro is swig-specific, and the module-level
        # KICAD_BACKEND is captured once at import, so an env var set after
        # import (e.g. by a live KiCad found via IPC) would not take effect
        # here, but a direct monkeypatch of the module attribute does.
        monkeypatch.setattr(kicad_interface, "KICAD_BACKEND", "swig")

        sch = tmp_path / "test.kicad_sch"
        sch.write_text(_SCH, encoding="utf-8")

        result = kicad_interface.KiCADInterface().handle_command(
            "replace_schematic_component",
            {
                "schematicPath": str(sch),
                "reference": "#PWR01",
                "newSymbol": "power:+3V3",
                "newRotation": 0,
            },
        )
        return sch, result

    def test_file_stays_parseable(self, tmp_path, monkeypatch):
        sch, result = self._swap(tmp_path, monkeypatch)
        assert result["success"] is True, result

        content = sch.read_text(encoding="utf-8")
        # This is the actual bug: the old code left an unbalanced quoted
        # string here and every later tool call on the file raised
        # AttributeError: 'NoneType' object has no attribute 'start'.
        sexpdata.loads(content)
        assert '(lib_id "power:+3V3")' in content

    def test_value_and_description_come_from_the_new_symbol(self, tmp_path, monkeypatch):
        sch, result = self._swap(tmp_path, monkeypatch)
        assert result["success"] is True, result

        import kicad_interface

        monkeypatch.setattr(kicad_interface, "KICAD_BACKEND", "swig")
        info = kicad_interface.KiCADInterface().handle_command(
            "get_schematic_component",
            {"schematicPath": str(sch), "reference": "#PWR01"},
        )
        assert info["success"] is True, info
        assert (
            info["fields"]["Value"]["value"] == "+3V3"
        ), "Value must follow the new symbol, not GND"
        assert info["fields"]["Description"]["value"] == V3V3_DESCRIPTION
        assert "GND" not in info["fields"]["Description"]["value"]


class TestOldPropertyRestorePatternWasBroken:
    """Pin the failure so the splice bug cannot be quietly reintroduced."""

    def test_naive_value_match_stops_at_the_escaped_quote(self):
        from utils.sexpr_format import escape_sexpr_string

        current_block = f'(property "Description" "{escape_sexpr_string(V3V3_DESCRIPTION)}"'
        naive = re.search(r'(\(property\s+"Description"\s+)"[^"]*"', current_block)
        assert naive is not None
        # The naive pattern's matched span ends at the escaped quote, not at
        # the token's real closing quote — exactly the splice point.
        assert naive.group(0) != current_block, "fixture no longer demonstrates the bug"

    def test_quoted_value_skip_matches_the_whole_token(self):
        from utils.sexpr_format import QUOTED_VALUE_SKIP, escape_sexpr_string

        current_block = f'(property "Description" "{escape_sexpr_string(V3V3_DESCRIPTION)}"'
        fixed = re.search(r'(\(property\s+"Description"\s+)' + QUOTED_VALUE_SKIP, current_block)
        assert fixed is not None
        assert fixed.group(0) == current_block


# A placed power:+3V3 symbol whose Description already holds +3V3's own escaped
# quote, as it looks right after replace_schematic_component's add_component
# step — before the (buggy) field-restore call overwrites it with GND's text.
_PLACED_3V3_SCH = """(kicad_sch (version 20250114) (generator "test")
  (uuid "aaaaaaaa-0000-0000-0000-000000000020")
  (paper "A4")
  (lib_symbols
  )
  (symbol (lib_id "power:+3V3") (at 100 100 0) (unit 1)
    (in_bom yes) (on_board yes) (dnp no)
    (uuid "dddddddd-0000-0000-0000-000000000021")
    (property "Reference" "#PWR01" (at 100 93.65 0) (effects (font (size 1.27 1.27)) (hide yes)))
    (property "Value" "+3V3" (at 100 103.81 0) (effects (font (size 1.27 1.27))))
    (property "Footprint" "" (at 100 100 0) (effects (font (size 1.27 1.27)) (hide yes)))
    (property "Datasheet" "" (at 100 100 0) (effects (font (size 1.27 1.27)) (hide yes)))
    (property "Description" "Power symbol creates a global label with name \\"+3V3\\""
      (at 100 100 0) (effects (font (size 1.27 1.27)) (hide yes))
    )
    (pin "1" (uuid "eeeeeeee-0000-0000-0000-000000000022"))
    (instances
      (project "test"
        (path "/" (reference "#PWR01") (unit 1))
      )
    )
  )
  (sheet_instances (path "/" (page "1")))
)
"""


class TestEditSchematicComponentDoesNotSpliceEscapedPropertyValues:
    """Exercises kicad_interface.py's _set_property_in_block directly — the
    exact call replace_schematic_component makes to restore an old field
    value, and the exact site that produced the real corruption."""

    def test_restoring_an_escaped_value_keeps_the_file_well_formed(self, tmp_path, monkeypatch):
        import kicad_interface

        monkeypatch.setattr(kicad_interface, "KICAD_BACKEND", "swig")
        sch = tmp_path / "test.kicad_sch"
        sch.write_text(_PLACED_3V3_SCH, encoding="utf-8")

        result = kicad_interface.KiCADInterface().handle_command(
            "edit_schematic_component",
            {
                "schematicPath": str(sch),
                "reference": "#PWR01",
                "properties": {"Description": {"value": GND_DESCRIPTION}},
            },
        )
        assert result["success"] is True, result

        content = sch.read_text(encoding="utf-8")
        sexpdata.loads(content)  # must still parse
        from utils.sexpr_format import escape_sexpr_string

        assert f'(property "Description" "{escape_sexpr_string(GND_DESCRIPTION)}"' in content
        desc_line = next(line for line in content.splitlines() if '"Description"' in line)
        assert "+3V3" not in desc_line, "the old value must not be spliced onto the new one"


class TestWritesKeepBackslashes:
    """The new value goes in through re.sub; a plain replacement string would
    read its backslashes as template escapes and halve them."""

    @pytest.mark.parametrize("value", ["C:\\new\\table", "D:\\docs\\", "line1\nline2"])
    @pytest.mark.parametrize("field", ["Value", "Footprint", "Datasheet"])
    def test_an_existing_field_is_written_as_given(self, tmp_path, monkeypatch, field, value):
        import kicad_interface
        from utils.sexpr_format import escape_sexpr_string

        monkeypatch.setattr(kicad_interface, "KICAD_BACKEND", "swig")
        sch = tmp_path / "test.kicad_sch"
        sch.write_text(_PLACED_3V3_SCH, encoding="utf-8")

        change = (
            {"properties": {field: {"value": value}}}
            if field == "Datasheet"
            else {field.lower(): value}
        )
        result = kicad_interface.KiCADInterface().handle_command(
            "edit_schematic_component",
            {"schematicPath": str(sch), "reference": "#PWR01", **change},
        )
        assert result["success"] is True, result
        content = sch.read_text(encoding="utf-8")
        assert f'(property "{field}" "{escape_sexpr_string(value)}"' in content
