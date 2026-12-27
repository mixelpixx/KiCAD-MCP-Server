"""Live Edge.Cuts and board preview tests."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from kicad_api.ipc_backend import IPCBoardAPI


def test_view_import_without_swig():
    path = Path(__file__).resolve().parents[1] / "python"
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys, runpy
sys.path.insert(0, sys.argv[1])
sys.modules['pcbnew'] = None
runpy.run_path(sys.argv[1] + '/commands/board/view.py')
""",
            str(path),
        ],
        check=True,
    )


def test_view_package_import_without_swig():
    # The preview handler imports commands.board.view, which runs the package
    # __init__ first; it must not load unrelated board commands.
    path = Path(__file__).resolve().parents[1] / "python"
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
sys.path.insert(0, sys.argv[1])
sys.modules['pcbnew'] = None
from commands.board.view import BoardViewCommands
import commands.board as board
assert 'commands.board.outline' not in sys.modules
assert board.BoardViewCommands is BoardViewCommands
assert board.BoardOutlineCommands is sys.modules['commands.board.outline'].BoardOutlineCommands
""",
            str(path),
        ],
        check=True,
    )


def interface(board):
    from kicad_interface import KiCADInterface

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = IPCBoardAPI(None, lambda *_: None)
    iface.ipc_board_api._board = board
    iface.ipc_backend = MagicMock()
    iface.ipc_backend.get_open_board_path.return_value = "/boards/main.kicad_pcb"
    return iface


def test_info_and_extents_ignore_non_edges():
    bt = pytest.importorskip("kipy.board_types")
    from kipy.geometry import Box2

    board = MagicMock()
    edge = SimpleNamespace(layer=bt.BoardLayer.BL_Edge_Cuts)
    silk = SimpleNamespace(layer=bt.BoardLayer.BL_F_SilkS)
    board.get_shapes.return_value = [edge, silk]
    board.get_footprints.return_value = []
    board.get_item_bounding_box.side_effect = lambda shape: (
        Box2.from_xywh(-25400000, 0, 50800000, 25400000)
        if shape is edge
        else Box2.from_xywh(0, 0, 200000000, 200000000)
    )
    iface = interface(board)
    assert iface.ipc_board_api.get_size() == {"width": 50.8, "height": 25.4, "unit": "mm"}
    result = iface._ipc_get_board_extents({"unit": "inch"})
    assert result["extents"] == {
        "left": -1,
        "right": 1,
        "top": 0,
        "bottom": 1,
        "width": 2,
        "height": 1,
        "center": {"x": 0, "y": 0.5},
        "unit": "inch",
    }
    assert iface._ipc_get_board_extents({"unit": "mil"})["extents"]["width"] == 2000
    assert not iface._ipc_get_board_extents({"unit": "ft"})["success"]
    board.get_shapes.return_value = [silk]
    assert iface.ipc_board_api.get_size()["width"] == 0


@pytest.mark.parametrize("handler", ["_ipc_get_board_extents", "_ipc_get_board_2d_view"])
def test_board_closed_after_open_path_probe(handler):
    iface = interface(None)
    iface.ipc_board_api._kicad = MagicMock()
    iface.ipc_board_api._kicad.get_board.side_effect = RuntimeError("board closed")

    result = getattr(iface, handler)({})

    assert not result["success"]
    assert "board closed" in result["message"]
    assert result.get("_no_open_document") is True


def test_extents_include_footprint_edge_cuts():
    bt = pytest.importorskip("kipy.board_types")
    from kipy.geometry import Box2

    board = MagicMock()
    edge = SimpleNamespace(layer=bt.BoardLayer.BL_Edge_Cuts)
    fp_edge = SimpleNamespace(layer=bt.BoardLayer.BL_Edge_Cuts)
    fp_silk = SimpleNamespace(layer=bt.BoardLayer.BL_F_SilkS)
    footprint = SimpleNamespace(definition=SimpleNamespace(shapes=[fp_edge, fp_silk]))
    boxes = {
        id(edge): Box2.from_xywh(100000000, 100000000, 50000000, 30000000),
        id(fp_edge): Box2.from_xywh(154950000, 100000000, 100000, 30000000),
        id(fp_silk): Box2.from_xywh(0, 0, 300000000, 300000000),
    }
    board.get_item_bounding_box.side_effect = lambda shape: boxes[id(shape)]
    board.get_footprints.return_value = [footprint]
    iface = interface(board)

    board.get_shapes.return_value = [edge]
    extents = iface._ipc_get_board_extents({})["extents"]
    assert (extents["left"], extents["right"]) == (100, 155.05)

    # Whole outline drawn by a footprint, nothing at board level.
    board.get_shapes.return_value = []
    extents = iface._ipc_get_board_extents({})["extents"]
    assert (extents["left"], extents["right"], extents["width"]) == (154.95, 155.05, 0.1)
    assert iface.ipc_board_api.get_size()["height"] == 30


def test_extents_does_not_hide_ipc_failure():
    board = MagicMock()
    board.get_shapes.side_effect = RuntimeError("read failed")
    iface = interface(board)
    result = iface._ipc_get_board_extents({})
    assert not result["success"] and not result.get("_no_open_document")
    assert "read failed" in result["message"]
    iface.ipc_backend.get_open_board_path.return_value = None
    assert iface._ipc_get_board_extents({})["_no_open_document"]


@pytest.mark.parametrize("explicit", [False, True])
def test_preview_snapshot_and_destination(tmp_path, monkeypatch, explicit):
    board = MagicMock()
    iface = interface(board)
    original = tmp_path / "original.kicad_pcb"
    original.write_bytes(b"saved")
    board.document.project.path = str(original.parent)
    board.document.board_filename = original.name
    iface.ipc_backend.get_open_board_path.return_value = str(original)
    snapshots = []

    def save(path, include_project):
        # The project beside the snapshot keeps text variables expanded.
        assert include_project
        snapshots.append(Path(path))
        Path(path).write_bytes(b"live")

    def render(args, **kwargs):
        assert Path(args[-1]).read_bytes() == b"live"
        Path(args[args.index("--output") + 1]).write_bytes(b"<svg/>")
        return SimpleNamespace(returncode=0)

    snapshot_board = MagicMock()
    monkeypatch.setattr(
        "utils.ipc_snapshot._snapshot_board", lambda source: (MagicMock(), snapshot_board)
    )
    snapshot_board.save_as.side_effect = save
    monkeypatch.setattr("commands.board.view.resolve_kicad_cli", lambda: "kicad-cli")
    monkeypatch.setattr(subprocess, "run", render)
    params = {"format": "svg", "responseMode": "file"}
    if explicit:
        params["pcbPath"] = str(original)
    result = iface._ipc_get_board_2d_view(params)
    assert result["success"], result
    assert Path(result["filePath"]) == tmp_path / "original_2d_view.svg"
    assert Path(result["filePath"]).read_bytes() == b"<svg/>"
    assert original.read_bytes() == b"saved"
    assert not snapshots[0].exists()
    assert snapshots[0].name == original.name
    snapshot_board.save_as.side_effect = RuntimeError("snapshot failed")
    result = iface._ipc_get_board_2d_view({})
    assert not result["success"] and not result.get("_no_open_document")
    assert "snapshot failed" in result["message"]


@pytest.mark.parametrize("open_dir", ["/other", "/boards"])
def test_preview_falls_back_after_board_switch_or_stale_cache(open_dir):
    requested = "/boards/main.kicad_pcb"
    board = MagicMock()
    board.document.project.path = "/other"
    board.document.board_filename = "main.kicad_pcb"
    board.save_as.side_effect = AssertionError("Unexpected snapshot of another board")
    iface = interface(board)
    iface.ipc_backend.get_open_board_path.side_effect = [requested, f"{open_dir}/main.kicad_pcb"]
    iface.use_ipc = True
    iface.board = None
    iface._try_enable_ipc_backend = lambda: None
    iface.command_routes = {
        "get_board_2d_view": lambda params: {"success": True, "path": params["pcbPath"]}
    }

    result = iface.handle_command("get_board_2d_view", {"pcbPath": requested})

    board.save_as.assert_not_called()
    assert result["path"] == requested, result
    assert not result["_realtime"]


def test_other_pcb_uses_file_renderer():
    board = MagicMock()
    iface = interface(board)
    iface.use_ipc = True
    iface.board = None
    iface._try_enable_ipc_backend = lambda: None
    iface.command_routes = {
        "get_board_2d_view": lambda params: {"success": True, "path": params["pcbPath"]}
    }
    result = iface.handle_command("get_board_2d_view", {"pcbPath": "/other.kicad_pcb"})
    assert result["path"] == "/other.kicad_pcb", result
    assert not result["_realtime"]
    board.save_as.assert_not_called()


def test_info_does_not_fall_back_on_live_geometry_error():
    board = MagicMock()
    board.get_shapes.side_effect = RuntimeError("read failed")
    result = interface(board)._ipc_get_board_info({})
    assert not result["success"] and not result.get("_no_open_document")
