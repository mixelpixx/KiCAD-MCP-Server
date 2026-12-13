"""File-format revisions of the KiCad that is actually running (#672).

KiCad refuses a file that declares a newer format than its own writer, so the
revision in a new file's header has to be one that the running install can
load. These are the revisions each major release writes. Where a project
declares a format of its own, that format still decides (the rule in
commands.symbol_creator); this module answers the cases where nothing else
does: a new footprint, and a new symbol library outside any project.

Two cases are not the same. A release this module has no row for (7 and
older, or anything newer than a row) keeps the header this server wrote
before, and a host whose pcbnew cannot be identified keeps it too, so
nothing changes where there is no KiCad to ask. A release that IS identified
gets its own row, because a header newer than the running install is refused:
KiCad 8 takes 20240108 for a footprint and 20231120 for a symbol library.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

#: What each major release writes into a new file, and the ``generator_version``
#: string that goes with it. Adding a release means adding a row; the newest row
#: is never bumped on a guess, because a header newer than the loader is refused.
REVISIONS: Dict[int, Dict[str, str]] = {
    8: {"footprint": "20240108", "symbol": "20231120", "generator": "8.0"},
    9: {"footprint": "20241229", "symbol": "20241209", "generator": "9.0"},
    10: {"footprint": "20260206", "symbol": "20251024", "generator": "10.0"},
}

#: The pair written when the running KiCad cannot be identified, or reports a
#: release with no row above — the values this server used before it asked, so
#: a host without a readable pcbnew is unaffected. An older release loads a
#: newer header only up to its own constant, so this is the fallback of last
#: resort, not a safe default for a release that has a row.
_FALLBACK: Dict[str, Tuple[str, str]] = {
    "footprint": ("20241229", "9.0"),
    "symbol": ("20241209", "9.0"),
}

_VERSION_RE = re.compile(r"^\D*(\d+)\.(\d+)")


def build_version() -> Any:
    """``pcbnew.GetBuildVersion()`` of the running KiCad, or None."""
    try:
        import pcbnew  # noqa: PLC0415 - only a KiCad install provides it
    except Exception:  # pragma: no cover - pcbnew is absent outside KiCad
        return None
    try:
        return pcbnew.GetBuildVersion()
    except Exception:  # pragma: no cover - a stub or a broken install
        return None


def major_version(build: Any) -> Optional[int]:
    """The major number of a build string: 10 for ``"(10.0.8)"``, 9 for
    ``"9.0.9-9.0.9~ubuntu24.04.1"``; None when it cannot be read."""
    match = _VERSION_RE.match(str(build or "").strip())
    return int(match.group(1)) if match else None


def running_major() -> Optional[int]:
    """The major version of the KiCad this process runs inside, or None."""
    return major_version(build_version())


def header(kind: str, major: Optional[int] = None) -> Tuple[str, str]:
    """The ``(version, generator_version)`` pair for a new file of *kind*.

    *kind* is ``"footprint"`` or ``"symbol"``; *major* defaults to the running
    KiCad. An unidentified or unknown release returns the pre-#672 constant;
    an identified one takes its own row.
    """
    if major is None:
        major = running_major()
    row = REVISIONS.get(major) if major is not None else None
    if row is None:
        return _FALLBACK[kind]
    return row[kind], row["generator"]


def footprint_header() -> Tuple[str, str]:
    """``(version, generator_version)`` for a new ``.kicad_mod``."""
    return header("footprint")


def symbol_header() -> Tuple[str, str]:
    """``(version, generator_version)`` for a new ``.kicad_sym`` when no project
    declares a format of its own."""
    return header("symbol")
