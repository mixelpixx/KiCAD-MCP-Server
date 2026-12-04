"""utils.board_nets: board net names, pad nets and caller-name resolution."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "python"))

from utils.board_nets import (  # noqa: E402
    board_file_name,
    board_net_names,
    board_pad_nets,
    resolve_net_name,
    resolve_net_or_pad,
)


def _board(nets, pads=(), file_name="/x/b.kicad_pcb"):
    items = [SimpleNamespace(GetNetname=lambda n=n: n) for n in nets]
    netinfo = MagicMock()
    netinfo.GetNetCount.return_value = len(items)
    netinfo.GetNetItem.side_effect = lambda k: items[k]
    board = MagicMock()
    board.GetNetInfo.return_value = netinfo
    board.GetFileName.return_value = file_name
    fps = {}
    for ref, number, net in pads:
        fps.setdefault(ref, []).append(
            SimpleNamespace(GetNumber=lambda n=number: n, GetNetname=lambda n=net: n)
        )
    board.GetFootprints.return_value = [
        SimpleNamespace(GetReference=lambda r=ref: r, Pads=lambda p=p: p) for ref, p in fps.items()
    ]
    return board


@pytest.mark.unit
def test_net_names_skip_the_empty_net_and_duplicates():
    assert board_net_names(_board(["", "GND", "/VBUS", "GND"])) == ["GND", "/VBUS"]


@pytest.mark.unit
def test_pad_nets_skip_unconnected_pads_and_keep_the_first_of_a_number():
    board = _board(
        [],
        pads=[("D23", "1", "Net-(D23-K)"), ("D23", "2", ""), ("U1", "5", "GND"), ("U1", "5", "X")],
    )
    assert board_pad_nets(board) == {"D23.1": "Net-(D23-K)", "U1.5": "GND"}


@pytest.mark.unit
def test_board_file_name_is_none_for_an_unsaved_or_failing_board():
    assert board_file_name(_board([])) == "/x/b.kicad_pcb"
    assert board_file_name(_board([], file_name="")) is None
    failing = MagicMock()
    failing.GetFileName.side_effect = RuntimeError("no board")
    assert board_file_name(failing) is None


@pytest.mark.unit
def test_a_bare_name_finds_the_root_sheet_net():
    nets = ["GND", "/VBUS"]
    assert resolve_net_name(nets, "GND") == "GND"
    assert resolve_net_name(nets, "VBUS") == "/VBUS"
    assert resolve_net_name(nets, "/VBUS") == "/VBUS"
    assert resolve_net_name(nets, "/GND") is None
    assert resolve_net_name(nets, "NOPE") is None


@pytest.mark.unit
def test_a_pad_reference_names_an_automatic_net_and_a_real_name_wins():
    pads = {"D23.1": "Net-(D23-K)", "R1.1": "Net-(R1-Pad1)"}
    assert resolve_net_or_pad(["Net-(D23-K)"], "D23.1", pads) == "Net-(D23-K)"
    assert resolve_net_or_pad(["R1.1", "Net-(R1-Pad1)"], "R1.1", pads) == "R1.1"
    assert resolve_net_or_pad(["Net-(D23-K)"], "R2.1", pads) is None
    assert resolve_net_or_pad(["Net-(D23-K)"], "D23.1") is None  # no pad map given
    assert resolve_net_or_pad(["Net-(D23-K)"], "not a pad", pads) is None
