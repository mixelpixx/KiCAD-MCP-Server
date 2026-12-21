"""Load a complete footprint through a private, disposable KiCad 11 board."""

import re
import subprocess
import tempfile
import time
from pathlib import Path

from utils.kicad_cli import resolve_kicad_cli
from utils.subprocess_flags import windows_no_console_flags


def _module_path(project, name):
    from commands.library import LibraryManager
    from commands.library_tables import list_library_table

    nick, sep, entry = name.partition(":")
    if not sep or not nick or not entry or any(c in entry for c in "/\\:"):
        raise ValueError("Live arrays require a qualified Library:Footprint ID")
    table = Path(project) / "fp-lib-table"
    root = None
    if project and table.is_file():
        data = list_library_table({"tableType": "footprint", "tablePath": str(table)})
        if not data["success"]:
            raise ValueError(data["message"])
        for row in data["entries"]:
            if row["name"] == nick:
                root = row["resolvedPath"]
                break
    if root is None:
        root = LibraryManager().get_library_path(nick)
    if not root or not Path(root).is_absolute():
        raise ValueError(f"Cannot resolve local footprint library: {nick}")
    path = Path(root) / (entry + ".kicad_mod")
    if not path.is_file() or path.resolve().parent != Path(root).resolve():
        raise ValueError(f"Footprint not found: {name}")
    return path


def _read_template(directory, module, back):
    from kipy import KiCad
    from kipy.proto.board.board_types_pb2 import BoardLayer

    cli = resolve_kicad_cli()
    if not cli:
        raise RuntimeError("Live arrays require KiCad 11 kicad-cli api-server")
    text = module.read_text(encoding="utf-8-sig").strip()
    version = re.search(r"\(version\s+(\d+)\)", text)
    if not text.startswith("(footprint ") or not version:
        raise ValueError("Expected a versioned KiCad footprint")
    # GetItemsFromLibrary omits mandatory fields in 11 rc1. Load the original
    # module in KiCad itself instead, preserving field styles and attributes.
    pcb = directory / "template.kicad_pcb"
    board_text = f"(kicad_pcb (version {version[1]}) (generator pcbnew) {text})"
    pcb.write_bytes(board_text.encode("utf-8"))
    socket = directory / "api.sock"
    proc = subprocess.Popen(
        [cli, "api-server", "--socket", str(socket), str(pcb)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=windows_no_console_flags(),
    )
    try:
        deadline = time.monotonic() + 10
        while True:
            if proc.poll() is not None:
                raise RuntimeError("Failed to start KiCad 11 api-server for the array template")
            try:
                server = KiCad(socket_path=f"ipc://{socket}", timeout_ms=1000)
                board = server.get_board()
                break
            except Exception:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Timeout loading the array template")
                time.sleep(0.1)
        path = Path(board.document.project.path) / board.document.board_filename
        if path.resolve() != pcb.resolve():
            raise RuntimeError("Unexpected template document")
        (fp,) = board.get_footprints()
        if fp.layer != BoardLayer.BL_F_Cu or fp.definition.id.name != module.stem:
            raise ValueError("Unexpected library footprint or source side")
        if back:
            # FlipItems cannot see newly staged CreateItems in the live commit.
            (fp,) = board.flip_items(fp)
            if fp.layer != BoardLayer.BL_B_Cu:
                raise RuntimeError("KiCad did not flip the array template")
        return fp
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def library_item(board, name, back):
    module = _module_path(board.document.project.path, name)
    with tempfile.TemporaryDirectory() as directory:
        fp = _read_template(Path(directory), module, back)
    fp.definition.id.library = name.split(":", 1)[0]
    return fp
