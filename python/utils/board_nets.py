"""Board net lookup shared by the board-analysis commands.

Plain helpers over a pcbnew ``BOARD`` (or anything with the same methods):
the board's net names, the net of each ``REF.PAD``, the board file name, and
the rules that turn a caller's net name into the board's own.
"""

import re
from typing import Any, Dict, Iterable, List, Optional

_PAD_REF = re.compile(r"^[A-Za-z][A-Za-z0-9_]*\.[A-Za-z0-9_+-]+$")


def board_net_names(board: Any) -> List[str]:
    """Every net name on *board*, in net-code order (the empty net left out)."""
    names: List[str] = []
    netinfo = board.GetNetInfo()
    for code in range(netinfo.GetNetCount()):
        net = netinfo.GetNetItem(code)
        if not net:
            continue
        name = str(net.GetNetname())
        if name and name not in names:
            names.append(name)
    return names


def board_pad_nets(board: Any) -> Dict[str, str]:
    """``{"REF.PAD": net name}`` for every pad on a net (first pad of a number wins)."""
    out: Dict[str, str] = {}
    for fp in board.GetFootprints():
        ref = str(fp.GetReference())
        for pad in fp.Pads():
            net = str(pad.GetNetname())
            if net:
                out.setdefault(f"{ref}.{pad.GetNumber()}", net)
    return out


def board_file_name(board: Any) -> Optional[str]:
    """The board's file path, or None for an unsaved board or a failing call."""
    try:
        path = board.GetFileName()
    except Exception:
        return None
    return path if isinstance(path, str) and path else None


def resolve_net_name(board_nets: Iterable[str], name: str) -> Optional[str]:
    """Board net for *name*: the exact name, else the root-sheet local net ``/name``.

    A local label on the root sheet gives the net ``/NAME`` on the board, so a
    caller passing ``NAME`` means ``/NAME``.
    """
    nets = board_nets if isinstance(board_nets, (set, frozenset, dict)) else set(board_nets)
    if name in nets:
        return name
    if not name.startswith("/") and "/" + name in nets:
        return "/" + name
    return None


def resolve_net_or_pad(
    board_nets: Iterable[str], name: str, pad_nets: Optional[Dict[str, str]] = None
) -> Optional[str]:
    """``resolve_net_name``, else the net of the pad ``REF.PAD`` (e.g. ``D23.1``).

    Nets wired without a label get KiCad's automatic names such as
    ``Net-(D23-K)``, which a caller cannot know in advance; a pad on the net
    names it reliably. A real net name wins over a pad reference.
    """
    net = resolve_net_name(board_nets, name)
    if net is not None or not pad_nets or not _PAD_REF.match(name):
        return net
    return pad_nets.get(name) or None
