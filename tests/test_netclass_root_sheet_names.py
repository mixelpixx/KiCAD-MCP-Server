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


# --- wiring: the tools resolve the name before they write it -----------------


def _root_sheet_board(tmp_path, class_name="PWR"):
    import json
    from unittest.mock import MagicMock

    pro = tmp_path / "p.kicad_pro"
    pro.write_text(
        json.dumps(
            {
                "net_settings": {
                    "classes": [{"name": "Default", "clearance": 0.2}],
                    "netclass_assignments": {},
                }
            }
        )
    )
    board = MagicMock()
    board.GetFileName.return_value = str(tmp_path / "p.kicad_pcb")
    nets = {"/GND", "/+12V"}
    nets_map = MagicMock()
    nets_map.has_key.side_effect = lambda n: n in nets
    nets_map.__getitem__.side_effect = lambda n: MagicMock(spec=["SetNetClass"], name=n)
    board.GetNetInfo.return_value.NetsByName.return_value = nets_map
    board.GetNetClasses.return_value = {class_name: MagicMock(name=class_name)}
    return board, pro


@pytest.mark.unit
def test_create_netclass_assigns_root_sheet_net_once(tmp_path):
    import json

    from commands.routing import RoutingCommands

    board, pro = _root_sheet_board(tmp_path)
    result = RoutingCommands(board).create_netclass(
        {"name": "PWR", "clearance": 0.3, "nets": ["GND", "/GND", "+12V"]}
    )
    assert result["success"] is True, result
    # "GND" and "/GND" are the same board net: reported and written once.
    assert result["netsAssigned"] == ["/GND", "/+12V"]
    assert result["netsNotAssigned"] == []
    assignments = json.loads(pro.read_text())["net_settings"]["netclass_assignments"]
    assert assignments == {"/GND": ["PWR"], "/+12V": ["PWR"]}


@pytest.mark.unit
def test_assign_net_to_class_finds_root_sheet_net(tmp_path):
    import json

    from commands.design_rules import DesignRuleCommands

    board, pro = _root_sheet_board(tmp_path)
    result = DesignRuleCommands(board).assign_net_to_class({"net": "GND", "netClass": "PWR"})
    assert result["success"] is True, result
    assignments = json.loads(pro.read_text())["net_settings"]["netclass_assignments"]
    assert assignments == {"/GND": ["PWR"]}
