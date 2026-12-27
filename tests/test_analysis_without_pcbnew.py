"""The analysis queries import and answer over IPC without pcbnew (KiCad 11).

KiCad 11 ships no SWIG bindings. The modules behind summarize_vias and
summarize_net_copper must import in a Python that has no ``pcbnew`` at all,
so this runs in a subprocess where importing ``pcbnew`` fails.
"""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

PYTHON_ROOT = Path(__file__).resolve().parents[1] / "python"


def test_analysis_modules_import_without_pcbnew():
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(PYTHON_ROOT)!r})

        class _NoPcbnew:
            def find_spec(self, name, path=None, target=None):
                if name == "pcbnew" or name.startswith("pcbnew."):
                    raise ImportError("no SWIG bindings in KiCad 11")
                return None

        sys.meta_path.insert(0, _NoPcbnew())

        from commands import analysis_geom, net_copper, via_summary

        assert "pcbnew" not in sys.modules
        assert analysis_geom.front_copper_id() == 0
        assert analysis_geom.back_copper_id() == 2
        assert analysis_geom.is_via(object()) is False
        print("ok")
        """)
    # Load the three modules directly, not through commands/__init__, which
    # still pulls in other SWIG modules of #681.
    script = script.replace(
        "from commands import analysis_geom, net_copper, via_summary",
        "import importlib.util, types\n"
        "pkg = types.ModuleType('commands'); pkg.__path__ = "
        f"[{str(PYTHON_ROOT / 'commands')!r}]; sys.modules['commands'] = pkg\n"
        "import commands.analysis_geom as analysis_geom\n"
        "import commands.net_copper as net_copper\n"
        "import commands.via_summary as via_summary",
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
