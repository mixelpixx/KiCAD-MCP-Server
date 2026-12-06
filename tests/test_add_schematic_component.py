"""
Tests for add_schematic_component handler, focusing on the unit parameter
for multi-unit symbols (e.g. quad optocouplers, dual op-amps).
"""

import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

TEMPLATES_DIR = Path(__file__).parent.parent / "python" / "templates"
EMPTY_SCH = TEMPLATES_DIR / "empty.kicad_sch"


def _write_temp_sch(content: str) -> Path:
    tmp = tempfile.NamedTemporaryFile(suffix=".kicad_sch", delete=False, mode="w", encoding="utf-8")
    tmp.write(content)
    tmp.close()
    return Path(tmp.name)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _unit_values_in_file(path: Path) -> list[int]:
    """Return all (unit N) values written for symbol instances in the schematic."""
    content = path.read_text()
    # Match top-level symbol instances: (symbol (lib_id ...) (at ...) (unit N) ...)
    return [
        int(n)
        for n in re.findall(r"\(symbol \(lib_id [^)]+\) \(at [^)]+\) \(unit (\d+)\)", content)
    ]


# ---------------------------------------------------------------------------
# Unit tests – create_component_instance
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestCreateComponentInstanceUnit:
    """Tests for DynamicSymbolLoader.create_component_instance unit parameter."""

    def setup_method(self) -> None:
        from commands.dynamic_symbol_loader import DynamicSymbolLoader

        self.DynamicSymbolLoader = DynamicSymbolLoader

    def _loader(self) -> Any:
        return self.DynamicSymbolLoader()

    def test_default_unit_is_1(self, tmp_path: Any) -> None:
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)
        loader = self._loader()
        loader.create_component_instance(
            sch, "Device", "R", reference="R1", value="10k", x=10, y=10
        )
        units = _unit_values_in_file(sch)
        assert 1 in units

    def test_explicit_unit_1(self, tmp_path: Any) -> None:
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)
        loader = self._loader()
        loader.create_component_instance(
            sch, "Device", "R", reference="R1", value="10k", x=10, y=10, unit=1
        )
        units = _unit_values_in_file(sch)
        assert units.count(1) >= 1

    def test_unit_2_written_correctly(self, tmp_path: Any) -> None:
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)
        loader = self._loader()
        loader.create_component_instance(
            sch, "Device", "R", reference="U1", value="TLP291-4", x=10, y=10, unit=2
        )
        units = _unit_values_in_file(sch)
        assert 2 in units

    def test_unit_4_written_correctly(self, tmp_path: Any) -> None:
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)
        loader = self._loader()
        loader.create_component_instance(
            sch, "Device", "R", reference="U1", value="TLP291-4", x=10, y=10, unit=4
        )
        units = _unit_values_in_file(sch)
        assert 4 in units

    def test_instances_block_uses_same_unit(self, tmp_path: Any) -> None:
        """The (instances ...) path block must also record the correct unit number."""
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)
        loader = self._loader()
        loader.create_component_instance(
            sch, "Device", "R", reference="U1", value="val", x=5, y=5, unit=3
        )
        content = sch.read_text()
        # The (unit 3) inside the (instances ...) block
        assert "(unit 3)" in content
        # Count occurrences — should appear at least twice (symbol header + instances)
        assert content.count("(unit 3)") >= 2

    def test_multiple_units_same_reference(self, tmp_path: Any) -> None:
        """Placing units A and B of the same reference produces two distinct unit entries."""
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)
        loader = self._loader()
        loader.create_component_instance(
            sch, "Device", "R", reference="U10", value="TLP291-4", x=10, y=10, unit=1
        )
        loader.create_component_instance(
            sch, "Device", "R", reference="U10", value="TLP291-4", x=10, y=35, unit=2
        )
        units = _unit_values_in_file(sch)
        assert 1 in units
        assert 2 in units


# ---------------------------------------------------------------------------
# Handler-level tests – _handle_add_schematic_component
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestHandlerAddSchematicComponent:
    """Tests for KiCADInterface._handle_add_schematic_component unit plumbing."""

    def _call_handler(self, params: dict) -> dict:
        from kicad_interface import KiCADInterface

        iface = KiCADInterface()
        return iface._handle_add_schematic_component(params)

    def test_missing_schematic_path_returns_error(self) -> None:
        result = self._call_handler({"component": {"type": "R", "library": "Device"}})
        assert result["success"] is False
        assert "path" in result["message"].lower() or "schematic" in result["message"].lower()

    def test_missing_component_returns_error(self, tmp_path: Any) -> None:
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)
        result = self._call_handler({"schematicPath": str(sch)})
        assert result["success"] is False

    def test_flat_jsonrpc_params_are_accepted(self, tmp_path: Any) -> None:
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)
        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "symbol": "Device:R",
                "reference": "R99",
                "value": "10k",
                "x": 10,
                "y": 10,
            }
        )
        assert result["success"] is True, result
        assert result["component_reference"] == "R99"
        assert '"Device:R"' in sch.read_text()

    def test_unit_defaults_to_1_in_handler(self, tmp_path: Any) -> None:
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)
        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": "Device",
                    "type": "R",
                    "reference": "R99",
                    "value": "1k",
                    "x": 10,
                    "y": 10,
                    # no "unit" key — should default to 1
                },
            }
        )
        assert result["success"] is True
        units = _unit_values_in_file(sch)
        assert 1 in units

    def test_unit_2_passed_through_handler(self, tmp_path: Any) -> None:
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)
        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": "Device",
                    "type": "R",
                    "reference": "U10",
                    "value": "TLP291-4",
                    "x": 25,
                    "y": 35,
                    "unit": 2,
                },
            }
        )
        assert result["success"] is True
        units = _unit_values_in_file(sch)
        assert 2 in units


# ---------------------------------------------------------------------------
# Hierarchical sub-sheets — no (sheet_instances ...) block
# ---------------------------------------------------------------------------


# Minimal sub-sheet: same outer (kicad_sch ...) form as a root schematic but
# WITHOUT (sheet_instances ...). Hierarchical KiCad designs only carry that
# block in the root .kicad_sch — every child sheet ends after lib_symbols /
# any placed (symbol ...) blocks. The fix under test must insert new symbol
# instances before the closing paren of (kicad_sch ...) when the marker is
# missing.
SUB_SHEET_NO_SHEET_INSTANCES = """(kicad_sch
\t(version 20260101)
\t(generator "eeschema")
\t(generator_version "10.0")
\t(uuid "bbbb2222-2222-2222-2222-bbbbbbbbbbbb")
\t(paper "A4")
\t(lib_symbols)
)
"""


@pytest.mark.unit
class TestCreateComponentInstanceSubSheet:
    """Hierarchical sub-sheets don't have (sheet_instances ...).

    Before the fix, create_component_instance raised
    'Could not find insertion point in schematic' on any sub-sheet, blocking
    every add_schematic_component call into a hierarchical design's child
    sheet.
    """

    def setup_method(self) -> None:
        from commands.dynamic_symbol_loader import DynamicSymbolLoader

        self.DynamicSymbolLoader = DynamicSymbolLoader

    def _loader(self) -> Any:
        return self.DynamicSymbolLoader()

    def test_sub_sheet_insertion_succeeds(self, tmp_path: Any) -> None:
        sch = tmp_path / "child.kicad_sch"
        sch.write_text(SUB_SHEET_NO_SHEET_INSTANCES, encoding="utf-8")

        ok = self._loader().create_component_instance(
            sch, "Device", "R", reference="R_TEST", value="100k", x=50, y=50
        )

        assert ok is True
        content = sch.read_text(encoding="utf-8")
        assert '"R_TEST"' in content
        assert "100k" in content

    def test_sub_sheet_keeps_outer_form_balanced(self, tmp_path: Any) -> None:
        """The new symbol must land inside (kicad_sch ...), with parens balanced."""
        sch = tmp_path / "child.kicad_sch"
        sch.write_text(SUB_SHEET_NO_SHEET_INSTANCES, encoding="utf-8")

        self._loader().create_component_instance(
            sch, "Device", "R", reference="R_TEST", value="1k", x=10, y=10
        )

        content = sch.read_text(encoding="utf-8")
        assert content.count("(") == content.count(
            ")"
        ), "Inserting into a sub-sheet must keep parens balanced"
        # The outer form must still parse via sexpdata.
        import sexpdata

        parsed = sexpdata.loads(content)
        assert isinstance(parsed, list)
        assert parsed[0] == sexpdata.Symbol("kicad_sch")

    def test_sub_sheet_round_trips_via_sexpdata(self, tmp_path: Any) -> None:
        """The injected symbol must survive a sexpdata load+dump round-trip."""
        import sexpdata

        sch = tmp_path / "child.kicad_sch"
        sch.write_text(SUB_SHEET_NO_SHEET_INSTANCES, encoding="utf-8")

        self._loader().create_component_instance(
            sch, "Device", "R", reference="R_TEST", value="1k", x=10, y=10
        )

        parsed = sexpdata.loads(sch.read_text(encoding="utf-8"))
        # The placed (symbol (lib_id ...) ...) block must be a top-level child of kicad_sch.
        symbol_items = [
            item
            for item in parsed[1:]
            if isinstance(item, list) and len(item) > 0 and item[0] == sexpdata.Symbol("symbol")
        ]
        # Confirm at least one of those carries our reference.
        assert any(
            sexpdata.dumps(s).find('"R_TEST"') >= 0 for s in symbol_items
        ), "Reference 'R_TEST' should appear in a top-level (symbol ...) child"


# ---------------------------------------------------------------------------
# Mirror parameter — known gap
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestAddComponentMirrorParam:
    """ComponentManager.add_component does NOT honor a 'mirror' kwarg today.

    The MCP add_schematic_component tool schema also doesn't expose mirror.
    A mirror is currently only applicable post-add via rotate_schematic_component.

    These tests pin down the silent-drop behavior so a fixture that passes
    'mirror': 'x' and then asserts something against the resulting schematic
    cannot accidentally pass for the wrong reason (the symbol ends up
    unmirrored). If/when add_component grows real mirror support, update both
    tests together — the second test then becomes the positive assertion.

    The schematic is seeded from template_with_symbols.kicad_sch because the
    legacy clone path requires a placed _TEMPLATE_* donor (issue #221 part B
    removed the dynamic-injection fallback, which silently lost components
    for add-then-save callers)."""

    def setup_method(self) -> None:
        from commands.component_schematic import ComponentManager
        from commands.schematic import SchematicManager

        self.ComponentManager = ComponentManager
        self.SchematicManager = SchematicManager

    def _add(self, sch_path: Path, mirror_value: Any) -> None:
        sch = self.SchematicManager.load_schematic(str(sch_path))
        params = {
            "type": "R",
            "reference": "R1",
            "value": "10k",
            "x": 100.0,
            "y": 100.0,
            "rotation": 0,
        }
        if mirror_value is not None:
            params["mirror"] = mirror_value
        self.ComponentManager.add_component(sch, params, sch_path)
        self.SchematicManager.save_schematic(sch, str(sch_path))

    def test_mirror_x_arg_is_silently_dropped(self, tmp_path: Any) -> None:
        sch = tmp_path / "mirror_x.kicad_sch"
        shutil.copy(TEMPLATES_DIR / "template_with_symbols.kicad_sch", sch)
        self._add(sch, "x")
        text = sch.read_text()
        assert "(mirror x)" not in text, (
            "ComponentManager.add_component now appears to honor mirror='x'. "
            "Update _build_mirror_case in test_pin_world_xy_eeschema_truth.py "
            "to drop the post-add mirror application and remove this test."
        )

    def test_mirror_y_arg_is_silently_dropped(self, tmp_path: Any) -> None:
        sch = tmp_path / "mirror_y.kicad_sch"
        shutil.copy(TEMPLATES_DIR / "template_with_symbols.kicad_sch", sch)
        self._add(sch, "y")
        text = sch.read_text()
        assert "(mirror y)" not in text, (
            "ComponentManager.add_component now appears to honor mirror='y'. "
            "See sibling test_mirror_x_arg_is_silently_dropped."
        )


# ---------------------------------------------------------------------------
# Grid snap — placement origin is snapped to the 1.27 mm connection grid so
# pins land on-grid and wires/net-labels can bind electrically.
# ---------------------------------------------------------------------------

WITH_SYMBOLS_SCH = TEMPLATES_DIR / "template_with_symbols.kicad_sch"


@pytest.mark.unit
class TestGridSnap:
    def _loader(self) -> Any:
        from commands.dynamic_symbol_loader import DynamicSymbolLoader

        return DynamicSymbolLoader()

    def test_origin_snapped_to_127_grid(self, tmp_path: Any) -> None:
        """Off-grid placement coordinates are snapped to the 1.27 mm grid."""
        sch = tmp_path / "grid.kicad_sch"
        shutil.copy(WITH_SYMBOLS_SCH, sch)
        # 100 is not a 1.27 multiple → round(100/1.27)*1.27 ≈ 100.33
        self._loader().create_component_instance(
            sch, "Device", "R", reference="R1", value="1k", x=100, y=100
        )
        content = sch.read_text()
        at = re.search(r'\(symbol \(lib_id "Device:R"\) \(at ([\d.]+) ([\d.]+)', content)
        assert at is not None
        for coord in (float(at.group(1)), float(at.group(2))):
            # on-grid ⇔ coord / 1.27 is (near) an integer
            assert abs(round(coord / 1.27) * 1.27 - coord) < 1e-6, f"{coord} off grid"

    def test_on_grid_coordinate_unchanged(self, tmp_path: Any) -> None:
        """A coordinate that is already on-grid stays unchanged (no drift)."""
        sch = tmp_path / "ongrid.kicad_sch"
        shutil.copy(WITH_SYMBOLS_SCH, sch)
        # 101.6 = 80 × 1.27 — already on the grid
        self._loader().create_component_instance(
            sch, "Device", "R", reference="R1", value="1k", x=101.6, y=50.8
        )
        content = sch.read_text()
        at = re.search(r'\(symbol \(lib_id "Device:R"\) \(at ([\d.]+) ([\d.]+)', content)
        assert at is not None
        assert float(at.group(1)) == 101.6
        assert float(at.group(2)) == 50.8

    def test_snapped_value_is_written_exactly_two_decimals(self, tmp_path: Any) -> None:
        """The snapped coordinate is written as e.g. 100.33, not 100.32999..."""
        sch = tmp_path / "clean.kicad_sch"
        shutil.copy(WITH_SYMBOLS_SCH, sch)
        # round(100 / 1.27) * 1.27 = 79 * 1.27, which carries float dust
        # (100.32999999999998) unless the snap rounds the product.
        self._loader().create_component_instance(
            sch, "Device", "R", reference="R1", value="1k", x=100, y=100
        )
        content = sch.read_text()
        at = re.search(r'\(symbol \(lib_id "Device:R"\) \(at ([\d.]+) ([\d.]+)', content)
        assert at is not None
        assert at.group(1) == "100.33", f"file contains {at.group(1)!r}"
        assert at.group(2) == "100.33"

    def test_placed_position_read_back_matches_reference_not_first_lib_id(
        self, tmp_path: Any
    ) -> None:
        """placed_at must report the just-placed instance, not the first same-type one.

        With two resistors in the schematic, a first-match lib_id search finds
        R1's block when R2 was placed — reporting the wrong coordinates and a
        spurious ``snapped`` flag. ``_find_placed_symbol_position`` matches by
        reference instead.
        """
        from commands.schematic_handlers import _find_placed_symbol_position

        sch = tmp_path / "two.kicad_sch"
        shutil.copy(WITH_SYMBOLS_SCH, sch)
        loader = self._loader()
        loader.create_component_instance(
            sch, "Device", "R", reference="R1", value="1k", x=101.6, y=50.8
        )
        loader.create_component_instance(
            sch, "Device", "R", reference="R2", value="10k", x=127, y=63.5
        )
        content = sch.read_text()
        assert _find_placed_symbol_position(content, "R1") == (101.6, 50.8)
        assert _find_placed_symbol_position(content, "R2") == (127.0, 63.5)
        assert _find_placed_symbol_position(content, "R99") is None


# ---------------------------------------------------------------------------
# Power symbols — auto-pick the next free #PWRnn (#524)
# ---------------------------------------------------------------------------

# A power symbol the way KiCad ships it: Reference hidden, Value shown.
# The placed blocks go before (sheet_instances ...), as create_component_instance does.
_POWER_SCH = """(kicad_sch (version 20250114) (generator "test")
  (uuid "{uuid}")
  (paper "A4")
  (lib_symbols
    (symbol "{lib_id}" (power) (in_bom no) (on_board yes)
      (property "Reference" "{ref_placeholder}" (at 0 -6.35 0)
        (effects (font (size 1.27 1.27)) (hide yes))
      )
      (property "Value" "{value}" (at 0 -3.81 0) (effects (font (size 1.27 1.27))))
      (property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))
      (property "Datasheet" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))
    )
  )
{sheet_block}  (sheet_instances (path "/" (page "1")))
)
"""


def _power_sch(
    path: Path,
    uuid: str,
    sheet_block: str = "",
    lib_id: str = "power:GND",
    ref_placeholder: str = "#PWR",
    value: str = "GND",
) -> Path:
    path.write_text(
        _POWER_SCH.format(
            uuid=uuid,
            sheet_block=sheet_block,
            lib_id=lib_id,
            ref_placeholder=ref_placeholder,
            value=value,
        ),
        encoding="utf-8",
    )
    return path


def _write_project_lib(
    tmp_path: Path, lib_name: str, symbol: str, ref_placeholder: str, power: bool
) -> None:
    """A project library with one symbol, registered in the project sym-lib-table.

    *power* decides whether the symbol definition carries the (power) flag.
    """
    flag = " (power)" if power else ""
    (tmp_path / f"{lib_name}.kicad_sym").write_text(
        f'(kicad_symbol_lib (version 20231120) (generator "test")\n'
        f'  (symbol "{symbol}"{flag} (pin_numbers hide) (pin_names hide)\n'
        f'    (property "Reference" "{ref_placeholder}" (at 0 -6.35 0)\n'
        "      (effects (font (size 1.27 1.27)) (hide yes))\n"
        "    )\n"
        f'    (property "Value" "{symbol}" (at 0 -3.81 0) (effects (font (size 1.27 1.27))))\n'
        '    (property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
        '    (property "Datasheet" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
        "  )\n"
        ")\n",
        encoding="utf-8",
    )
    lib_file = tmp_path / f"{lib_name}.kicad_sym"
    (tmp_path / "sym-lib-table").write_text(
        "(sym_lib_table\n"
        f'  (lib (name "{lib_name}")(type "KiCad")(uri "{lib_file}")(options "")(descr ""))\n'
        ")\n",
        encoding="utf-8",
    )


def _placed_power_block(text: str, reference: str, lib_id: str = "power:GND") -> str:
    """The placed *lib_id* block whose Reference property is *reference*."""
    starts = [m.start() for m in re.finditer(rf'\(symbol \(lib_id "{re.escape(lib_id)}"\)', text)]
    assert starts, f"no placed {lib_id} block in schematic"
    for start in reversed(starts):
        depth = 0
        i = start
        while i < len(text):
            if text[i] == "(":
                depth += 1
            elif text[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        block = text[start : i + 1]
        if f'(property "Reference" "{reference}"' in block:
            return block
    raise AssertionError(f"no placed {lib_id} block with reference {reference}")


@pytest.mark.unit
class TestAddSchematicComponentPowerReference:
    """add_schematic_component picks the next free #PWRnn for power symbols (#524).

    Before the fix, placing power:GND with "#PWR?" (or no reference) wrote the
    literal placeholder into the schematic, so every power symbol placed that
    way ended up with the same unannotated reference "#PWR?" — the only
    workaround was cloning a power symbol by hand. (A lone "#PWR?" loads in
    KiCad; the duplicate references are the problem.)
    """

    def _call_handler(self, params: dict) -> dict:
        from kicad_interface import KiCADInterface

        return KiCADInterface()._handle_add_schematic_component(params)

    def _place(
        self,
        sch: Path,
        reference: Any,
        x: float = 100,
        y: float = 100,
        symbol: str = "GND",
        library: str = "power",
    ) -> dict:
        return self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": library,
                    "type": symbol,
                    "reference": reference,
                    "value": symbol,
                    "x": x,
                    "y": y,
                },
            }
        )

    def _seed(self, sch: Path, *references: str, symbol: str = "GND") -> None:
        """Place power symbols with explicit references, via the loader."""
        from commands.dynamic_symbol_loader import DynamicSymbolLoader

        loader = DynamicSymbolLoader(project_path=sch.parent)
        y = 50.8
        for reference in references:
            loader.create_component_instance(
                sch, "power", symbol, reference=reference, value=symbol, x=101.6, y=y
            )
            y += 25.4

    def test_pwr_question_mark_allocates_next_free(self, tmp_path: Any) -> None:
        sch = _power_sch(tmp_path / "test.kicad_sch", "aaaaaaaa-0000-0000-0000-000000000001")
        self._seed(sch, "#PWR01", "#PWR02")

        result = self._place(sch, "#PWR?")

        assert result["success"] is True
        assert result["component_reference"] == "#PWR03"
        text = sch.read_text(encoding="utf-8")
        assert '"#PWR?"' not in text
        block = _placed_power_block(text, "#PWR03")
        assert '(reference "#PWR03")' in block

    def test_missing_reference_allocates_next_free(self, tmp_path: Any) -> None:
        sch = _power_sch(tmp_path / "test.kicad_sch", "aaaaaaaa-0000-0000-0000-000000000001")
        self._seed(sch, "#PWR01", "#PWR02")

        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": "power",
                    "type": "GND",
                    # no "reference" key at all
                    "value": "GND",
                    "x": 100,
                    "y": 100,
                },
            }
        )

        assert result["success"] is True
        assert result["component_reference"] == "#PWR03"
        assert '"#PWR?"' not in sch.read_text(encoding="utf-8")

    def test_explicit_reference_is_left_alone(self, tmp_path: Any) -> None:
        sch = _power_sch(tmp_path / "test.kicad_sch", "aaaaaaaa-0000-0000-0000-000000000001")
        self._seed(sch, "#PWR01", "#PWR02")

        result = self._place(sch, "#PWR07")

        assert result["success"] is True
        assert result["component_reference"] == "#PWR07"
        assert _placed_power_block(sch.read_text(encoding="utf-8"), "#PWR07")

    def test_non_power_symbol_without_reference_is_an_error(self, tmp_path: Any) -> None:
        """The optional reference is power-only: a resistor with no reference is an error."""
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)

        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {"library": "Device", "type": "R", "value": "1k", "x": 10, "y": 10},
            }
        )

        assert result["success"] is False
        assert "reference" in result["message"].lower()
        assert '"X?"' not in sch.read_text(encoding="utf-8")

    def test_non_power_symbol_with_x_question_mark_is_an_error(self, tmp_path: Any) -> None:
        """An explicit "X?" is no reference either: it used to be the silent default."""
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)

        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": "Device",
                    "type": "R",
                    "reference": "X?",
                    "value": "1k",
                    "x": 10,
                    "y": 10,
                },
            }
        )

        assert result["success"] is False
        assert "reference" in result["message"].lower()
        assert '"X?"' not in sch.read_text(encoding="utf-8")

    def test_non_power_symbol_with_empty_reference_is_an_error(self, tmp_path: Any) -> None:
        """An empty reference is no reference either."""
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)

        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": "Device",
                    "type": "R",
                    "reference": "",
                    "value": "1k",
                    "x": 10,
                    "y": 10,
                },
            }
        )

        assert result["success"] is False
        assert "reference" in result["message"].lower()

    def test_non_power_symbol_with_explicit_reference_still_works(self, tmp_path: Any) -> None:
        """Only the omission is an error: an explicit reference places as before."""
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)

        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": "Device",
                    "type": "R",
                    "reference": "R1",
                    "value": "1k",
                    "x": 10,
                    "y": 10,
                },
            }
        )

        assert result["success"] is True
        assert result["component_reference"] == "R1"

    def test_pwr_flag_without_reference_allocates_next_free_flg(self, tmp_path: Any) -> None:
        """power:PWR_FLAG is a power symbol with prefix #FLG, never #PWR (#524)."""
        sch = _power_sch(
            tmp_path / "test.kicad_sch",
            "aaaaaaaa-0000-0000-0000-000000000001",
            lib_id="power:PWR_FLAG",
            ref_placeholder="#FLG",
            value="PWR_FLAG",
        )
        self._seed(sch, "#FLG01", symbol="PWR_FLAG")

        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": "power",
                    "type": "PWR_FLAG",
                    # no "reference" key at all
                    "value": "PWR_FLAG",
                    "x": 100,
                    "y": 100,
                },
            }
        )

        assert result["success"] is True
        assert result["component_reference"] == "#FLG02"
        text = sch.read_text(encoding="utf-8")
        assert '"X?"' not in text
        block = _placed_power_block(text, "#FLG02", lib_id="power:PWR_FLAG")
        assert '(reference "#FLG02")' in block

        # The "#FLG?" placeholder allocates the same way.
        result = self._place(sch, "#FLG?", x=150, symbol="PWR_FLAG")

        assert result["success"] is True
        assert result["component_reference"] == "#FLG03"

    def test_project_library_power_symbol_allocates_next_free(self, tmp_path: Any) -> None:
        """A project-library symbol with the (power) flag is a power symbol too (#524).

        The definition is not in the schematic yet — this is its first placement —
        so the flag is read from the library itself, not from lib_symbols.
        """
        _write_project_lib(tmp_path, "MyLib", "MyGND", "#PWR", power=True)
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)

        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": "MyLib",
                    "type": "MyGND",
                    # no "reference" key at all
                    "value": "MyGND",
                    "x": 100,
                    "y": 100,
                },
            }
        )

        assert result["success"] is True, result
        assert result["component_reference"] == "#PWR01"
        text = sch.read_text(encoding="utf-8")
        assert '"X?"' not in text
        block = _placed_power_block(text, "#PWR01", lib_id="MyLib:MyGND")
        assert '(reference "#PWR01")' in block

    def test_power_symbol_definition_already_in_schematic_allocates_next_free(
        self, tmp_path: Any
    ) -> None:
        """A (power) definition already in lib_symbols counts even with no library file."""
        sch = _power_sch(
            tmp_path / "test.kicad_sch",
            "aaaaaaaa-0000-0000-0000-000000000001",
            lib_id="MyLib:MyGND",
            ref_placeholder="#PWR",
            value="MyGND",
        )
        # No sym-lib-table, no .kicad_sym: the library cannot resolve.

        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": "MyLib",
                    "type": "MyGND",
                    # no "reference" key at all
                    "value": "MyGND",
                    "x": 100,
                    "y": 100,
                },
            }
        )

        assert result["success"] is True, result
        assert result["component_reference"] == "#PWR01"

    def test_project_library_symbol_without_power_flag_still_needs_a_reference(
        self, tmp_path: Any
    ) -> None:
        """The (power) flag is what makes a project-library symbol a power symbol."""
        _write_project_lib(tmp_path, "MyLib", "MyR", "R", power=False)
        sch = tmp_path / "test.kicad_sch"
        shutil.copy(EMPTY_SCH, sch)

        result = self._call_handler(
            {
                "schematicPath": str(sch),
                "component": {
                    "library": "MyLib",
                    "type": "MyR",
                    # no "reference" key at all
                    "value": "1k",
                    "x": 100,
                    "y": 100,
                },
            }
        )

        assert result["success"] is False
        assert "reference" in result["message"].lower()

    def test_number_taken_on_another_sheet_is_not_repicked(self, tmp_path: Any) -> None:
        """#PWR02 lives only on the sub-sheet; the root placement must not reuse it."""
        (tmp_path / "design.kicad_pro").write_text('{"meta":{"version":1}}', encoding="utf-8")
        root_uuid = "aaaaaaaa-0000-0000-0000-000000000001"
        block_uuid = "bbbbbbbb-0000-0000-0000-000000000002"
        sub_uuid = "cccccccc-0000-0000-0000-000000000003"
        sheet_block = (
            "  (sheet (at 50 50) (size 30 20)\n"
            f'    (uuid "{block_uuid}")\n'
            '    (property "Sheet name" "Sub" (at 50 48 0) (effects (font (size 1.27 1.27))))\n'
            '    (property "Sheet file" "sub.kicad_sch" (at 50 72 0)'
            " (effects (font (size 1.27 1.27))))\n"
            "  )\n"
        )
        root = _power_sch(tmp_path / "design.kicad_sch", root_uuid, sheet_block)
        sub = _power_sch(tmp_path / "sub.kicad_sch", sub_uuid)
        self._seed(sub, "#PWR02")

        result = self._place(root, "#PWR?")

        assert result["success"] is True
        assert result["component_reference"] == "#PWR01"
        assert _placed_power_block(root.read_text(encoding="utf-8"), "#PWR01")
