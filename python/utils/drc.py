"""CLI design checks on a saved board or an isolated IPC snapshot."""

import json
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from utils.kicad_cli import kicad_cli_not_found_message, resolve_kicad_cli
from utils.subprocess_flags import windows_no_console_flags

logger = logging.getLogger("kicad_interface")


def drc_target_matches(board_file: str, params: Dict[str, Any]) -> bool:
    for key in ("boardPath", "pcbPath"):
        if key in params and (
            not board_file
            or not params[key]
            or Path(params[key]).resolve() != Path(board_file).resolve()
        ):
            return False
    return True


def _report_destination(report: str, output: Path) -> Path:
    dest = Path(os.path.abspath(os.path.expanduser(report)))
    if (
        dest.is_symlink()
        or dest.suffix.lower().startswith(".kicad_")
        or dest.name.lower() in ("fp-lib-table", "sym-lib-table")
        or dest.resolve() == output.resolve()
        or (dest.exists() and dest.stat().st_nlink > 1)
    ):
        raise ValueError("Report path conflicts with project or violations file")
    return dest


class DrcRunner:
    def run_file(self, board_file: str, params: Dict[str, Any]) -> Dict[str, Any]:
        import subprocess

        try:
            report_path = params.get("reportPath")
            # Caller-overridable timeout (seconds). Defaults to 600s for big boards
            # but smaller MCP transport budgets (e.g. 120s) can lower it explicitly.
            try:
                timeout_sec = int(params.get("timeoutSec", 600))
            except (TypeError, ValueError):
                timeout_sec = 600
            timeout_sec = max(10, min(timeout_sec, 1800))  # clamp to [10, 1800]

            # Get the board file path
            if not board_file or not os.path.exists(board_file):
                return {
                    "success": False,
                    "message": "Board file not found",
                    "errorDetails": "Cannot run DRC without a saved board file",
                }

            board_path = Path(board_file)
            output = board_path.with_name(board_path.stem + "_drc_violations.json")
            if output.is_symlink() or (output.is_file() and output.stat().st_nlink > 1):
                raise ValueError("Unsafe linked violations file")
            if report_path:
                report_path = str(_report_destination(report_path, output))
            # Find kicad-cli executable
            kicad_cli = self._find_kicad_cli()
            if not kicad_cli:
                return {
                    "success": False,
                    "message": kicad_cli_not_found_message(),
                }

            with tempfile.TemporaryDirectory(prefix="kicad-drc-") as folder:
                json_output = str(Path(folder) / "raw.json")
                # Build command
                cmd = [
                    kicad_cli,
                    "pcb",
                    "drc",
                    "--format",
                    "json",
                    "--output",
                    json_output,
                    "--units",
                    "mm",
                ]
                refill_requested = bool(params.get("refillZones", True))
                refill_supported = (
                    self._cli_supports_refill(kicad_cli) if refill_requested else False
                )
                drc_flags = self._drc_flags(params, refill_supported)
                cmd += drc_flags
                cmd.append(board_file)

                logger.info(f"Running DRC command (timeout={timeout_sec}s): {' '.join(cmd)}")

                # Run DRC. subprocess.run kills the child on TimeoutExpired.
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    stdin=subprocess.DEVNULL,
                    creationflags=windows_no_console_flags(),
                )

                if result.returncode != 0:
                    details = self._cli_error_details(result)
                    logger.error(f"DRC command failed: {details}")
                    return {
                        "success": False,
                        "message": "DRC command failed",
                        "errorDetails": details,
                    }

                notes = []
                warnings = []
                zones_refilled = refill_requested and refill_supported
                if zones_refilled:
                    notes.append(
                        "Zones were refilled for this check only; the refilled copper was not "
                        "saved. Exports plot the saved fills, so run refill_zones and save the "
                        "board before exporting."
                    )
                elif refill_requested:
                    notes.append(
                        "This kicad-cli has no --refill-zones (it arrived in KiCad 10), so DRC "
                        "checked the zone fills saved in the board file."
                    )
                if params.get("schematicParity", False):
                    sch = os.path.splitext(board_file)[0] + ".kicad_sch"
                    out = (result.stdout or "") + (result.stderr or "")
                    if "Failed to fetch schematic netlist" in out or not os.path.exists(sch):
                        warnings.append(
                            "Schematic parity did not run: kicad-cli could not load the "
                            f"schematic ({os.path.basename(sch)} next to the board). Zero parity "
                            "issues here does not mean board and schematic agree."
                        )

                # Read JSON output
                with open(json_output, "r", encoding="utf-8") as f:
                    drc_data = json.load(f)

                violations, violation_counts, severity_counts, category_counts = (
                    self._parse_drc_report(drc_data)
                )

                # Never open a public destination for writing: links can change during DRC.
                violations_file = Path(folder) / "violations.json"
                with violations_file.open("w", encoding="utf-8", newline="") as f:
                    json.dump(
                        {
                            "board": board_file,
                            "timestamp": drc_data.get("date", "unknown"),
                            "total_violations": len(violations),
                            "violation_counts": violation_counts,
                            "severity_counts": severity_counts,
                            "category_counts": category_counts,
                            "violations": violations,
                        },
                        f,
                        indent=2,
                    )

                # Save text report if requested
                if report_path:
                    private_report = Path(folder) / "report.rpt"
                    cmd_report = [
                        kicad_cli,
                        "pcb",
                        "drc",
                        "--format",
                        "report",
                        "--output",
                        str(private_report),
                        "--units",
                        "mm",
                        *drc_flags,
                        board_file,
                    ]
                    report_result = subprocess.run(
                        cmd_report,
                        capture_output=True,
                        text=True,
                        timeout=timeout_sec,
                        stdin=subprocess.DEVNULL,
                        creationflags=windows_no_console_flags(),
                    )
                    if report_result.returncode != 0:
                        details = self._cli_error_details(report_result)
                        logger.error(f"DRC report export failed: {details}")
                        return {
                            "success": False,
                            "message": "DRC report export failed",
                            "errorDetails": details,
                        }

                    _publish(private_report, Path(report_path))
                _publish(violations_file, output)

                # Return summary only (not full violations list)
                return {
                    "success": True,
                    "message": f"Found {len(violations)} DRC violations",
                    "summary": {
                        "total": len(violations),
                        "by_severity": severity_counts,
                        "by_type": violation_counts,
                        "by_category": category_counts,
                    },
                    "zonesRefilled": zones_refilled,
                    "notes": notes,
                    "warnings": warnings,
                    "violationsFile": str(output),
                    "reportPath": report_path if report_path else None,
                }

        except subprocess.TimeoutExpired:
            logger.error(f"DRC command timed out after {timeout_sec}s")
            return {
                "success": False,
                "message": "DRC command timed out",
                "errorDetails": (
                    f"Command took longer than {timeout_sec} seconds; "
                    "raise timeoutSec param for very large boards"
                ),
            }
        except Exception as e:
            logger.error(f"Error running DRC: {str(e)}")
            return {
                "success": False,
                "message": "Failed to run DRC",
                "errorDetails": str(e),
            }

    # kicad-cli's JSON report keeps three lists. Only "violations" was read before, so a
    # board with missing connections or schematic mismatches reported none of them.
    DRC_REPORT_CATEGORIES = ("violations", "unconnected_items", "schematic_parity")

    _refill_support: Dict[str, bool] = {}

    @classmethod
    def _cli_supports_refill(cls, kicad_cli: str) -> bool:
        """Whether this kicad-cli's ``pcb drc`` has ``--refill-zones`` (KiCad 10+), cached per path."""
        if kicad_cli not in cls._refill_support:
            import subprocess

            try:
                h = subprocess.run(
                    [kicad_cli, "pcb", "drc", "--help"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    stdin=subprocess.DEVNULL,
                    creationflags=windows_no_console_flags(),
                )
                cls._refill_support[kicad_cli] = "--refill-zones" in (h.stdout or "") + (
                    h.stderr or ""
                )
            except Exception:
                cls._refill_support[kicad_cli] = False
        return cls._refill_support[kicad_cli]

    @staticmethod
    def _cli_error_details(result) -> str:
        """kicad-cli prints argument errors on stdout; return stderr, or stdout's tail when empty."""
        err = (result.stderr or "").strip()
        if err:
            return err
        return "\n".join((result.stdout or "").strip().splitlines()[-20:])

    @staticmethod
    def _drc_flags(params: Dict[str, Any], refill_supported: bool = True) -> list:
        """kicad-cli flags from run_drc params.

        ``refillZones`` (default True) matches the DRC dialog's default "Refill all zones
        before performing DRC". Without it a board whose fills are stale reports clearance
        errors against copper that a refill would move, and misses ones it would create.
        It is only passed when this kicad-cli supports it (KiCad 10+).
        ``schematicParity`` (default False) adds the schematic-vs-board check; it needs the
        project's schematic next to the board.
        ``includeWarnings`` (default True, from the JSON-RPC schema): False passes
        ``--severity-error`` so only errors are reported; kicad-cli reports errors
        and warnings by default.
        """
        flags = []
        if params.get("refillZones", True) and refill_supported:
            flags.append("--refill-zones")
        if params.get("schematicParity", False):
            flags.append("--schematic-parity")
        if params.get("includeWarnings", True) is False:
            flags.append("--severity-error")
        return flags

    @classmethod
    def _parse_drc_report(cls, drc_data: Dict[str, Any]):
        """Flatten a kicad-cli DRC JSON report.

        Returns (violations, counts_by_type, counts_by_severity, counts_by_category). Each
        violation keeps its ``category`` and the ``items`` it names (description, uuid, pos),
        so a caller can tell WHAT is shorted or unconnected, not only where.
        """
        violations = []
        violation_counts: Dict[str, int] = {}
        severity_counts = {"error": 0, "warning": 0, "info": 0}
        category_counts: Dict[str, int] = {}
        for category in cls.DRC_REPORT_CATEGORIES:
            for violation in drc_data.get(category, []) or []:
                vtype = violation.get("type", "unknown")
                vseverity = violation.get("severity", "error")
                items = violation.get("items", []) or []
                loc_x, loc_y = 0, 0
                if items and "pos" in items[0]:
                    loc_x = items[0]["pos"].get("x", 0)
                    loc_y = items[0]["pos"].get("y", 0)
                violations.append(
                    {
                        "type": vtype,
                        "severity": vseverity,
                        "category": category,
                        "message": violation.get("description", ""),
                        "location": {"x": loc_x, "y": loc_y, "unit": "mm"},
                        "items": [
                            {
                                "description": it.get("description", ""),
                                "uuid": it.get("uuid"),
                                "pos": it.get("pos"),
                            }
                            for it in items
                        ],
                    }
                )
                violation_counts[vtype] = violation_counts.get(vtype, 0) + 1
                if vseverity in severity_counts:
                    severity_counts[vseverity] += 1
                category_counts[category] = category_counts.get(category, 0) + 1
        return violations, violation_counts, severity_counts, category_counts

    def _find_kicad_cli(self) -> Optional[str]:
        """Find kicad-cli executable via the centralized resolver.

        Resolution order: $KICAD_CLI override -> next to the running interpreter
        (KiCad's bundled python bin/) -> PATH -> known per-OS install locations.
        """
        return resolve_kicad_cli()


def _publish(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        name = Path(folder) / "output"
        shutil.copyfile(source, name)
        # Restrict the staged file before it becomes visible at the public path.
        name.chmod(0o600)
        os.replace(name, destination)


def _copy_sheets(root: Path, folder: Path) -> None:
    from utils.sheet_tree import sub_sheet_files

    pending = [root]
    seen = set()
    while pending:
        sheet = pending.pop()
        if sheet in seen:
            continue
        seen.add(sheet)
        relative = sheet.relative_to(root.parent)
        if sheet.suffix.lower() != ".kicad_sch" or ".." in relative.parts or not sheet.is_file():
            raise ValueError(f"Missing or unsupported schematic sheet: {sheet}")
        sheet.resolve().relative_to(root.parent.resolve())
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(sheet, target)
        for name in sub_sheet_files(target.read_text(encoding="utf-8-sig")):
            if Path(name).is_absolute() or "$" in name:
                raise ValueError(f"Unsupported schematic sheet path: {name}")
            pending.append(Path(os.path.abspath(sheet.parent / name)))


def live_drc(
    board: Any, original: Path, params: Dict[str, Any], list_violations: bool
) -> Dict[str, Any]:
    if not original.is_absolute() or original.suffix.lower() != ".kicad_pcb":
        raise ValueError("Expected an absolute PCB document path")
    with tempfile.TemporaryDirectory(prefix="kicad-drc-") as folder:
        copy = Path(folder) / original.name
        board.save_as(str(copy), include_project=True)
        if not copy.with_suffix(".kicad_pro").is_file():
            raise ValueError("Missing project in IPC snapshot")
        rules = original.with_suffix(".kicad_dru")
        if rules.exists():
            shutil.copyfile(rules, copy.with_suffix(".kicad_dru"))
        # Keep project library URIs pointing at the saved library locations.
        from utils.sexpr_format import escape_sexpr_string

        for name in ("fp-lib-table", "sym-lib-table"):
            table = original.parent / name
            if table.is_file():
                text = table.read_text(encoding="utf-8-sig").replace(
                    "${KIPRJMOD}", escape_sexpr_string(original.parent.as_posix())
                )
                (copy.parent / name).write_bytes(text.encode("utf-8"))
        options = {} if list_violations else dict(params)
        if options.get("schematicParity"):
            root = original.with_suffix(".kicad_sch")
            if root.exists():
                _copy_sheets(root, copy.parent)
        report = options.get("reportPath")
        if report:
            options["reportPath"] = str(Path(folder) / "report.rpt")
        result = DrcRunner().run_file(str(copy), options)
        if not result.get("success"):
            return result
        src = Path(result["violationsFile"])
        data = json.loads(src.read_text(encoding="utf-8"))
        data.update(board=str(original), checkedSource="ipc_snapshot")
        src.write_bytes(json.dumps(data, indent=2).encode("utf-8"))
        output = original.parent / src.name
        if report:
            dest = _report_destination(report, output)
            _publish(Path(options["reportPath"]), dest)
            result["reportPath"] = str(dest)
        _publish(src, output)
        if list_violations:
            severity = params.get("severity", "all")
            result = dict(
                success=True,
                violations=[
                    v
                    for v in data["violations"]
                    if severity == "all" or v.get("severity") == severity
                ],
            )
        elif options.get("schematicParity"):
            result["notes"].append(
                "Parity uses the saved schematic hierarchy, not unsaved schematic edits."
            )
        result.update(checkedSource="ipc_snapshot", violationsFile=str(output))
        return result
