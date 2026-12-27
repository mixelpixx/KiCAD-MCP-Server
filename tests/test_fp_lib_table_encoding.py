"""``fp-lib-table`` is UTF-8, whatever the locale encoding is."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.library import LibraryManager


@pytest.mark.unit
def test_non_ascii_rows_are_read_as_utf8(tmp_path):
    # UTF-8 "\u00c1" holds the byte 0x81, which cp1252 cannot decode. On Windows that
    # used to drop every library of the table, not only this row.
    names = ["Plain", "Bauteile_\u00fc", "\u00c1rea"]
    rows = []
    for name in names:
        (tmp_path / f"{name}.pretty").mkdir()
        uri = (tmp_path / f"{name}.pretty").as_posix()
        rows.append(f'  (lib (name "{name}")(type "KiCad")(uri "{uri}")(options "")(descr ""))')
    table = tmp_path / "fp-lib-table"
    table.write_text("\n".join(["(fp_lib_table", *rows, ")", ""]), encoding="utf-8")

    manager = LibraryManager.__new__(LibraryManager)
    manager.project_path = None
    manager.libraries = {}
    manager.footprint_cache = {}
    manager._parse_fp_lib_table(table)

    assert {n: Path(p) for n, p in manager.libraries.items()} == {
        n: tmp_path / f"{n}.pretty" for n in names
    }
