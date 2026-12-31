"""KiCADProcessManager.get_process_info must list KiCad, not programs that mention it.

kicad-cli, editors and other servers can all have a KiCad path in their command
line, so only the name of the running program decides.
"""

import re
import subprocess
from pathlib import Path
from typing import Tuple

import pytest
from utils.kicad_process import KiCADProcessManager, check_and_launch_kicad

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
            name = "comm=" if request.param == "Linux" else "ucomm="
            assert cmd == f"ps axww -o pid= -o stat= -o {name} -o args=".split()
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


def test_kicad_is_listed_next_to_undecodable_bytes(monkeypatch) -> None:
    def fake_ps(cmd, errors="strict", **_kwargs):
        output = b"100 S vim vim /home/me/pl\xe4tze.txt\n101 S kicad /usr/bin/kicad\n"
        return subprocess.CompletedProcess(cmd, 0, output.decode("utf-8", errors), "")

    monkeypatch.setattr(kicad_process.platform, "system", lambda: "Linux")
    monkeypatch.setattr(kicad_process.subprocess, "run", fake_ps)
    assert [p["pid"] for p in KiCADProcessManager.get_process_info()] == ["101"]


@pytest.mark.parametrize(
    "ucomm, args, is_kicad",
    [
        pytest.param("kicad", "/usr/bin/kicad", True, id="kicad"),
        pytest.param("eeschema", "/usr/bin/eeschema", True, id="eeschema"),
        pytest.param(".kicad-wrapped", "/nix/store/abc-kicad/bin/kicad", True, id="renamed"),
        pytest.param("kicad-cli", "/usr/bin/kicad-cli pcb drc a.kicad_pcb", False, id="cli"),
        pytest.param("vim", "vim /home/me/kicad/notes.txt", False, id="editor"),
    ],
)
def test_linux_launches_only_when_none_is_listed(monkeypatch, ucomm, args, is_kicad) -> None:
    processes = {"100": (ucomm, args)}

    def fake_run(cmd, **_kwargs):
        # Answers pgrep too: is_running() would take an error here for "not running"
        if cmd[0] == "pgrep":
            match, column = (re.search, 1) if "-f" in cmd else (re.fullmatch, 0)
            lines = [pid for pid, names in processes.items() if match(cmd[-1], names[column])]
        elif "-p" in cmd:
            lines = [processes[cmd[2]][1]]
        else:
            lines = [f"{pid:>5} S    {name:<16} {line}" for pid, (name, line) in processes.items()]
        return subprocess.CompletedProcess(cmd, 0 if lines else 1, "\n".join(lines), "")

    def fake_popen(cmd, **_kwargs):
        processes["101"] = ("pcbnew", " ".join(cmd))

    monkeypatch.setattr(kicad_process.platform, "system", lambda: "Linux")
    monkeypatch.setattr(kicad_process.subprocess, "run", fake_run)
    monkeypatch.setattr(kicad_process.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(kicad_process.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(KiCADProcessManager, "get_executable_path", lambda: Path("/usr/bin/pcbnew"))

    result = check_and_launch_kicad(Path("/home/me/a.kicad_pcb"))
    assert result["running"] is True
    assert result["launched"] is not is_kicad
    assert [p["pid"] for p in result["processes"]] == ["100" if is_kicad else "101"]
