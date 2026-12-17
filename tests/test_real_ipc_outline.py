"""Run with KICAD_OUTLINE_CLI=/absolute/path/to/nightly/kicad-cli."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import sexpdata

CLI = os.getenv("KICAD_OUTLINE_CLI")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CLI, reason="requires KiCad api-server"),
]
BOARD = """(kicad_pcb (version 20240108) (generator pcbnew)
 (layers (0 "F.Cu" signal)(31 "B.Cu" signal)(36 "B.SilkS" user)(37 "F.SilkS" user)
 (38 "B.Mask" user)(39 "F.Mask" user)(44 "Edge.Cuts" user))
 (gr_line (start 14 13)(end 16 13)(stroke(width 0.2)(type solid))(layer "F.SilkS")))"""


def _children(node, key):
    return [v for v in node if isinstance(v, list) and str(v[0]) == key]


def _field(node, key):
    (child,) = _children(node, key)
    return child[1:]


def _connect(server):
    from kipy import KiCad
    from kipy.errors import ApiError, ConnectionError

    client = KiCad(socket_path=server.socket_url)
    deadline = time.monotonic() + 15
    while True:
        try:
            return client, client.get_board()
        except (ApiError, ConnectionError):
            if time.monotonic() > deadline:
                raise
            time.sleep(0.1)


def test_nightly_outline(tmp_path, monkeypatch):
    from kipy.board_types import BoardArc, BoardLayer
    from kipy.server import KiCadServer

    path = tmp_path / "outline.kicad_pcb"
    path.write_text(BOARD)
    server = KiCadServer(CLI, str(path))
    server.start()

    def call(command, success=True, **params):
        params.setdefault("boardPath", str(path))
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "python/kicad_interface.py"),
            ],
            env=dict(os.environ, KICAD_BACKEND="ipc", KICAD_API_SOCKET=server.socket_url),
            input=json.dumps({"command": command, "params": params}) + "\n",
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        result = json.loads(proc.stdout.splitlines()[-1])
        assert result["success"] == success, result
        if success:
            assert result["_backend"] == "ipc" and result["_realtime"]
        return result

    def save_and_check(shape):
        board.save()
        report = tmp_path / f"{shape}.json"
        subprocess.run(
            [CLI, "pcb", "drc", "--format", "json", "-o", str(report), str(path)],
            check=True,
            timeout=30,
        )
        violations = json.loads(report.read_text())["violations"]
        print([v["type"] for v in violations])
        assert not [
            v
            for v in violations
            if v["severity"] == "error" or v["type"] in ("invalid_outline", "silk_edge_clearance")
        ]
        return sexpdata.loads(path.read_text())

    try:
        client, board = _connect(server)
        print(client.get_version())
        (silk,) = board.get_shapes()
        uid = silk.id.value
        call("add_board_outline", shape="rectangle", width=50, height=40)
        assert len(board.get_shapes()) == 5
        assert path.read_text() == BOARD
        rectangle = save_and_check("rectangle")
        outline = [
            v for v in _children(rectangle, "gr_line") if _field(v, "layer") == ["Edge.Cuts"]
        ]
        assert sorted(_field(v, "start") for v in outline) == [[0, 0], [0, 40], [50, 0], [50, 40]]
        call("clear_board_outline", False, pcbPath=str(tmp_path / "wrong.kicad_pcb"))
        call("replace_board_outline", False, shape="rectangle", width=-1, height=50)
        assert len(board.get_shapes()) == 5
        call("replace_board_outline", shape="circle", x=1, y=1, radius=0.75, unit="inch")
        (circle,) = [i for i in board.get_shapes() if i.id.value != uid]
        assert (circle.center.x, circle.center.y, circle.radius_point.x) == (
            25400000,
            25400000,
            44450000,
        )
        (saved_circle,) = _children(save_and_check("circle"), "gr_circle")
        assert _field(saved_circle, "center") == [25.4, 25.4]
        assert _field(saved_circle, "end") == [44.45, 25.4]
        call(
            "replace_board_outline",
            shape="polygon",
            points=[{"x": 0, "y": 0}, {"x": 40, "y": 0}, {"x": 0, "y": 40}],
        )
        polygon = save_and_check("polygon")
        outline = [v for v in _children(polygon, "gr_line") if _field(v, "layer") == ["Edge.Cuts"]]
        assert sorted(_field(v, "start") for v in outline) == [[0, 0], [0, 40], [40, 0]]
        last_saved = path.read_bytes()
        assert call("clear_board_outline")["removed"] == 3
        assert [i.proto for i in board.get_shapes()] == [silk.proto]
        call(
            "replace_board_outline",
            shape="rounded_rectangle",
            x=1,
            y=2,
            width=50,
            height=55,
            cornerRadius=2,
        )
        items = call("list_graphics", layer="Edge.Cuts")["graphics"]
        assert len(items) == 8 and all(i["layer"] == "Edge.Cuts" for i in items)
        assert sorted(i["shape"] for i in items) == ["0"] * 4 + ["2"] * 4
        assert sum(isinstance(i, BoardArc) for i in board.get_shapes()) == 4

        # Force an exception after the real create and delete requests.
        from kicad_api.outline import change_outline

        before = {i.id.value: i.proto for i in board.get_shapes()}

        def fail_push(*args):
            raise RuntimeError("injected push failure")

        with monkeypatch.context() as patch:
            patch.setattr(board, "push_commit", fail_push)
            with pytest.raises(RuntimeError, match="injected"):
                change_outline(board, {"width": 20, "height": 15}, replace=True)
        assert {i.id.value: i.proto for i in board.get_shapes()} == before

        call(
            "update_graphic",
            uuid=uid,
            unit="mil",
            width=10,
            end={"x": 700, "y": 400},
            layer="B.SilkS",
        )
        (edited,) = [i for i in board.get_shapes() if i.id.value == uid]
        assert edited.layer == BoardLayer.BL_B_SilkS and edited.start == silk.start
        assert edited.attributes.stroke.width == 254000 and edited.end.x == 17780000
        call("add_board_text", text="REV A", x=20, y=15, size=1.2, thickness=0.2)
        (text,) = board.get_text()
        assert text.attributes.size.x == 1200000 and text.attributes.stroke_width == 200000
        call("update_graphic", uuid=text.id.value, text="REV B")
        assert board.get_text()[0].value == "REV B"
        call("delete_graphic", uuid=text.id.value)
        assert not board.get_text()

        for x, plated in [(20, False), (30, True)]:
            call(
                "add_mounting_hole",
                position={"x": x, "y": 25},
                diameter=3.2,
                padDiameter=4.5,
                plated=plated,
            )
        assert {fp.reference_field.text.value for fp in board.get_footprints()} == {"MH1", "MH2"}
        assert path.read_bytes() == last_saved
        saved = save_and_check("rounded")
        arcs = _children(saved, "gr_arc")
        lines = [v for v in _children(saved, "gr_line") if _field(v, "layer") == ["Edge.Cuts"]]
        assert len(arcs) == len(lines) == 4
        assert sorted(_field(a, "mid") for a in arcs) == [
            [1.585786, 2.585786],
            [1.585786, 56.414214],
            [50.414214, 2.585786],
            [50.414214, 56.414214],
        ]
        assert sorted(_field(v, "start") for v in arcs + lines) == sorted(
            _field(v, "end") for v in arcs + lines
        )
        assert all(_field(v, "layer") == ["Edge.Cuts"] for v in arcs)
        assert any(
            _field(v, "uuid") == [uid] and _field(v, "layer") == ["B.SilkS"]
            for v in _children(saved, "gr_line")
        )
        fps = _children(saved, "footprint")
        assert len(fps) == 2
        for fp in fps:
            (pad,) = _children(fp, "pad")
            assert _field(pad, "drill") == [3.2] and _field(pad, "size") == [4.5, 4.5]
            x, y = _field(_field(fp, "transform"), "translate")
            assert y == 25 and x in (20, 30)
            assert str(pad[2]) == ("thru_hole" if x == 30 else "np_thru_hole")
            assert _field(pad, "layers") == (["*.Cu", "*.Mask"] if x == 30 else ["*.Mask"])

    finally:
        server.stop()


def test_board_text_survives_reload(tmp_path):
    from kicad_api.ipc_backend import IPCBoardAPI
    from kicad_interface import KiCADInterface
    from kipy.board_types import BoardLayer
    from kipy.server import KiCadServer

    path = tmp_path / "text.kicad_pcb"
    path.write_text(BOARD)
    server = KiCadServer(CLI, str(path))
    try:
        server.start()
        client, board = _connect(server)
        iface = KiCADInterface.__new__(KiCADInterface)
        iface.ipc_board_api = IPCBoardAPI(client, lambda *_: None)
        params = {
            "text": "REV A",
            "position": {"x": 800, "y": 600, "unit": "mil"},
            "size": 50,
            "thickness": 8,
            "rotation": 30,
            "style": "italic",
            "mirror": True,
            "layer": "B.SilkS",
        }
        result = iface._ipc_add_text(params)
        if not result["success"]:
            # Some KiCad 10.99 builds report 30 degrees but write zero.
            assert result["message"] == "KiCad serialized text rotation as 0 instead of 30", result
            assert not board.get_text()
            params["rotation"] = 0
            result = iface._ipc_add_text(params)
        assert result["success"], result
        board.save()
    finally:
        server.stop()

    server = KiCadServer(CLI, str(path))
    try:
        server.start()
        client, board = _connect(server)
        (item,) = board.get_text()
        assert item.value == "REV A" and item.layer == BoardLayer.BL_B_SilkS
        assert (item.position.x, item.position.y) == (20320000, 15240000)
        attrs = item.attributes
        assert (attrs.size.x, attrs.size.y) == (1270000, 1270000)
        assert attrs.stroke_width == 203200
        assert attrs.angle == params["rotation"]
        assert attrs.italic and attrs.mirrored and not attrs.bold
    finally:
        server.stop()
