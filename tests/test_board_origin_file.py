"""set_board_origin / get_board_origin on the board file, without pcbnew.

KiCad 11 has no SWIG bindings, so the file path edits the ``(setup ...)``
section of the .kicad_pcb as text: ``(aux_axis_origin X Y)`` and
``(grid_origin X Y)`` in millimetres, the tokens KiCad itself writes.
"""

import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from commands.board.origin import BoardOriginCommands

pytestmark = pytest.mark.unit

PYTHON_ROOT = Path(__file__).resolve().parents[1] / "python"

BOARD = """(kicad_pcb
\t(version 20241229)
\t(generator "pcbnew")
\t(general
\t\t(thickness 1.6)
\t)
\t(paper "A4")
\t(setup
\t\t(pad_to_mask_clearance 0)
\t\t(aux_axis_origin 62.23 153.67)
\t\t(pcbplotparams
\t\t\t(useauxorigin no)
\t\t)
\t)
\t(net 0 "")
\t(gr_text "aux_axis_origin 1 2"
\t\t(at 0 0 0)
\t\t(layer "F.SilkS")
\t)
)
"""


@pytest.fixture()
def commands():
    return BoardOriginCommands()


@pytest.fixture()
def board(tmp_path):
    path = tmp_path / "board.kicad_pcb"
    path.write_text(BOARD, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "setup", ["", "(setup)", "(setup\r\n\t\t(pcbplotparams)\r\n\t)", "(setup (grid_origin 3 4))"]
)
@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
def test_insert_preserves_board_format(commands, board, setup, bom):
    board.write_bytes(bom + f"(kicad_pcb\r\n\t{setup}\r\n)\r\n".encode())
    params = {"boardPath": str(board)}
    assert commands.get_board_origin(params)["success"]
    assert commands.set_board_origin(dict(params, x=1, y=2))["success"]
    data = board.read_bytes()
    assert data.startswith(bom + b"(kicad_pcb")
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert commands.get_board_origin(params)["aux"] == {"x": 1, "y": 2}
    if "grid_origin" in setup:
        assert data.index(b"(aux_axis_origin") < data.index(b"(grid_origin")


def _symlink_or_skip(link, target):
    try:
        link.symlink_to(target)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"Cannot create symlinks: {exc}")


def test_board_symlink_allows_reads_but_rejects_writes_before_open(commands, board, monkeypatch):
    original = board.read_bytes()
    link = board.with_name("link.kicad_pcb")
    _symlink_or_skip(link, board)
    params = {"boardPath": str(link)}
    assert commands.get_board_origin(params)["aux"] == {"x": 62.23, "y": 153.67}

    def fail_open(*args, **kwargs):
        pytest.fail("Opened symlink during write")

    monkeypatch.setattr("commands.board.origin.open", fail_open, raising=False)
    result = commands.set_board_origin(dict(params, x=1, y=2))
    assert result["success"] is False
    assert "symlink" in result["message"].lower()
    assert link.is_symlink() and link.readlink() == board
    assert board.read_bytes() == original


def test_replace_ignores_existing_temp_symlink(commands, board):
    target = board.parent / "unrelated"
    target.write_bytes(b"untouched")
    link = board.with_name(board.name + ".mcp-tmp")
    _symlink_or_skip(link, target)
    result = commands.set_board_origin({"boardPath": str(board), "x": 1, "y": 2})
    assert result["success"], result
    assert target.read_bytes() == b"untouched"
    assert link.is_symlink() and link.resolve() == target
    assert not board.is_symlink()
    assert b"(aux_axis_origin 1 2)" in board.read_bytes()


def test_replace_preserves_mode(commands, board):
    board.chmod(0o640)
    mode = stat.S_IMODE(board.stat().st_mode)
    assert commands.set_board_origin({"boardPath": str(board), "x": 1, "y": 2})["success"]
    assert stat.S_IMODE(board.stat().st_mode) == mode


def test_failed_replace_cleans_up_only_its_temp_file(commands, board, monkeypatch):
    original = board.read_bytes()
    unrelated = board.with_name(board.name + ".mcp-tmp")
    unrelated.write_bytes(b"untouched")

    def fail_replace(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    result = commands.set_board_origin({"boardPath": str(board), "x": 1, "y": 2})
    assert not result["success"] and "replace failed" in result["message"]
    assert board.read_bytes() == original
    assert set(board.parent.iterdir()) == {board, unrelated}
    assert unrelated.read_bytes() == b"untouched"


@pytest.mark.parametrize(
    "decoy",
    [
        '"(grid_origin 3 4)"',
        '(pcbplotparams (outputdirectory "(grid_origin 3 4)"))',
        "(nested (grid_origin 3 4))",
    ],
)
def test_only_direct_setup_origins_are_read_and_replaced(commands, board, decoy):
    text = f"(kicad_pcb (setup {decoy} (grid_origin 5 6)))"
    board.write_text(text, encoding="utf-8")
    params = {"boardPath": str(board)}
    assert commands.get_board_origin(params)["grid"] == {"x": 5, "y": 6}
    assert commands.set_board_origin(dict(params, type="grid", x=7, y=8))["success"]
    assert board.read_text(encoding="utf-8") == text.replace(
        "(grid_origin 5 6)", "(grid_origin 7 8)"
    )


def test_insert_skips_quoted_and_nested_plot_anchors(commands, board):
    prefix = '(kicad_pcb (setup "start\n  (pcbplotparams)" (nested\n  (pcbplotparams))\n'
    suffix = '  (pcbplotparams (outputdirectory "plots"))))'
    board.write_text(prefix + suffix, encoding="utf-8")
    params = {"boardPath": str(board)}
    assert commands.set_board_origin(dict(params, type="grid", x=1, y=2))["success"]
    assert board.read_text(encoding="utf-8") == prefix + "  (grid_origin 1 2)\n" + suffix
    assert commands.get_board_origin(params)["grid"] == {"x": 1, "y": 2}


@pytest.mark.parametrize(
    "x, y, unit",
    [
        (2147.483648, 0, "mm"),
        (0, -2147.483649, "mm"),
        (90000, 0, "mil"),
        (0, float("nan"), "mm"),
        (1e308, 0, "mm"),
    ],
)
def test_invalid_origin_keeps_file_unchanged(commands, board, x, y, unit):
    original = board.read_bytes()
    result = commands.set_board_origin({"boardPath": str(board), "x": x, "y": y, "unit": unit})
    assert not result["success"]
    assert board.read_bytes() == original


def test_signed_nm_limits_round_trip(commands, board):
    params = {"boardPath": str(board), "x": -2147.483648, "y": 2147.483647}
    assert commands.set_board_origin(params)["success"]
    assert commands.get_board_origin(params)["aux"] == {"x": params["x"], "y": params["y"]}


def test_reads_the_origins_kicad_wrote(commands, board):
    result = commands.get_board_origin({"boardPath": str(board)})
    assert result["success"] is True
    assert result["aux"] == {"x": 62.23, "y": 153.67}
    # KiCad leaves out an origin at (0, 0).
    assert result["grid"] == {"x": 0.0, "y": 0.0}


def test_set_aux_replaces_the_token_and_touches_nothing_else(commands, board):
    result = commands.set_board_origin({"boardPath": str(board), "x": 10, "y": 20})
    assert result["success"] is True, result
    assert result["origin"] == {"type": "aux", "x": 10.0, "y": 20.0, "unit": "mm"}

    text = board.read_text(encoding="utf-8")
    assert "\t\t(aux_axis_origin 10 20)\n" in text
    assert text.replace("(aux_axis_origin 10 20)", "(aux_axis_origin 62.23 153.67)") == BOARD
    assert commands.get_board_origin({"boardPath": str(board)})["aux"] == {"x": 10.0, "y": 20.0}


def test_set_grid_inserts_the_token_inside_setup(commands, board):
    result = commands.set_board_origin({"boardPath": str(board), "type": "grid", "x": 5.5, "y": -6})
    assert result["success"] is True, result

    text = board.read_text(encoding="utf-8")
    setup = text[text.index("(setup") : text.index("(net 0")]
    assert "(grid_origin 5.5 -6)" in setup
    assert setup.index("(grid_origin") < setup.index("(pcbplotparams")
    origins = commands.get_board_origin({"boardPath": str(board)})
    assert origins["grid"] == {"x": 5.5, "y": -6.0}
    assert origins["aux"] == {"x": 62.23, "y": 153.67}


def test_both_with_inch_units(commands, board):
    result = commands.set_board_origin(
        {"boardPath": str(board), "type": "both", "x": 1, "y": 0.5, "unit": "inch"}
    )
    assert result["success"] is True, result
    origins = commands.get_board_origin({"boardPath": str(board)})
    assert origins["aux"] == {"x": 25.4, "y": 12.7}
    assert origins["grid"] == {"x": 25.4, "y": 12.7}


def test_board_without_setup_gets_one(commands, tmp_path):
    path = tmp_path / "bare.kicad_pcb"
    path.write_text('(kicad_pcb (version 20240108) (generator "pcbnew"))', encoding="utf-8")
    result = commands.set_board_origin({"boardPath": str(path), "x": 3, "y": 4})
    assert result["success"] is True, result
    assert commands.get_board_origin({"boardPath": str(path)})["aux"] == {"x": 3.0, "y": 4.0}


def test_not_a_board_file_is_refused_and_left_alone(commands, tmp_path):
    path = tmp_path / "junk.kicad_pcb"
    path.write_text("(kicad_sch (version 1)", encoding="utf-8")
    result = commands.set_board_origin({"boardPath": str(path), "x": 1, "y": 2})
    assert result["success"] is False
    assert path.read_text(encoding="utf-8") == "(kicad_sch (version 1)"
    assert commands.get_board_origin({"boardPath": str(path)})["success"] is False


def test_origin_module_imports_and_works_without_pcbnew(tmp_path):
    path = tmp_path / "board.kicad_pcb"
    path.write_text(BOARD, encoding="utf-8")
    script = textwrap.dedent(f"""
        import sys, types
        sys.path.insert(0, {str(PYTHON_ROOT)!r})

        class _NoPcbnew:
            def find_spec(self, name, path=None, target=None):
                if name == "pcbnew" or name.startswith("pcbnew."):
                    raise ImportError("no SWIG bindings in KiCad 11")
                return None

        sys.meta_path.insert(0, _NoPcbnew())
        # Load the module itself, not the commands package, which still pulls
        # in other SWIG modules of #681.
        for name, sub in (("commands", "commands"), ("commands.board", "commands/board")):
            pkg = types.ModuleType(name)
            pkg.__path__ = [{str(PYTHON_ROOT)!r} + "/" + sub]
            sys.modules[name] = pkg
        from commands.board.origin import BoardOriginCommands

        c = BoardOriginCommands()
        r = c.set_board_origin({{"boardPath": {str(path)!r}, "type": "grid", "x": 7, "y": 8}})
        assert r["success"], r
        g = c.get_board_origin({{"boardPath": {str(path)!r}}})
        assert g["grid"] == {{"x": 7.0, "y": 8.0}}, g
        assert "pcbnew" not in sys.modules
        print("ok")
        """)
    result = subprocess.run(
        [sys.executable, "-c", script],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
