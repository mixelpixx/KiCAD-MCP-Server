"""
Post-processing that links a kicad-cli-imported Eagle board to the schematic
written by commands/eagle.py, so the pair behaves like a native KiCad project
("Update PCB from Schematic" and DRC schematic parity work).

Ported from the eagle-to-kicad conversion workflow verified on wedgedrv_v10
(24 parts / 24 nets, 0 parity issues):

1. move the board onto the drawing sheet; aux + grid origin = Eagle (0,0)
2. copy the Eagle DRU (<designrules> params in the .brd) into the board rules
3. link each footprint to its schematic symbol (KIID path /<symbol uuid>),
   set the footprint lib nickname, export <lib>.pretty, write fp-lib-table
4. copy extra symbol fields (MPN, MANUFACTURER, ...) onto the footprints
5. run DRC with --schematic-parity and do what "Update PCB from Schematic"
   would do for nets: rename Eagle nets (N$x) to the schematic's names and give
   pads the schematic marks unconnected their unconnected-(...) net
6. refill zones, save, and report a DRC summary

Everything needs pcbnew (KiCad's Python) and kicad-cli; failures are reported,
never raised, so the import itself still succeeds.
"""

from __future__ import annotations

import collections
import logging
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("kicad_interface")

_SKIP_FIELDS = {"Reference", "Value", "Footprint", "Datasheet", "Description"}


def _blocks(text: str, head: str):
    """Yield every balanced (...) block in text that starts with `head`
    (e.g. '(symbol'), skipping quoted strings while matching brackets."""
    i = 0
    while True:
        i = text.find(head, i)
        if i < 0:
            return
        depth, j, instr = 0, i, False
        while j < len(text):
            c = text[j]
            if instr:
                if c == "\\":
                    j += 1
                elif c == '"':
                    instr = False
            elif c == '"':
                instr = True
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        yield text[i : j + 1]
        i = j + 1


def schematic_symbols(sch_path: str) -> Dict[str, Tuple[str, Dict[str, str]]]:
    """reference -> (symbol uuid, {field: value}) for placed symbols."""
    text = open(sch_path, encoding="utf-8").read()
    # placed symbols live after lib_symbols; skip the library section
    ls = next(_blocks(text, "(lib_symbols"), "")
    body = text.replace(ls, "", 1) if ls else text
    out: Dict[str, Tuple[str, Dict[str, str]]] = {}
    for blk in _blocks(body, "(symbol"):
        if not re.match(r"\(symbol\s*\(lib_id ", blk):
            continue
        props = dict(re.findall(r'\(property\s+"([^"]+)"\s+"((?:[^"\\]|\\.)*)"', blk))
        ref = props.get("Reference", "")
        # the symbol's own uuid is the first (uuid ...) not inside a (pin ...)
        stripped = re.sub(r'\(pin\s+"[^"]*"\s*\(uuid[^)]*\)\s*\)', "", blk)
        stripped = re.sub(r"\(instances.*", "", stripped, flags=re.S)
        u = re.search(r'\(uuid\s+"?([0-9a-fA-F-]{36})"?\)', stripped)
        if ref and u and not ref.startswith("#"):
            out.setdefault(ref, (u.group(1), props))
    return out


def eagle_rules(brd_path: str) -> Dict[str, float]:
    """Eagle DRU values (mm) from the <designrules> block of a .brd."""
    try:
        root = ET.parse(brd_path).getroot()
    except Exception:  # noqa: BLE001
        return {}
    prm = {p.get("name"): p.get("value") for p in root.iter("param")}

    def mm(k: str) -> Optional[float]:
        s = prm.get(k)
        if not s:
            return None
        m = re.match(r"\s*([0-9.]+)\s*(mm|mil|in|mic)?", s)
        if not m:
            return None
        return (
            float(m.group(1))
            * {"mm": 1, "mil": 0.0254, "in": 25.4, "mic": 0.001}[m.group(2) or "mm"]
        )

    clr = [v for v in (mm("mdWireWire"), mm("mdWirePad"), mm("mdPadPad"), mm("mdWireVia")) if v]
    out: Dict[str, float] = {}
    if clr:
        out["clearance"] = min(clr)
    for key, name in (("track", "msWidth"), ("drill", "msDrill"), ("edge", "mdCopperDimension")):
        v = mm(name)
        if v:
            out[key] = v
    return out


def link_board(
    pcb_path: str,
    sch_path: str,
    brd_path: str,
    lib_name: str,
    offset_mm: Tuple[float, float] = (50.0, 65.0),
) -> Dict[str, Any]:
    import pcbnew  # KiCad's Python

    res: Dict[str, Any] = {}
    b = pcbnew.LoadBoard(pcb_path)
    mm = pcbnew.FromMM
    off = pcbnew.VECTOR2I(mm(offset_mm[0]), mm(offset_mm[1]))
    for coll in (b.GetFootprints(), b.GetDrawings(), b.GetTracks(), b.Zones()):
        for it in coll:
            it.Move(off)
    ds = b.GetDesignSettings()
    ds.SetAuxOrigin(off)
    ds.SetGridOrigin(off)

    rules = eagle_rules(brd_path)
    if "clearance" in rules:
        ds.m_MinClearance = mm(rules["clearance"])
        ds.m_HoleClearance = mm(rules["clearance"])
        ds.m_NetSettings.GetDefaultNetclass().SetClearance(mm(rules["clearance"]))
    if "track" in rules:
        ds.m_TrackMinWidth = mm(rules["track"])
    if "drill" in rules:
        ds.m_MinThroughDrill = mm(rules["drill"])
    if "edge" in rules:
        ds.m_CopperEdgeClearance = mm(rules["edge"])
    res["rules_mm"] = rules

    syms = schematic_symbols(sch_path)
    d = os.path.dirname(pcb_path)
    pretty = os.path.join(d, lib_name + ".pretty")
    io = pcbnew.PCB_IO_KICAD_SEXPR()
    if not os.path.isdir(pretty):
        io.CreateLibrary(pretty)
    saved, missing = set(), []
    for f in b.GetFootprints():
        ref = f.GetReference()
        if ref not in syms:
            missing.append(ref)
            continue
        uid, props = syms[ref]
        f.SetPath(pcbnew.KIID_PATH("/" + uid))
        f.SetSheetname("Root")
        f.SetSheetfile(os.path.basename(sch_path))
        for k in ("Datasheet", "Description"):
            if k in props and f.HasField(k):
                f.GetField(k).SetText(props[k])
        for k, v in props.items():
            if k in _SKIP_FIELDS or f.HasField(k):
                continue
            f.SetField(k, v)
            fd = f.GetField(k)
            fd.SetVisible(False)
            fd.SetLayer(pcbnew.F_Fab)
        nm = f.GetFPID().GetLibItemName().wx_str()
        f.SetFPID(pcbnew.LIB_ID(lib_name, nm))
        if nm not in saved:
            c = pcbnew.FOOTPRINT(f)
            if c.IsFlipped():
                c.Flip(c.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
            c.SetOrientationDegrees(0)
            c.SetPosition(pcbnew.VECTOR2I(0, 0))
            c.SetPath(pcbnew.KIID_PATH())
            c.SetReference("REF**")
            io.FootprintSave(pretty, c)
            saved.add(nm)
    res["footprints_linked"] = len(b.GetFootprints()) - len(missing)
    res["footprints_not_in_schematic"] = missing
    res["footprint_library"] = pretty
    _write_fp_lib_table(d, lib_name)
    pcbnew.SaveBoard(pcb_path, b)
    return res


def _write_fp_lib_table(d: str, lib_name: str) -> None:
    path = os.path.join(d, "fp-lib-table")
    entry = (
        f'  (lib (name "{lib_name}")(type "KiCad")'
        f'(uri "${{KIPRJMOD}}/{lib_name}.pretty")(options "")(descr ""))\n'
    )
    if os.path.exists(path):
        t = open(path, encoding="utf-8").read()
        if f'(name "{lib_name}")' in t:
            return
        t = t.rstrip().rstrip(")") + entry + ")\n"
    else:
        t = "(fp_lib_table\n  (version 7)\n" + entry + ")\n"
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(t)


def _drc(cli: str, pcb_path: str, rpt: str, flags=()) -> str:
    from utils.subprocess_flags import windows_no_console_flags

    subprocess.run(
        [cli, "pcb", "drc", "--schematic-parity", "--severity-all", *flags, "-o", rpt, pcb_path],
        capture_output=True,
        text=True,
        timeout=300,
        stdin=subprocess.DEVNULL,
        creationflags=windows_no_console_flags(),
    )
    return open(rpt, encoding="utf-8", errors="replace").read() if os.path.exists(rpt) else ""


def _netlist_pad_nets(cli: str, sch_path: str) -> Dict[Tuple[str, str], str]:
    """(ref, pad) -> net name from `kicad-cli sch export netlist` (kicadxml)."""
    from utils.subprocess_flags import windows_no_console_flags

    out = os.path.splitext(sch_path)[0] + "_import_net.xml"
    try:
        subprocess.run(
            [cli, "sch", "export", "netlist", "--format", "kicadxml", "-o", out, sch_path],
            capture_output=True,
            text=True,
            timeout=300,
            stdin=subprocess.DEVNULL,
            creationflags=windows_no_console_flags(),
        )
        root = ET.parse(out).getroot()
    except Exception:  # noqa: BLE001
        return {}
    finally:
        try:
            os.remove(out)
        except OSError:
            pass
    m: Dict[Tuple[str, str], str] = {}
    for n in root.iter("net"):
        name = (n.get("name") or "").lstrip("/")
        for x in n.iter("node"):
            m[(x.get("ref", ""), x.get("pin", ""))] = name
    return m


def _rename_from_netlist(b, pad_nets: Dict[Tuple[str, str], str]) -> Tuple[int, int]:
    """Give every board net the schematic's name for its pads (what "Update PCB
    from Schematic" does) and put pads the schematic leaves unconnected on their
    unconnected-(...) net.  Only renames a net when all its pads agree."""
    import pcbnew

    votes: Dict[str, set] = collections.defaultdict(set)
    nc: List[Tuple[Any, str]] = []
    for f in b.GetFootprints():
        ref = f.GetReference()
        for p in f.Pads():
            name = pad_nets.get((ref, p.GetNumber()))
            if name is None:
                continue
            if p.GetNetCode() > 0:
                votes[p.GetNetname()].add(name)
            elif name.startswith("unconnected-"):
                nc.append((p, name))
    renamed = 0
    taken = {str(n.GetNetname()) for n in b.GetNetInfo().NetsByNetcode().values()}
    for old, names in votes.items():
        if len(names) != 1:
            continue
        new = names.pop()
        if new != old and new not in taken:
            ni = b.FindNet(old)
            if ni:
                ni.SetNetname(new)
                taken.add(new)
                renamed += 1
    for p, name in nc:
        ni = b.FindNet(name)
        if not ni:
            ni = pcbnew.NETINFO_ITEM(b, name)
            b.Add(ni)
        p.SetNet(ni)
    return renamed, len(nc)


def fix_parity(pcb_path: str, cli: str, sch_path: Optional[str] = None) -> Dict[str, Any]:
    """Rename board nets / set NC nets to match the schematic, refill zones,
    and return a DRC summary (violations by type, clearance by ref).

    Pass 1 uses the schematic netlist (works whatever the parity report says;
    some KiCad builds report unnamed-net pads only as "No corresponding pin
    found in schematic", which carries no target name).  Pass 2 applies any
    remaining "doesn't match net given by schematic (X)" renames from DRC."""
    import pcbnew

    rpt = os.path.splitext(pcb_path)[0] + "_import_drc.rpt"
    n1 = c1 = 0
    if sch_path:
        pad_nets = _netlist_pad_nets(cli, sch_path)
        if pad_nets:
            b0 = pcbnew.LoadBoard(pcb_path)
            n1, c1 = _rename_from_netlist(b0, pad_nets)
            pcbnew.SaveBoard(pcb_path, b0)
    s = _drc(cli, pcb_path, rpt, ("--refill-zones",))
    b = pcbnew.LoadBoard(pcb_path)
    ren: Dict[str, str] = {}
    miss: List[Tuple[str, str, str]] = []
    for blk in re.split(r"\n(?=\[)", s):
        m = re.match(
            r"\[net_conflict\]: Pad net \((.*?)\) doesn't match net given by schematic \((.*)\)",
            blk,
        )
        if m:
            ren[m.group(1)] = m.group(2)  # {slash}-escaped text IS the real net name
            continue
        m = re.match(r"\[net_conflict\]: Pad missing net given by schematic \((.*)\)", blk)
        if m:
            p = re.search(r"Pad (\S+) \[<no net>\] of (\S+) on", blk)
            if p:
                miss.append((p.group(2), p.group(1), m.group(1)))
    for old, new in ren.items():
        n = b.FindNet(old)
        if n:
            n.SetNetname(new)
    for ref, pad, net in miss:
        ni = b.FindNet(net)
        if not ni:
            ni = pcbnew.NETINFO_ITEM(b, net)
            b.Add(ni)
        fp = b.FindFootprintByReference(ref)
        if fp:
            for p in fp.Pads():
                if p.GetNumber() == pad:
                    p.SetNet(ni)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    pcbnew.SaveBoard(pcb_path, b)

    s = _drc(cli, pcb_path, rpt)
    counts = collections.Counter(re.findall(r"^\[(\w+)\]", s, re.M))
    found = dict(
        (k.strip(), int(v)) for v, k in re.findall(r"\*\* Found (\d+) ([A-Za-z ]+?) \*\*", s)
    )
    cl = re.findall(r"\[clearance\].*?(?=\n\[|\Z)", s, re.S)
    by_ref = collections.Counter(r for blk in cl for r in set(re.findall(r" of (\S+) on", blk)))
    try:
        os.remove(rpt)
    except OSError:
        pass
    return {
        "nets_renamed": n1 + len(ren),
        "unconnected_pads_assigned": c1 + len(miss),
        "drc_found": found,
        "drc_by_type": dict(counts),
        "clearance_by_footprint": dict(by_ref),
    }


def append_missing_lib_symbols(sch_path: str, lib_path: str, prefix: str = "eagle_import:") -> int:
    """Copy symbols embedded in the schematic's lib_symbols that the generated
    .kicad_sym lacks (multi-gate parts such as connectors and dual isolators)
    into the library, so ERC does not report 'not found in symbol library'."""
    sch = open(sch_path, encoding="utf-8").read()
    lib = open(lib_path, encoding="utf-8").read()
    have = set(re.findall(r'\n\s*\(symbol\s+"([^"]+)"', lib))
    ls = next(_blocks(sch, "(lib_symbols"), "")
    add = []
    for blk in _blocks(ls[1:], "(symbol"):
        m = re.match(r'\(symbol\s+"([^"]+)"', blk)
        if not m or not m.group(1).startswith(prefix):
            continue
        name = m.group(1)[len(prefix) :]
        if name in have:
            continue
        add.append(blk.replace(f'"{m.group(1)}"', f'"{name}"', 1))
        have.add(name)
    if add:
        k = lib.rstrip().rfind(")")
        lib = lib[:k].rstrip() + "\n" + "\n".join("  " + a for a in add) + "\n)\n"
        with open(lib_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(lib)
    return len(add)
