"""KiCADProcessManager.get_process_info must list KiCad, not programs that mention it.

kicad-cli, editors and other servers can all have a KiCad path in their command
line, so only the name of the running program decides.
"""

import subprocess
from typing import Tuple

import pytest
from utils.kicad_process import KiCADProcessManager

from utils import kicad_process

BUNDLE = "/Applications/KiCad/KiCad.app/Contents"
KICAD_PYTHON = (
    f"{BUNDLE}/Frameworks/Python.framework/Versions/3.9/Resources/Python.app/Contents/MacOS/Python"
)
MCP_SERVER = ("S", "Python", f"{KICAD_PYTHON} /home/me/KiCAD-MCP-Server/python/kicad_interface.py")
KICAD = ("S", "kicad", "/usr/bin/kicad")


@pytest.fixture(params=["Linux", "Darwin"])
def running(request, monkeypatch):
    monkeypatch.setattr(kicad_process.platform, "system", lambda: request.param)

    def with_processes(*processes: Tuple[str, str, str]) -> None:
        def fake_ps(cmd, **_kwargs):
            assert cmd == "ps axww -o pid= -o stat= -o ucomm= -o args=".split()
            lines = [
                f"{pid:>5} {stat:<4} {ucomm:<16} {args}\n"
                for pid, (stat, ucomm, args) in enumerate(processes, start=100)
            ]
            return subprocess.CompletedProcess(cmd, 0, "".join(lines), "")

        monkeypatch.setattr(kicad_process.subprocess, "run", fake_ps)

    return with_processes


@pytest.mark.parametrize(
    "ucomm, args",
    [
        pytest.param("kicad", "kicad", id="bare-name"),
        pytest.param("pcbnew", "/usr/bin/pcbnew /home/me/a.kicad_pcb", id="pcbnew"),
        pytest.param("eeschema", "/usr/bin/eeschema", id="eeschema"),
        pytest.param("kicad", "/Applications/KiCad 9.app/Contents/MacOS/kicad", id="space-in-path"),
        pytest.param(".kicad-real", "/gnu/store/abc-kicad/bin/kicad", id="renamed-by-guix"),
        pytest.param(".eeschema-wrapp", "/nix/store/abc-kicad/bin/eeschema", id="renamed-by-nix"),
    ],
)
def test_kicad_is_listed(running, ucomm, args) -> None:
    running(MCP_SERVER, ("S", ucomm, args))
    assert KiCADProcessManager.get_process_info() == [
        {"pid": "101", "name": args.split()[0], "command": args}
    ]


@pytest.mark.parametrize(
    "stat, ucomm, args",
    [
        pytest.param("S", "kicad-cli", f"{BUNDLE}/MacOS/kicad-cli pcb drc a.kicad_pcb", id="cli"),
        pytest.param("S", "Python", f"{KICAD_PYTHON} /Users/someone/other.py", id="kicad-python"),
        pytest.param("S", "node", "node /home/me/kicad-mcp/dist/index.js", id="node-server"),
        pytest.param("S", "vim", "vim /home/me/kicad/notes.txt", id="editor"),
        pytest.param("S", "code", "/usr/bin/code /home/me/kicad", id="folder-named-kicad"),
        pytest.param(
            "S",
            "python",
            "/home/me/kicad files/KiCAD-MCP-Server/venv/bin/python kicad_interface.py",
            id="server-in-folder-with-space",
        ),
        pytest.param(
            "S", ".kicad-cli-real", "/home/me/kicad files/bin/kicad-cli version", id="renamed-cli"
        ),
        pytest.param("Z", "kicad", "[kicad] <defunct>", id="exited"),
        pytest.param("S", "", "program", id="empty-kernel-name"),
    ],
)
def test_other_programs_are_not_listed(running, stat, ucomm, args) -> None:
    running((stat, ucomm, args), KICAD)
    assert [p["pid"] for p in KiCADProcessManager.get_process_info()] == ["101"]
