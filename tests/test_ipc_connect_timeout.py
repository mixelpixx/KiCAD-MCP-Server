"""Select the requested KiCad instance and bound a stuck kipy dial.

kipy dials with pynng block_on_dial=True (no timeout), so a busy KiCad that
isn't servicing its socket could make connect() hang until the client's ~240s
watchdog fires. _open_with_timeout caps a single attempt so the caller falls
back to SWIG in seconds instead.
"""

import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = pytest.mark.unit

from kicad_api.base import ConnectionError as IPCConnectionError  # noqa: E402
from kicad_api.ipc_backend import IPCBackend  # noqa: E402


def test_bounds_a_stuck_dial():
    class StuckKiCad:
        def __init__(self, socket_path=None):
            time.sleep(30)  # emulate a GUI-busy hang

        def ping(self):
            pass

    b = IPCBackend()
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        b._open_with_timeout(StuckKiCad, "ipc:///tmp/x.sock", 0.5)
    assert time.monotonic() - t0 < 5.0  # bounded, not the 30s sleep


def test_returns_fast_connection():
    class FastKiCad:
        def __init__(self, socket_path=None):
            pass

        def ping(self):
            pass

    kicad, elapsed = IPCBackend()._open_with_timeout(FastKiCad, None, 5.0)
    assert isinstance(kicad, FastKiCad)
    assert elapsed >= 0.0


def test_propagates_fast_failure():
    class FailKiCad:
        def __init__(self, socket_path=None):
            raise ConnectionError("connection refused")

        def ping(self):
            pass

    with pytest.raises(ConnectionError):
        IPCBackend()._open_with_timeout(FailKiCad, None, 5.0)


@pytest.mark.parametrize("explicit", [None, "ipc:///explicit.sock"])
def test_connect_prefers_the_selected_instance(monkeypatch, explicit):
    client = Mock()
    monkeypatch.setitem(sys.modules, "kipy", SimpleNamespace(KiCad=client))
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc:///selected.sock")

    assert IPCBackend().connect(explicit)
    client.assert_called_once_with(socket_path=explicit or "ipc:///selected.sock")


@pytest.mark.parametrize("explicit", [None, "ipc:///explicit.sock"])
def test_connect_does_not_try_other_instances_when_selected_socket_is_down(monkeypatch, explicit):
    client = Mock(side_effect=OSError("connection refused"))
    monkeypatch.setitem(sys.modules, "kipy", SimpleNamespace(KiCad=client))
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc:///closed.sock")

    with pytest.raises(IPCConnectionError, match="connection refused") as exc:
        IPCBackend().connect(explicit)
    selected = explicit or "ipc:///closed.sock"
    client.assert_called_once_with(socket_path=selected)
    message = str(exc.value)
    assert selected in message
    if explicit:
        assert "socket_path" in message
        assert "KICAD_API_SOCKET" not in message
        assert "ipc:///closed.sock" not in message
    else:
        assert "KICAD_API_SOCKET" in message


def test_connect_does_not_blame_an_empty_socket_setting(monkeypatch):
    client = Mock(side_effect=OSError("connection refused"))
    monkeypatch.setitem(sys.modules, "kipy", SimpleNamespace(KiCad=client))
    monkeypatch.setenv("KICAD_API_SOCKET", "")

    with pytest.raises(IPCConnectionError, match="connection refused") as exc:
        IPCBackend().connect()
    client.assert_called_with()
    assert "KICAD_API_SOCKET" not in str(exc.value)
