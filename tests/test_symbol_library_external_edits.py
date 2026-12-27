"""Libraries that other programs edit while the server runs (#748).

A parts plugin adds a symbol to a library that was already read, and does not
always lay the file out the way KiCad does. The symbol must be found by search
and listing without a restart, and whatever is listed must also be placeable.
"""

import os
import sys
from pathlib import Path

import pytest
import sexpdata

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.dynamic_symbol_loader import DynamicSymbolLoader
from commands.library_symbol import SymbolLibraryCommands, SymbolLibraryManager

NEW = "1812L020_60DR"
HEADER = "(kicad_symbol_lib (version 20231120) (generator other)\n  "


def _symbol(name, newline="\n    ", extra=""):
    return newline.join(
        [
            f'(symbol "{name}"',
            '(property "Reference" "F" (at 0 0 0) (effects (font (size 1.27 1.27))))',
            f'(property "Value" "{name}" (at 0 2 0) (effects (font (size 1.27 1.27))))',
            '(property "Description" "PTC (0.2A" (at 0 4 0) (effects (font (size 1.27 1.27))))',
            *([extra] if extra else []),
            f'(symbol "{name}_1_1" (pin passive line (at 0 0 0) (length 2.54)'
            ' (name "A" (effects (font (size 1.27 1.27))))'
            ' (number "1" (effects (font (size 1.27 1.27)))))))',
        ]
    )


LAYOUTS = {
    "own line": HEADER + _symbol("OLD") + "\n  " + _symbol(NEW) + "\n)\n",
    "behind the previous symbol": HEADER + _symbol("OLD") + _symbol(NEW) + ")",
    "one line": HEADER + _symbol("OLD") + "\n  " + _symbol(NEW, " ") + "\n)\n",
    "whole file on one line": (HEADER + _symbol("OLD") + _symbol(NEW) + ")").replace("\n", " "),
    "extra spaces": HEADER + _symbol(NEW).replace("(symbol ", "(symbol  ") + "\n)\n",
}


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(SymbolLibraryManager, "_get_global_sym_lib_table", lambda self: None)
    _write_table(tmp_path, "Parts")
    _write(tmp_path / "Parts.kicad_sym", HEADER + _symbol("OLD") + "\n)\n")
    return tmp_path


_clock = [1_800_000_000_000_000_000]


def _write(path, text):
    """Write with a new mtime each time, whatever the file system's resolution."""
    path.write_text(text, encoding="utf-8")
    _clock[0] += 10**9
    os.utime(path, ns=(_clock[0], _clock[0]))


def _write_table(project, *names):
    rows = "".join(
        f'  (lib (name "{n}")(type "KiCad")(uri "${{KIPRJMOD}}/{n}.kicad_sym")'
        '(options "")(descr ""))\n'
        for n in names
    )
    _write(project / "sym-lib-table", f"(sym_lib_table\n{rows})\n")


def _names(result):
    assert result["success"], result
    return [s["name"] for s in result["symbols"]]


def test_a_symbol_added_to_a_library_already_read_is_found(project):
    commands = SymbolLibraryCommands(SymbolLibraryManager(project_path=project))
    params = {"projectPath": str(project / "p.kicad_pro")}
    assert _names(commands.search_symbols({"query": NEW, **params})) == []

    _write(project / "Parts.kicad_sym", LAYOUTS["own line"])

    assert _names(commands.search_symbols({"query": NEW, **params})) == [NEW]
    assert _names(commands.list_library_symbols({"library": "Parts", **params})) == ["OLD", NEW]
    assert commands.get_symbol_info({"symbol": f"Parts:{NEW}", **params})["success"]


def test_an_unchanged_library_is_read_once(project, monkeypatch):
    manager = SymbolLibraryManager(project_path=project)
    first = manager.list_symbols("Parts")
    monkeypatch.setattr(manager, "_parse_kicad_sym_file", lambda *a: pytest.fail("read again"))
    assert manager.list_symbols("Parts") is first


def test_a_symbol_rewritten_inside_a_directory_library_is_found(project):
    shards = project / "Shards.kicad_symdir"
    shards.mkdir()
    _write(shards / "A.kicad_sym", HEADER + _symbol("A") + "\n)\n")
    manager = SymbolLibraryManager(project_path=project)
    manager.libraries["Shards"] = str(shards)
    assert [s.name for s in manager.list_symbols("Shards")] == ["A"]

    _write(shards / "A.kicad_sym", HEADER + _symbol("B") + "\n)\n")
    assert [s.name for s in manager.list_symbols("Shards")] == ["B"]


@pytest.mark.parametrize("with_project", [True, False])
def test_a_library_added_to_the_table_is_found(project, with_project):
    commands = SymbolLibraryCommands(SymbolLibraryManager(project_path=project))
    params = {"projectPath": str(project / "p.kicad_pro")} if with_project else {}
    assert commands.list_symbol_libraries(params)["libraries"] == ["Parts"]
    manager = commands.library_manager
    commands.list_symbol_libraries(params)
    assert commands.library_manager is manager, "rebuilt although nothing changed"

    _write(project / "More.kicad_sym", HEADER + _symbol(NEW) + "\n)\n")
    _write_table(project, "Parts", "More")

    assert _names(commands.search_symbols({"query": NEW, **params})) == [NEW]


@pytest.mark.parametrize("layout", LAYOUTS)
def test_every_listed_symbol_can_be_placed(project, layout):
    _write(project / "Parts.kicad_sym", LAYOUTS[layout])
    listed = [s.name for s in SymbolLibraryManager(project_path=project).list_symbols("Parts")]
    assert NEW in listed

    sch = project / "p.kicad_sch"
    sch.write_text(
        '(kicad_sch (version 20250114) (generator "eeschema")\n'
        '  (uuid "11111111-1111-1111-1111-111111111111")\n  (paper "A4")\n'
        "  (lib_symbols\n  )\n"
        '  (sheet_instances (path "/" (page "1")))\n)\n',
        encoding="utf-8",
    )
    DynamicSymbolLoader(project_path=project).add_component(
        sch, "Parts", NEW, reference="F1", value="PTC", x=50.8, y=50.8, project_path=project
    )

    tree = sexpdata.loads(sch.read_text(encoding="utf-8"))
    lib_symbols = next(i for i in tree if isinstance(i, list) and str(i[0]) == "lib_symbols")
    (definition,) = [i for i in lib_symbols[1:] if isinstance(i, list)]
    assert definition[1] == f"Parts:{NEW}"
    units = [i for i in definition if isinstance(i, list) and str(i[0]) == "symbol"]
    assert [u[1] for u in units] == [f"{NEW}_1_1"]
    placed = [i for i in tree if isinstance(i, list) and str(i[0]) == "symbol"]
    assert len(placed) == 1
    properties = {i[1]: i[2] for i in placed[0] if isinstance(i, list) and str(i[0]) == "property"}
    assert properties["Reference"] == "F1"
    assert properties["Description"] == "PTC (0.2A"


@pytest.mark.parametrize("newline", ["\n    ", " "])
def test_a_derived_symbol_on_one_line_keeps_its_parent_body(project, newline):
    child = f'(symbol "{NEW}" (extends "OLD") (property "Value" "child" (at 0 2 0)))'
    _write(project / "Parts.kicad_sym", HEADER + _symbol("OLD", newline) + "\n  " + child + "\n)\n")
    block = DynamicSymbolLoader(project_path=project).extract_symbol_from_library("Parts", NEW)
    tree = sexpdata.loads(block)
    lists = [i for i in tree if isinstance(i, list)]
    assert [i[1] for i in lists if str(i[0]) == "symbol"] == [f"{NEW}_1_1"]
    assert [i[2] for i in lists if str(i[0]) == "property" and i[1] == "Value"] == ["child"]


def test_a_unit_is_not_a_symbol_but_a_symbol_may_be_named_like_one(project):
    loader = DynamicSymbolLoader(project_path=project)
    text = HEADER + _symbol("OLD") + "\n  " + _symbol("SOT_23_5") + "\n)\n"
    assert loader._extract_symbol_block(text, "OLD_1_1") is None
    assert '"SOT_23_5_1_1"' in loader._extract_symbol_block(text, "SOT_23_5")
