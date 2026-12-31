"""Unit tests for flat/nested ``symbol`` support in add_schematic_component (#407)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from commands.schematic_handlers import SchematicHandlersMixin  # noqa: E402


class _DummyHandler(SchematicHandlersMixin):
    def _reload_kicad_schematic(self) -> None:
        return None


def _run_add(tmp_path: Path, params: dict) -> tuple[dict, MagicMock]:
    sch = tmp_path / "test.kicad_sch"
    sch.write_text("(kicad_sch)\n", encoding="utf-8")
    loader = MagicMock()
    loader.placed_instances = []
    handler = _DummyHandler()
    with (
        patch("commands.dynamic_symbol_loader.DynamicSymbolLoader", return_value=loader),
        patch(
            "commands.schematic_handlers.resolve_placement_reference",
            return_value=(
                params.get("reference") or params.get("component", {}).get("reference", "R1"),
                None,
            ),
        ),
        patch("commands.schematic_handlers.instance_report", return_value={}),
    ):
        result = handler._handle_add_schematic_component({"schematicPath": str(sch), **params})
    return result, loader


def test_top_level_symbol_with_library_prefix(tmp_path: Path) -> None:
    result, loader = _run_add(
        tmp_path,
        {"symbol": "Analog_ADC:MCP3008", "reference": "U1", "value": "MCP3008", "x": 10, "y": 20},
    )
    assert result["success"] is True
    assert result["symbol_source"] == "Analog_ADC:MCP3008"
    loader.add_component.assert_called_once()
    args, kwargs = loader.add_component.call_args
    assert args[1] == "Analog_ADC"
    assert args[2] == "MCP3008"
    assert kwargs["reference"] == "U1"
    assert kwargs["value"] == "MCP3008"
    assert kwargs["x"] == 10
    assert kwargs["y"] == 20


def test_nested_symbol_defaults_library_to_device(tmp_path: Path) -> None:
    result, loader = _run_add(
        tmp_path,
        {"component": {"symbol": "C", "reference": "C1"}},
    )
    assert result["success"] is True
    assert result["symbol_source"] == "Device:C"
    args, _ = loader.add_component.call_args
    assert args[1] == "Device"
    assert args[2] == "C"


def test_missing_component_and_symbol_returns_error(tmp_path: Path) -> None:
    result, _ = _run_add(tmp_path, {})
    assert result["success"] is False
    assert result["message"] == "Component definition is required"
