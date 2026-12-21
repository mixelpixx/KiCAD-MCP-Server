"""Live BOM reads must not consult the file-backed footprint list."""

import json
from unittest.mock import MagicMock

import pytest

from commands.export import ExportCommands

pytestmark = pytest.mark.unit


def _part(ref, excluded=False):
    fp = MagicMock()
    fp.reference_field.text.value = ref
    fp.value_field.text.value = "10k"
    fp.definition.id.library = "Parts"
    fp.definition.id.name = "R"
    fp.layer = 3
    fp.attributes.exclude_from_bill_of_materials = excluded
    fp.attributes.do_not_populate = ref == "R2"
    return fp


def _interface(board):
    from kicad_interface import KiCADInterface

    iface = KiCADInterface.__new__(KiCADInterface)
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api._get_board.return_value = board
    assert "export_bom" in iface.FILE_ANSWERABLE_READS
    assert "export_bom" not in iface._BOARD_READS_WITHOUT_IPC
    return getattr(iface, iface.IPC_CAPABLE_COMMANDS["export_bom"])


def test_live_rows_use_board_layer_and_keep_dnp(tmp_path):
    board = MagicMock()
    board.get_layer_name.return_value = "Top copper"
    board.get_footprints.return_value = [_part("R1"), _part("H1", True), _part("R2")]
    path = tmp_path / "bom.json"
    result = _interface(board)(
        {
            "outputPath": str(path),
            "format": "JSON",
            "groupByValue": False,
            "includeAttributes": ["DNP"],
        }
    )
    assert result["success"], result
    assert result["excludedFromBom"] == ["H1"]
    rows = json.loads(path.read_text())["components"]
    assert [(r["reference"], r["DNP"]) for r in rows] == [("R1", False), ("R2", True)]
    assert all(r["layer"] == "Top copper" and r["footprint"] == "Parts:R" for r in rows)
    board.get_layer_name.assert_called_once_with(3)


@pytest.mark.parametrize("fmt", ["CSV", "XML", "HTML", "JSON"])
def test_live_grouped_formats(tmp_path, fmt):
    board = MagicMock()
    board.get_footprints.return_value = [_part("R1"), _part("R2"), _part("H1", True)]
    path = tmp_path / "out"
    result = _interface(board)({"outputPath": str(path), "format": fmt})
    assert result["success"], result
    assert result["file"]["componentCount"] == 1
    text = path.read_text()
    assert "R1" in text and "R2" in text and "H1" not in text


def test_missing_board_requests_file_fallback():
    assert _interface(None)({})["_no_open_document"]


def test_real_kipy_attributes(tmp_path):
    kbt = pytest.importorskip("kipy.board_types")
    fp = kbt.FootprintInstance()
    fp.reference_field.text.value = "R1"
    fp.definition.id.name = "Local"
    fp.definition.proto.attributes.description = "Resistor"
    fp.definition.proto.attributes.keywords = "R"
    board = MagicMock()
    board.get_footprints.return_value = [fp]
    board.get_layer_name.return_value = "F.Cu"
    path = tmp_path / "out.json"
    result = _interface(board)(
        {
            "outputPath": str(path),
            "format": "JSON",
            "groupByValue": False,
            "includeAttributes": ["Description", "Keywords", "Unknown"],
        }
    )
    assert result["success"], result
    row = json.loads(path.read_text())["components"][0]
    assert row["Description"] == "Resistor" and row["Keywords"] == "R"
    assert row["footprint"] == "Local" and "Unknown" not in row


@pytest.mark.parametrize("empty", [True, False])
def test_dispatch_falls_back_only_on_confirmed_empty_document_list(empty):
    pytest.importorskip("kipy.proto.common.types")
    iface = _interface(None).__self__
    iface.use_ipc = True
    iface.board = None
    iface._try_enable_ipc_backend = MagicMock()
    iface._live_board_access = MagicMock(return_value=None)
    iface._refuse_if_schematic_open = MagicMock(return_value=None)
    iface._load_board_named_by_params = MagicMock(return_value=None)
    iface.ipc_board_api._get_board.side_effect = ConnectionError("unavailable")
    probe = iface.ipc_board_api._kicad.get_open_documents
    if empty:
        probe.return_value = []
    else:
        probe.side_effect = TimeoutError()
    saved = MagicMock(return_value={"success": True})
    iface.command_routes = {"export_bom": saved}
    result = iface.handle_command("export_bom", {})
    assert result["success"] is empty, result
    assert saved.called is empty
    assert result["_backend"] == ("swig" if empty else "ipc")


def test_live_read_failure_does_not_replace_existing_bom(tmp_path):
    path = tmp_path / "out"
    path.write_text("old")
    board = MagicMock()
    board.get_footprints.side_effect = RuntimeError("disconnected")
    saved = MagicMock()
    result = ExportCommands(saved).export_bom({"outputPath": str(path)}, ipc_board=board)
    assert not result["success"] and "disconnected" in result["errorDetails"]
    saved.GetFootprints.assert_not_called()
    assert path.read_text() == "old"
