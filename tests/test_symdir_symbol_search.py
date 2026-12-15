"""Symbol listing and search over KiCad 10 sharded (``.kicad_symdir``) libraries.

KiCad 10 ships its stock symbol libraries as ``<Lib>.kicad_symdir`` directories
holding one ``<Symbol>.kicad_sym`` file per symbol, and the stock sym-lib-table
points at those directories. ``SymbolLibraryManager._parse_kicad_sym_file`` used
to ``open()`` the library path directly, which raised ``IsADirectoryError`` for
every symdir library. The error was caught and logged, so the library parsed as
empty, and ``search_symbols`` / ``list_library_symbols`` found no stock symbols
at all.
"""

import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands import library_symbol as library_symbol_mod  # noqa: E402
from commands.library_symbol import SymbolLibraryManager  # noqa: E402


def _shard(name: str, value: str, description: str, extends: str = "") -> str:
    extends_clause = f' (extends "{extends}")' if extends else ""
    return (
        "(kicad_symbol_lib (version 20241209) (generator test)\n"
        f'  (symbol "{name}"{extends_clause} (in_bom yes) (on_board yes)\n'
        f'    (property "Reference" "U" (at 0 0 0))\n'
        f'    (property "Value" "{value}" (at 0 0 0))\n'
        f'    (property "Description" "{description}" (at 0 0 0))\n'
        "  )\n"
        ")\n"
    )


@pytest.fixture(autouse=True)
def _isolated_parse_cache(monkeypatch):
    """The process-wide parse cache must not leak between tests."""
    monkeypatch.setattr(library_symbol_mod, "_SYMBOL_CACHE_BY_PATH", {})


@pytest.fixture
def symdir(tmp_path: Path) -> Path:
    lib = tmp_path / "Amplifier_Operational.kicad_symdir"
    lib.mkdir()
    (lib / "LM358.kicad_sym").write_text(
        _shard("LM358", "LM358", "Low-Power, Dual Operational Amplifiers"), encoding="utf-8"
    )
    (lib / "LM2904.kicad_sym").write_text(
        _shard("LM2904", "LM2904", "Dual op-amp, automotive grade", extends="LM358"),
        encoding="utf-8",
    )
    # Anything that is not a shard must be ignored, not parsed.
    (lib / "README.txt").write_text("not a symbol", encoding="utf-8")
    return lib


def _manager(libraries: dict) -> SymbolLibraryManager:
    """A manager over explicit libraries, skipping table discovery and warm-up."""
    manager = SymbolLibraryManager.__new__(SymbolLibraryManager)
    manager.project_path = None
    manager.libraries = {nick: str(path) for nick, path in libraries.items()}
    manager.symbol_cache = {}
    manager._cache_lock = threading.Lock()
    return manager


@pytest.mark.unit
def test_list_symbols_reads_every_shard(symdir):
    symbols = _manager({"Amplifier_Operational": symdir}).list_symbols("Amplifier_Operational")

    assert sorted(s.name for s in symbols) == ["LM2904", "LM358"]
    assert {s.full_ref for s in symbols} == {
        "Amplifier_Operational:LM358",
        "Amplifier_Operational:LM2904",
    }
    by_name = {s.name: s for s in symbols}
    assert by_name["LM358"].description == "Low-Power, Dual Operational Amplifiers"
    assert by_name["LM2904"].value == "LM2904"


@pytest.mark.unit
def test_search_finds_symbol_in_symdir_library(symdir):
    results = _manager({"Amplifier_Operational": symdir}).search_symbols("LM358")

    assert "Amplifier_Operational:LM358" in [s.full_ref for s in results]


@pytest.mark.unit
def test_symdir_and_single_file_libraries_coexist(symdir, tmp_path):
    single = tmp_path / "Device.kicad_sym"
    single.write_text(_shard("R", "R", "Resistor"), encoding="utf-8")
    manager = _manager({"Amplifier_Operational": symdir, "Device": single})

    assert [s.full_ref for s in manager.list_symbols("Device")] == ["Device:R"]
    assert len(manager.list_symbols("Amplifier_Operational")) == 2


@pytest.mark.unit
def test_shard_edited_in_place_is_not_served_from_cache(symdir):
    """Rewriting a shard leaves the directory's own mtime unchanged, but the
    process-wide cache must still notice and re-parse."""
    nick = "Amplifier_Operational"
    first = _manager({nick: symdir}).list_symbols(nick)
    assert {s.name: s.value for s in first}["LM358"] == "LM358"

    dir_stat = os.stat(symdir)
    shard = symdir / "LM358.kicad_sym"
    shard.write_text(
        _shard("LM358", "LM358-EDITED", "Low-Power, Dual Operational Amplifiers"),
        encoding="utf-8",
    )
    bumped = time.time_ns() + 1_000_000_000
    os.utime(shard, ns=(bumped, bumped))
    # Pin the directory's mtime back so only the shard looks changed.
    os.utime(symdir, ns=(dir_stat.st_atime_ns, dir_stat.st_mtime_ns))

    second = _manager({nick: symdir}).list_symbols(nick)
    assert {s.name: s.value for s in second}["LM358"] == "LM358-EDITED"
