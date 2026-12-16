"""
Tests for net label pin-snapping and connect_to_net richer response.

Covers:
  - add_schematic_net_label with componentRef+pinNumber snaps to exact pin coords
  - add_schematic_net_label without position and without pin ref returns error
  - add_schematic_net_label with unknown pin returns an informative error
  - connect_to_net returns pin_location, label_location, wire_stub on success
  - connect_to_net returns success=False with message on failure
  - connect_passthrough uses new dict return from connect_to_net correctly
  - tool_schemas.py reflects new optional fields
"""

import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Path setup – mirror existing test files
# ---------------------------------------------------------------------------

PYTHON_DIR = Path(__file__).parent.parent / "python"
sys.path.insert(0, str(PYTHON_DIR))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_iface() -> Any:
    """Return a KiCADInterface instance with __init__ stubbed out."""
    for mod in ["pcbnew", "skip"]:
        sys.modules.setdefault(mod, types.ModuleType(mod))
    from kicad_interface import KiCADInterface

    with patch.object(KiCADInterface, "__init__", lambda self, *a, **kw: None):
        return KiCADInterface.__new__(KiCADInterface)


# ---------------------------------------------------------------------------
# 1. Schema tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestAddNetLabelSchema:
    """Verify tool_schemas.py reflects the new add_schematic_net_label API."""

    @pytest.fixture(autouse=True)
    def load_schemas(self) -> Any:
        from schemas.tool_schemas import SCHEMATIC_TOOLS

        self.tools = {t["name"]: t for t in SCHEMATIC_TOOLS}

    def test_position_is_optional(self) -> None:
        schema = self.tools["add_schematic_net_label"]["inputSchema"]
        assert "position" not in schema["required"], "position must not be required"

    def test_component_ref_property_exists(self) -> None:
        schema = self.tools["add_schematic_net_label"]["inputSchema"]
        assert "componentRef" in schema["properties"]

    def test_pin_number_property_exists(self) -> None:
        schema = self.tools["add_schematic_net_label"]["inputSchema"]
        assert "pinNumber" in schema["properties"]

    def test_only_schematic_path_and_net_name_required(self) -> None:
        schema = self.tools["add_schematic_net_label"]["inputSchema"]
        assert set(schema["required"]) == {"schematicPath", "netName"}


@pytest.mark.unit
class TestConnectToNetSchema:
    """Verify tool_schemas.py reflects the richer connect_to_net description."""

    @pytest.fixture(autouse=True)
    def load_schemas(self) -> Any:
        from schemas.tool_schemas import SCHEMATIC_TOOLS

        self.tools = {t["name"]: t for t in SCHEMATIC_TOOLS}

    def test_description_mentions_pin_location(self) -> None:
        desc = self.tools["connect_to_net"]["description"]
        assert "pin_location" in desc

    def test_description_mentions_label_location(self) -> None:
        desc = self.tools["connect_to_net"]["description"]
        assert "label_location" in desc


# ---------------------------------------------------------------------------
# 2. _handle_add_schematic_net_label – unit tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestHandleAddSchematicNetLabelSnapping:
    """Unit tests for the pin-snapping path of _handle_add_schematic_net_label."""

    @pytest.fixture(autouse=True)
    def setup(self) -> Any:
        self.iface = _make_iface()

    # -- happy-path: snap to pin -----------------------------------------

    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[42.0, 13.5])
    def test_snap_uses_pin_coords(self, mock_pin_loc: Any, mock_add_label: Any) -> None:
        result = self.iface._handle_add_schematic_net_label(
            {
                "schematicPath": "/fake/sch.kicad_sch",
                "netName": "VCC",
                "componentRef": "U1",
                "pinNumber": "1",
            }
        )
        assert result["success"] is True
        assert result["actual_position"] == [42.0, 13.5]
        assert result["snapped_to_pin"] == {"component": "U1", "pin": "1"}
        # WireManager.add_label must have been called with the pin coords
        mock_add_label.assert_called_once()
        call_args = mock_add_label.call_args
        assert call_args[0][2] == [42.0, 13.5]  # position positional arg

    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[10.0, 20.0])
    def test_snap_ignores_provided_position(self, mock_pin_loc: Any, mock_add_label: Any) -> None:
        """If both position and componentRef/pinNumber are given, pin coords win."""
        result = self.iface._handle_add_schematic_net_label(
            {
                "schematicPath": "/fake/sch.kicad_sch",
                "netName": "GND",
                "position": [999.0, 999.0],
                "componentRef": "R1",
                "pinNumber": "2",
            }
        )
        assert result["success"] is True
        assert result["actual_position"] == [10.0, 20.0]

    # -- error: pin not found --------------------------------------------

    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=None)
    def test_snap_unknown_pin_returns_error(self, mock_pin_loc: Any) -> None:
        result = self.iface._handle_add_schematic_net_label(
            {
                "schematicPath": "/fake/sch.kicad_sch",
                "netName": "VCC",
                "componentRef": "U99",
                "pinNumber": "99",
            }
        )
        assert result["success"] is False
        assert "U99" in result["message"] or "pin" in result["message"].lower()

    # -- error: no position and no pin ref --------------------------------

    def test_no_position_no_ref_returns_error(self) -> None:
        result = self.iface._handle_add_schematic_net_label(
            {
                "schematicPath": "/fake/sch.kicad_sch",
                "netName": "VCC",
            }
        )
        assert result["success"] is False
        assert "position" in result["message"].lower() or "componentRef" in result["message"]

    # -- happy-path: explicit position ------------------------------------

    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    def test_explicit_position_used_when_no_ref(self, mock_add_label: Any) -> None:
        result = self.iface._handle_add_schematic_net_label(
            {
                "schematicPath": "/fake/sch.kicad_sch",
                "netName": "CLK",
                "position": [55.0, 77.0],
            }
        )
        assert result["success"] is True
        assert result["actual_position"] == [55.0, 77.0]
        assert "snapped_to_pin" not in result

    # -- missing required params -----------------------------------------

    def test_missing_net_name_returns_error(self) -> None:
        result = self.iface._handle_add_schematic_net_label(
            {
                "schematicPath": "/fake/sch.kicad_sch",
                "position": [10.0, 20.0],
            }
        )
        assert result["success"] is False


# ---------------------------------------------------------------------------
# 3. connect_to_net – unit tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestConnectToNetRicherResponse:
    """connect_to_net now returns coordinates instead of a bare bool."""

    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    @patch("commands.wire_manager.WireManager.add_wire", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_angle", return_value=0.0)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[100.0, 50.0])
    def test_success_returns_coordinates(
        self,
        mock_pin_loc: Any,
        mock_pin_angle: Any,
        mock_add_wire: Any,
        mock_add_label: Any,
    ) -> None:
        from commands.connection_schematic import ConnectionManager

        result = ConnectionManager.connect_to_net(Path("/fake/sch.kicad_sch"), "U1", "5", "VCC")
        assert result["success"] is True
        assert result["pin_location"] == [100.0, 50.0]
        assert "label_location" in result
        assert "wire_stub" in result
        # wire_stub is [[pin_x, pin_y], [label_x, label_y]]
        assert result["wire_stub"][0] == [100.0, 50.0]
        assert result["wire_stub"][1] == result["label_location"]

    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=None)
    def test_unknown_pin_returns_failure_dict(self, mock_pin_loc: Any) -> None:
        from commands.connection_schematic import ConnectionManager

        result = ConnectionManager.connect_to_net(Path("/fake/sch.kicad_sch"), "U99", "99", "VCC")
        assert result["success"] is False
        assert "message" in result

    @patch("commands.wire_manager.WireManager.add_wire", return_value=False)
    @patch("commands.pin_locator.PinLocator.get_pin_angle", return_value=0.0)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[10.0, 20.0])
    def test_wire_failure_returns_failure_dict(
        self, mock_pin_loc: Any, mock_pin_angle: Any, mock_add_wire: Any
    ) -> None:
        from commands.connection_schematic import ConnectionManager

        result = ConnectionManager.connect_to_net(Path("/fake/sch.kicad_sch"), "R1", "1", "GND")
        assert result["success"] is False
        assert "message" in result

    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    @patch("commands.wire_manager.WireManager.add_wire", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_angle", return_value=0.0)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[100.0, 50.0])
    def test_net_named_by_a_global_label_gets_a_global_label(
        self,
        mock_pin_loc: Any,
        mock_pin_angle: Any,
        mock_add_wire: Any,
        mock_add_label: Any,
        tmp_path: Path,
    ) -> None:
        """A local label on a sub-sheet is not part of a global net of the same
        name: KiCad puts the pin on its own /child/+3V3 net."""
        from commands.connection_schematic import ConnectionManager

        (tmp_path / "root.kicad_sch").write_text(
            '(kicad_sch\n\t(global_label "+3V3"\n\t\t(shape input)\n\t)\n)\n', encoding="utf-8"
        )
        child = tmp_path / "child.kicad_sch"
        child.write_text("(kicad_sch)\n", encoding="utf-8")

        result = ConnectionManager.connect_to_net(child, "R99", "1", "+3V3")
        assert result["success"] is True
        assert result["label_type"] == "global_label"
        assert mock_add_label.call_args.kwargs["label_type"] == "global_label"

    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    @patch("commands.wire_manager.WireManager.add_wire", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_angle", return_value=0.0)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[100.0, 50.0])
    def test_sub_sheet_in_a_subfolder_finds_the_global_label(
        self,
        mock_pin_loc: Any,
        mock_pin_angle: Any,
        mock_add_wire: Any,
        mock_add_label: Any,
        tmp_path: Path,
    ) -> None:
        """Sub-sheets can live below the project folder; the global label on
        the root sheet one folder up still names the net."""
        from commands.connection_schematic import ConnectionManager

        (tmp_path / "board.kicad_pro").write_text("{}\n", encoding="utf-8")
        (tmp_path / "board.kicad_sch").write_text(
            '(kicad_sch\n\t(global_label "in2"\n\t\t(shape input)\n\t)\n)\n', encoding="utf-8"
        )
        (tmp_path / "sheets").mkdir()
        child = tmp_path / "sheets" / "rp2040.kicad_sch"
        child.write_text("(kicad_sch)\n", encoding="utf-8")

        result = ConnectionManager.connect_to_net(child, "R99", "1", "in2")
        assert result["success"] is True
        assert result["label_type"] == "global_label"
        assert mock_add_label.call_args.kwargs["label_type"] == "global_label"

    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    @patch("commands.wire_manager.WireManager.add_wire", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_angle", return_value=0.0)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[100.0, 50.0])
    def test_other_nets_keep_a_local_label(
        self,
        mock_pin_loc: Any,
        mock_pin_angle: Any,
        mock_add_wire: Any,
        mock_add_label: Any,
        tmp_path: Path,
    ) -> None:
        from commands.connection_schematic import ConnectionManager

        sheet = tmp_path / "board.kicad_sch"
        sheet.write_text(
            '(kicad_sch\n\t(global_label "+3V3"\n\t\t(shape input)\n\t)\n'
            '\t(label "+3V3_EN"\n\t)\n)\n',
            encoding="utf-8",
        )

        result = ConnectionManager.connect_to_net(sheet, "R1", "1", "+3V3_EN")
        assert result["success"] is True
        assert result["label_type"] == "label"
        assert mock_add_label.call_args.kwargs["label_type"] == "label"

    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    @patch("commands.wire_manager.WireManager.add_wire", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_angle", return_value=0.0)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[100.0, 50.0])
    def test_net_named_by_a_power_symbol_gets_that_power_symbol(
        self,
        mock_pin_loc: Any,
        mock_pin_angle: Any,
        mock_add_wire: Any,
        mock_add_label: Any,
        tmp_path: Path,
    ) -> None:
        """Power symbols are global but are not global labels: a local label on
        a sub-sheet left the pin on its own /child/+1V8 net (#634)."""
        from commands.connection_schematic import ConnectionManager

        (tmp_path / "board.kicad_pro").write_text("{}\n", encoding="utf-8")
        (tmp_path / "board.kicad_sch").write_text(POWER_SHEET, encoding="utf-8")
        child = tmp_path / "child.kicad_sch"
        child.write_text("(kicad_sch)\n", encoding="utf-8")

        with patch.object(
            ConnectionManager, "_place_power_symbol", return_value="#PWR0002"
        ) as place:
            result = ConnectionManager.connect_to_net(child, "R99", "1", "+1V8")

        assert result["success"] is True
        assert result["label_type"] == "power_symbol"
        assert result["power_symbol"] == {"reference": "#PWR0002", "lib_id": "MyLib:+1V8"}
        place.assert_called_once_with(
            child,
            "MyLib:+1V8",
            "+1V8",
            result["label_location"],
            source_sheet=tmp_path / "board.kicad_sch",
        )
        mock_add_label.assert_not_called()

    @patch("commands.wire_manager.WireManager.delete_wire", return_value=True)
    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    @patch("commands.wire_manager.WireManager.add_wire", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_angle", return_value=0.0)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[100.0, 50.0])
    def test_a_power_symbol_that_cannot_be_placed_falls_back_to_a_label(
        self,
        mock_pin_loc: Any,
        mock_pin_angle: Any,
        mock_add_wire: Any,
        mock_add_label: Any,
        mock_delete_wire: Any,
        tmp_path: Path,
    ) -> None:
        """A failed placement used to return an error after the stub was written."""
        from commands.connection_schematic import ConnectionManager

        sheet = tmp_path / "board.kicad_sch"
        sheet.write_text(POWER_SHEET, encoding="utf-8")

        with patch.object(
            ConnectionManager,
            "_place_power_symbol",
            side_effect=ValueError("Symbol '+1V8' not found in library 'MyLib'"),
        ):
            result = ConnectionManager.connect_to_net(sheet, "R1", "1", "+1V8")

        assert result["success"] is True
        assert result["label_type"] == "label"
        assert "power_symbol" not in result
        assert "not found in library" in result["warning"]
        assert mock_add_label.call_args.kwargs["label_type"] == "label"
        mock_delete_wire.assert_not_called()

    @patch("commands.wire_manager.WireManager.delete_wire", return_value=True)
    @patch("commands.wire_manager.WireManager.add_label", return_value=False)
    @patch("commands.wire_manager.WireManager.add_wire", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_angle", return_value=0.0)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[100.0, 50.0])
    def test_a_failed_label_removes_the_stub(
        self,
        mock_pin_loc: Any,
        mock_pin_angle: Any,
        mock_add_wire: Any,
        mock_add_label: Any,
        mock_delete_wire: Any,
        tmp_path: Path,
    ) -> None:
        from commands.connection_schematic import ConnectionManager

        sheet = tmp_path / "board.kicad_sch"
        sheet.write_text("(kicad_sch)\n", encoding="utf-8")

        result = ConnectionManager.connect_to_net(sheet, "R1", "1", "SIG")

        assert result["success"] is False
        stub = mock_add_wire.call_args.args[1:]
        mock_delete_wire.assert_called_once_with(sheet, *stub)

    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    @patch("commands.wire_manager.WireManager.add_wire", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_angle", return_value=0.0)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[100.0, 50.0])
    def test_a_local_power_symbol_does_not_name_the_net_elsewhere(
        self,
        mock_pin_loc: Any,
        mock_pin_angle: Any,
        mock_add_wire: Any,
        mock_add_label: Any,
        tmp_path: Path,
    ) -> None:
        """A (power local) symbol names a net only on its own sheet."""
        from commands.connection_schematic import ConnectionManager

        (tmp_path / "board.kicad_pro").write_text("{}\n", encoding="utf-8")
        (tmp_path / "board.kicad_sch").write_text(
            POWER_SHEET.replace("\t\t\t(power)\n", "\t\t\t(power local)\n"), encoding="utf-8"
        )
        child = tmp_path / "child.kicad_sch"
        child.write_text("(kicad_sch)\n", encoding="utf-8")

        with patch.object(ConnectionManager, "_place_power_symbol") as place:
            result = ConnectionManager.connect_to_net(child, "R99", "1", "+1V8")

        assert result["label_type"] == "label"
        place.assert_not_called()

    @patch("commands.wire_manager.WireManager.add_label", return_value=True)
    @patch("commands.wire_manager.WireManager.add_wire", return_value=True)
    @patch("commands.pin_locator.PinLocator.get_pin_angle", return_value=0.0)
    @patch("commands.pin_locator.PinLocator.get_pin_location", return_value=[100.0, 50.0])
    def test_a_symbol_without_the_power_flag_does_not_name_the_net(
        self,
        mock_pin_loc: Any,
        mock_pin_angle: Any,
        mock_add_wire: Any,
        mock_add_label: Any,
        tmp_path: Path,
    ) -> None:
        from commands.connection_schematic import ConnectionManager

        sheet = tmp_path / "board.kicad_sch"
        sheet.write_text(POWER_SHEET.replace("\t\t\t(power)\n", ""), encoding="utf-8")

        result = ConnectionManager.connect_to_net(sheet, "R1", "1", "+1V8")
        assert result["label_type"] == "label"
        assert mock_add_label.call_args.kwargs["label_type"] == "label"


POWER_SHEET = """(kicad_sch
\t(lib_symbols
\t\t(symbol "MyLib:+1V8"
\t\t\t(power)
\t\t\t(property "Reference" "#PWR"
\t\t\t)
\t\t\t(property "Value" "+1V8"
\t\t\t)
\t\t)
\t)
\t(symbol
\t\t(lib_id "MyLib:+1V8")
\t\t(at 10 10 0)
\t\t(unit 1)
\t\t(property "Reference" "#PWR0001"
\t\t)
\t\t(property "Value" "+1V8"
\t\t)
\t)
)
"""


@pytest.mark.unit
def test_placed_power_symbols_maps_values_to_lib_ids() -> None:
    from utils.symbol_instances import placed_power_symbols

    assert placed_power_symbols(POWER_SHEET) == {"+1V8": "MyLib:+1V8"}
    assert placed_power_symbols(POWER_SHEET.replace("\t\t\t(power)\n", "")) == {}
    local = POWER_SHEET.replace("\t\t\t(power)\n", "\t\t\t(power local)\n")
    assert placed_power_symbols(local) == {"+1V8": "MyLib:+1V8"}
    assert placed_power_symbols(local, global_only=True) == {}
    assert placed_power_symbols(POWER_SHEET, global_only=True) == {"+1V8": "MyLib:+1V8"}


EMPTY_CHILD_SHEET = """(kicad_sch
\t(version 20250114)
\t(lib_symbols
\t)
)
"""


@pytest.mark.unit
def test_power_definition_is_copied_from_the_sheet_that_uses_it(tmp_path: Path) -> None:
    """With no library table, the library lookup fails; the definition the
    project already embeds is copied instead."""
    from commands.connection_schematic import ConnectionManager
    from utils.symbol_instances import lib_symbol_definition

    source = tmp_path / "board.kicad_sch"
    source.write_text(POWER_SHEET, encoding="utf-8")
    child = tmp_path / "child.kicad_sch"
    child.write_text(EMPTY_CHILD_SHEET, encoding="utf-8")

    ConnectionManager._copy_power_definition(child, "MyLib:+1V8", source)

    text = child.read_text(encoding="utf-8")
    assert lib_symbol_definition(text, "MyLib:+1V8") == lib_symbol_definition(
        POWER_SHEET, "MyLib:+1V8"
    )
    assert '\t(lib_symbols\n\t\t(symbol "MyLib:+1V8"' in text
    assert text.endswith("\t\t)\n\t)\n)\n")

    # A second copy leaves the sheet alone.
    ConnectionManager._copy_power_definition(child, "MyLib:+1V8", source)
    assert child.read_text(encoding="utf-8") == text


PROJECT_ROOT_SHEET = """(kicad_sch
	(version 20250114)
	(generator "eeschema")
	(uuid "11111111-1111-1111-1111-111111111111")
	(paper "A4")
	(lib_symbols
		(symbol "MyLib:+1V8"
			(power)
			(pin_names
				(offset 0)
			)
			(exclude_from_sim no)
			(in_bom yes)
			(on_board yes)
			(property "Reference" "#PWR"
				(at 0 -3.81 0)
				(effects
					(font
						(size 1.27 1.27)
					)
					(hide yes)
				)
			)
			(property "Value" "+1V8"
				(at 0 3.556 0)
				(effects
					(font
						(size 1.27 1.27)
					)
				)
			)
			(symbol "+1V8_1_1"
				(pin power_in line
					(at 0 0 90)
					(length 0)
					(hide yes)
					(name "+1V8")
					(number "1")
				)
			)
		)
	)
	(symbol
		(lib_id "MyLib:+1V8")
		(at 10 10 0)
		(unit 1)
		(uuid "22222222-2222-2222-2222-222222222222")
		(property "Reference" "#PWR01"
			(at 10 13 0)
		)
		(property "Value" "+1V8"
			(at 10 7 0)
		)
		(instances
			(project "board"
				(path "/11111111-1111-1111-1111-111111111111"
					(reference "#PWR01")
					(unit 1)
				)
			)
		)
	)
	(sheet
		(at 50 50)
		(size 20 20)
		(uuid "33333333-3333-3333-3333-333333333333")
		(property "Sheetname" "child"
			(at 50 49 0)
		)
		(property "Sheetfile" "child.kicad_sch"
			(at 50 71 0)
		)
		(instances
			(project "board"
				(path "/11111111-1111-1111-1111-111111111111"
					(page "2")
				)
			)
		)
	)
	(sheet_instances
		(path "/"
			(page "1")
		)
	)
)
"""


@pytest.mark.unit
def test_power_symbol_is_placed_when_its_library_is_in_no_table(tmp_path: Path) -> None:
    """Placing used to raise "Symbol '+1V8' not found in library 'MyLib'" when
    the project library was missing from every library table."""
    from commands.connection_schematic import ConnectionManager
    from utils.symbol_instances import lib_symbol_definition, placed_power_symbols

    (tmp_path / "board.kicad_pro").write_text("{}\n", encoding="utf-8")
    (tmp_path / "board.kicad_sch").write_text(PROJECT_ROOT_SHEET, encoding="utf-8")
    child = tmp_path / "child.kicad_sch"
    child.write_text(EMPTY_CHILD_SHEET, encoding="utf-8")

    found = ConnectionManager._power_symbol_for_net(child, "+1V8")
    assert found == ("MyLib:+1V8", tmp_path / "board.kicad_sch")
    reference = ConnectionManager._place_power_symbol(
        child, "MyLib:+1V8", "+1V8", [100.0, 50.0], source_sheet=found[1]
    )

    text = child.read_text(encoding="utf-8")
    assert reference.startswith("#PWR")
    assert lib_symbol_definition(text, "MyLib:+1V8") is not None
    assert placed_power_symbols(text) == {"+1V8": "MyLib:+1V8"}


# ---------------------------------------------------------------------------
# 4. connect_passthrough – uses dict return correctly
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestConnectPassthroughUsesDict:
    """connect_passthrough must handle the dict returned by connect_to_net."""

    @patch(
        "commands.connection_schematic.ConnectionManager.connect_to_net",
        return_value={
            "success": True,
            "pin_location": [0, 0],
            "label_location": [2.54, 0],
            "wire_stub": [[0, 0], [2.54, 0]],
            "message": "ok",
        },
    )
    @patch(
        "commands.pin_locator.PinLocator.get_all_symbol_pins",
        side_effect=[{"1": [0.0, 0.0]}, {"1": [10.0, 10.0]}],
    )
    def test_passthrough_succeeds_with_dict_return(self, mock_pins: Any, mock_connect: Any) -> None:
        from commands.connection_schematic import ConnectionManager

        result = ConnectionManager.connect_passthrough(
            Path("/fake/sch.kicad_sch"), "J1", "J2", net_prefix="PIN"
        )
        assert len(result["connected"]) == 1
        assert len(result["failed"]) == 0

    @patch(
        "commands.connection_schematic.ConnectionManager.connect_to_net",
        return_value={"success": False, "message": "pin not found"},
    )
    @patch(
        "commands.pin_locator.PinLocator.get_all_symbol_pins",
        side_effect=[{"1": [0.0, 0.0]}, {"1": [10.0, 10.0]}],
    )
    def test_passthrough_records_failure_with_dict_return(
        self, mock_pins: Any, mock_connect: Any
    ) -> None:
        from commands.connection_schematic import ConnectionManager

        result = ConnectionManager.connect_passthrough(
            Path("/fake/sch.kicad_sch"), "J1", "J2", net_prefix="PIN"
        )
        assert len(result["failed"]) >= 1
