"""Routing pattern selection, translation and failure behavior."""

from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from commands.ipc_routing_pattern import copy_live

pytestmark = pytest.mark.unit


@pytest.fixture
def board(monkeypatch):
    monkeypatch.setattr(
        "commands.ipc_routing_pattern.preflight",
        lambda *_: {"newErrors": {}, "routingVerified": True},
    )
    types = pytest.importorskip("kipy.board_types")
    if not hasattr(types.Track, "clone"):
        pytest.skip("Cloning requires kicad-python 0.8+")
    from kipy.geometry import Vector2

    def fp(ref, x):
        pad_net = types.Net()
        pad_net.name = "N" if ref == "R1" else "OUT"
        pad = NS(number="1", position=Vector2.from_xy(x, 0), net=pad_net, padstack=NS(layers=[3]))
        return NS(
            reference_field=NS(text=NS(value=ref)),
            position=Vector2.from_xy(x, 0),
            layer=3,
            definition=NS(pads=[pad]),
        )

    api = MagicMock()
    api.get_footprints.return_value = [fp("R1", 0), fp("R2", 10000000)]
    track = types.ArcTrack()
    track.proto.id.value = "old"
    net = types.Net()
    net.name = "N"
    track.net = net
    track.start = Vector2.from_xy(0, 0)
    track.mid = Vector2.from_xy(1000000, 1000000)
    track.end = Vector2.from_xy(2000000, 0)
    track.width = 100000
    api.get_tracks.return_value = [track]
    api.get_vias.return_value = []

    def create(items):
        items[0].proto.id.value = "new"
        api.get_tracks.return_value.extend(items)
        return items

    api.create_items.side_effect = create
    return api


PARAMS = {"sourceRefs": ["R1"], "targetRefs": ["R2"]}


def test_arc_preserves_midpoint_and_maps_target_net(board):
    result = copy_live(board, dict(PARAMS, traceWidth=0.25, includeVias=False))
    assert result["success"], result
    assert result["resultingNetCounts"] == {"OUT": 1}
    assert result["netMapping"] == {"N": "OUT"}
    old, new = board.get_tracks.return_value
    assert old.net.name == "N" and old.width == 100000
    assert (new.start.x, new.mid.x, new.end.x) == (10000000, 11000000, 12000000)
    assert new.mid.y == 1000000 and new.width == 250000
    board.get_vias.assert_not_called()
    board.push_commit.assert_called_once()
    board.save.assert_not_called()


def test_repeat_copy_skips_existing_copper(board):
    assert copy_live(board, PARAMS)["createdTraces"] == 1
    result = copy_live(board, PARAMS)
    assert result["success"] and result["createdTraces"] == 0, result
    assert result["skippedExisting"] == 1 and result["warnings"]
    board.create_items.assert_called_once()
    board.push_commit.assert_called_once()


@pytest.mark.parametrize("straight", [True, False])
def test_reversed_target_is_existing_copper(board, straight):
    from kipy.board_types import Track

    if straight:
        arc = board.get_tracks.return_value[0]
        track = Track()
        track.proto.id.value = "old"
        track.start, track.end = arc.start, arc.end
        track.net, track.width, track.layer = arc.net, arc.width, arc.layer
        board.get_tracks.return_value = [track]
    assert copy_live(board, PARAMS)["createdTraces"] == 1
    target = board.get_tracks.return_value[-1]
    original = target.clone()
    target.start, target.end = original.end, original.start
    result = copy_live(board, PARAMS)
    assert result["success"] and result["skippedExisting"] == 1, result
    assert result["createdTraces"] == 0
    board.create_items.assert_called_once()


def test_partial_copy_keeps_missing_tracks(board):
    assert copy_live(board, PARAMS)["success"]
    extra = board.get_tracks.return_value[0].clone()
    extra.proto.id.value = "extra"
    extra.width = 200000
    board.get_tracks.return_value.append(extra)
    board.get_tracks.return_value[1].proto.id.value = "previous"
    result = copy_live(board, PARAMS)
    assert result["success"] and result["createdTraces"] == 1, result
    assert result["skippedExisting"] == 1
    assert board.get_tracks.return_value[-1].width == 200000


def test_unmapped_copper_not_copied(board):
    board.get_footprints.return_value[0].definition.pads[0].net.name = ""
    result = copy_live(board, PARAMS)
    assert not result["success"] and "No source pad nets" in result["errorDetails"]
    board.begin_commit.assert_not_called()


def test_shared_source_requires_explicit_opt_in(board):
    src = board.get_footprints.return_value[0]
    extra = NS(reference_field=NS(text=NS(value="R3")), definition=src.definition)
    board.get_footprints.return_value.append(extra)
    assert not copy_live(board, PARAMS)["success"]
    board.begin_commit.assert_not_called()
    assert copy_live(board, dict(PARAMS, allowSharedNets=True))["success"]


@pytest.mark.parametrize("bad", ["layer", "number", "position", "duplicate", "net"])
def test_nonmatching_target_refused(board, bad):
    fp = board.get_footprints.return_value[1]
    pad = fp.definition.pads[0]
    if bad == "layer":
        fp.layer = 34
    elif bad == "number":
        pad.number = "2"
    elif bad == "position":
        pad.position = NS(x=0, y=0)
    elif bad == "duplicate":
        fp.definition.pads.append(pad)
    else:
        pad.net.name = ""
    assert not copy_live(board, PARAMS)["success"]
    board.begin_commit.assert_not_called()


@pytest.mark.parametrize("verified", [True, False])
def test_trial_refusal_never_writes_live_board(board, monkeypatch, verified):
    result = {"routingVerified": verified, "newErrors": {"clearance": 1} if verified else {}}
    monkeypatch.setattr("commands.ipc_routing_pattern.preflight", lambda *_: result)
    reply = copy_live(board, PARAMS)
    assert not reply["success"] and reply["drc"] == result
    board.begin_commit.assert_not_called()


@pytest.mark.parametrize("state", ["applied", "absent", "unreadable", "partial", "reassigned"])
def test_lost_push_reply(board, state):
    if state == "partial":
        extra = board.get_tracks.return_value[0].clone()
        extra.proto.id.value = "extra"
        extra.width = 120000
        board.get_tracks.return_value.append(extra)

        def create(items):
            for i, item in enumerate(items):
                item.proto.id.value = f"copy-{i}"
            board.get_tracks.return_value.append(items[0])
            return items

        board.create_items.side_effect = create

    def lost(*args):
        if state == "absent":
            board.get_tracks.return_value.pop()
        if state == "unreadable":
            board.get_tracks.side_effect = TimeoutError("busy")
        if state == "reassigned":
            board.get_tracks.return_value[-1].net = board.get_tracks.return_value[0].net
        raise TimeoutError("lost EndCommit")

    board.push_commit.side_effect = lost
    result = copy_live(board, PARAMS)
    assert result["success"] == (state == "applied"), result
    if state == "absent":
        assert result["committed"] is False
        board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    elif state in ("unreadable", "partial"):
        assert result["committed"] is None and "inspect" in result["message"].lower()
    else:
        assert result["committed"] is True
        if state == "applied":
            assert result["resultingNetCounts"] == {"OUT": 1}
            assert any("reply" in warning for warning in result["warnings"])
    if state != "absent":
        board.drop_commit.assert_not_called()


def test_missing_commit_and_failed_drop_is_unknown(board):
    def unsent(*args):
        board.get_tracks.return_value.pop()
        raise TimeoutError("unsent")

    board.push_commit.side_effect = unsent
    board.drop_commit.side_effect = TimeoutError("busy")
    result = copy_live(board, PARAMS)
    assert not result["success"] and result["committed"] is None
    assert "Inspect" in result["message"]


def test_reassigned_after_push_is_not_reported_as_success(board):
    def reassign(*args):
        board.get_tracks.return_value[-1].net = board.get_tracks.return_value[0].net

    board.push_commit.side_effect = reassign
    result = copy_live(board, PARAMS)
    assert not result["success"] and result["committed"]
    board.drop_commit.assert_not_called()


@pytest.mark.parametrize("extra", [{"traceWidth": -1}, {"targetRefs": ["R1"]}, {"targetRefs": []}])
def test_invalid_request_never_begins(board, extra):
    assert not copy_live(board, {**PARAMS, **extra})["success"]
    board.begin_commit.assert_not_called()


def test_missing_items_drop_commit(board):
    board.create_items.side_effect = lambda items: []
    assert not copy_live(board, PARAMS)["success"]
    board.drop_commit.assert_called_once_with(board.begin_commit.return_value)
    board.push_commit.assert_not_called()


def test_failed_post_commit_read_is_not_a_failed_copy(board):
    board.get_tracks.side_effect = [board.get_tracks.return_value, TimeoutError()]
    result = copy_live(board, PARAMS)
    assert result["success"] and result["resultingNetCounts"] is None
    assert "committed" in result["warnings"][-1]
    board.drop_commit.assert_not_called()


@pytest.mark.parametrize(
    "net, count, expected",
    [("OUT[1]", 1, 0), ("OUT[1]", 3, 1), ("OUT[2]", 1, 1), (None, 1, 1)],
)
def test_drc_compares_open_connections_per_net(monkeypatch, tmp_path, net, count, expected):
    import json

    from commands import routing_preflight as check

    monkeypatch.setattr(check.subprocess, "run", lambda *a, **kw: NS(returncode=0))

    def report(kind, name, size):
        path = tmp_path / "board.kicad_pcb"
        entries = []
        for i in range(size):
            desc = f"{kind} [{name}] on F.Cu" if name else kind
            entries.append(
                {
                    "type": "unconnected_items",
                    "items": [{"uuid": f"{kind}-{i}", "description": desc}, {"uuid": "fixed"}],
                    "pos": {"x": size},
                }
            )
        path.with_suffix(".json").write_text(
            json.dumps({"violations": [], "unconnected_items": entries})
        )
        return check._check("cli", path)

    before = report("Pad 1", "OUT[1]" if net else None, 2)
    after = report("Track", net, count)
    assert sum((after - before).values()) == expected


def test_preflight_uses_snapshot_client_and_checks_rules(monkeypatch, tmp_path):
    from collections import Counter
    from pathlib import Path

    from commands import routing_preflight as check

    api = MagicMock()
    api.document = NS(board_filename="mix.kicad_pcb", project=NS(path=tmp_path, name="mix"))
    rules = tmp_path / "mix.kicad_dru"
    rules.write_text("original")
    source = MagicMock()
    paths = []

    def save(filename, include_project):
        assert include_project
        path = Path(filename)
        paths.append(path)
        path.write_text("pcb")
        path.with_suffix(".kicad_pro").write_text("project")

    def trial(*args):
        assert paths[0].with_suffix(".kicad_dru").read_text() == "original"
        rules.write_text("changed")
        return tmp_path / "after.kicad_pcb", True

    source.save_as.side_effect = save
    monkeypatch.setattr("utils.ipc_snapshot._snapshot_board", lambda board: (MagicMock(), source))
    monkeypatch.setattr(check, "resolve_kicad_cli", lambda: "kicad-cli")
    monkeypatch.setattr(check, "_candidate", trial)
    monkeypatch.setattr(check, "_check", lambda *_: Counter())
    with pytest.raises(RuntimeError, match="project changed"):
        check.preflight(api, [], None)
    api.save_as.assert_not_called()
    assert len(paths) == 2 and not any(path.exists() for path in paths)


@pytest.mark.parametrize("before,after", [(0, 0), (0, None), (None, 0), (None, 1), (-1, -1)])
@pytest.mark.parametrize(
    "kind,limit", [("unconnected_items", 499), ("clearance", 499), ("track_width", 199)]
)
def test_full_drc_list(board, monkeypatch, tmp_path, before, after, kind, limit):
    # Offsets from the number at which KiCad stops listing; None is a short list.
    before, after = (1 if n is None else limit + n for n in (before, after))
    from collections import Counter

    from commands import routing_preflight as check

    board.document.board_filename = "mix.kicad_pcb"
    monkeypatch.setattr("commands.ipc_routing_pattern.preflight", check.preflight)
    monkeypatch.setattr(check, "resolve_kicad_cli", lambda: "kicad-cli")
    monkeypatch.setattr(check, "_snapshot", lambda *_: tmp_path / "board.kicad_pcb")
    monkeypatch.setattr(check, "_candidate", lambda *_: (tmp_path / "trial.kicad_pcb", True))
    reports = [Counter({(kind, "old"): before}), Counter({(kind, "new"): after})]
    monkeypatch.setattr(check, "_check", MagicMock(side_effect=reports))
    result = copy_live(board, PARAMS)
    if max(before, after) < limit:
        assert result["drc"]["newErrors"] == {kind: after}
    elif kind == "unconnected_items":
        assert result["success"] and not result["drc"]["newErrors"], result
        assert any("unconnected" in w.lower() for w in result["warnings"])
        return
    else:
        assert "too many" in result["errorDetails"].lower() and kind in result["errorDetails"]
    assert not result["success"]
    board.begin_commit.assert_not_called()


def test_drc_does_not_hide_new_error_when_total_is_unchanged(monkeypatch, tmp_path):
    from collections import Counter

    from commands import routing_preflight as check

    api = MagicMock()
    api.document.board_filename = "test.kicad_pcb"
    monkeypatch.setattr(check, "resolve_kicad_cli", lambda: "kicad-cli")
    monkeypatch.setattr(check, "_snapshot", lambda *_: tmp_path / "before.kicad_pcb")
    monkeypatch.setattr(check, "_candidate", lambda *_: (tmp_path / "after.kicad_pcb", True))
    reports = [Counter({("clearance", "old"): 1}), Counter({("clearance", "new"): 1})]
    monkeypatch.setattr(check, "_check", MagicMock(side_effect=reports))
    result = check.preflight(api, [], None)
    assert result["newErrors"] == {"clearance": 1}


def test_trial_checks_reread_net_instead_of_creation_reply(board, monkeypatch, tmp_path):
    from commands import routing_preflight as check
    from commands.ipc_routing_pattern import _geometry

    board.document.project.path = str(tmp_path)
    board.document.board_filename = "test.kicad_pcb"
    client = MagicMock()
    client.get_board.return_value = board
    monkeypatch.setattr("kipy.KiCad", lambda **kwargs: client)
    proc = MagicMock()
    proc.poll.return_value = None
    monkeypatch.setattr(check.subprocess, "Popen", lambda *a, **kw: proc)
    monkeypatch.setattr(check, "_snapshot", lambda *_: tmp_path / "after.kicad_pcb")
    copy = board.get_tracks.return_value[0].clone()
    create = board.create_items.side_effect

    def reassign(items):
        result = create(items)
        result[0].net = board.get_footprints.return_value[1].definition.pads[0].net
        return result

    board.create_items.side_effect = reassign
    _, verified = check._candidate(
        "cli", MagicMock(), tmp_path / "test.kicad_pcb", [copy], _geometry
    )
    assert not verified
    proc.terminate.assert_called_once()


def test_file_geometric_fallback_cannot_copy_other_nets_without_opt_in():
    from commands.routing import RoutingCommands

    api = MagicMock()
    src, dst = MagicMock(), MagicMock()
    src.GetReference.return_value = "R1"
    dst.GetReference.return_value = "R2"
    src.GetPosition.return_value = NS(x=0, y=0)
    dst.GetPosition.return_value = NS(x=10000000, y=0)
    src.Pads.return_value = []
    api.GetFootprints.return_value = [src, dst]
    trace = MagicMock()
    trace.GetNetname.return_value = "GND"
    trace.GetStart.return_value = NS(x=0, y=0)
    trace.GetEnd.return_value = NS(x=1000000, y=0)
    api.Tracks.return_value = [trace]
    result = RoutingCommands(api).copy_routing_pattern(PARAMS)
    assert not result["success"] and "allowSharedNets" in result["errorDetails"]
    api.Add.assert_not_called()
