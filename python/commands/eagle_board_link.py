"""
Link a kicad-cli-imported Eagle board to the schematic commands/eagle.py
writes, so the pair behaves like a native KiCad project: DRC schematic parity
is clean and "Update PCB from Schematic" works.

No pcbnew (KiCad 11 has no SWIG bindings): the .kicad_pcb, .kicad_sch and
.kicad_pro are edited as text/JSON, and everything that needs KiCad's own
code is done by kicad-cli:

1. footprint library: kicad-cli 11 writes one itself on `pcb import`
   (<project>-import-fps), and board footprints that already point at a
   library in the project's fp-lib-table are used as they are.  Otherwise
   (kicad-cli 10) each Eagle library in the .brd is written to a small
   .lbr and converted with `kicad-cli fp upgrade`, which builds the
   footprints the same way `kicad-cli pcb import` built the board's copies,
   in library orientation.  The footprints the board uses go into
   <project>.pretty (with an fp-lib-table entry).  A package name used by two
   Eagle libraries is suffixed with the library name, so each board footprint
   points at its own pads.
2. footprints: lib_id <project>:<name>, the link to the schematic symbol
   ((path "/<uuid>"), sheetname, sheetfile), the schematic's value, and the
   extra symbol fields (MPN, ...) as hidden properties.
3. nets: what "Update PCB from Schematic" does.  Each board net takes the name
   the schematic gives its pads (`kicad-cli sch export netlist`), when all its
   pads agree and the new name doesn't belong to another net; pads with no net
   take the schematic's net, unconnected-(...) included.
4. Eagle design rules (clearance, minimum track and drill, copper to edge)
   go into the .kicad_pro.
5. the schematic's Footprint fields are set to the same <project>:<name>.
6. zones are refilled (`kicad-cli pcb drc --refill-zones --save-board`) and a
   DRC summary with schematic parity is returned.

Failures are reported in the result, never raised, so the import itself
still succeeds.
"""

from __future__ import annotations

import collections
import copy
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from commands.eagle import _blocks
from utils.subprocess_flags import windows_no_console_flags

logger = logging.getLogger("kicad_interface")

# Fields every footprint already has, or that are not copied from the symbol
_STANDARD_FIELDS = {"Reference", "Value", "Footprint", "Datasheet", "Description"}
_STR = r'"((?:[^"\\]|\\.)*)"'


def _q(s: str) -> str:
    """Quote a string for an s-expression."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _unq(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


def _run(cmd: List[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        creationflags=windows_no_console_flags(),
    )


# ── Schematic side ─────────────────────────────────────────────────────────────
def _placed_symbols(sch_text: str) -> Iterator[str]:
    """Placed symbol blocks of a schematic (not the lib_symbols definitions)."""
    ls = next(_blocks(sch_text, "(lib_symbols"), "")
    body = sch_text.replace(ls, "", 1) if ls else sch_text
    for blk in _blocks(body, "(symbol"):
        if re.match(r"\(symbol\s*\(lib_id ", blk):
            yield blk


def schematic_symbols(sch_path: str) -> Dict[str, Tuple[str, Dict[str, str]]]:
    """reference -> (symbol uuid, {field: value}) for placed symbols."""
    with open(sch_path, encoding="utf-8") as fh:
        text = fh.read()
    out: Dict[str, Tuple[str, Dict[str, str]]] = {}
    for blk in _placed_symbols(text):
        props = {
            _unq(k): _unq(v) for k, v in re.findall(r"\(property\s+" + _STR + r"\s+" + _STR, blk)
        }
        ref = props.get("Reference", "")
        # the symbol's own uuid: the first (uuid ...) outside its (pin ...) entries
        stripped = re.sub(r'\(pin\s+"[^"]*"\s*\(uuid[^)]*\)\s*\)', "", blk)
        stripped = re.sub(r"\(instances.*", "", stripped, flags=re.S)
        u = re.search(r'\(uuid\s+"?([0-9a-fA-F-]{36})"?\)', stripped)
        if ref and u and not ref.startswith("#"):
            out.setdefault(ref, (u.group(1), props))
    return out


def schematic_pad_nets(cli: str, sch_path: str) -> Dict[Tuple[str, str], str]:
    """(reference, pad) -> net name, from `kicad-cli sch export netlist`."""
    fd, out = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    try:
        _run([cli, "sch", "export", "netlist", "--format", "kicadxml", "-o", out, sch_path])
        root = ET.parse(out).getroot()
    except Exception:  # noqa: BLE001
        return {}
    finally:
        try:
            os.remove(out)
        except OSError:
            pass
    nets: Dict[Tuple[str, str], str] = {}
    for n in root.iter("net"):
        for x in n.iter("node"):
            nets[(x.get("ref", ""), x.get("pin", ""))] = n.get("name") or ""
    return nets


def set_schematic_footprints(sch_path: str, footprints: Dict[str, str]) -> int:
    """Set the Footprint field of each placed symbol (by reference)."""
    with open(sch_path, encoding="utf-8") as fh:
        text = fh.read()
    n = 0
    for blk in list(_placed_symbols(text)):
        m = re.search(r'\(property\s+"Reference"\s+' + _STR, blk)
        if not m or _unq(m.group(1)) not in footprints:
            continue
        new = re.sub(
            r'(\(property\s+"Footprint"\s+)' + _STR,
            lambda mm: mm.group(1) + _q(footprints[_unq(m.group(1))]),
            blk,
            count=1,
        )
        if new != blk:
            text = text.replace(blk, new, 1)
            n += 1
    with open(sch_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return n


# ── Eagle side ─────────────────────────────────────────────────────────────────
def eagle_rules(brd_path: str) -> Dict[str, float]:
    """Eagle DRU values (mm) from the <designrules> block of a .brd."""
    try:
        root = ET.parse(brd_path).getroot()
    except Exception:  # noqa: BLE001
        return {}
    prm = {p.get("name"): p.get("value") for p in root.iter("param")}

    def mm(k: str) -> Optional[float]:
        s = prm.get(k)
        m = re.match(r"\s*([0-9.]+)\s*(mm|mil|in|mic)?", s or "")
        if not m:
            return None
        scale = {"mm": 1.0, "mil": 0.0254, "in": 25.4, "mic": 0.001}[m.group(2) or "mm"]
        return round(float(m.group(1)) * scale, 6)

    clr = [v for v in (mm("mdWireWire"), mm("mdWirePad"), mm("mdPadPad"), mm("mdWireVia")) if v]
    out: Dict[str, float] = {}
    if clr:
        out["clearance"] = min(clr)
    for key, name in (("track", "msWidth"), ("drill", "msDrill"), ("edge", "mdCopperDimension")):
        v = mm(name)
        if v:
            out[key] = v
    return out


def eagle_elements(brd_path: str) -> Dict[str, Tuple[int, str]]:
    """element name (reference) -> (index of its library in the .brd, package)."""
    root = ET.parse(brd_path).getroot()
    libs = root.findall("drawing/board/libraries/library")
    index = {(lb.get("name", ""), lb.get("urn", "")): i for i, lb in enumerate(libs)}
    by_name: Dict[str, int] = {}
    for i, lb in enumerate(libs):
        by_name.setdefault(lb.get("name", ""), i)
    out: Dict[str, Tuple[int, str]] = {}
    for el in root.iter("element"):
        key = (el.get("library", ""), el.get("library_urn", ""))
        i = index.get(key, by_name.get(key[0], -1))
        if i >= 0:
            out[el.get("name", "")] = (i, el.get("package", ""))
    return out


def eagle_library_names(brd_path: str) -> List[str]:
    root = ET.parse(brd_path).getroot()
    return [lb.get("name", "") for lb in root.findall("drawing/board/libraries/library")]


def convert_eagle_libraries(brd_path: str, cli: str, work: str, wanted: Set[int]) -> Dict[int, str]:
    """Write each wanted Eagle library of the .brd to <work>/<i>.lbr and convert
    it with `kicad-cli fp upgrade`.  Returns {library index: .pretty dir}."""
    root = ET.parse(brd_path).getroot()
    drawing = root.find("drawing")
    libs = root.findall("drawing/board/libraries/library")
    out: Dict[int, str] = {}
    for i in sorted(wanted):
        e = ET.Element("eagle", version=root.get("version", "9.6.2"))
        d = ET.SubElement(e, "drawing")
        for tag in ("settings", "grid", "layers"):
            node = drawing.find(tag) if drawing is not None else None
            if node is not None:
                d.append(copy.deepcopy(node))
        d.append(copy.deepcopy(libs[i]))
        lbr = os.path.join(work, f"lib{i}.lbr")
        ET.ElementTree(e).write(lbr, encoding="utf-8", xml_declaration=True)
        pretty = os.path.join(work, f"lib{i}.pretty")
        _run([cli, "fp", "upgrade", "--force", "-o", pretty, lbr])
        if os.path.isdir(pretty):
            out[i] = pretty
    return out


def existing_library_ids(d: str, board_names: Dict[str, str]) -> Dict[str, str]:
    """reference -> lib_id, for board footprints that already point at a
    footprint in a library of the project's fp-lib-table.

    kicad-cli 11 writes the board's footprints into a project library itself
    on `pcb import` (<project>-import-fps.pretty, with an fp-lib-table entry,
    and distinct names for a package name two Eagle libraries share).  Those
    footprints are used as they are, so no second library is built."""
    path = os.path.join(d, "fp-lib-table")
    try:
        with open(path, encoding="utf-8") as fh:
            table = fh.read()
    except OSError:
        return {}
    uris: Dict[str, str] = {}
    for blk in _blocks(table, "(lib "):
        n = re.search(r"\(name\s+" + _STR + r"\)", blk)
        u = re.search(r"\(uri\s+" + _STR + r"\)", blk)
        if n and u:
            uri = _unq(u.group(1)).replace("${KIPRJMOD}", d).replace("$(KIPRJMOD)", d)
            uris[_unq(n.group(1))] = uri if os.path.isabs(uri) else os.path.join(d, uri)
    out: Dict[str, str] = {}
    for ref, lib_id in board_names.items():
        nick, sep, name = lib_id.partition(":")
        if sep and nick in uris and os.path.isfile(os.path.join(uris[nick], name + ".kicad_mod")):
            out[ref] = lib_id
    return out


def footprint_names(
    elements: Dict[str, Tuple[int, str]],
    board_names: Dict[str, str],
    lib_names: List[str],
) -> Dict[str, Tuple[int, str, str]]:
    """reference -> (Eagle library index, kicad-cli footprint name, library
    footprint name).  The library name is the footprint name kicad-cli gave
    the board, suffixed with _<Eagle library> when that name comes from more
    than one Eagle library."""
    sources: Dict[str, Set[int]] = collections.defaultdict(set)
    for ref, (li, _pkg) in elements.items():
        if ref in board_names:
            sources[board_names[ref]].add(li)
    out: Dict[str, Tuple[int, str, str]] = {}
    used: Dict[Tuple[int, str], str] = {}
    taken = {n for n, s in sources.items() if len(s) == 1}
    for ref in sorted(elements):
        if ref not in board_names:
            continue
        li, name = elements[ref][0], board_names[ref]
        if (li, name) not in used:
            new = name
            if len(sources[name]) > 1:
                base = f"{name}_{re.sub(r'[^A-Za-z0-9_.-]', '_', lib_names[li])}"
                new, k = base, 2
                while new in taken:
                    new, k = f"{base}_{k}", k + 1
                taken.add(new)
            used[(li, name)] = new
        out[ref] = (li, name, used[(li, name)])
    return out


def _build_footprint_library(
    brd_path: str,
    cli: str,
    d: str,
    lib_name: str,
    board_names: Dict[str, str],
    fps: List[str],
    lib_ids: Dict[str, str],
) -> None:
    """<d>/<lib_name>.pretty from the Eagle libraries in the .brd (kicad-cli
    10, whose pcb import writes no library), for the given footprints; adds
    their lib ids to lib_ids."""
    elements = {r: e for r, e in eagle_elements(brd_path).items() if r in board_names}
    names = footprint_names(elements, board_names, eagle_library_names(brd_path))
    pretty = os.path.join(d, lib_name + ".pretty")
    os.makedirs(pretty, exist_ok=True)
    fp_by_ref = {_fp_ref(b): b for b in fps}
    work = tempfile.mkdtemp(prefix="eagle_lbr_")
    try:
        converted = convert_eagle_libraries(
            brd_path, cli, work, {li for li, _, _ in names.values()}
        )
        for ref, (li, name, new) in names.items():
            src = os.path.join(converted.get(li, ""), name + ".kicad_mod")
            if not os.path.isfile(src):
                continue
            dst = os.path.join(pretty, new + ".kicad_mod")
            with open(src, encoding="utf-8") as fh:
                mod = fh.read()
            mod = re.sub(r"^\(footprint\s+" + _STR, f"(footprint {_q(new)}", mod, count=1)
            mod, _n = match_board_pads(mod, fp_by_ref[ref])
            with open(dst, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(mod)
            lib_ids[ref] = f"{lib_name}:{new}"
    finally:
        shutil.rmtree(work, ignore_errors=True)
    write_fp_lib_table(d, lib_name)


# ── Board text edits ───────────────────────────────────────────────────────────
def _footprint_blocks(text: str) -> List[str]:
    return [b for b in _blocks(text, '(footprint "')]


def _fp_ref(blk: str) -> str:
    m = re.search(r'\(property\s+"Reference"\s+' + _STR, blk)
    return _unq(m.group(1)) if m else ""


def _fp_name(blk: str) -> str:
    m = re.match(r"\(footprint\s+" + _STR, blk)
    return _unq(m.group(1)) if m else ""


def _child_indent(blk: str) -> str:
    m = re.search(r"\n([ \t]+)\(", blk)
    return m.group(1) if m else "\t\t"


def _hidden_property(name: str, value: str, blk: str, ind: str) -> str:
    bottom = re.search(r'^\(footprint\s+"[^"]*"\s*\(layer\s+"B\.Cu"\)', blk) is not None
    at = re.search(r"\n[ \t]+\(at\s+[-0-9.]+\s+[-0-9.]+(?:\s+([-0-9.]+))?\)", blk)
    ang = at.group(1) if at and at.group(1) else "0"
    i2 = ind + "\t"
    mirror = f"\n{i2}\t(justify mirror)" if bottom else ""
    return (
        f"{ind}(property {_q(name)} {_q(value)}\n"
        f"{i2}(at 0 0 {ang})\n"
        f'{i2}(layer "{"B" if bottom else "F"}.Fab")\n'
        f"{i2}(hide yes)\n"
        f'{i2}(uuid "{uuid.uuid4()}")\n'
        f"{i2}(effects\n{i2}\t(font\n{i2}\t\t(size 1 1)\n{i2}\t\t(thickness 0.15)\n{i2}\t){mirror}\n{i2})\n"
        f"{ind})\n"
    )


def _set_property(blk: str, name: str, value: str) -> str:
    return re.sub(
        r'(\(property\s+"' + re.escape(name) + r'"\s+)' + _STR,
        lambda m: m.group(1) + _q(value),
        blk,
        count=1,
    )


def _link_footprint(
    blk: str,
    lib_id: Optional[str],
    sym_uuid: Optional[str],
    sheetfile: str,
    props: Dict[str, str],
) -> str:
    """lib_id, symbol link, value and extra fields of one footprint block."""
    if lib_id:
        blk = re.sub(r"^\(footprint\s+" + _STR, lambda m: f"(footprint {_q(lib_id)}", blk)
    if "Value" in props:
        blk = _set_property(blk, "Value", props["Value"])
    for k in ("Datasheet", "Description"):
        if k in props and re.search(r'\(property\s+"' + k + '"', blk):
            blk = _set_property(blk, k, props[k])
    ind = _child_indent(blk)
    if sym_uuid:
        link = {
            "path": _q("/" + sym_uuid),
            "sheetname": _q("/"),
            "sheetfile": _q(sheetfile),
        }
        for key, val in link.items():
            if re.search(r"\n[ \t]+\(" + key + r"\s", blk):
                blk = re.sub(r"(\n[ \t]+\(" + key + r"\s+)" + _STR, lambda m: m.group(1) + val, blk)
            else:
                blk = _insert_after_properties(blk, f"{ind}({key} {val})\n")
    have = {_unq(n) for n in re.findall(r"\(property\s+" + _STR, blk)}
    extra = "".join(
        _hidden_property(k, v, blk, ind)
        for k, v in sorted(props.items())
        if k not in _STANDARD_FIELDS and k not in have and not k.startswith("ki_")
    )
    if extra:
        blk = _insert_after_properties(blk, extra)
    return blk


def _insert_after_properties(blk: str, chunk: str) -> str:
    """Insert chunk (whole lines) after the footprint's last top-level property
    or link entry, i.e. where KiCad writes path/sheetname/sheetfile."""
    end = 0
    for head in ("(property ", "(path ", "(sheetname ", "(sheetfile "):
        for sub in _blocks(blk, head):
            pos = blk.find(sub)
            # top level only: the line holding it is indented like the children
            if pos > 0 and blk[:pos].endswith(_child_indent(blk)):
                end = max(end, pos + len(sub))
    if end == 0:  # no property at all: after the (uuid ...) / (at ...) lines
        m = list(re.finditer(r"\n[ \t]+\((?:uuid|at|layer)\s[^\n]*\)", blk))
        end = m[-1].end() if m else blk.find("\n")
    nl = blk.find("\n", end)
    nl = len(blk) - 1 if nl < 0 else nl + 1
    return blk[:nl] + chunk + blk[nl:]


def _pads(blk: str) -> List[Tuple[str, str, Optional[str]]]:
    """(pad block, pad number, net name or None) for a footprint block."""
    out = []
    for p in _blocks(blk, "(pad "):
        m = re.match(r"\(pad\s+" + _STR, p)
        n = re.search(r"\(net\s+" + _STR + r"\)", p)
        out.append((p, _unq(m.group(1)) if m else "", _unq(n.group(1)) if n else None))
    return out


def _pad_key_list(blk: str) -> Dict[str, List[str]]:
    """pad number -> its pad blocks, in file order."""
    out: Dict[str, List[str]] = collections.defaultdict(list)
    for p, num, _net in _pads(blk):
        out[num].append(p)
    return out


_PAD_PLACEMENT = re.compile(r"\n[ \t]+\((?:at|layers|uuid|net|pinfunction|pintype)\s[^\n]*")


def match_board_pads(mod: str, board_fp: str) -> Tuple[str, int]:
    """Give the library footprint the pad settings of the board's copy.

    `kicad-cli pcb import` applies the Eagle design rules (SMD roundness,
    restring, solder mask and paste expansion) to the board's pads; a library
    converted on its own gets Eagle's defaults, so DRC would report every
    footprint as different from its library copy.  Shape, size, drill and
    margins live in the pad's own frame, so they are copied from the board pad
    with the same number; position, angle and layers stay as the library has
    them (the board copy may be rotated or on the bottom).  On a bottom-side
    footprint, custom-shape and chamfered pads are left alone (their corners
    and primitives are mirrored).  Returns (new text, pads changed)."""
    flipped = re.search(r'^\(footprint\s+"[^"]*"\s*\(layer\s+"B\.Cu"\)', board_fp) is not None
    board = _pad_key_list(board_fp)
    seen: Dict[str, int] = collections.defaultdict(int)
    changed = 0
    for lp, num, _net in _pads(mod):
        i = seen[num]
        seen[num] += 1
        if i >= len(board.get(num, [])):
            continue
        bp = board[num][i]
        if flipped and re.search(r"\((?:primitives|chamfer)\s", bp):
            continue
        keep = {
            m.group(0).split("(")[1].split()[0]: m.group(0) for m in _PAD_PLACEMENT.finditer(lp)
        }
        new = _PAD_PLACEMENT.sub("", bp)
        extra = len(_child_indent(bp)) - len(_child_indent(lp))  # board is nested deeper
        if extra > 0:
            new = re.sub("\n" + "\t" * extra, "\n", new)
        head_end = new.find("\n")
        tail = "".join(keep[k] for k in ("at", "layers") if k in keep)
        new = new[:head_end] + tail + new[head_end:]
        if "uuid" in keep:
            k = new.rstrip().rfind(")")
            new = new[:k].rstrip() + keep["uuid"] + "\n" + _child_indent(lp)[:-1] + ")"
        if new != lp:
            mod = mod.replace(lp, new, 1)
            changed += 1
    return mod, changed


def plan_nets(
    footprints: List[str], pad_nets: Dict[Tuple[str, str], str]
) -> Tuple[Dict[str, str], Dict[Tuple[str, str], str], List[Dict[str, Any]]]:
    """What "Update PCB from Schematic" would do to the nets.

    Returns (renames {board net: schematic net}, pads to give a net
    {(ref, pad): net}, conflicts).  A board net is renamed when all its pads
    that the schematic knows agree on one name, and that name is not kept by
    another board net whose own pads say otherwise (two board nets the
    schematic calls the same net become that one net)."""
    votes: Dict[str, Set[str]] = collections.defaultdict(set)
    board_nets: Set[str] = set()
    assign: Dict[Tuple[str, str], str] = {}
    for blk in footprints:
        ref = _fp_ref(blk)
        for _p, num, net in _pads(blk):
            name = pad_nets.get((ref, num))
            if net:
                board_nets.add(net)
                if name is not None:
                    votes[net].add(name)
            elif name:
                assign[(ref, num)] = name
    target = {net: next(iter(v)) for net, v in votes.items() if len(v) == 1}
    conflicts: List[Dict[str, Any]] = [
        {"board_net": net, "schematic_nets": sorted(v)} for net, v in votes.items() if len(v) > 1
    ]
    renames: Dict[str, str] = {}
    for net, new in sorted(target.items()):
        if new == net:
            continue
        # `new` is the name of another board net.  Fine if that net is renamed
        # away, or if the schematic calls it `new` too (the two become one
        # net, as Update PCB from Schematic would do).  Otherwise renaming
        # would merge two nets the schematic keeps apart: leave it.
        if new in board_nets and new not in target:
            conflicts.append({"board_net": net, "schematic_net": new, "reason": "name in use"})
            continue
        renames[net] = new
    return renames, assign, conflicts


def _rename_nets(text: str, renames: Dict[str, str]) -> str:
    if not renames:
        return text

    def sub(m: "re.Match[str]") -> str:
        old = _unq(m.group(2))
        return f"({m.group(1)} {_q(renames[old])})" if old in renames else m.group(0)

    return re.sub(r"\((net|net_name)\s+" + _STR + r"\)", sub, text)


def _assign_pad_nets(blk: str, ref: str, assign: Dict[Tuple[str, str], str]) -> str:
    for p, num, net in _pads(blk):
        name = assign.get((ref, num))
        if net is None and name:
            ind = _child_indent(p)
            m = re.search(r"\n[ \t]+\(uuid\s", p)
            if m:
                np = p[: m.start()] + f"\n{ind}(net {_q(name)})" + p[m.start() :]
            else:
                np = p[:-1].rstrip() + f"\n{ind}(net {_q(name)})\n" + ")"
            blk = blk.replace(p, np, 1)
    return blk


def parity_net_fixes(
    cli: str, pcb_path: str, board_nets: Set[str]
) -> Tuple[Dict[str, str], Dict[Tuple[str, str], str], List[Dict[str, Any]]]:
    """Net names DRC schematic parity still asks for after the first pass.

    `kicad-cli sch export netlist` and the parity check name some auto-named
    nets differently (on multi-unit symbols the netlist says Net-(IC1A-I),
    parity Net-(IC1-I)_1), so the names parity reports in "doesn't match net
    given by schematic (X)" are applied too, with the same rule as the first
    pass: a name another board net keeps is not taken."""
    fd, rpt = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        _run(
            [cli, "pcb", "drc", "--schematic-parity", "--severity-all", "--format", "json"]
            + ["-o", rpt, pcb_path]
        )
        with open(rpt, encoding="utf-8") as fh:
            parity = json.load(fh).get("schematic_parity", [])
    except Exception:  # noqa: BLE001
        return {}, {}, []
    finally:
        try:
            os.remove(rpt)
        except OSError:
            pass
    votes: Dict[str, Set[str]] = collections.defaultdict(set)
    assign: Dict[Tuple[str, str], str] = {}
    for v in parity:
        if v.get("type") != "net_conflict":
            continue
        desc = v.get("description", "")
        m = re.match(r"Pad net \((.*?)\) doesn't match net given by schematic \((.*)\)$", desc)
        if m:
            votes[m.group(1)].add(m.group(2))
            continue
        m = re.match(r"Pad missing net given by schematic \((.*)\)$", desc)
        if m:
            for it in v.get("items", []):
                p = re.match(r"Pad (\S+) \[<no net>\] of (\S+) on", it.get("description", ""))
                if p:
                    assign[(p.group(2), p.group(1))] = m.group(1)
    renames: Dict[str, str] = {}
    conflicts: List[Dict[str, Any]] = []
    target = {net: next(iter(v)) for net, v in votes.items() if len(v) == 1}
    for net, new in sorted(target.items()):
        if new in board_nets and new not in target:
            conflicts.append({"board_net": net, "schematic_net": new, "reason": "name in use"})
            continue
        renames[net] = new
    conflicts += [
        {"board_net": net, "schematic_nets": sorted(v)} for net, v in votes.items() if len(v) > 1
    ]
    return renames, assign, conflicts


# ── Project files ──────────────────────────────────────────────────────────────
def write_fp_lib_table(d: str, lib_name: str) -> None:
    path = os.path.join(d, "fp-lib-table")
    entry = (
        f'  (lib (name {_q(lib_name)})(type "KiCad")'
        f'(uri "${{KIPRJMOD}}/{lib_name}.pretty")(options "")(descr ""))\n'
    )
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            t = fh.read()
        if f"(name {_q(lib_name)})" in t:
            return
        t = t.rstrip()[:-1].rstrip() + "\n" + entry + ")\n"
    else:
        t = "(fp_lib_table\n  (version 7)\n" + entry + ")\n"
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(t)


def write_rules(pro_path: str, rules: Dict[str, float]) -> bool:
    """Eagle DRU values into the .kicad_pro board rules and Default net class."""
    if not rules or not os.path.exists(pro_path):
        return False
    with open(pro_path, encoding="utf-8") as fh:
        pro = json.load(fh)
    r = pro.setdefault("board", {}).setdefault("design_settings", {}).setdefault("rules", {})
    if "clearance" in rules:
        r["min_clearance"] = rules["clearance"]
        r["min_hole_clearance"] = rules["clearance"]
        for cls in pro.get("net_settings", {}).get("classes", []):
            if cls.get("name") == "Default":
                cls["clearance"] = rules["clearance"]
    if "track" in rules:
        r["min_track_width"] = rules["track"]
    if "drill" in rules:
        r["min_through_hole_diameter"] = rules["drill"]
    if "edge" in rules:
        r["min_copper_edge_clearance"] = rules["edge"]
    with open(pro_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(pro, fh, indent=2)
        fh.write("\n")
    return True


# ── DRC ────────────────────────────────────────────────────────────────────────
def drc_summary(cli: str, pcb_path: str, refill: bool = False) -> Dict[str, Any]:
    """Run DRC with schematic parity (optionally refilling and saving zones)
    and count the violations by type."""
    fd, rpt = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    cmd = [cli, "pcb", "drc", "--schematic-parity", "--severity-all", "--format", "json"]
    if refill:
        cmd += ["--refill-zones", "--save-board"]
    try:
        _run(cmd + ["-o", rpt, pcb_path])
        with open(rpt, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as e:  # noqa: BLE001
        return {"ran": False, "error": str(e)}
    finally:
        try:
            os.remove(rpt)
        except OSError:
            pass
    viol = data.get("violations", [])
    parity = data.get("schematic_parity", [])
    return {
        "ran": True,
        "violations": dict(collections.Counter(v.get("type", "") for v in viol)),
        "unconnected_items": len(data.get("unconnected_items", [])),
        "schematic_parity": dict(collections.Counter(v.get("type", "") for v in parity)),
        "schematic_parity_total": len(parity),
    }


# ── Entry point ────────────────────────────────────────────────────────────────
def link_board(
    pcb_path: str, sch_path: str, brd_path: str, lib_name: str, cli: str
) -> Dict[str, Any]:
    """Link the board to the schematic (see the module docstring)."""
    res: Dict[str, Any] = {}
    with open(pcb_path, encoding="utf-8") as fh:
        text = fh.read()
    if re.search(r'\(net\s+\d+\s+"', text):
        return {"skipped": "board uses numbered nets (a pre-KiCad 10 file format)"}
    d = os.path.dirname(os.path.abspath(pcb_path))
    syms = schematic_symbols(sch_path)
    pad_nets = schematic_pad_nets(cli, sch_path)

    # 1. footprint library: the one kicad-cli made (KiCad 11), else build it
    fps = _footprint_blocks(text)
    board_names = {_fp_ref(b): _fp_name(b) for b in fps}
    lib_ids: Dict[str, str] = existing_library_ids(d, board_names)
    todo = {r: n for r, n in board_names.items() if r not in lib_ids}
    if todo:
        _build_footprint_library(brd_path, cli, d, lib_name, todo, fps, lib_ids)
        res["footprint_library"] = os.path.join(d, lib_name + ".pretty")
    else:
        res["footprint_library"] = sorted({i.split(":", 1)[0] for i in lib_ids.values()})
        res["footprint_library_from"] = "kicad-cli pcb import"
    res["library_footprints"] = len(set(lib_ids.values()))
    res["footprints_without_library"] = sorted(set(board_names) - set(lib_ids))

    # 2.-3. footprints and nets

    renames, assign, conflicts = plan_nets(fps, pad_nets)
    sheetfile = os.path.basename(sch_path)
    linked, missing = 0, []
    for blk in fps:
        ref = _fp_ref(blk)
        sym = syms.get(ref)
        if sym is None:
            missing.append(ref)
        new = _link_footprint(
            blk, lib_ids.get(ref), sym[0] if sym else None, sheetfile, sym[1] if sym else {}
        )
        new = _assign_pad_nets(new, ref, assign)
        if sym:
            linked += 1
        text = text.replace(blk, new, 1)
    text = _rename_nets(text, renames)
    with open(pcb_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)

    # 3b. second pass with the names parity asks for
    board_nets = {_unq(n) for n in re.findall(r"\(net\s+" + _STR + r"\)", text)}
    renames2, assign2, conflicts2 = parity_net_fixes(cli, pcb_path, board_nets)
    if renames2 or assign2:
        for blk in _footprint_blocks(text):
            new = _assign_pad_nets(blk, _fp_ref(blk), assign2)
            if new != blk:
                text = text.replace(blk, new, 1)
        text = _rename_nets(text, renames2)
        with open(pcb_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    renames.update(renames2)
    assign.update(assign2)
    conflicts = [c for c in conflicts if c.get("board_net") not in renames2] + conflicts2
    res["footprints_linked"] = linked
    res["footprints_not_in_schematic"] = missing
    res["nets_renamed"] = len(renames)
    res["pads_given_a_net"] = len(assign)
    if conflicts:
        res["net_conflicts"] = conflicts

    # 4. design rules
    rules = eagle_rules(brd_path)
    pro = os.path.splitext(pcb_path)[0] + ".kicad_pro"
    if write_rules(pro, rules):
        res["rules_mm"] = rules

    # 5. schematic Footprint fields
    res["schematic_footprints_set"] = set_schematic_footprints(sch_path, lib_ids)

    # 6. refill zones (only if there are any) and report DRC
    res["drc"] = drc_summary(cli, pcb_path, refill=re.search(r"\(zone\s", text) is not None)
    return res
