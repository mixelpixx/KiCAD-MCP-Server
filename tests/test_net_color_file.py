"""Per-net color overrides belong to a closed project, not the live net class."""

import json
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.unit


@pytest.fixture
def saved(tmp_path):
    from kicad_interface import KiCADInterface

    path = tmp_path / "board.kicad_pcb"
    path.write_bytes(b"""(kicad_pcb (version 20261031)
    (gr_text "(net \\"fake\\")")
    (footprint "test" (pad "1" smd rect (net "A(1)")))
    (segment (net "VCC")) (zone (net "GND")) (via (net "S\\\\T")))""")
    pro = path.with_suffix(".kicad_pro")
    pro.write_bytes(b'{"net_settings":{"classes":[{"name":"Power"}],"net_colors":null},"other":42}')
    iface = KiCADInterface.__new__(KiCADInterface)
    iface.board = None
    iface.use_ipc = False
    iface.session_backend = None
    iface.session_board_path = None
    iface._try_enable_ipc_backend = MagicMock()
    iface.ipc_backend = None
    iface.ipc_board_api = None
    iface.command_routes = {"set_net_color": iface._set_net_color}
    return iface, path, pro


def call(saved, **params):
    iface, path, _ = saved
    return iface.handle_command(
        "set_net_color", {"boardPath": str(path), "net": "GND", "color": "#0088ff", **params}
    )


@pytest.mark.parametrize("name", ["A(1)", "GND", "VCC", "S\\T"])
def test_saved_names(saved, name):
    iface, path, pro = saved
    original = path.read_bytes()
    result = call(saved, net=name)
    assert result["success"] and result["persisted"] and result["_backend"] == "file", result
    assert json.loads(pro.read_bytes())["net_settings"]["net_colors"] == {name: "rgb(0, 136, 255)"}
    assert call(saved, net=name, clear=True)["success"]
    assert json.loads(pro.read_bytes()) == {
        "net_settings": {"classes": [{"name": "Power"}], "net_colors": {}},
        "other": 42,
    }
    assert path.read_bytes() == original and iface.board is None


@pytest.mark.parametrize(
    "mode",
    [
        "fake",
        "missing",
        "pcbPath",
        "invalid",
        "wrong_ext",
        "blank",
        "pin",
        "locked",
        "project",
        "schematic",
        "busy",
        "switched",
        "malformed",
        "bad_colors",
        "clear_type",
        "symlink",
    ],
)
def test_no_write(saved, mode):
    iface, path, pro = saved
    params = {}
    if mode == "fake":
        params["net"] = "fake"
    if mode == "missing":
        params["net"] = "vcc"
    if mode == "pcbPath":
        params["pcbPath"] = "other.kicad_pcb"
    if mode == "invalid":
        params["color"] = "#11"
    if mode == "wrong_ext":
        params["boardPath"] = str(pro)
    if mode == "blank":
        params["boardPath"] = ""
    if mode == "clear_type":
        params["clear"] = "false"
    if mode == "malformed":
        path.write_bytes(b'(kicad_pcb (net 1 "GND")')
    if mode == "bad_colors":
        pro.write_bytes(b'{"net_settings":{"net_colors":["invalid"]}}')
    if mode == "pin":
        iface.session_backend = "ipc"
        iface.session_board_path = str(path.with_name("other.kicad_pcb"))
    if mode in ("locked", "project", "schematic"):
        target = {"locked": path, "project": pro, "schematic": path.with_suffix(".kicad_sch")}[mode]
        target.with_name("~" + target.name + ".lck").touch()
    if mode in ("busy", "switched"):
        iface.use_ipc = True
        iface.ipc_backend = MagicMock()
        iface.ipc_backend.get_open_board_path.side_effect = (
            TimeoutError() if mode == "busy" else ["other.kicad_pcb", str(path)]
        )
    if mode == "symlink":
        dest = pro.rename(pro.with_name("other.kicad_pro"))
        try:
            pro.symlink_to(dest)
        except OSError:
            pytest.skip("requires symlinks")
    before = pro.read_bytes()
    assert not call(saved, **params)["success"]
    assert pro.read_bytes() == before


def test_multiline_pad_and_escaped_quote(saved):
    _, path, _ = saved
    path.write_bytes(b"""(kicad_pcb (version 20261031) (footprint "R" (pad
        "1" smd rect (net "A\\"B"))))""")
    result = call(saved, net='A"B')
    assert result["success"], result


def test_lock_appears_during_last_probe(saved):
    iface, path, pro = saved
    iface.use_ipc = True
    iface.ipc_backend = MagicMock()

    def probe():
        if iface.ipc_backend.get_open_board_path.call_count > 1:
            pro.with_name("~" + pro.name + ".lck").touch()
        return str(path.with_name("other.kicad_pcb"))

    iface.ipc_backend.get_open_board_path.side_effect = probe
    before = pro.read_bytes()
    result = call(saved)
    assert not result["success"] and "lock" in result["errorDetails"], result
    assert pro.read_bytes() == before


@pytest.mark.parametrize("change", ["lock", "project", "board"])
def test_change_during_serialization_aborts_replace(saved, monkeypatch, change):
    _, path, pro = saved
    external = b'{"external": true}'
    expected = external if change == "project" else pro.read_bytes()
    dump = json.dump
    replace = MagicMock()

    def concurrent_write(*args, **kwargs):
        dump(*args, **kwargs)
        if change == "lock":
            pro.with_name("~" + pro.name + ".lck").touch()
        elif change == "project":
            pro.write_bytes(external)
        else:
            path.write_bytes(b"(kicad_pcb (version 20261031))")

    monkeypatch.setattr(json, "dump", concurrent_write)
    monkeypatch.setattr("utils.project_settings_guard.os.replace", replace)
    result = call(saved)
    assert not result["success"], result
    replace.assert_not_called()
    assert pro.read_bytes() == expected
    assert not list(pro.parent.glob(".prosettings-*"))


def test_loaded_swig_net_not_yet_saved(saved):
    iface, path, pro = saved
    iface.session_backend = "swig"
    iface.board = MagicMock()
    iface.board.GetFileName.return_value = str(path)
    iface.board.GetNetInfo.return_value.NetsByName.return_value.has_key.side_effect = (
        lambda name: name == "new"
    )
    result = iface.handle_command("set_net_color", {"net": "new", "color": "#ABCDEF"})
    assert result["success"], result
    assert json.loads(pro.read_bytes())["net_settings"]["net_colors"] == {
        "new": "rgb(171, 205, 239)"
    }


@pytest.mark.parametrize("running", [False, True])
def test_kicad_gone_after_the_worker_connected(saved, monkeypatch, running):
    """Closing KiCad, as the tool asks, must not block the edit."""
    iface, _, pro = saved
    iface.use_ipc = True
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.is_connected.return_value = False
    iface.ipc_backend.get_open_board_path.return_value = None
    monkeypatch.setattr("kicad_interface.KiCADProcessManager.is_running", lambda: running)
    before = pro.read_bytes()
    result = call(saved)
    assert result["success"] is not running, result
    assert (pro.read_bytes() == before) is running


def test_large_board_lookup_is_fast():
    import time

    from commands.net_color import _saved_net

    item = '(segment (start 1 1) (end 2 2) (width 0.2) (layer "F.Cu") (net "A"))\n'
    text = "(kicad_pcb (version 20261031)\n" + item * 200_000 + ")"
    start = time.monotonic()
    assert not _saved_net(text, "missing")
    assert time.monotonic() - start < 5
