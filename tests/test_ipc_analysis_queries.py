"""summarize_vias and summarize_net_copper route over IPC when KiCad holds the board.

Both are read-only queries. With a live KiCad they answer from the board in
the editor (``kipy``), not from the server's SWIG copy, which KiCad 11 does
not have.
"""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

kbt = pytest.importorskip("kipy.board_types")

from kipy.geometry import Vector2  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer  # noqa: E402

pytestmark = pytest.mark.unit

COMMANDS = ("summarize_vias", "summarize_net_copper")


def _via(net_name: str) -> Any:
    via = kbt.Via()
    via.position = Vector2.from_xy(1_000_000, 1_000_000)
    via.drill_diameter = 300_000
    via.padstack.drill.start_layer = BoardLayer.BL_F_Cu
    via.padstack.drill.end_layer = BoardLayer.BL_B_Cu
    net = kbt.Net()
    net.name = net_name
    via.net = net
    return via


def _live_board() -> Any:
    gnd = kbt.Net()
    gnd.name = "GND"
    return SimpleNamespace(
        get_vias=lambda: [_via("GND"), _via("GND")],
        get_tracks=lambda: [],
        get_zones=lambda: [],
        get_nets=lambda: [gnd],
        get_layer_name=lambda layer: {BoardLayer.BL_F_Cu: "F.Cu", BoardLayer.BL_B_Cu: "B.Cu"}[
            layer
        ],
    )


def _iface() -> Any:
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = True
    iface.board = None
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api._get_board.return_value = _live_board()
    return iface


def test_both_queries_are_ipc_capable_and_not_guarded_as_file_reads():
    from kicad_interface import KiCADInterface

    for command in COMMANDS:
        assert command in KiCADInterface.IPC_CAPABLE_COMMANDS
        assert command not in KiCADInterface._BOARD_READS_WITHOUT_IPC


def test_summarize_vias_reads_the_live_board():
    iface = _iface()
    handler = getattr(iface, iface.IPC_CAPABLE_COMMANDS["summarize_vias"])
    result = handler({"net": "GND"})
    assert result["success"] is True
    assert result["viaCount"] == 2
    assert result["throughAllCopperCount"] == 2


def test_summarize_net_copper_reads_the_live_board():
    iface = _iface()
    handler = getattr(iface, iface.IPC_CAPABLE_COMMANDS["summarize_net_copper"])
    result = handler({"net": "GND"})
    assert result["success"] is True
    assert result["shape"] == "vias_only"
    assert result["viaCount"] == 2


def test_no_open_board_falls_back_to_the_file():
    """A live KiCad with no board open must not answer for it; the file path does."""
    from kicad_interface import KiCADInterface

    iface = _iface()
    iface.ipc_board_api._get_board.side_effect = ConnectionError("No board open in KiCAD")
    for command in COMMANDS:
        assert command in KiCADInterface.FILE_ANSWERABLE_READS
        result = getattr(iface, iface.IPC_CAPABLE_COMMANDS[command])({"net": "GND"})
        assert result["success"] is False
        assert result["_no_open_document"] is True
