"""Regenerate ses_import.kicad_pcb and ses_import.kicad10.json with KiCad 10's pcbnew.

    python tests/fixtures/make_ses_import_fixture.py

The board is placement.kicad_pcb plus routing that the import must replace (an unlocked
track and via) or keep (a locked track). The JSON is what KiCad 10's ImportSpecctraSES
makes of ses_import.ses on that board: the reference the IPC import is compared with
in test_real_ipc_import_ses.py.
"""

import json
import shutil
import tempfile
from pathlib import Path

import pcbnew

HERE = Path(__file__).resolve().parent


def nm(mm: float) -> int:
    return pcbnew.FromMM(mm)


def build_board(path: Path) -> None:
    board = pcbnew.LoadBoard(str(HERE / "placement.kicad_pcb"))
    nets = board.GetNetsByName()

    def track(x1, y1, x2, y2, layer, net, locked=False):
        t = pcbnew.PCB_TRACK(board)
        t.SetStart(pcbnew.VECTOR2I(nm(x1), nm(y1)))
        t.SetEnd(pcbnew.VECTOR2I(nm(x2), nm(y2)))
        t.SetWidth(nm(0.2))
        t.SetLayer(layer)
        t.SetNet(nets[net])
        t.SetLocked(locked)
        board.Add(t)

    track(5, 40, 15, 40, pcbnew.F_Cu, "SIG")
    track(5, 42, 15, 42, pcbnew.B_Cu, "GND", locked=True)
    via = pcbnew.PCB_VIA(board)
    via.SetPosition(pcbnew.VECTOR2I(nm(20), nm(40)))
    via.SetWidth(pcbnew.F_Cu, nm(0.6))
    via.SetDrill(nm(0.3))
    via.SetNet(nets["SIG"])
    board.Add(via)
    board.Save(str(path))


def dump(board) -> dict:
    copper = list(board.GetEnabledLayers().CuStack())
    index = {layer: i for i, layer in enumerate(copper)}
    tracks, vias = [], []
    for t in board.GetTracks():
        if t.GetClass() == "PCB_VIA":
            vias.append(
                {
                    "pos": [t.GetPosition().x, t.GetPosition().y],
                    "diameter": t.GetWidth(pcbnew.F_Cu),
                    "drill": t.GetDrillValue(),
                    "layers": sorted([index[t.TopLayer()], index[t.BottomLayer()]]),
                    "net": str(t.GetNetname()),
                    "locked": t.IsLocked(),
                }
            )
            continue
        rec = {
            "start": [t.GetStart().x, t.GetStart().y],
            "end": [t.GetEnd().x, t.GetEnd().y],
            "layer": index[t.GetLayer()],
            "width": t.GetWidth(),
            "net": str(t.GetNetname()),
            "locked": t.IsLocked(),
        }
        if t.GetClass() == "PCB_ARC":
            rec["mid"] = [t.GetMid().x, t.GetMid().y]
        tracks.append(rec)
    key = json.dumps
    return {"tracks": sorted(tracks, key=key), "vias": sorted(vias, key=key)}


if __name__ == "__main__":
    fixture = HERE / "ses_import.kicad_pcb"
    build_board(fixture)
    work = Path(tempfile.mkdtemp())
    shutil.copy(fixture, work / fixture.name)
    board = pcbnew.LoadBoard(str(work / fixture.name))
    assert pcbnew.ImportSpecctraSES(board, str(HERE / "ses_import.ses"))
    expected = dump(board)
    expected["kicad"] = str(pcbnew.Version())
    (HERE / "ses_import.kicad10.json").write_text(json.dumps(expected, indent=1) + "\n")
    print(f"{len(expected['tracks'])} tracks, {len(expected['vias'])} vias")
