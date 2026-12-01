"""GUI-driver channel unit tests — everything testable without a live pcbnew.

Covered here:
* destructive flagging + name→(id, kind) resolution against a captured-shape tree
* the JSON-lines socket protocol end-to-end over loopback: the REAL helper
  listener (``gui_driver_plugin/plugins/listener.py``) run with a stub
  executor + a fake ``driver`` module, driven by the REAL MCP client
  (``commands.gui_driver.GuiDriverCommands``)
* MCP registration (command_routes + TOOL_SCHEMAS)

NOT covered (needs a live pcbnew, verified by the maintainer via the probe
technique): real wx menu/toolbar introspection, event injection actually
firing KiCad actions, dialog scraping, screenshots.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import stat
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "python"))

import commands.gui_driver as gui_driver  # noqa: E402
from commands.gui_driver import (  # noqa: E402
    DESTRUCTIVE_PREFIX,
    HELPER_IDENTIFIER,
    HELPER_VERSION,
    HELPER_VERSION_MARKER,
    GuiDriverCommands,
    ensure_helper_installed,
    flag_destructive_tree,
    is_destructive,
    kicad_plugin_dirs,
    remove_helper_installed,
    resolve_name,
)

# ---------------------------------------------------------------------------
# fixture tree — shape as captured from the live pcbnew probe (2026-07-24)
# ---------------------------------------------------------------------------


def _captured_tree():
    return {
        "frame": {"name": "PcbFrame", "title": "PCB Editor"},
        "menus": [
            {
                "name": "File",
                "children": [
                    {"name": "New...", "id": 4097, "action": None, "enabled": True},
                    {"name": "Revert", "id": 4098, "action": None, "enabled": True},
                    {
                        "name": "Fabrication Outputs",
                        "id": 4099,
                        "action": None,
                        "enabled": True,
                        "children": [
                            {
                                "name": "Gerbers (.gbr)...",
                                "id": 4100,
                                "action": None,
                                "enabled": True,
                            }
                        ],
                    },
                ],
            },
            {
                "name": "View",
                "children": [
                    {"name": "Zoom to Fit", "id": 4200, "action": None, "enabled": True},
                ],
            },
            {
                "name": "Tools",
                "children": [
                    {
                        "name": "Update PCB from Schematic…",
                        "id": 4300,
                        "action": None,
                        "enabled": True,
                    },
                    {
                        "name": "External Plugins",
                        "id": 4301,
                        "action": None,
                        "enabled": True,
                        "children": [
                            {
                                "name": "Refresh Plugins",
                                "id": -2240,
                                "action": None,
                                "enabled": True,
                            },
                            {"name": "Git Plugin", "id": -2242, "action": None, "enabled": True},
                            {
                                "name": "Open kiHarness",
                                "id": -2245,
                                "action": None,
                                "enabled": True,
                            },
                        ],
                    },
                ],
            },
        ],
        "toolbars": [
            {
                "name": "",
                "class": "AuiToolBar",
                "tools": [
                    {"id": 5001, "tooltip": "Zoom to fit board", "label": ""},
                    {"id": 5002, "tooltip": "Show design rules checker window", "label": ""},
                ],
            }
        ],
    }


# ---------------------------------------------------------------------------
# destructive flagging + resolution (pure logic)
# ---------------------------------------------------------------------------


class TestDestructiveFlagging:
    def test_seed_labels_flagged_with_prefix(self):
        tree = flag_destructive_tree(_captured_tree())
        file_children = tree["menus"][0]["children"]
        new = file_children[0]
        revert = file_children[1]
        assert new["destructive"] is True
        assert new["name"] == DESTRUCTIVE_PREFIX + "New..."
        assert revert["destructive"] is True

    def test_ellipsis_variants_match(self):
        # seed says "Update PCB from Schematic…" (unicode); a "..." rename still hits
        assert is_destructive({"name": "Update PCB from Schematic..."})
        assert is_destructive({"name": "Update PCB from Schematic…"})

    def test_non_destructive_untouched(self):
        tree = flag_destructive_tree(_captured_tree())
        zoom = tree["menus"][1]["children"][0]
        assert "destructive" not in zoom
        assert zoom["name"] == "Zoom to Fit"

    def test_nested_children_walked(self):
        # nothing in the nested Fabrication Outputs submenu is destructive,
        # but the walk must reach it without crashing
        tree = flag_destructive_tree(_captured_tree())
        gerbers = tree["menus"][0]["children"][2]["children"][0]
        assert gerbers["name"] == "Gerbers (.gbr)..."

    def test_flagging_is_advisory_not_gating(self):
        # click by the FLAGGED name (prefix included) must still resolve
        tree = flag_destructive_tree(_captured_tree())
        assert resolve_name(tree, DESTRUCTIVE_PREFIX + "Revert") == (4098, "menu")


class TestDestructiveSeedSingleSource:
    def test_seed_labels_match_docs_file(self):
        # the runtime list IS the file: if the two ever disagree, this fails
        lines = [
            line.strip()
            for line in (REPO_ROOT / "python" / "resources" / "gui_destructive_seed.txt")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        assert gui_driver.DESTRUCTIVE_SEED_LABELS == lines

    def test_loader_reads_the_file_not_embedded_data(self, tmp_path):
        # a file holding a label that exists nowhere in the code must load
        # as-is, proving the runtime list comes from the file
        seed = tmp_path / "seed.txt"
        seed.write_text("Nuke Everything...\n\n  Keep Me  \n", encoding="utf-8")
        assert gui_driver._load_destructive_seed_labels(seed) == [
            "Nuke Everything...",
            "Keep Me",
        ]

    def test_loader_strips_a_utf8_bom(self, tmp_path):
        seed = tmp_path / "seed.txt"
        seed.write_bytes("\ufeffRevert\nDelete\n".encode("utf-8"))
        assert gui_driver._load_destructive_seed_labels(seed) == ["Revert", "Delete"]

    def test_seed_loaded_without_error(self):
        assert gui_driver.DESTRUCTIVE_SEED_ERROR is None
        assert gui_driver.DESTRUCTIVE_SEED_LABELS

    def test_missing_file_is_logged_not_raised(self, tmp_path, caplog):
        # a missing seed file must not raise at import (that would kill the
        # Python worker and every tool with it), but it must be loud
        caplog.set_level(logging.ERROR, logger="kicad_interface")
        labels, error = gui_driver._load_destructive_seed(tmp_path / "missing.txt")
        assert labels == []
        assert error and "destructive flagging is unavailable" in error
        assert any(
            r.levelno == logging.ERROR and "destructive flagging is unavailable" in r.getMessage()
            for r in caplog.records
        )

    def test_undecodable_file_is_logged_not_raised(self, tmp_path):
        seed = tmp_path / "seed.txt"
        seed.write_bytes(b"\xff\xfe\xfa not utf-8\n")
        labels, error = gui_driver._load_destructive_seed(seed)
        assert labels == []
        assert error and "destructive flagging is unavailable" in error

    def test_gui_tree_warns_when_seed_unavailable(self, monkeypatch):
        monkeypatch.setattr(
            gui_driver, "DESTRUCTIVE_SEED_ERROR", "destructive flagging is unavailable"
        )
        monkeypatch.setattr(
            GuiDriverCommands,
            "_call",
            lambda self, req: {"success": True, "result": _captured_tree()},
        )
        out = GuiDriverCommands().kicad_gui_tree({})
        assert out["success"] is True
        assert out["warning"] == "destructive flagging is unavailable"

    def test_gui_tree_has_no_warning_when_seed_loaded(self, monkeypatch):
        monkeypatch.setattr(
            GuiDriverCommands,
            "_call",
            lambda self, req: {"success": True, "result": _captured_tree()},
        )
        out = GuiDriverCommands().kicad_gui_tree({})
        assert out["success"] is True
        assert "warning" not in out


class TestResolveName:
    def test_menu_by_label(self):
        assert resolve_name(_captured_tree(), "Zoom to Fit") == (4200, "menu")

    def test_nested_submenu_item(self):
        assert resolve_name(_captured_tree(), "Open kiHarness") == (-2245, "menu")

    def test_case_and_ellipsis_insensitive(self):
        assert resolve_name(_captured_tree(), "new") == (4097, "menu")
        assert resolve_name(_captured_tree(), "Gerbers (.gbr)") == (4100, "menu")

    def test_toolbar_by_tooltip_after_menus(self):
        assert resolve_name(_captured_tree(), "Zoom to fit board") == (5001, "tool")

    def test_miss_returns_none(self):
        assert resolve_name(_captured_tree(), "No Such Entry") is None


# ---------------------------------------------------------------------------
# loopback protocol: real listener + real client, stubbed wx layer
# ---------------------------------------------------------------------------


@pytest.fixture()
def helper(monkeypatch, tmp_path):
    """The real helper listener on an ephemeral port with a fake driver module.

    Token check disabled here (``token=""``) so these tests target the protocol/
    resolution behaviour; the token itself is exercised in TestSessionToken. The
    token file is redirected to tmp so no test ever writes the real KiCad config dir.
    """
    monkeypatch.setenv("KICAD_GUI_DRIVER_TOKEN_FILE", str(tmp_path / "gui_driver.token"))
    plugin_root = REPO_ROOT / "gui_driver_plugin"
    monkeypatch.syspath_prepend(str(plugin_root))
    for mod in ("plugins", "plugins.listener", "plugins.driver"):
        sys.modules.pop(mod, None)

    # Fake `plugins.driver` BEFORE the package can import the real one (which
    # imports wx at module top). `from . import driver` picks this up.
    fake = types.ModuleType("plugins.driver")
    fake.calls = []
    fake.full_tree = lambda frame=None: _captured_tree()
    fake.window_titles = lambda: ["PCB Editor", "DRC Control"]

    def _click(item_id=None, name=None, kind="menu", frame_match=None):
        fake.calls.append({"id": item_id, "name": name, "kind": kind})
        return {"id": item_id, "kind": kind, "processed": True}

    fake.click = _click
    fake.run_plugin = lambda name, frame_match=None: {
        "id": -2245,
        "kind": "menu",
        "processed": True,
    }
    fake.screenshot = lambda path=None, frame_match=None: {
        "path": path or "/tmp/x.png",
        "width": 1,
        "height": 1,
    }
    fake.scrape = lambda title: {"class": "Dialog", "name": title, "id": 1, "children": []}
    fake.click_button = lambda title, label: {"id": 9, "label": label}
    fake.list_frames = lambda: [{"name": "PcbFrame"}]

    import plugins  # noqa: F401 — the package __init__ is NOT run here...

    # ...actually `import plugins` DOES run __init__, which calls listener.start()
    # on the default port with the wx executor. Stop that instance and run our own.
    sys.modules["plugins.driver"] = fake
    setattr(sys.modules["plugins"], "driver", fake)
    from plugins import listener

    listener.stop()

    def stub_executor(fn, timeout=None):  # listener thread runs the fn directly
        return fn()

    port = listener.start(port=0, executor=stub_executor, token="")  # token disabled here
    assert port
    monkeypatch.setenv("KICAD_GUI_DRIVER_PORT", str(port))
    yield types.SimpleNamespace(port=port, driver=fake, listener=listener)
    listener.stop()
    for mod in ("plugins", "plugins.listener", "plugins.driver"):
        sys.modules.pop(mod, None)


class TestSocketProtocol:
    def test_ping_raw(self, helper):
        with socket.create_connection(("127.0.0.1", helper.port)) as conn:
            conn.sendall(b'{"cmd": "ping"}\n')
            line = conn.makefile("r").readline()
        response = json.loads(line)
        assert response["ok"] is True
        assert response["result"]["pong"] is True

    def test_unknown_cmd_is_error_line(self, helper):
        with socket.create_connection(("127.0.0.1", helper.port)) as conn:
            conn.sendall(b'{"cmd": "explode"}\n')
            response = json.loads(conn.makefile("r").readline())
        assert response["ok"] is False
        assert "explode" in response["error"]

    def test_malformed_json_reported_not_fatal(self, helper):
        with socket.create_connection(("127.0.0.1", helper.port)) as conn:
            reader = conn.makefile("r")
            conn.sendall(b"not json\n")
            assert json.loads(reader.readline())["ok"] is False
            conn.sendall(b'{"cmd": "ping"}\n')  # same connection still works
            assert json.loads(reader.readline())["ok"] is True

    def test_gui_tree_flags_destructive(self, helper):
        out = GuiDriverCommands().kicad_gui_tree({})
        assert out["success"] is True
        names = [c["name"] for c in out["tree"]["menus"][0]["children"]]
        assert DESTRUCTIVE_PREFIX + "New..." in names
        assert DESTRUCTIVE_PREFIX + "Revert" in names

    def test_gui_click_resolves_name_to_id(self, helper):
        out = GuiDriverCommands().kicad_gui_click({"name": "Open kiHarness"})
        assert out["success"] is True
        # the client resolved the name and the helper received the id
        assert helper.driver.calls[-1]["id"] == -2245
        assert helper.driver.calls[-1]["kind"] == "menu"

    def test_gui_click_toolbar_tooltip(self, helper):
        out = GuiDriverCommands().kicad_gui_click({"name": "Zoom to fit board"})
        assert out["success"] is True
        assert helper.driver.calls[-1] == {"id": 5001, "name": None, "kind": "tool"}

    def test_run_action_plugin(self, helper):
        out = GuiDriverCommands().kicad_run_action_plugin({"name": "Open kiHarness"})
        assert out["success"] is True and out["plugin"] == "Open kiHarness"

    def test_wait_for_found(self, helper):
        out = GuiDriverCommands().kicad_gui_wait_for({"title": "DRC", "timeout": 2})
        assert out["success"] is True and out["found"] is True
        assert out["title"] == "DRC Control"

    def test_wait_for_timeout(self, helper):
        out = GuiDriverCommands().kicad_gui_wait_for({"title": "Nope", "timeout": 0.3})
        assert out["success"] is True and out["found"] is False

    def test_helper_unreachable_is_friendly(self, monkeypatch):
        monkeypatch.setenv("KICAD_GUI_DRIVER_PORT", "1")  # nothing listens there
        # keep the unit test off the real KiCad tree: no dirs → nothing to install
        monkeypatch.setattr(gui_driver, "kicad_plugin_dirs", lambda: [])
        out = GuiDriverCommands().kicad_gui_tree({})
        assert out["success"] is False
        assert "not reachable" in out["error"]
        # opt-in: default path does NOT auto-install; it points at the explicit tool
        assert "install_gui_driver" in out["error"]


@pytest.fixture()
def tok_helper(monkeypatch, tmp_path):
    """The real listener with a session token set (the production configuration)."""
    monkeypatch.setenv("KICAD_GUI_DRIVER_TOKEN_FILE", str(tmp_path / "tok"))
    monkeypatch.syspath_prepend(str(REPO_ROOT / "gui_driver_plugin"))
    for mod in ("plugins", "plugins.listener", "plugins.driver"):
        sys.modules.pop(mod, None)
    fake = types.SimpleNamespace()
    fake.full_tree = lambda frame=None: {"menus": [], "toolbars": []}
    sys.modules["plugins.driver"] = fake
    import plugins  # noqa: F401 — opt-in __init__ does NOT auto-start here

    setattr(sys.modules["plugins"], "driver", fake)
    from plugins import listener

    listener.stop()
    port = listener.start(port=0, executor=lambda fn, timeout=None: fn(), token="s3cret-token")
    assert port
    monkeypatch.setenv("KICAD_GUI_DRIVER_PORT", str(port))
    yield types.SimpleNamespace(port=port, token="s3cret-token")
    listener.stop()
    for mod in ("plugins", "plugins.listener", "plugins.driver"):
        sys.modules.pop(mod, None)


@pytest.fixture()
def listener_helper(monkeypatch, tmp_path):
    """Import the real listener without starting it, so a test can choose the
    idle timeout and connection cap before ``start()`` runs. Stops it afterwards."""
    monkeypatch.setenv("KICAD_GUI_DRIVER_TOKEN_FILE", str(tmp_path / "tok"))
    monkeypatch.syspath_prepend(str(REPO_ROOT / "gui_driver_plugin"))
    for mod in ("plugins", "plugins.listener", "plugins.driver"):
        sys.modules.pop(mod, None)
    fake = types.SimpleNamespace()
    fake.full_tree = lambda frame=None: {"menus": [], "toolbars": []}
    sys.modules["plugins.driver"] = fake
    import plugins  # noqa: F401 — opt-in __init__ does NOT auto-start here

    setattr(sys.modules["plugins"], "driver", fake)
    from plugins import listener

    listener.stop()

    def _start(**kwargs):
        kwargs.setdefault("token", "s3cret-token")
        port = listener.start(port=0, executor=lambda fn, timeout=None: fn(), **kwargs)
        assert port
        return port

    yield types.SimpleNamespace(start=_start, listener=listener, token="s3cret-token")

    listener.stop()
    for mod in ("plugins", "plugins.listener", "plugins.driver"):
        sys.modules.pop(mod, None)


class TestSessionToken:
    """The token-gated channel only accepts the caller holding the minted secret."""

    def _raw(self, port, obj):
        with socket.create_connection(("127.0.0.1", port)) as conn:
            conn.sendall((json.dumps(obj) + "\n").encode("utf-8"))
            return json.loads(conn.makefile("r").readline())

    def test_missing_token_is_unauthorized(self, tok_helper):
        r = self._raw(tok_helper.port, {"cmd": "ping"})
        assert r["ok"] is False and "unauthorized" in r["error"]

    def test_wrong_token_is_unauthorized(self, tok_helper):
        r = self._raw(tok_helper.port, {"cmd": "ping", "token": "nope"})
        assert r["ok"] is False and "unauthorized" in r["error"]

    def test_correct_token_authorized(self, tok_helper):
        r = self._raw(tok_helper.port, {"cmd": "ping", "token": tok_helper.token})
        assert r["ok"] is True and r["result"]["pong"] is True

    def test_client_reads_token_file_and_authorizes(self, tok_helper):
        # the real client reads the token file the listener wrote and gets in
        assert GuiDriverCommands().kicad_gui_tree({})["success"] is True

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="POSIX mode bits are not enforced on Windows; the profile ACL protects "
        "the default token path there (see test_default_token_path_matches_client)",
    )
    def test_token_file_is_mode_0600(self, tok_helper, tmp_path):
        import stat

        tf = tmp_path / "tok"
        assert tf.read_text().strip() == tok_helper.token
        assert stat.S_IMODE(tf.stat().st_mode) == 0o600

    def test_token_file_holds_the_token(self, tok_helper, tmp_path):
        assert (tmp_path / "tok").read_text().strip() == tok_helper.token

    @pytest.mark.parametrize(
        "platform, expected_rel",
        [
            ("win32", "Roaming/kicad/gui_driver_8770.token"),
            ("darwin", "Library/Preferences/kicad/gui_driver_8770.token"),
            ("linux", ".local/share/kicad/gui_driver_8770.token"),
        ],
    )
    def test_default_token_path_matches_client(
        self, tok_helper, monkeypatch, tmp_path, platform, expected_rel
    ):
        """Listener (writer) and MCP client (reader) must agree on the default path,
        and on Windows it must sit under %APPDATA%: that directory's inherited
        profile ACL is what keeps other users out, since 0600 is not enforced there."""
        from plugins import listener

        monkeypatch.delenv("KICAD_GUI_DRIVER_TOKEN_FILE", raising=False)
        monkeypatch.setenv("KICAD_GUI_DRIVER_PORT", "8770")
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        monkeypatch.setattr(sys, "platform", platform)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

        written = listener._token_path()
        assert written == gui_driver._token_path()
        assert written.relative_to(tmp_path).as_posix() == expected_rel


class TestListenerHardening:
    """Merge-time fixes from the #333 security review: a bounded pre-auth read and
    a validated screenshot path. Both run against the real listener over loopback."""

    def _send(self, port, payload: bytes):
        with socket.create_connection(("127.0.0.1", port), timeout=10) as conn:
            conn.sendall(payload)
            reader = conn.makefile("rb")
            first = reader.readline()
            rest = reader.read()  # the listener closes the connection after an oversize line
        return json.loads(first), rest

    def test_oversize_line_is_refused_before_auth_and_connection_closed(self, tok_helper):
        from plugins import listener

        # no newline at all: an unbounded readline would keep buffering
        response, rest = self._send(tok_helper.port, b"x" * (listener.MAX_REQUEST_BYTES + 100))
        assert response["ok"] is False
        assert "longer than" in response["error"]
        assert rest == b""

    def test_line_at_the_limit_is_still_read(self, tok_helper):
        from plugins import listener

        request = {"cmd": "ping", "token": tok_helper.token, "pad": ""}
        base = len(json.dumps(request)) + 1  # + newline
        request["pad"] = "p" * (listener.MAX_REQUEST_BYTES - base)
        line = (json.dumps(request) + "\n").encode("utf-8")
        assert len(line) == listener.MAX_REQUEST_BYTES
        with socket.create_connection(("127.0.0.1", tok_helper.port), timeout=10) as conn:
            conn.sendall(line)
            response = json.loads(conn.makefile("rb").readline())
        assert response["ok"] is True and response["result"]["pong"] is True

    def test_non_object_request_is_an_error_line(self, tok_helper):
        with socket.create_connection(("127.0.0.1", tok_helper.port), timeout=10) as conn:
            conn.sendall(b"[1, 2]\n")
            response = json.loads(conn.makefile("rb").readline())
        assert response["ok"] is False and "JSON object" in response["error"]

    @pytest.mark.parametrize(
        "bad, why",
        [
            ("relative.png", "absolute"),
            ("{tmp}/shot.txt", ".png"),
            ("{tmp}/missing-dir/shot.png", "does not exist"),
            ("{tmp}/a-directory.png", "not a regular file"),
            ("", "non-empty"),
        ],
    )
    def test_screenshot_path_is_validated(self, helper, tmp_path, bad, why):
        (tmp_path / "a-directory.png").mkdir()
        path = bad.replace("{tmp}", str(tmp_path))
        out = GuiDriverCommands().kicad_gui_screenshot({"path": path})
        assert out["success"] is False
        assert why in out["error"]

    def test_screenshot_symlink_is_refused(self, helper, tmp_path):
        victim = tmp_path / "victim.kicad_pcb"
        victim.write_text("board")
        link = tmp_path / "shot.png"
        try:
            link.symlink_to(victim)
        except (OSError, NotImplementedError):
            pytest.skip("creating symlinks needs extra privileges on this platform")
        out = GuiDriverCommands().kicad_gui_screenshot({"path": str(link)})
        assert out["success"] is False and "not a regular file" in out["error"]
        assert victim.read_text() == "board"

    def test_valid_screenshot_path_reaches_the_driver(self, helper, tmp_path):
        target = tmp_path / "Board Shot.PNG"
        out = GuiDriverCommands().kicad_gui_screenshot({"path": str(target)})
        assert out["success"] is True
        assert out["path"] == str(target)

    def test_screenshot_without_path_still_uses_a_temp_file(self, helper):
        out = GuiDriverCommands().kicad_gui_screenshot({})
        assert out["success"] is True

    def test_idle_connection_is_closed_after_the_timeout(self, listener_helper):
        port = listener_helper.start(idle_timeout=0.25)
        with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
            conn.settimeout(5)
            assert conn.recv(1) == b""

    def test_connection_cap_refuses_an_extra_connection(self, listener_helper):
        port = listener_helper.start(max_connections=1)
        first = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            second = socket.create_connection(("127.0.0.1", port), timeout=5)
            second.settimeout(5)
            refusal = json.loads(second.makefile("rb").readline())
            second.close()
            assert refusal["ok"] is False
            assert "too many" in refusal["error"]

            # the connection already inside the cap is still served
            first.sendall(
                (json.dumps({"cmd": "ping", "token": listener_helper.token}) + "\n").encode()
            )
            response = json.loads(first.makefile("rb").readline())
            assert response["ok"] is True and response["result"]["pong"] is True
        finally:
            first.close()

    def test_wrong_token_is_logged_without_the_presented_value(self, listener_helper, caplog):
        port = listener_helper.start()
        caplog.set_level(logging.WARNING, logger="plugins.listener")
        with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
            conn.sendall((json.dumps({"cmd": "ping", "token": "not-the-secret"}) + "\n").encode())
            response = json.loads(conn.makefile("rb").readline())
        assert response["ok"] is False and "unauthorized" in response["error"]
        warnings = [r for r in caplog.records if r.name == "plugins.listener"]
        assert any("invalid" in r.getMessage() and "token" in r.getMessage() for r in warnings)
        assert "not-the-secret" not in caplog.text
        assert listener_helper.token not in caplog.text

    def test_start_registers_an_exit_hook(self, listener_helper, monkeypatch):
        registered = []
        monkeypatch.setattr(
            listener_helper.listener.atexit, "register", lambda fn: registered.append(fn)
        )
        listener_helper.start()
        assert listener_helper.listener.stop in registered


class TestInstallOptIn:
    """Deploying the helper into the user's KiCad is an explicit action, not a
    side effect of a failed connect."""

    def test_default_does_not_autoinstall(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KICAD_GUI_DRIVER_PORT", "1")
        monkeypatch.delenv("KICAD_GUI_DRIVER_AUTOINSTALL", raising=False)
        plugins = tmp_path / "9.0" / "3rdparty" / "plugins"
        plugins.mkdir(parents=True)
        monkeypatch.setattr(gui_driver, "kicad_plugin_dirs", lambda: [plugins])
        out = GuiDriverCommands().kicad_gui_tree({})
        assert out["success"] is False
        assert "install_gui_driver" in out["error"]
        assert not (plugins / HELPER_IDENTIFIER).exists()  # nothing written

    def test_install_tool_deploys(self, tmp_path, monkeypatch):
        plugins = tmp_path / "9.0" / "3rdparty" / "plugins"
        plugins.mkdir(parents=True)
        monkeypatch.setattr(gui_driver, "kicad_plugin_dirs", lambda: [plugins])
        monkeypatch.setattr(GuiDriverCommands, "_try_refresh_plugins_atspi", lambda self: False)
        out = GuiDriverCommands().install_gui_driver({})
        assert out["success"] is True
        assert (plugins / HELPER_IDENTIFIER / "listener.py").is_file()


# ---------------------------------------------------------------------------
# helper self-install: per-OS path resolution + idempotent deploy
# ---------------------------------------------------------------------------


class TestPluginDirResolution:
    """kicad_plugin_dirs with injected platform/environ/home — no monkeying with
    the live OS needed; the injectables ARE the per-OS switch under test."""

    def _fake_kicad_tree(self, tmp_path, base_rel):
        base = tmp_path / base_rel
        (base / "9.0" / "3rdparty" / "plugins").mkdir(parents=True)
        (base / "8.0" / "3rdparty" / "plugins").mkdir(parents=True)
        (base / "not-a-version").mkdir()  # must not match the <ver> glob
        return base

    def test_linux_path_and_version_glob(self, tmp_path):
        self._fake_kicad_tree(tmp_path, ".local/share/kicad")
        dirs = kicad_plugin_dirs(platform="linux", environ={}, home=tmp_path)
        assert [d.parts[-3] for d in dirs] == ["8.0", "9.0"]
        # as_posix(): the assertion is about path shape, not the host separator
        assert all(d.as_posix().endswith("3rdparty/plugins") for d in dirs)
        assert str(dirs[0]).startswith(str(tmp_path / ".local/share/kicad"))

    def test_windows_uses_appdata(self, tmp_path):
        base = self._fake_kicad_tree(tmp_path, "AppData/Roaming/kicad")
        dirs = kicad_plugin_dirs(
            platform="win32",
            environ={"APPDATA": str(base.parent)},
            home=tmp_path,
        )
        assert len(dirs) == 2
        assert str(dirs[0]).startswith(str(base))

    def test_windows_without_appdata_is_empty(self, tmp_path):
        assert kicad_plugin_dirs(platform="win32", environ={}, home=tmp_path) == []

    def test_macos_preferences_path(self, tmp_path):
        self._fake_kicad_tree(tmp_path, "Library/Preferences/kicad")
        dirs = kicad_plugin_dirs(platform="darwin", environ={}, home=tmp_path)
        assert len(dirs) == 2
        assert "Library/Preferences/kicad" in dirs[0].as_posix()

    def test_no_kicad_installed_is_empty(self, tmp_path):
        assert kicad_plugin_dirs(platform="linux", environ={}, home=tmp_path) == []


class TestEnsureHelperInstalled:
    def _plugins_dir(self, tmp_path):
        d = tmp_path / "9.0" / "3rdparty" / "plugins"
        d.mkdir(parents=True)
        return d

    def test_fresh_install_root_flatten(self, tmp_path):
        plugins = self._plugins_dir(tmp_path)
        out = ensure_helper_installed(plugin_dirs=[plugins])
        target = plugins / HELPER_IDENTIFIER
        assert out["installed"] == [str(target)]
        # ROOT-FLATTEN: files directly at <id>/, no <id>/plugins/ nesting
        assert (target / "__init__.py").is_file()
        assert (target / "listener.py").is_file()
        assert not (target / "plugins").exists()
        assert (target / HELPER_VERSION_MARKER).read_text().strip() == HELPER_VERSION
        assert not (target / "__pycache__").exists()

    def test_second_call_is_idempotent(self, tmp_path):
        plugins = self._plugins_dir(tmp_path)
        ensure_helper_installed(plugin_dirs=[plugins])
        out = ensure_helper_installed(plugin_dirs=[plugins])
        assert out["installed"] == []
        assert out["current"] == [str(plugins / HELPER_IDENTIFIER)]

    def test_stale_version_marker_redeploys(self, tmp_path):
        plugins = self._plugins_dir(tmp_path)
        ensure_helper_installed(plugin_dirs=[plugins])
        target = plugins / HELPER_IDENTIFIER
        (target / HELPER_VERSION_MARKER).write_text("0.0.0-old\n")
        (target / "listener.py").write_text("# stale helper\n")
        out = ensure_helper_installed(plugin_dirs=[plugins])
        assert out["installed"] == [str(target)]
        assert "# stale helper" not in (target / "listener.py").read_text()
        assert (target / HELPER_VERSION_MARKER).read_text().strip() == HELPER_VERSION

    def test_multiple_versions_all_deployed(self, tmp_path):
        dirs = []
        for ver in ("8.0", "9.0"):
            d = tmp_path / ver / "3rdparty" / "plugins"
            d.mkdir(parents=True)
            dirs.append(d)
        out = ensure_helper_installed(plugin_dirs=dirs)
        assert len(out["installed"]) == 2

    def test_missing_bundle_is_a_noop(self, tmp_path):
        plugins = self._plugins_dir(tmp_path)
        out = ensure_helper_installed(plugin_dirs=[plugins], bundled=tmp_path / "no-such-bundle")
        assert out == {"installed": [], "current": []}


class TestRemoveHelperInstalled:
    """remove_helper_installed: the uninstall half of the deploy/remove pair —
    it deletes ONLY the <HELPER_IDENTIFIER> dir the installer writes."""

    def _plugins_dir(self, tmp_path):
        d = tmp_path / "9.0" / "3rdparty" / "plugins"
        d.mkdir(parents=True)
        return d

    def test_removes_deployed_helper_only(self, tmp_path):
        plugins = self._plugins_dir(tmp_path)
        ensure_helper_installed(plugin_dirs=[plugins])
        neighbour = plugins / "some.other.plugin"
        neighbour.mkdir()
        (neighbour / "plugin.py").write_text("# not ours\n")
        out = remove_helper_installed(plugin_dirs=[plugins])
        target = plugins / HELPER_IDENTIFIER
        assert out["removed"] == [str(target)]
        assert out["not_present"] == []
        assert out["skipped"] == []
        assert out["failed"] == []
        assert not target.exists()
        assert (neighbour / "plugin.py").is_file()  # other plugins untouched

    def test_plugin_manager_copy_without_marker_is_skipped(self, tmp_path):
        """KiCad's plugin manager installs the same package into the same dir,
        without the HELPER_VERSION marker; that copy is not ours to delete."""
        plugins = self._plugins_dir(tmp_path)
        target = plugins / HELPER_IDENTIFIER
        target.mkdir()
        (target / "__init__.py").write_text("# installed by the plugin manager\n")
        out = remove_helper_installed(plugin_dirs=[plugins])
        assert out["removed"] == []
        assert out["failed"] == []
        assert [s["path"] for s in out["skipped"]] == [str(target)]
        assert "marker" in out["skipped"][0]["reason"]
        assert (target / "__init__.py").is_file()

    def test_read_only_files_are_removed(self, tmp_path):
        """copy2 keeps file modes, so a read-only checkout deploys read-only
        files; on Windows rmtree alone would stop at the first one."""
        plugins = self._plugins_dir(tmp_path)
        ensure_helper_installed(plugin_dirs=[plugins])
        target = plugins / HELPER_IDENTIFIER
        for f in target.rglob("*"):
            if f.is_file():
                f.chmod(stat.S_IREAD)
        out = remove_helper_installed(plugin_dirs=[plugins])
        assert out["removed"] == [str(target)]
        assert out["failed"] == []
        assert not target.exists()

    def test_onerror_clears_read_only_bit_and_retries(self, tmp_path):
        f = tmp_path / "ro.py"
        f.write_text("x\n")
        f.chmod(stat.S_IREAD)
        exc = PermissionError("read-only")
        gui_driver._rmtree_onerror(os.unlink, str(f), (PermissionError, exc, None))
        assert not f.exists()

    def test_onerror_reraises_anything_else(self):
        exc = OSError("Cannot call rmtree on a symbolic link")
        with pytest.raises(OSError, match="symbolic link"):
            gui_driver._rmtree_onerror(os.path.islink, "x", (OSError, exc, None))

    @pytest.mark.skipif(sys.platform != "win32", reason="directory junctions are Windows-only")
    def test_junction_is_not_followed(self, tmp_path):
        """Path.is_symlink() is False for a junction; rmtree must still refuse
        it, so the junction's target survives."""
        import _winapi

        plugins = self._plugins_dir(tmp_path)
        real = tmp_path / "elsewhere"
        real.mkdir()
        (real / HELPER_VERSION_MARKER).write_text("0.0.0\n")
        (real / "keep.txt").write_text("keep\n")
        target = plugins / HELPER_IDENTIFIER
        _winapi.CreateJunction(str(real), str(target))
        out = remove_helper_installed(plugin_dirs=[plugins])
        assert out["removed"] == []
        assert out["failed"] == [str(target)]
        assert (real / "keep.txt").is_file()
        assert (real / HELPER_VERSION_MARKER).is_file()

    def test_nothing_installed_is_a_noop(self, tmp_path):
        plugins = self._plugins_dir(tmp_path)
        out = remove_helper_installed(plugin_dirs=[plugins])
        assert out["removed"] == []
        assert out["not_present"] == [str(plugins / HELPER_IDENTIFIER)]
        assert out["failed"] == []

    def test_multiple_versions_all_removed(self, tmp_path):
        dirs = []
        for ver in ("8.0", "9.0"):
            d = tmp_path / ver / "3rdparty" / "plugins"
            d.mkdir(parents=True)
            dirs.append(d)
            ensure_helper_installed(plugin_dirs=[d])
        out = remove_helper_installed(plugin_dirs=dirs)
        assert len(out["removed"]) == 2
        assert all(not (d / HELPER_IDENTIFIER).exists() for d in dirs)

    def test_rmtree_failure_is_reported_not_raised(self, tmp_path, monkeypatch):
        plugins = self._plugins_dir(tmp_path)
        ensure_helper_installed(plugin_dirs=[plugins])

        def _boom(path, *args, **kwargs):
            raise OSError("disk on fire")

        monkeypatch.setattr(gui_driver.shutil, "rmtree", _boom)
        out = remove_helper_installed(plugin_dirs=[plugins])
        assert out["removed"] == []
        assert out["failed"] == [str(plugins / HELPER_IDENTIFIER)]
        assert (plugins / HELPER_IDENTIFIER).is_dir()  # left in place

    def test_file_wearing_the_identifier_is_left_alone(self, tmp_path):
        plugins = self._plugins_dir(tmp_path)
        decoy = plugins / HELPER_IDENTIFIER
        decoy.write_text("not a directory\n")
        out = remove_helper_installed(plugin_dirs=[plugins])
        assert out["removed"] == []
        assert out["failed"] == [str(decoy)]
        assert decoy.is_file()


class TestUninstallTool:
    """uninstall_gui_driver: the tool-level mirror of install_gui_driver."""

    def test_uninstall_removes_and_reports(self, tmp_path, monkeypatch):
        plugins = tmp_path / "9.0" / "3rdparty" / "plugins"
        plugins.mkdir(parents=True)
        monkeypatch.setattr(gui_driver, "kicad_plugin_dirs", lambda: [plugins])
        ensure_helper_installed(plugin_dirs=[plugins])
        out = GuiDriverCommands().uninstall_gui_driver({})
        assert out["success"] is True
        assert out["removed"] == [str(plugins / HELPER_IDENTIFIER)]
        assert out["failed"] == []
        assert not (plugins / HELPER_IDENTIFIER).exists()
        assert "Restart KiCad" in out["next"]

    def test_uninstall_when_nothing_installed(self, tmp_path, monkeypatch):
        plugins = tmp_path / "9.0" / "3rdparty" / "plugins"
        plugins.mkdir(parents=True)
        monkeypatch.setattr(gui_driver, "kicad_plugin_dirs", lambda: [plugins])
        out = GuiDriverCommands().uninstall_gui_driver({})
        assert out["success"] is True
        assert out["removed"] == []
        assert out["not_present"] == [str(plugins / HELPER_IDENTIFIER)]

    def test_uninstall_failure_is_a_failed_envelope(self, tmp_path, monkeypatch):
        plugins = tmp_path / "9.0" / "3rdparty" / "plugins"
        plugins.mkdir(parents=True)
        monkeypatch.setattr(gui_driver, "kicad_plugin_dirs", lambda: [plugins])
        ensure_helper_installed(plugin_dirs=[plugins])

        def _boom(path, *args, **kwargs):
            raise OSError("disk on fire")

        monkeypatch.setattr(gui_driver.shutil, "rmtree", _boom)
        out = GuiDriverCommands().uninstall_gui_driver({})
        assert out["success"] is False
        assert out["failed"] == [str(plugins / HELPER_IDENTIFIER)]
        assert "failed" in out["error"]


class TestGracefulFailWithSelfInstall:
    """The REQUIRED contract: _call still returns success:False instantly on
    connect failure — self-install only improves the message, never raises."""

    def _unreachable(self, monkeypatch):
        monkeypatch.setenv("KICAD_GUI_DRIVER_PORT", "1")  # nothing listens there
        monkeypatch.setenv("KICAD_GUI_DRIVER_AUTOINSTALL", "1")  # exercise the auto-install path
        return GuiDriverCommands()

    def test_fresh_install_prompts_refresh(self, tmp_path, monkeypatch):
        plugins = tmp_path / "9.0" / "3rdparty" / "plugins"
        plugins.mkdir(parents=True)
        monkeypatch.setattr(gui_driver, "kicad_plugin_dirs", lambda: [plugins])
        monkeypatch.setattr(GuiDriverCommands, "_try_refresh_plugins_atspi", lambda self: False)
        out = self._unreachable(monkeypatch).kicad_gui_tree({})
        assert out["success"] is False
        assert "not reachable" in out["error"]
        assert "self-installed" in out["error"]
        assert "Refresh Plugins" in out["error"]
        assert (plugins / HELPER_IDENTIFIER / "__init__.py").is_file()

    def test_atspi_refresh_success_changes_prompt_to_retry(self, tmp_path, monkeypatch):
        plugins = tmp_path / "9.0" / "3rdparty" / "plugins"
        plugins.mkdir(parents=True)
        monkeypatch.setattr(gui_driver, "kicad_plugin_dirs", lambda: [plugins])
        monkeypatch.setattr(GuiDriverCommands, "_try_refresh_plugins_atspi", lambda self: True)
        out = self._unreachable(monkeypatch).kicad_gui_tree({})
        assert out["success"] is False
        assert "AT-SPI" in out["error"] and "retry" in out["error"]

    def test_already_current_keeps_not_running_hint(self, tmp_path, monkeypatch):
        plugins = tmp_path / "9.0" / "3rdparty" / "plugins"
        plugins.mkdir(parents=True)
        ensure_helper_installed(plugin_dirs=[plugins])  # pre-install, current
        monkeypatch.setattr(gui_driver, "kicad_plugin_dirs", lambda: [plugins])
        out = self._unreachable(monkeypatch).kicad_gui_tree({})
        assert out["success"] is False
        assert "Is KiCad running" in out["error"]

    def test_install_blowup_never_breaks_graceful_fail(self, monkeypatch):
        def _boom():
            raise RuntimeError("disk on fire")

        monkeypatch.setattr(gui_driver, "ensure_helper_installed", _boom)
        out = self._unreachable(monkeypatch).kicad_gui_tree({})
        assert out["success"] is False
        assert "not reachable" in out["error"]

    def test_atspi_refresh_is_linux_gated(self, monkeypatch):
        monkeypatch.setattr(gui_driver.sys, "platform", "win32")
        assert GuiDriverCommands()._try_refresh_plugins_atspi() is False

    def test_atspi_refresh_swallows_exceptions(self, monkeypatch):
        monkeypatch.setattr(gui_driver.sys, "platform", "linux")

        def _boom(self, params):
            raise RuntimeError("no a11y bus")

        monkeypatch.setattr(GuiDriverCommands, "kicad_gui_click_atspi", _boom)
        assert GuiDriverCommands()._try_refresh_plugins_atspi() is False


# ---------------------------------------------------------------------------
# MCP registration
# ---------------------------------------------------------------------------

GUI_TOOL_NAMES = [
    "install_gui_driver",
    "uninstall_gui_driver",
    "kicad_gui_tree",
    "kicad_gui_click",
    "kicad_run_action_plugin",
    "kicad_gui_wait_for",
    "kicad_gui_screenshot",
    "kicad_pcb_snapshot",
    "kicad_reload_and_open_plugin",
    "kicad_run_drc",
    "kicad_gui_tree_atspi",
    "kicad_gui_click_atspi",
]


class TestRegistration:
    def test_tool_schemas_present(self):
        from schemas.tool_schemas import TOOL_SCHEMAS

        for name in GUI_TOOL_NAMES:
            assert name in TOOL_SCHEMAS, name

    def test_command_routes_present(self):
        import kicad_interface

        interface = kicad_interface.KiCADInterface()
        for name in GUI_TOOL_NAMES:
            assert name in interface.command_routes, name


# ---------------------------------------------------------------------------
# real driver.py against a fake wx: prove plugin triggers fire ASYNCHRONOUSLY
# (via wx.CallAfter) so a plugin whose Run() blocks the UI thread neither
# freezes KiCad nor trips the listener's UI_CALL_TIMEOUT.
# ---------------------------------------------------------------------------


def _load_real_driver_with_fake_wx(monkeypatch):
    """Import the real gui_driver_plugin driver with a minimal fake wx."""
    plugin_root = REPO_ROOT / "gui_driver_plugin"
    monkeypatch.syspath_prepend(str(plugin_root))
    for mod in ("plugins", "plugins.driver", "wx"):
        sys.modules.pop(mod, None)

    calls = {"call_after": [], "process_event": []}

    class _Frame:
        def GetName(self):
            return "PcbFrame"

        def GetTitle(self):
            return "board — PCB Editor"

        def ProcessEvent(self, evt):
            calls["process_event"].append(evt)
            return True

    fake_wx = types.ModuleType("wx")
    fake_wx.wxEVT_COMMAND_MENU_SELECTED = 10001
    fake_wx.wxEVT_COMMAND_TOOL_CLICKED = 10002
    fake_wx.GetTopLevelWindows = lambda: [_Frame()]
    fake_wx.CommandEvent = lambda evt_type, item_id: {"type": evt_type, "id": item_id}
    fake_wx.CallAfter = lambda fn, *a, **k: calls["call_after"].append((fn, a, k))
    sys.modules["wx"] = fake_wx

    import plugins.driver as driver  # noqa: E402 — real module, fake wx underneath

    return driver, calls


class TestDriverAsyncTrigger:
    def test_async_click_uses_call_after_not_process_event(self, monkeypatch):
        driver, calls = _load_real_driver_with_fake_wx(monkeypatch)
        out = driver.click(item_id=-2245, async_trigger=True)
        # returns immediately, marked async — Run() is NOT awaited
        assert out["triggered"] is True and out["async"] is True and out["id"] == -2245
        assert len(calls["call_after"]) == 1
        assert calls["process_event"] == []  # nothing fired synchronously
        # the queued callback, when the UI tick runs it, performs the real trigger
        fn, a, k = calls["call_after"][0]
        fn(*a, **k)
        assert len(calls["process_event"]) == 1

    def test_sync_click_still_processes_immediately(self, monkeypatch):
        driver, calls = _load_real_driver_with_fake_wx(monkeypatch)
        out = driver.click(item_id=42, async_trigger=False)
        assert out["processed"] is True and out["id"] == 42
        assert len(calls["process_event"]) == 1
        assert calls["call_after"] == []
