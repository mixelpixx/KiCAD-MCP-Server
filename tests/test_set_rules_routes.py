"""Project targeting and atomicity for set_design_rules."""

import json
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from utils.kicad_project import new_project_settings

pytestmark = pytest.mark.unit


@pytest.fixture
def setup(tmp_path):
    from kicad_interface import KiCADInterface

    i = KiCADInterface.__new__(KiCADInterface)
    i.session_backend = None
    i.session_board_path = None
    i.board = None
    i.use_ipc = True
    i._try_enable_ipc_backend = MagicMock()
    i.ipc_backend = MagicMock()
    i.ipc_board_api = MagicMock()
    active = tmp_path / "active.kicad_pcb"
    i.ipc_backend.get_open_board_path.return_value = str(active)
    i.ipc_board_api.get_open_board_path.return_value = str(active)
    board = i.ipc_board_api._kicad.get_board.return_value
    board.document = NS(project=NS(path=str(tmp_path), name="active"), board_filename=active.name)
    path = tmp_path / "saved.kicad_pcb"
    path.write_bytes(b"(kicad_pcb)")
    pro = path.with_suffix(".kicad_pro")
    pro.write_bytes(json.dumps(new_project_settings(pro.name)).encode())
    i.command_routes = {"set_design_rules": MagicMock(return_value={"success": True})}
    yield i, path, pro, board
    board.save.assert_not_called()
    i.command_routes["set_design_rules"].assert_not_called()


def call(s, **params):
    return s[0].handle_command("set_design_rules", params)


@pytest.mark.parametrize("mode", ["running", "started", "unknown", "closed"])
def test_no_ipc_requires_confirmed_closure(setup, monkeypatch, mode):
    from utils import kicad_process

    iface, path, pro, _ = setup
    iface.use_ipc = False
    iface.ipc_backend = iface.ipc_board_api = None
    before = pro.read_bytes()
    monkeypatch.setattr(kicad_process.platform, "system", lambda: "Linux")
    probe = MagicMock(return_value=NS(returncode=0 if mode == "running" else 1))
    if mode == "unknown":
        probe.side_effect = FileNotFoundError("pgrep")
    monkeypatch.setattr(kicad_process.subprocess, "run", probe)
    dump = json.dump

    def serialize(*args, **kwargs):
        dump(*args, **kwargs)
        if mode == "started":
            probe.return_value = NS(returncode=0)

    monkeypatch.setattr(json, "dump", serialize)
    result = call(setup, boardPath=str(path), trackWidth=0.35)
    iface._try_enable_ipc_backend.assert_called_once()
    if mode == "closed":
        assert result["success"] and result["persisted"], result
    else:
        assert not result["success"] and "closed" in result["errorDetails"], result
        assert pro.read_bytes() == before
    assert not list(path.parent.glob(".prosettings-*"))


def test_same_project_different_pcb(setup):
    i, path, pro, board = setup
    board.document.project.name = path.stem
    before = pro.read_bytes()
    result = call(setup, boardPath=str(path), trackWidth=0.35)
    assert not result["success"], result
    assert pro.read_bytes() == before


def test_saved(setup):
    _, path, pro, board = setup
    original = json.loads(pro.read_bytes())
    result = call(
        setup,
        boardPath=str(path),
        trackWidth=0.312345,
        clearance=0.19,
        minHoleDiameter=0.25,
        microViaDrill=0.08,
        minMicroViaDrill=0.08,
    )
    assert (
        result["success"]
        and result["persisted"]
        and result["_backend"] == "file"
        and not result["_realtime"]
    ), result
    original["net_settings"]["classes"][0]["track_width"] = 0.312345
    original["board"]["design_settings"] = {
        "rules": {
            "min_clearance": 0.19,
            "min_through_hole_diameter": 0.25,
            "min_microvia_drill": 0.08,
        }
    }
    assert json.loads(pro.read_bytes()) == original
    assert path.read_bytes() == b"(kicad_pcb)"
    board.get_project.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        dict(),
        dict(trackWidth=True),
        dict(clearance=-1),
        dict(viaDrill=0.65),
        dict(viaDiameter=0.2),
        dict(minMicroViaDiameter=0.25, minMicroViaDrill=0.26),
        dict(minHoleDiameter=0.2, minViaDrill=0.3),
        dict(minTrackWidth=float("nan")),
        dict(trackWidth=1e-10),
        dict(trackWidth=9999),
        dict(viaDiameter=float("inf")),
        dict(requireCourtyard=True),
        dict(courtyardClearance=0.1),
        dict(trackWidth=0.3, clearence=0.2),
    ],
)
def test_no_partial_write(setup, bad):
    _, path, pro, board = setup
    before = pro.read_bytes()
    result = call(setup, boardPath=str(path), **bad)
    assert not result["success"], result
    assert pro.read_bytes() == before
    board.get_project.assert_not_called()


@pytest.mark.parametrize(
    "mode",
    [
        "busy",
        "unknown",
        "same",
        "pinned",
        "pcbPath",
        "locked",
        "schematic",
        "link",
        "missing",
        "race",
        "lock_race",
        "switch",
        "invalid",
        "wrong",
    ],
)
def test_file_guards(setup, mode, monkeypatch):
    i, path, pro, board = setup
    params = {"boardPath": str(path), "trackWidth": 0.35}
    if mode == "unknown":
        i.ipc_backend.get_open_board_path.return_value = None
    if mode == "busy":
        i.ipc_backend.is_connected.return_value = False
    if mode == "same":
        i.ipc_backend.get_open_board_path.return_value = str(path)
    if mode == "switch":
        i.ipc_backend.get_open_board_path.side_effect = [
            str(path.with_name("active.kicad_pcb")),
            str(path),
        ]
    if mode == "pinned":
        i.session_backend = "ipc"
        i.session_board_path = str(path.with_name("active.kicad_pcb"))
    if mode == "pcbPath":
        params["pcbPath"] = "other.kicad_pcb"
    if mode == "wrong":
        params["boardPath"] = str(pro)
    if mode == "invalid":
        pro.write_bytes(b'{"board": []}')
    if mode == "missing":
        path.unlink()
    lock = pro.with_name("~saved.kicad_pro.lck")
    if mode == "locked":
        lock.touch()
    if mode == "schematic":
        pro.with_name("~saved.kicad_sch.lck").touch()
    if mode == "link":
        dst = pro.rename(pro.with_name("other.kicad_pro"))
        try:
            pro.symlink_to(dst)
        except OSError:
            pytest.skip("requires symlinks")
    before = pro.read_bytes()
    if mode in ("race", "lock_race"):
        dump = json.dump

        def changed(*args, **kw):
            dump(*args, **kw)
            if mode == "race":
                pro.write_bytes(b"external")
            else:
                lock.touch()

        monkeypatch.setattr(json, "dump", changed)
    result = call(setup, **params)
    assert not result["success"], result
    assert pro.read_bytes() == (b"external" if mode == "race" else before)
    assert not list(path.parent.glob(".prosettings-*"))
    board.get_project.return_value.set_net_classes.assert_not_called()


@pytest.mark.parametrize(
    "mode",
    ["mixed", "unknown", "other", "switch", "disconnected", "api", "via", "failed", "ignored"],
)
def test_live_failure(setup, mode, monkeypatch):
    from utils import ipc_design_rules

    i, path, pro, board = setup
    project = board.get_project.return_value
    params = {"trackWidth": 0.32}
    if mode == "mixed":
        params["clearance"] = 0.15
    if mode == "unknown":
        params["courtyardClearance"] = 0.12
    if mode == "other":
        params["pcbPath"] = "other.kicad_pcb"
    if mode == "switch":
        i.ipc_board_api.get_open_board_path.side_effect = [
            i.ipc_backend.get_open_board_path.return_value,
            "other.kicad_pcb",
        ]
    if mode == "disconnected":
        i.ipc_backend.is_connected.return_value = False
    if mode == "api":
        i.ipc_board_api = None
    if mode == "via":
        params["viaDrill"] = 0.9
    monkeypatch.setattr(
        ipc_design_rules,
        "live_design_rules",
        lambda b: {"success": True, "rules": dict(trackWidth=0.2, viaDiameter=0.6, viaDrill=0.3)},
    )
    if mode in ("failed", "ignored"):
        cls = pytest.importorskip("kipy.project").NetClass(None)
        cls.proto.name = "Default"
        cls.track_width = 200000
        project.get_net_classes.return_value = [cls]
        if mode == "failed":
            project.set_net_classes.side_effect = TimeoutError()
    result = call(setup, **params)
    assert not result["success"], result
    if mode in ("failed", "ignored"):
        project.set_net_classes.assert_called_once()
    else:
        project.set_net_classes.assert_not_called()
