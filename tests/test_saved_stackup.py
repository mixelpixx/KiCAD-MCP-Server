"""Saved physical stackup edits without SWIG or an implicit board switch."""

from unittest.mock import MagicMock

import pytest
from commands.stackup import StackupCommands

pytestmark = pytest.mark.unit
BOARD = b"""(kicad_pcb (version 20261031)
 (general (thickness 1.6))
 (layers (0 "F.Cu" signal "TOP") (2 "B.Cu" signal))
 (setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035))
 (layer "dielectric 1" (type "core") (thickness 1.53 locked))
 (layer "B.Cu" (type "copper") (thickness 0.035))))
 (gr_text "unrelated (stackup)"))\n"""


@pytest.fixture
def saved(tmp_path):
    from kicad_interface import KiCADInterface

    path = tmp_path / "board.kicad_pcb"
    path.write_bytes(BOARD)
    i = KiCADInterface.__new__(KiCADInterface)
    i.board = None
    i.session_backend = None
    i.session_board_path = None
    i.use_ipc = False
    i.ipc_backend = None
    i.ipc_board_api = None
    i._try_enable_ipc_backend = MagicMock()
    i._auto_save_backup_keep = 20
    i._auto_save_board = MagicMock()
    i._reload_stackup_file = MagicMock()
    i.command_routes = {"set_stackup_layer": StackupCommands(None, i).set_stackup_layer}
    yield i, path
    i._auto_save_board.assert_not_called()
    i._reload_stackup_file.assert_not_called()
    assert i.board is None


def call(saved, **params):
    i, path = saved
    return i.handle_command(
        "set_stackup_layer", {"boardPath": str(path), "layer": "TOP", "thicknessMm": 0.07, **params}
    )


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
@pytest.mark.parametrize("eol", [b"\n", b"\r\n"])
def test_saved_alias_and_format(saved, bom, eol):
    _, path = saved
    original = bom + BOARD.replace(b"\n", eol)
    path.write_bytes(original)
    result = call(saved)
    assert result["success"] and result["_backend"] == "file" and not result["_realtime"], result
    assert result["layer"]["layerId"] == 0 and result["layer"]["name"] == "TOP"
    assert path.read_bytes() == original.replace(b"1.6)", b"1.635)").replace(b"0.035)", b"0.07)", 1)
    (backup,) = (path.parent / ".mcp-backups").iterdir()
    assert backup.read_bytes() == original


@pytest.mark.parametrize(
    "bad",
    [
        BOARD.replace(b"(general", b"(dummy (general (thickness 7))) (general"),
        BOARD.replace(b"(setup", b'(dummy (stackup (layer "X"))) (setup'),
        BOARD.replace(b"1.53 locked", b"2147.48 locked"),
        BOARD.replace(b"(general (thickness 1.6))", b""),
        BOARD.replace(b"(general (thickness 1.6))", b"(general)"),
    ],
)
def test_invalid_structure_or_total(saved, bad):
    _, path = saved
    path.write_bytes(bad)
    assert not call(saved)["success"]
    assert path.read_bytes() == bad


def test_mixed_newlines(saved):
    _, path = saved
    original = BOARD.replace(b'"F.Cu" (type', b'"F.Cu"\r\n (type').replace(
        b'(type "copper") ', b'(type "copper")\n ', 1
    )
    path.write_bytes(original)
    assert call(saved)["success"]
    assert path.read_bytes() == original.replace(b"1.6)", b"1.635)").replace(b"0.035)", b"0.07)", 1)


@pytest.mark.parametrize("mode", ["closed", "busy", "restarted", "locked", "error", "missing"])
def test_dispatch_after_ipc_disconnect(tmp_path, monkeypatch, mode):
    from kicad_interface import KiCADInterface

    path = tmp_path / "board.kicad_pcb"
    path.write_bytes(BOARD)
    i = KiCADInterface.__new__(KiCADInterface)
    i.board = None
    i.session_backend = "ipc"
    i.session_board_path = str(path)
    i.use_ipc = True
    i.ipc_backend = MagicMock()
    i.ipc_backend.is_connected.return_value = False
    i.ipc_backend.get_open_board_path.return_value = None
    i.ipc_board_api = None
    i._try_enable_ipc_backend = MagicMock()
    i._auto_save_backup_keep = 20
    i._auto_save_board = MagicMock(return_value={"saved": True})
    i._reload_stackup_file = MagicMock(return_value=True)
    loaded = MagicMock()
    loaded.GetFileName.return_value = str(path)
    i._safe_load_board = MagicMock(return_value=loaded)
    i._dirty_state = MagicMock(return_value={"dirty": False})
    i._record_board_signature = MagicMock()
    commands = StackupCommands(None, i)
    i._update_command_handlers = lambda: setattr(commands, "board", i.board)
    i.command_routes = {"set_stackup_layer": commands.set_stackup_layer}
    running = MagicMock(return_value=mode == "busy")
    if mode == "restarted":
        running.side_effect = [False, False, True]
    if mode == "locked":
        path.with_name("~board.kicad_pcb.lck").touch()
    if mode in ("error", "missing"):
        from utils import kicad_process

        probe = MagicMock(return_value=MagicMock(returncode=2))
        if mode == "missing":
            probe.side_effect = FileNotFoundError("pgrep")
        monkeypatch.setattr(kicad_process.platform, "system", lambda: "Linux")
        monkeypatch.setattr(kicad_process.subprocess, "run", probe)
    else:
        monkeypatch.setattr("kicad_interface.KiCADProcessManager.is_running", running)
    result = i.handle_command("set_stackup_layer", {"index": 0, "thicknessMm": 0.07})
    if mode == "closed":
        assert result["success"] and i.session_backend == "swig", result
        i._safe_load_board.assert_called_once_with(str(path))
        i._reload_stackup_file.assert_called_once()
        i._auto_save_board.assert_called_once()
        assert b"(thickness 0.07)" in path.read_bytes()
    else:
        assert not result["success"], result
        if mode in ("error", "missing"):
            i._safe_load_board.assert_not_called()
        i._auto_save_board.assert_not_called()
        assert path.read_bytes() == BOARD


def test_inline_material(saved):
    _, path = saved
    result = call(
        saved,
        layer="dielectric 1",
        material='A "B"',
        epsilonR=4.2,
        lossTangent=0.01,
        thicknessMm=1.5,
    )
    assert result["success"], result
    assert result["layer"]["material"] == 'A "B"'
    assert path.read_bytes().count(b"(layer ") == 3
    assert b"(thickness 1.5 locked)" in path.read_bytes()


@pytest.mark.parametrize(
    "params",
    [
        dict(thicknessMm=float("inf")),
        dict(thicknessMm=float("nan")),
        dict(thicknessMm=1e-10),
        dict(thicknessMm=3000),
        dict(index=1),
        dict(pcbPath="other"),
        dict(layer="dielectric 1", material="a\0b"),
        dict(layer="dielectric 1", epsilonR=float("nan")),
    ],
)
def test_invalid(saved, params):
    assert not call(saved, **params)["success"]
    assert saved[1].read_bytes() == BOARD


@pytest.mark.parametrize(
    "mode",
    [
        "pcb",
        "pro",
        "pin",
        "unknown",
        "busy",
        "other",
        "switch",
        "malformed",
        "stale",
        "nested",
        "wrong",
        "backup_link",
        "link",
    ],
)
def test_unsafe(saved, mode, monkeypatch):
    i, path = saved
    if mode in ("pcb", "pro"):
        f = path.with_suffix(".kicad_" + mode)
        f.with_name("~" + f.name + ".lck").touch()
    if mode == "pin":
        i.session_backend = "ipc"
        i.session_board_path = str(path.with_name("other.kicad_pcb"))
    if mode in ("busy", "unknown", "switch"):
        i.use_ipc = True
        i.ipc_backend = MagicMock()
        i.ipc_backend.get_open_board_path.side_effect = (
            [str(path.with_name("other.kicad_pcb")), str(path)]
            if mode == "switch"
            else [None, None]
        )
        if mode == "busy":
            i.ipc_backend.is_connected.return_value = False
            monkeypatch.setattr("kicad_interface.KiCADProcessManager.is_running", lambda: True)
    if mode == "malformed":
        path.write_bytes(BOARD[:-3])
    if mode == "stale":
        path.write_bytes(BOARD.replace(b'(2 "B.Cu"', b'(4 "In1.Cu" signal) (2 "B.Cu"'))
    if mode == "nested":
        path.write_bytes(BOARD.replace(b"(setup ", b"(not_setup "))
    if mode == "other":
        path.write_bytes(BOARD.replace(b"kicad_pcb", b"kicad_sch"))
    if mode == "wrong":
        path = path.rename(path.with_suffix(".txt"))
    if mode in ("link", "backup_link"):
        try:
            if mode == "link":
                path.symlink_to(path.rename(path.with_name("actual.kicad_pcb")))
            else:
                (path.parent / ".mcp-backups").symlink_to(path.parent, target_is_directory=True)
        except OSError:
            pytest.skip("requires symlinks")
    before = path.read_bytes()
    result = call(saved, boardPath=str(path))
    assert not result["success"], result
    assert path.read_bytes() == before


@pytest.mark.parametrize("mode", ["lock", "file"])
def test_changed_during_backup(saved, monkeypatch, mode):
    _, path = saved
    original = StackupCommands._backup_board

    def race(*args, **kwargs):
        original(*args, **kwargs)
        if mode == "lock":
            path.with_name("~" + path.name + ".lck").touch()
        else:
            path.write_bytes(b"changed elsewhere")

    monkeypatch.setattr(StackupCommands, "_backup_board", race)
    assert not call(saved)["success"]
    assert path.read_bytes() == (BOARD if mode == "lock" else b"changed elsewhere")
    assert not list(path.parent.glob(".stackup-*"))
