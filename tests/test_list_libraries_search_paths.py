"""Unit tests for list_libraries honoring search_paths (#407)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from commands.library import LibraryCommands  # noqa: E402


def test_list_libraries_includes_extra_search_paths(tmp_path: Path) -> None:
    """Extra directories and .pretty paths passed via search_paths are included."""
    parent = tmp_path / "extra_libs"
    parent.mkdir()
    (parent / "Custom_A.pretty").mkdir()
    (parent / "Resistor_SMD.pretty").mkdir()  # duplicate of base library
    (parent / "not_a_lib").mkdir()

    direct_pretty = tmp_path / "Direct_Lib.pretty"
    direct_pretty.mkdir()

    manager = MagicMock()
    manager.list_libraries.return_value = ["Resistor_SMD", "Capacitor_SMD"]

    commands = LibraryCommands(library_manager=manager)
    result = commands.list_libraries(
        {
            "search_paths": [
                str(parent),
                str(direct_pretty),
                str(tmp_path / "missing"),
            ]
        }
    )

    assert result["success"] is True
    assert result["libraries"] == [
        "Resistor_SMD",
        "Capacitor_SMD",
        "Custom_A",
        "Direct_Lib",
    ]
    assert result["count"] == 4


def test_list_libraries_supports_camelcase_search_paths(tmp_path: Path) -> None:
    """searchPaths alias is also accepted for callers using camelCase."""
    pretty_dir = tmp_path / "Camel_Lib.pretty"
    pretty_dir.mkdir()

    manager = MagicMock()
    manager.list_libraries.return_value = []

    commands = LibraryCommands(library_manager=manager)
    result = commands.list_libraries({"searchPaths": [str(pretty_dir)]})

    assert result == {"success": True, "libraries": ["Camel_Lib"], "count": 1}
