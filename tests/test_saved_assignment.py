"""Saved net membership must not depend on a loaded SWIG board."""

import json
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from utils.kicad_project import new_project_settings

pytestmark = pytest.mark.unit
CMD = "assign_net_to_class"


@pytest.fixture
def saved(tmp_path):
    from kicad_interface import KiCADInterface

    path = tmp_path / "saved.kicad_pcb"
    path.write_bytes(b"""(kicad_pcb (version 20261031) (segment (net "/PWR+"))
    (gr_text "(net \\"Fake\\")") (zone (net "GND")) (via (net "/GND")))""")
    pro = path.with_suffix(".kicad_pro")
    data = new_project_settings(pro.name)
    settings = data["net_settings"]
    settings["classes"].append({"name": "Power", "priority": 0, "track_width": 0.8})
    settings["netclass_patterns"] = [{"netclass": "Power", "pattern": "USB.*"}]
    pro.write_bytes(json.dumps(data).encode())
    i = KiCADInterface.__new__(KiCADInterface)
    i.board = None
    i.session_backend = None
    i.session_board_path = None
    i.use_ipc = True
    i._try_enable_ipc_backend = MagicMock()
    i.ipc_backend = MagicMock()
    i.ipc_backend.get_open_board_path.return_value = str(tmp_path / "other.kicad_pcb")
    i.ipc_board_api = MagicMock()
    i.ipc_board_api._kicad.get_board.return_value.document = NS(
        project=NS(path=str(tmp_path), name="other"), board_filename="other.kicad_pcb"
    )
    i.command_routes = {CMD: MagicMock(return_value={"success": True})}
    yield i, path, pro
    i.command_routes[CMD].assert_not_called()
    i.ipc_board_api._kicad.get_board.return_value.get_project.assert_not_called()


def call(saved, **params):
    i, path, _ = saved
    return i.handle_command(
        CMD, {"boardPath": str(path), "net": "PWR+", "netClass": "Power", **params}
    )


@pytest.mark.parametrize(
    "name, other",
    [
        ("/P$", "/P[$]"),
        ("/A+", r"/A\+"),
        ("/B?", r"/B\X"),
        ("/C*", r"/C\XY"),
        ("/Z{a}", "/Z[{]a[}]"),
    ],
)
def test_pattern_collision_on_later_pad(saved, name, other):
    from utils.sexpr_format import escape_sexpr_string

    _, path, pro = saved
    path.write_bytes(
        (
            f'(kicad_pcb (version 20261031) (segment (net "{name}")) '
            f'(footprint "R" (pad "1" smd rect (net "{escape_sexpr_string(other)}"))))'
        ).encode()
    )
    before = pro.read_bytes()
    result = call(saved, net=name)
    assert not result["success"] and other in result["errorDetails"], result
    assert pro.read_bytes() == before


def test_malformed_board_or_non_net_metadata(saved):
    _, path, pro = saved
    original = pro.read_bytes()
    for invalid in [
        b'(kicad_pcb) (net 1 "PWR+")',
        b'(kicad_pcb (version 20261031) (metadata (net "PWR+")))',
    ]:
        path.write_bytes(invalid)
        assert not call(saved)["success"]
        assert pro.read_bytes() == original


def test_exact_name_precedes_root_and_reassignment(saved):
    i, path, pro = saved
    original = path.read_bytes()
    expected = json.loads(pro.read_bytes())
    assert call(saved, net="GND")["net"] == "GND"
    assert call(saved)["net"] == "/PWR+"
    result = call(saved, netClass="Default")
    assert (
        result["success"]
        and result["persisted"]
        and result["_backend"] == "file"
        and not result["_realtime"]
    ), result
    expected["net_settings"]["netclass_assignments"] = {"GND": ["Power"], "/PWR+": ["Default"]}
    expected["net_settings"]["netclass_patterns"].extend(
        [{"pattern": "GND", "netclass": "Power"}, {"pattern": r"/PWR\+", "netclass": "Default"}]
    )
    assert json.loads(pro.read_bytes()) == expected
    assert path.read_bytes() == original and i.board is None


@pytest.mark.parametrize(
    "mode",
    [
        "busy",
        "unknown",
        "same",
        "switch",
        "project",
        "pin",
        "loaded",
        "conflict",
        "missing",
        "symlink",
        "board_lock",
        "project_lock",
        "sch_lock",
        "bad_json",
        "bad_map",
        "bad_list",
        "missing_class",
        "ambiguous_class",
        "fake",
        "case",
        "empty",
        "empty_path",
        "multiple",
        "broad",
    ],
)
def test_refused(saved, mode):
    i, path, pro = saved
    params = {}
    if mode == "busy":
        i.ipc_backend.is_connected.return_value = False
    if mode == "unknown":
        i.ipc_backend.get_open_board_path.return_value = None
    if mode == "same":
        i.ipc_backend.get_open_board_path.return_value = str(path)
    if mode == "switch":
        i.ipc_backend.get_open_board_path.side_effect = [
            str(path.with_name("other.kicad_pcb")),
            str(path),
        ]
    if mode == "project":
        i.ipc_board_api._kicad.get_board.return_value.document.project.name = "saved"
    if mode == "pin":
        i.session_backend = "ipc"
        i.session_board_path = str(path)
    if mode == "loaded":
        i.board = MagicMock()
    if mode == "conflict":
        params["pcbPath"] = "other.kicad_pcb"
    if mode == "missing":
        path.unlink()
    if mode == "symlink":
        dst = pro.rename(pro.with_name("real.kicad_pro"))
        try:
            pro.symlink_to(dst)
        except OSError:
            pytest.skip("requires symlinks")
    if mode.endswith("_lock"):
        ext = {"board_lock": "pcb", "project_lock": "pro", "sch_lock": "sch"}[mode]
        pro.with_name("~saved.kicad_" + ext + ".lck").touch()
    if mode == "bad_json":
        pro.write_bytes(b"{")
    if mode in ("bad_map", "bad_list", "ambiguous_class", "multiple", "broad"):
        data = json.loads(pro.read_bytes())
        s = data["net_settings"]
        if mode == "bad_map":
            s["netclass_assignments"] = []
        if mode == "bad_list":
            s["netclass_patterns"] = {}
        if mode == "ambiguous_class":
            s["classes"].append({"name": "Power"})
        if mode == "multiple":
            s["netclass_assignments"] = {"/PWR+": ["Power", "Other"]}
        if mode == "broad":
            s["netclass_patterns"].append({"pattern": "/PWR+", "netclass": "Default"})
        pro.write_bytes(json.dumps(data).encode())
    if mode == "missing_class":
        params["netClass"] = "Unknown"
    if mode == "fake":
        params["net"] = "Fake"
    if mode == "case":
        params["net"] = "gnd"
    if mode == "empty":
        params["net"] = ""
    if mode == "empty_path":
        params["boardPath"] = ""
    before = pro.read_bytes()
    result = call(saved, **params)
    assert not result["success"], result
    assert pro.read_bytes() == before


@pytest.mark.parametrize(
    "mode", ["board", "project", "lock", "start", "running", "probe", "closed"]
)
def test_before_replace(saved, mode, monkeypatch):
    from utils import kicad_process

    i, path, pro = saved
    i.use_ipc = False
    before = pro.read_bytes()
    monkeypatch.setattr(kicad_process.platform, "system", lambda: "Linux")
    probe = MagicMock(return_value=NS(returncode=0 if mode == "running" else 1))
    if mode == "probe":
        probe.side_effect = FileNotFoundError()
    monkeypatch.setattr(kicad_process.subprocess, "run", probe)
    dump = json.dump

    def race(*args, **kw):
        dump(*args, **kw)
        if mode == "start":
            probe.return_value = NS(returncode=0)
        if mode == "board":
            path.write_bytes(b"changed")
        if mode == "project":
            pro.write_bytes(b"changed")
        if mode == "lock":
            pro.with_name("~saved.kicad_pro.lck").touch()

    monkeypatch.setattr(json, "dump", race)
    result = call(saved)
    assert result["success"] == (mode == "closed"), result
    if mode != "closed":
        assert pro.read_bytes() == (b"changed" if mode == "project" else before)
    assert not list(path.parent.glob(".prosettings-*"))
