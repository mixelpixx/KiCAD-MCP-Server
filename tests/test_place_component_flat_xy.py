"""place_component accepts the call the JSON-RPC schema declares.

``python/schemas/tool_schemas.py`` declares ``place_component`` with
``footprint`` and flat ``x``/``y`` in millimetres. The zod schema in
``src/tools/component.ts`` sends ``componentId`` (the footprint to load) and
``position`` instead, and the handlers only read that shape:

- SWIG answered "componentId and position are required" to the schema's call.
- IPC read the footprint only from ``footprint`` and used ``componentId`` as
  the reference, so the zod call placed a placeholder footprint whose
  reference was the footprint name. A missing ``position`` was taken as (0, 0).
"""

import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

pytestmark = [pytest.mark.unit, pytest.mark.stub_pcbnew]

import pcbnew as _pcbnew_stub  # noqa: E402

FOOTPRINT = "Resistor_SMD:R_0805_2012Metric"


def _swig_place(params, monkeypatch):
    from commands.component import ComponentCommands

    board = MagicMock(name="board")
    board.GetLayerID.return_value = 0
    library_manager = MagicMock(name="library_manager")
    library_manager.find_footprint.return_value = ("/libs/Resistor_SMD.pretty", "R_0805_2012Metric")
    library_manager.libraries = {"Resistor_SMD": "/libs/Resistor_SMD.pretty"}
    module = MagicMock(name="footprint")
    monkeypatch.setattr(_pcbnew_stub, "FootprintLoad", MagicMock(return_value=module))
    monkeypatch.setattr(_pcbnew_stub, "VECTOR2I", MagicMock(name="VECTOR2I"))
    monkeypatch.setattr(_pcbnew_stub, "F_Cu", 0, raising=False)
    monkeypatch.setattr(_pcbnew_stub, "B_Cu", 2, raising=False)
    commands = ComponentCommands(board=board, library_manager=library_manager)
    return commands.place_component(params), board, library_manager


def _ipc_iface() -> Any:
    with patch("kicad_interface.USE_IPC_BACKEND", True):
        from kicad_interface import KiCADInterface

        iface = KiCADInterface.__new__(KiCADInterface)
    iface.use_ipc = True
    iface.board = None
    iface.ipc_board_api = MagicMock()
    iface.ipc_board_api.place_component.return_value = True
    return iface


def test_swig_reads_footprint_and_flat_xy(monkeypatch) -> None:
    result, board, library_manager = _swig_place(
        {"reference": "R1", "footprint": FOOTPRINT, "x": 10, "y": 20}, monkeypatch
    )

    assert result["success"] is True, result
    library_manager.find_footprint.assert_called_once_with(FOOTPRINT)
    _pcbnew_stub.VECTOR2I.assert_any_call(10_000_000, 20_000_000)
    board.Add.assert_called_once()


def test_swig_still_reads_component_id_and_position(monkeypatch) -> None:
    result, board, library_manager = _swig_place(
        {"componentId": FOOTPRINT, "position": {"x": 1, "y": 2, "unit": "inch"}}, monkeypatch
    )

    assert result["success"] is True, result
    library_manager.find_footprint.assert_called_once_with(FOOTPRINT)
    _pcbnew_stub.VECTOR2I.assert_any_call(25_400_000, 50_800_000)


@pytest.mark.parametrize(
    "params",
    [{"reference": "R1", "footprint": FOOTPRINT}, {"reference": "R1", "x": 10, "y": 20}],
)
def test_swig_without_footprint_or_position_is_refused(params, monkeypatch) -> None:
    result, board, _ = _swig_place(params, monkeypatch)

    assert result["success"] is False
    board.Add.assert_not_called()


def test_ipc_reads_footprint_and_flat_xy() -> None:
    iface = _ipc_iface()

    result = iface._ipc_place_component(
        {"reference": "R1", "footprint": FOOTPRINT, "x": 10, "y": 20}
    )

    assert result["success"] is True, result
    _, kwargs = iface.ipc_board_api.place_component.call_args
    assert (kwargs["reference"], kwargs["footprint"]) == ("R1", FOOTPRINT)
    assert (kwargs["x"], kwargs["y"]) == (10, 20)


def test_ipc_loads_the_component_id_footprint_without_using_it_as_reference() -> None:
    iface = _ipc_iface()

    iface._ipc_place_component(
        {"componentId": FOOTPRINT, "position": {"x": 10, "y": 20, "unit": "mm"}}
    )

    _, kwargs = iface.ipc_board_api.place_component.call_args
    assert kwargs["footprint"] == FOOTPRINT
    assert kwargs["reference"] == ""


@pytest.mark.parametrize(
    "params",
    [{"reference": "R1", "footprint": FOOTPRINT}, {"reference": "R1", "x": 10, "y": 20}],
)
def test_ipc_without_footprint_or_position_is_refused(params) -> None:
    iface = _ipc_iface()

    result = iface._ipc_place_component(params)

    assert result["success"] is False
    iface.ipc_board_api.place_component.assert_not_called()


@pytest.mark.parametrize("reference, set_calls", [("R1", 1), ("", 0)])
def test_ipc_backend_keeps_the_library_reference_when_none_is_given(
    reference, set_calls, monkeypatch, tmp_path
) -> None:
    import kicad_api.ipc_backend as ipc_backend
    from kicad_api.ipc_backend import IPCBoardAPI

    (tmp_path / "demo.kicad_pcb").write_text("(kicad_pcb)")
    board = MagicMock(name="kipy.Board")
    board.name = "demo.kicad_pcb"
    board.get_project.return_value = SimpleNamespace(path=str(tmp_path))
    api = IPCBoardAPI(MagicMock(name="kipy.KiCad"), notify_callback=MagicMock())
    api._board = board
    monkeypatch.setattr(ipc_backend, "preserve_project_settings", lambda path: nullcontext())
    monkeypatch.setattr(_pcbnew_stub, "LoadBoard", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(_pcbnew_stub, "SaveBoard", MagicMock())
    footprint = MagicMock(name="FOOTPRINT")

    assert api._place_loaded_footprint(footprint, reference, 1.0, 2.0, 0.0, "F.Cu", "")

    assert footprint.SetReference.call_count == set_calls
