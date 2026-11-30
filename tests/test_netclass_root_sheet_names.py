"""create_netclass / assign_net_to_class: a bare net name finds the root-sheet net.

batch_connect places local labels by default; on the root sheet KiCad names their
nets "/NAME" on the board, so nets=["GND"] used to assign nothing.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from commands.routing import resolve_board_net_name  # noqa: E402


class _Nets:
    def __init__(self, names):
        self.names = set(names)

    def has_key(self, k):  # pcbnew's NETNAMES_MAP API
        return k in self.names


@pytest.mark.unit
def test_exact_name_wins():
    assert resolve_board_net_name(_Nets({"GND", "/GND"}), "GND") == "GND"


@pytest.mark.unit
def test_bare_name_resolves_to_root_sheet_net():
    nets = _Nets({"/GND", "/+12V", "/sub/SIG"})
    assert resolve_board_net_name(nets, "GND") == "/GND"
    assert resolve_board_net_name(nets, "+12V") == "/+12V"


@pytest.mark.unit
def test_unknown_and_sub_sheet_names_stay_unresolved():
    nets = _Nets({"/GND", "/sub/SIG"})
    assert resolve_board_net_name(nets, "VCC") is None
    assert resolve_board_net_name(nets, "SIG") is None  # only the root sheet is implied
    assert resolve_board_net_name(nets, "/VCC") is None
