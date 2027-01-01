"""
refill_zones runs `python -c "import pcbnew ..."` in the folder the server was
started in, which is usually the user's project. Python looks there first, so a
pcbnew.py inside a project was run instead of KiCad's module.
"""

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = pytest.mark.skipif(
    os.environ.get("KICAD_USE_REAL_PCBNEW") == "1",
    reason="drives KiCADInterface against the stubbed pcbnew",
)

# Just enough of pcbnew for the zone fill script.
STAND_IN = "from unittest.mock import MagicMock\nLoadBoard = ZONE_FILLER = MagicMock()\n"


@pytest.mark.unit
def test_refill_zones_ignores_pcbnew_in_the_project_folder(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    project = tmp_path / "project"
    installed.mkdir()
    project.mkdir()
    (installed / "pcbnew.py").write_text(STAND_IN)
    marker = project / "ran"
    (project / "pcbnew.py").write_text(f"open({str(marker)!r}, 'w').close()\n{STAND_IN}")
    monkeypatch.setenv("PYTHONPATH", str(installed))
    monkeypatch.chdir(project)

    with patch("kicad_interface.USE_IPC_BACKEND", False):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface()
    iface.use_ipc = False
    board = MagicMock(name="board")
    board.GetFileName.return_value = str(project / "p.kicad_pcb")
    board.GetAreaCount.return_value = 1
    iface.board = board
    iface._safe_load_board = lambda p: board

    result = iface._handle_refill_zones({})

    assert result["success"], result
    assert not marker.exists()
