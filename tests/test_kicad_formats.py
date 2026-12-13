"""New file headers carry the revisions of the KiCad that is running (#672).

KiCad refuses a file that declares a newer format than its own writer, so the
revision in a new header cannot be a constant that ignores the install. Where a
project declares a format of its own, that format still decides (#420); this
covers the cases where nothing else does — a new footprint, and a symbol library
outside any project. An install that cannot be identified keeps the values this
server wrote before.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.footprint import FootprintCreator  # noqa: E402
from commands.symbol_creator import symbol_lib_header  # noqa: E402
from utils.kicad_formats import (  # noqa: E402
    REVISIONS,
    footprint_header,
    header,
    major_version,
    running_major,
    symbol_header,
)

pytestmark = pytest.mark.unit


def _running(monkeypatch, build):
    """Make ``pcbnew.GetBuildVersion()`` report *build* for one test."""
    monkeypatch.setattr(sys.modules["pcbnew"], "GetBuildVersion", lambda: build)


def _unreadable(monkeypatch):
    """A pcbnew that answers with something that is not a version string."""
    monkeypatch.setattr(sys.modules["pcbnew"], "GetBuildVersion", lambda: object())


# ── parsing ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "build, expected",
    [
        ("10.0.6", 10),
        ("(10.0.8)", 10),
        ("9.0.9-9.0.9~ubuntu24.04.1", 9),
        ("  9.0.4  ", 9),
        ("", None),
        (None, None),
        ("not a version", None),
    ],
)
def test_major_version(build, expected) -> None:
    assert major_version(build) == expected


def test_running_major_reads_pcbnew(monkeypatch) -> None:
    _running(monkeypatch, "10.0.6")
    assert running_major() == 10
    _running(monkeypatch, "9.0.4")
    assert running_major() == 9
    _unreadable(monkeypatch)
    assert running_major() is None


# ── headers ──────────────────────────────────────────────────────────


def test_footprint_header_follows_running_kicad(monkeypatch) -> None:
    _running(monkeypatch, "10.0.6")
    assert footprint_header() == ("20260206", "10.0")
    _running(monkeypatch, "9.0.4")
    assert footprint_header() == ("20241229", "9.0")


def test_symbol_header_follows_running_kicad(monkeypatch) -> None:
    _running(monkeypatch, "10.0.6")
    assert symbol_header() == ("20251024", "10.0")
    _running(monkeypatch, "9.0.4")
    assert symbol_header() == ("20241209", "9.0")


def test_kicad8_gets_its_own_revisions(monkeypatch) -> None:
    # 8 is a supported install (KICAD8_* paths): its own constants, not the 9
    # pair, which its parser refuses as a future format.
    _running(monkeypatch, "8.0.1")
    assert footprint_header() == ("20240108", "8.0")
    assert symbol_header() == ("20231120", "8.0")


def test_release_with_no_row_keeps_the_previous_constants(monkeypatch) -> None:
    _running(monkeypatch, "7.0.10")
    assert footprint_header() == ("20241229", "9.0")
    assert symbol_header() == ("20241209", "9.0")


def test_unreadable_build_keeps_the_previous_constants(monkeypatch) -> None:
    _unreadable(monkeypatch)
    assert footprint_header() == ("20241229", "9.0")
    assert symbol_header() == ("20241209", "9.0")


def test_header_takes_an_explicit_major() -> None:
    assert header("footprint", 10) == ("20260206", "10.0")
    assert header("symbol", 9) == ("20241209", "9.0")
    assert header("symbol", 8) == ("20231120", "8.0")
    assert header("footprint", 8) == ("20240108", "8.0")
    assert header("symbol", None) is not None


def test_every_release_row_is_complete() -> None:
    for major, row in REVISIONS.items():
        assert set(row) == {"footprint", "symbol", "generator"}, major
        assert row["generator"] == f"{major}.0"


# ── call sites ───────────────────────────────────────────────────────


def test_create_footprint_writes_the_running_revision(monkeypatch, tmp_path: Path) -> None:
    _running(monkeypatch, "10.0.6")
    result = FootprintCreator().create_footprint(str(tmp_path / "lib"), "TestFP")
    assert result["success"], result
    text = Path(result["path"]).read_text(encoding="utf-8")
    assert "(version 20260206)" in text
    assert '(generator_version "10.0")' in text


def test_create_footprint_on_kicad9_writes_the_kicad9_revision(monkeypatch, tmp_path: Path) -> None:
    _running(monkeypatch, "9.0.4")
    result = FootprintCreator().create_footprint(str(tmp_path / "lib"), "TestFP")
    assert result["success"], result
    text = Path(result["path"]).read_text(encoding="utf-8")
    assert "(version 20241229)" in text
    assert '(generator_version "9.0")' in text


def test_symbol_library_outside_a_project_uses_the_running_kicad(
    monkeypatch, tmp_path: Path
) -> None:
    # A global library, nowhere near a .kicad_pro: nothing else declares a format.
    _running(monkeypatch, "10.0.6")
    assert symbol_lib_header(None) == ("20251024", "10.0")
    assert symbol_lib_header(str(tmp_path)) == ("20251024", "10.0")


def test_symbol_library_keeps_the_kicad9_header_when_the_install_is_unknown(
    monkeypatch, tmp_path: Path
) -> None:
    _unreadable(monkeypatch)
    assert symbol_lib_header(None) == ("20241209", "9.0")
    assert symbol_lib_header(str(tmp_path)) == ("20241209", "9.0")


def test_project_format_still_decides_the_symbol_header(monkeypatch, tmp_path: Path) -> None:
    # #420: the project's declared format wins over the install, both ways.
    project = tmp_path / "proj"
    project.mkdir()
    (project / "proj.kicad_pro").write_text('{"meta":{}}\n', encoding="utf-8")
    (project / "proj.kicad_sch").write_text(
        '(kicad_sch (version 20260101) (generator "test")\n(symbol_instances)\n)\n',
        encoding="utf-8",
    )
    _running(monkeypatch, "9.0.4")
    assert symbol_lib_header(str(project)) == ("20251024", "10.0")
