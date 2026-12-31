"""Single placement must never save/revert a board or create a placeholder (#378)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from kicad_api.ipc_backend import IPCBoardAPI

pytestmark = pytest.mark.unit


def _board(name="demo.kicad_pcb", project_path="/projects/demo"):
    board = MagicMock(name="kipy.Board")
    board.name = name
    board.get_project.return_value = SimpleNamespace(path=project_path)
    board.document = SimpleNamespace(board_filename=name, project=board.get_project())
    return board


def _api(board):
    kicad = MagicMock(name="kipy.KiCad")
    kicad.get_board.return_value = board
    api = IPCBoardAPI(kicad, notify_callback=MagicMock())
    api._board = board
    return api


class TestBoardFilePath:
    def test_composes_project_directory_and_board_name(self):
        api = _api(_board("demo.kicad_pcb", "/projects/demo"))
        assert Path(api._board_file_path()) == Path("/projects/demo/demo.kicad_pcb")

    def test_board_name_alone_when_there_is_no_project_path(self):
        api = _api(_board("demo.kicad_pcb", ""))
        assert api._board_file_path() == "demo.kicad_pcb"

    def test_none_when_no_board_is_open(self):
        api = _api(None)
        api._kicad.get_board.side_effect = RuntimeError("no board open")
        assert api._board_file_path() is None


def test_unqualified_library_name(monkeypatch, tmp_path):
    from commands.ipc_place import _qualified

    (tmp_path / "R.kicad_mod").touch()
    manager = MagicMock()
    manager.return_value.libraries = {"Local": str(tmp_path)}
    monkeypatch.setattr("commands.library.LibraryManager", manager)
    assert _qualified(str(tmp_path), "R") == "Local:R"
    manager.assert_called_once_with(tmp_path)
    manager.return_value.libraries["Other"] = str(tmp_path)
    with pytest.raises(ValueError, match="ambiguous"):
        _qualified(str(tmp_path), "R")


@pytest.mark.parametrize(
    "mode", ["ok", "missing", "switched", "partial", "occupied", "lost", "cancel", "unknown"]
)
def test_live_placement(monkeypatch, mode):
    bt = pytest.importorskip("kipy.board_types")
    if not hasattr(bt.FootprintInstance, "clone"):
        pytest.skip("needs footprint cloning")
    board = _board()
    board.get_layer_by_name.return_value = bt.BoardLayer.BL_F_Cu
    api = _api(board)
    src = bt.FootprintInstance()
    src.layer = bt.BoardLayer.BL_F_Cu
    src.reference_field.text.value = "R1"
    src.definition.id.name = "R"
    src.definition.id.library = "Lib"
    load = MagicMock(return_value=src)
    monkeypatch.setattr("commands.ipc_place.library_item", load)
    if mode == "missing":
        load.side_effect = ValueError("Missing")
    if mode == "switched":
        api._kicad.get_board.side_effect = [board, _board("other.kicad_pcb")]
    board.get_footprints.return_value = [src] if mode == "occupied" else []

    def create(items):
        items[0].id.value = "fresh"
        return [] if mode == "partial" else items

    board.create_items.side_effect = create

    def push(*args):
        if mode not in ("cancel", "unknown"):
            board.get_footprints.return_value = board.create_items.call_args.args[0]
        if mode == "unknown":
            board.get_footprints.side_effect = TimeoutError()
        if mode != "ok":
            raise TimeoutError()

    board.push_commit.side_effect = push
    if mode in ("ok", "lost"):
        assert api.place_component("R1", "Lib:R", 1, 2, 90, "F.Cu", "10k")
        board.push_commit.assert_called_once()
        board.drop_commit.assert_not_called()
    else:
        with pytest.raises((ValueError, RuntimeError)):
            api.place_component("R1", "Lib:R", 1, 2)
        if mode in ("partial", "cancel"):
            board.drop_commit.assert_called_once()
        elif mode == "unknown":
            board.drop_commit.assert_not_called()
            board.create_items.assert_called_once()
        else:
            board.begin_commit.assert_not_called()
    board.save.assert_not_called()
    board.revert.assert_not_called()


def test_unnamed_net_code_is_not_unconnected():
    from commands.ipc_place import _check_unconnected

    net = SimpleNamespace(name="", proto=SimpleNamespace(code=SimpleNamespace(value=7)))
    footprint = SimpleNamespace(definition=SimpleNamespace(pads=[SimpleNamespace(net=net)]))
    with pytest.raises(ValueError, match="pad net"):
        _check_unconnected(footprint)


def test_board_path_does_not_discard_dirty_board(tmp_path):
    from kicad_interface import KiCADInterface

    iface = KiCADInterface.__new__(KiCADInterface)
    iface._authoritative_board_path = MagicMock(return_value=str(tmp_path / "dirty.kicad_pcb"))
    iface._last_auto_save_status = {"memChangesUnsaved": True}
    iface._handle_open_board = MagicMock()
    other = tmp_path / "other.kicad_pcb"
    other.touch()
    result = iface._load_board_named_by_params("place_component", {"boardPath": str(other)})
    assert not result["success"] and "not saved" in result["message"]
    iface._handle_open_board.assert_not_called()


def test_json_schema_accepts_both_forms_but_not_partial_coordinates():
    from schemas.tool_schemas import TOOL_SCHEMAS

    validate = (
        pytest.importorskip("jsonschema")
        .Draft7Validator(TOOL_SCHEMAS["place_component"]["inputSchema"])
        .is_valid
    )
    assert validate(dict(componentId="Lib:R", position=dict(x=1, y=2, unit="inch")))
    assert validate(dict(footprint="Lib:R", x=1, y=2, unit="mil", layer="bottom"))
    assert not validate(dict(componentId="Lib:R", x=1))
    assert not validate(dict(footprint="Lib:R", position=dict(x=1, y=2), x=3))
    assert not validate(dict(x=1, y=2))
