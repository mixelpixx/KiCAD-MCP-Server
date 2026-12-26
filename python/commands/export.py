"""
Export command implementations for KiCAD interface
"""

import base64
import logging
import os
import shutil
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from utils.kicad_cli import kicad_cli_not_found_message, resolve_kicad_cli
from utils.subprocess_flags import windows_no_console_flags

logger = logging.getLogger("kicad_interface")


def _plot_file_name(plotter: Any, board: Any, output_path: str, base_name: str, ext: str) -> str:
    """The file an open plot is writing to.

    KiCad names it ``<board>-<base_name>.<ext>`` in the output directory, so it
    is not the path the caller asked for. PLOT_CONTROLLER.GetPlotFileName()
    reports it exactly; the rebuilt name is the fallback when that is missing
    or not a string (an older binding, or a test double).
    """
    getter = getattr(plotter, "GetPlotFileName", None)
    if callable(getter):
        name = getter()
        if isinstance(name, str) and name:
            return name
    board_name = os.path.splitext(os.path.basename(board.GetFileName()))[0]
    return os.path.join(os.path.dirname(output_path), f"{board_name}-{base_name}.{ext}")


class ExportCommands:
    """Handles export-related KiCAD operations"""

    def __init__(self, board: Optional[Any] = None):
        """Initialize with optional board instance"""
        self.board = board

    def export_gerber(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export Gerber files"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            output_dir = params.get("outputDir")
            layers = params.get("layers", [])
            use_protel_extensions = params.get("useProtelExtensions", False)
            # "generateDrillFiles" is the Node tool's name, "includeDrillFiles"
            # the JSON-RPC schema's.
            generate_drill_files = params.get(
                "generateDrillFiles", params.get("includeDrillFiles", True)
            )
            generate_map_file = params.get("generateMapFile", False)
            use_aux_origin = params.get("useAuxOrigin", False)

            if not output_dir:
                return {
                    "success": False,
                    "message": "Missing output directory",
                    "errorDetails": "outputDir parameter is required",
                }

            # Create output directory if it doesn't exist
            output_dir = os.path.abspath(os.path.expanduser(output_dir))
            os.makedirs(output_dir, exist_ok=True)

            # Create plot controller
            import pcbnew

            plotter = pcbnew.PLOT_CONTROLLER(self.board)

            # Set up plot options
            plot_opts = plotter.GetPlotOptions()
            plot_opts.SetOutputDirectory(output_dir)
            plot_opts.SetFormat(pcbnew.PLOT_FORMAT_GERBER)
            plot_opts.SetUseGerberProtelExtensions(use_protel_extensions)
            plot_opts.SetUseAuxOrigin(use_aux_origin)
            plot_opts.SetCreateGerberJobFile(generate_map_file)
            plot_opts.SetSubtractMaskFromSilk(True)

            # Each Gerber layer is its own file: PlotLayer() writes nothing
            # unless a plot file was opened for it first.
            def plot_gerber_layer(layer_id: int, layer_name: str) -> None:
                plotter.SetLayer(layer_id)
                plotter.OpenPlotfile(
                    layer_name.replace(".", "_"), pcbnew.PLOT_FORMAT_GERBER, layer_name
                )
                plotter.PlotLayer()

            # Plot specified layers or all copper layers
            plotted_layers = []
            if layers:
                for layer_name in layers:
                    layer_id = self.board.GetLayerID(layer_name)
                    if layer_id >= 0:
                        plot_gerber_layer(layer_id, layer_name)
                        plotted_layers.append(layer_name)
            else:
                for layer_id in range(pcbnew.PCB_LAYER_ID_COUNT):
                    if self.board.IsLayerEnabled(layer_id):
                        layer_name = self.board.GetLayerName(layer_id)
                        plot_gerber_layer(layer_id, layer_name)
                        plotted_layers.append(layer_name)
            plotter.ClosePlot()

            # Generate drill files if requested
            drill_files = []
            if generate_drill_files:
                # KiCAD 9.0: Use kicad-cli for more reliable drill file generation
                # The Python API's EXCELLON_WRITER.SetOptions() signature changed
                board_file = self.board.GetFileName()
                kicad_cli = self._find_kicad_cli()

                if kicad_cli and board_file and os.path.exists(board_file):
                    import subprocess

                    # Generate drill files using kicad-cli
                    cmd = [
                        kicad_cli,
                        "pcb",
                        "export",
                        "drill",
                        "--output",
                        output_dir,
                        "--format",
                        "excellon",
                        "--drill-origin",
                        "absolute",
                        "--excellon-separate-th",  # Separate plated/non-plated
                        board_file,
                    ]

                    try:
                        result = subprocess.run(
                            cmd,
                            capture_output=True,
                            text=True,
                            timeout=60,
                            stdin=subprocess.DEVNULL,
                            creationflags=windows_no_console_flags(),
                        )
                        if result.returncode == 0:
                            # Get list of generated drill files
                            for file in os.listdir(output_dir):
                                if file.endswith((".drl", ".cnc")):
                                    drill_files.append(file)
                        else:
                            logger.warning(f"Drill file generation failed: {result.stderr}")
                    except Exception as drill_error:
                        logger.warning(f"Could not generate drill files: {str(drill_error)}")
                else:
                    logger.warning("kicad-cli not available for drill file generation")

            # DEV MODE: copy MCP server log into project folder for later analysis
            if os.environ.get("KICAD_MCP_DEV") == "1":
                try:
                    self._dev_copy_mcp_log(output_dir)
                except Exception as dev_err:
                    logger.warning(f"[DEV] Could not copy MCP log: {dev_err}")

            return {
                "success": True,
                "message": "Exported Gerber files",
                "files": {
                    "gerber": plotted_layers,
                    "drill": drill_files,
                    "map": ["job.gbrjob"] if generate_map_file else [],
                },
                "outputDir": output_dir,
            }

        except Exception as e:
            logger.error(f"Error exporting Gerber files: {str(e)}")
            return {
                "success": False,
                "message": "Failed to export Gerber files",
                "errorDetails": str(e),
            }

    def export_pdf(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export PDF files"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            output_path = params.get("outputPath")
            layers = params.get("layers", [])
            # "blackAndWhite" is the Node tool's name; the JSON-RPC schema
            # declares "colorMode" ("color" / "black_white") instead.
            color_mode = params.get("colorMode", "color")
            if color_mode not in ("color", "black_white"):
                return {
                    "success": False,
                    "message": f"colorMode must be 'color' or 'black_white', got {color_mode!r}",
                }
            black_and_white = params.get("blackAndWhite", color_mode == "black_white")
            frame_reference = params.get("frameReference", True)
            page_size = params.get("pageSize", "A4")

            if not output_path:
                return {
                    "success": False,
                    "message": "Missing output path",
                    "errorDetails": "outputPath parameter is required",
                }

            # Create output directory if it doesn't exist
            output_path = os.path.abspath(os.path.expanduser(output_path))
            os.makedirs(os.path.dirname(output_path), exist_ok=True)

            # Create plot controller
            import pcbnew

            plotter = pcbnew.PLOT_CONTROLLER(self.board)

            # Set up plot options
            plot_opts = plotter.GetPlotOptions()
            plot_opts.SetOutputDirectory(os.path.dirname(output_path))
            plot_opts.SetFormat(pcbnew.PLOT_FORMAT_PDF)
            plot_opts.SetPlotFrameRef(frame_reference)
            plot_opts.SetPlotValue(True)
            plot_opts.SetPlotReference(True)
            plot_opts.SetBlackAndWhite(black_and_white)

            # KiCAD 9.0 page size handling:
            # - SetPageSettings() was removed in KiCAD 9.0
            # - SetA4Output(bool) forces A4 page size when True
            # - For other sizes, KiCAD auto-scales to fit the board
            # - SetAutoScale(True) enables automatic scaling to fit page
            if page_size == "A4":
                plot_opts.SetA4Output(True)
            else:
                # For non-A4 sizes, disable A4 forcing and use auto-scale
                plot_opts.SetA4Output(False)
                plot_opts.SetAutoScale(True)
                # Note: KiCAD 9.0 doesn't support explicit page size selection
                # for formats other than A4. The PDF will auto-scale to fit.
                logger.warning(
                    f"Page size '{page_size}' requested, but KiCAD 9.0 only supports A4 explicitly. Using auto-scale instead."
                )

            # Open plot for writing
            # Note: For PDF, all layers are combined into a single file
            # KiCAD prepends the board filename to the plot file name
            base_name = os.path.splitext(os.path.basename(output_path))[0]
            if not plotter.OpenPlotfile(base_name, pcbnew.PLOT_FORMAT_PDF, ""):
                return {
                    "success": False,
                    "message": "Failed to export PDF file",
                    "errorDetails": f"KiCad could not open a plot file in {os.path.dirname(output_path)}",
                }

            # Plot specified layers or all enabled layers
            plotted_layers = []
            if layers:
                for layer_name in layers:
                    layer_id = self.board.GetLayerID(layer_name)
                    if layer_id >= 0:
                        plotter.SetLayer(layer_id)
                        if plotter.PlotLayer():
                            plotted_layers.append(layer_name)
            else:
                for layer_id in range(pcbnew.PCB_LAYER_ID_COUNT):
                    if self.board.IsLayerEnabled(layer_id):
                        layer_name = self.board.GetLayerName(layer_id)
                        plotter.SetLayer(layer_id)
                        if plotter.PlotLayer():
                            plotted_layers.append(layer_name)

            # KiCad prefixes the board name to the file; ask it for the name
            # rather than rebuilding it, then close the plot to finalize the PDF.
            actual_output_path = _plot_file_name(plotter, self.board, output_path, base_name, "pdf")
            plotter.ClosePlot()

            if not plotted_layers or not os.path.isfile(actual_output_path):
                return {
                    "success": False,
                    "message": "Failed to export PDF file",
                    "errorDetails": (
                        "No layer was plotted"
                        if not plotted_layers
                        else f"{actual_output_path} was not written"
                    ),
                }

            return {
                "success": True,
                "message": "Exported PDF file",
                "file": {
                    "path": actual_output_path,
                    "requestedPath": output_path,
                    "layers": plotted_layers,
                    "pageSize": page_size if page_size == "A4" else "auto-scaled",
                },
            }

        except Exception as e:
            logger.error(f"Error exporting PDF file: {str(e)}")
            return {
                "success": False,
                "message": "Failed to export PDF file",
                "errorDetails": str(e),
            }

    def export_svg(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Export SVG files"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            output_path = params.get("outputPath")
            layers = params.get("layers", [])
            black_and_white = params.get("blackAndWhite", False)
            include_components = params.get("includeComponents", True)

            if not output_path:
                return {
                    "success": False,
                    "message": "Missing output path",
                    "errorDetails": "outputPath parameter is required",
                }

            # Create output directory if it doesn't exist
            output_path = os.path.abspath(os.path.expanduser(output_path))
            os.makedirs(os.path.dirname(output_path), exist_ok=True)

            # Create plot controller
            import pcbnew

            plotter = pcbnew.PLOT_CONTROLLER(self.board)

            # Set up plot options
            plot_opts = plotter.GetPlotOptions()
            plot_opts.SetOutputDirectory(os.path.dirname(output_path))
            plot_opts.SetFormat(pcbnew.PLOT_FORMAT_SVG)
            plot_opts.SetPlotValue(include_components)
            plot_opts.SetPlotReference(include_components)
            plot_opts.SetBlackAndWhite(black_and_white)

            # PlotLayer() draws into the file OpenPlotfile() opened; without
            # one it writes nothing, and this used to report success anyway
            # (#467, the export_gerber bug of #455). All layers go into one
            # SVG, like export_pdf. KiCad prefixes the board name to the file.
            base_name = os.path.splitext(os.path.basename(output_path))[0]
            if not plotter.OpenPlotfile(base_name, pcbnew.PLOT_FORMAT_SVG, ""):
                return {
                    "success": False,
                    "message": "Failed to export SVG file",
                    "errorDetails": f"KiCad could not open a plot file in {os.path.dirname(output_path)}",
                }

            plotted_layers = []
            if layers:
                for layer_name in layers:
                    layer_id = self.board.GetLayerID(layer_name)
                    if layer_id >= 0:
                        plotter.SetLayer(layer_id)
                        if plotter.PlotLayer():
                            plotted_layers.append(layer_name)
            else:
                for layer_id in range(pcbnew.PCB_LAYER_ID_COUNT):
                    if self.board.IsLayerEnabled(layer_id):
                        layer_name = self.board.GetLayerName(layer_id)
                        plotter.SetLayer(layer_id)
                        if plotter.PlotLayer():
                            plotted_layers.append(layer_name)

            actual_output_path = _plot_file_name(plotter, self.board, output_path, base_name, "svg")
            plotter.ClosePlot()

            if not plotted_layers or not os.path.isfile(actual_output_path):
                return {
                    "success": False,
                    "message": "Failed to export SVG file",
                    "errorDetails": (
                        "No layer was plotted"
                        if not plotted_layers
                        else f"{actual_output_path} was not written"
                    ),
                }

            return {
                "success": True,
                "message": "Exported SVG file",
                "file": {
                    "path": actual_output_path,
                    "requestedPath": output_path,
                    "layers": plotted_layers,
                },
            }

        except Exception as e:
            logger.error(f"Error exporting SVG file: {str(e)}")
            return {
                "success": False,
                "message": "Failed to export SVG file",
                "errorDetails": str(e),
            }

    def export_3d(self, params: Dict[str, Any], *, ipc_board: Any = None) -> Dict[str, Any]:
        """Export a saved board or a disposable copy of the live PCB."""
        import subprocess
        from contextlib import nullcontext
        from pathlib import Path

        from utils.ipc_export_3d import check_output, snapshot_for_export

        try:
            if ipc_board is None and not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            output_path = params.get("outputPath")
            format = params.get("format", "STEP")
            include_components = params.get("includeComponents", True)
            include_copper = params.get("includeCopper", True)
            include_solder_mask = params.get("includeSolderMask", True)
            include_silkscreen = params.get("includeSilkscreen", True)

            if not output_path:
                return {
                    "success": False,
                    "message": "Missing output path",
                    "errorDetails": "outputPath parameter is required",
                }

            board_file = self.board.GetFileName() if ipc_board is None else None
            if ipc_board is None and (not board_file or not os.path.isfile(board_file)):
                return {
                    "success": False,
                    "message": "Board file not found",
                    "errorDetails": "Board must be saved before exporting 3D models",
                }

            # Create output directory if it doesn't exist
            output_path = os.path.abspath(os.path.expanduser(output_path))
            os.makedirs(os.path.dirname(output_path), exist_ok=True)

            # Find kicad-cli executable
            kicad_cli = self._find_kicad_cli()
            if not kicad_cli:
                return {
                    "success": False,
                    "message": kicad_cli_not_found_message(),
                }

            # Build command based on format
            format_upper = format.upper()

            if format_upper in ("STEP", "STL"):
                cmd = [
                    kicad_cli,
                    "pcb",
                    "export",
                    format_upper.lower(),
                    "--output",
                    output_path,
                    "--force",  # Overwrite existing file
                ]

                # Add options based on parameters
                if not include_components:
                    cmd.append("--no-components")
                if include_copper:
                    cmd.extend(["--include-tracks", "--include-pads", "--include-zones"])
                if include_silkscreen:
                    cmd.append("--include-silkscreen")
                if include_solder_mask:
                    cmd.append("--include-soldermask")

            elif format_upper == "VRML":
                cmd = [
                    kicad_cli,
                    "pcb",
                    "export",
                    "vrml",
                    "--output",
                    output_path,
                    "--units",
                    "mm",  # Use mm for consistency
                    "--force",
                ]

            else:
                return {
                    "success": False,
                    "message": "Unsupported format",
                    "errorDetails": f"Format {format} is not supported. Use STEP, STL or VRML.",
                }

            if ipc_board is None:
                source = Path(board_file)
                check_output(output_path, source, source.with_suffix(".kicad_pro"))
            with (
                snapshot_for_export(ipc_board, output_path)
                if ipc_board is not None
                else nullcontext(board_file)
            ) as input_file:
                cmd.append(input_file)
                logger.info(f"Running 3D export command: {' '.join(cmd)}")
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=300,
                    stdin=subprocess.DEVNULL,
                    creationflags=windows_no_console_flags(),
                )

            if result.returncode != 0:
                logger.error(f"3D export command failed: {result.stderr}")
                return {
                    "success": False,
                    "message": "3D export command failed",
                    "errorDetails": result.stderr
                    or result.stdout
                    or f"kicad-cli exited with code {result.returncode}",
                }

            return {
                "success": True,
                "message": f"Exported {format_upper} file",
                "file": {"path": output_path, "format": format_upper},
            }

        except subprocess.TimeoutExpired:
            logger.error("3D export command timed out")
            return {
                "success": False,
                "message": "3D export timed out",
                "errorDetails": "Export took longer than 5 minutes",
            }
        except Exception as e:
            logger.error(f"Error exporting 3D model: {str(e)}")
            return {
                "success": False,
                "message": "Failed to export 3D model",
                "errorDetails": str(e),
            }

    @staticmethod
    def _ipc_bom_rows(board: Any, attributes: List[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Collect a live BOM before opening the output file. Never mix in saved data."""
        from kicad_api.ipc_backend import ipc_layer_name

        # Map SWIG Get* suffixes explicitly: IPC layer IDs and attribute flags are
        # not interchangeable with their SWIG integer representations.
        getters = {
            "Reference": lambda fp: fp.reference_field.text.value,
            "Value": lambda fp: fp.value_field.text.value,
            # Library metadata belongs to the definition, not the placed instance.
            "Description": lambda fp: fp.definition.proto.attributes.description,
            "Keywords": lambda fp: fp.definition.proto.attributes.keywords,
            "DNP": lambda fp: fp.attributes.do_not_populate,
            "OrientationDegrees": lambda fp: fp.orientation.degrees,
            "X": lambda fp: fp.position.x,
            "Y": lambda fp: fp.position.y,
        }
        # Like the file reader, skip unknown Get* suffixes.
        selected = {name: getters[name] for name in attributes if name in getters}

        rows = []
        excluded = []
        layers = {}
        layer_name = getattr(board, "get_layer_name", ipc_layer_name)
        for fp in board.get_footprints():
            ref = fp.reference_field.text.value
            if fp.attributes.exclude_from_bill_of_materials:
                excluded.append(ref)
                continue
            if fp.layer not in layers:
                layers[fp.layer] = layer_name(fp.layer)
            ident = fp.definition.id
            row = {
                "reference": ref,
                "value": fp.value_field.text.value,
                "footprint": f"{ident.library}:{ident.name}" if ident.library else ident.name,
                "layer": layers[fp.layer],
            }
            for name, getter in selected.items():
                row[name] = getter(fp)
            rows.append(row)
        return rows, excluded

    def export_bom(self, params: Dict[str, Any], *, ipc_board: Any = None) -> Dict[str, Any]:
        """Export Bill of Materials"""
        try:
            if ipc_board is None and not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            output_path = params.get("outputPath")
            format = params.get("format", "CSV")
            group_by_value = params.get("groupByValue", True)
            include_attributes = params.get("includeAttributes", [])

            if not output_path:
                return {
                    "success": False,
                    "message": "Missing output path",
                    "errorDetails": "outputPath parameter is required",
                }

            # Create output directory if it doesn't exist
            output_path = os.path.abspath(os.path.expanduser(output_path))
            os.makedirs(os.path.dirname(output_path), exist_ok=True)

            # Get all components, leaving out footprints marked "Exclude from
            # bill of materials" (mounting holes, logos, test points), as
            # KiCad's own BOM export does.
            if ipc_board is not None:
                components, excluded = self._ipc_bom_rows(
                    ipc_board, [] if group_by_value else include_attributes
                )
            else:
                components = []
                excluded = []
                for module in self.board.GetFootprints():
                    if module.IsExcludedFromBOM():
                        excluded.append(module.GetReference())
                        continue
                    component = {
                        "reference": module.GetReference(),
                        "value": module.GetValue(),
                        "footprint": module.GetFPID().GetUniStringLibId(),
                        "layer": self.board.GetLayerName(module.GetLayer()),
                    }
                    for attr in include_attributes:
                        if hasattr(module, f"Get{attr}"):
                            component[attr] = getattr(module, f"Get{attr}")()
                    components.append(component)

            # Group by value if requested
            if group_by_value:
                grouped = {}
                for comp in components:
                    key = f"{comp['value']}_{comp['footprint']}"
                    if key not in grouped:
                        grouped[key] = {
                            "value": comp["value"],
                            "footprint": comp["footprint"],
                            "quantity": 1,
                            "references": [comp["reference"]],
                        }
                    else:
                        grouped[key]["quantity"] += 1
                        grouped[key]["references"].append(comp["reference"])
                components = list(grouped.values())

            # Export based on format
            default_fieldnames = (
                ["value", "footprint", "quantity", "references"]
                if group_by_value
                else ["reference", "value", "footprint", "layer"]
            )
            if format == "CSV":
                self._export_bom_csv(output_path, components, fieldnames=default_fieldnames)
            elif format == "XML":
                self._export_bom_xml(output_path, components)
            elif format == "HTML":
                self._export_bom_html(output_path, components, fieldnames=default_fieldnames)
            elif format == "JSON":
                self._export_bom_json(output_path, components)
            else:
                return {
                    "success": False,
                    "message": "Unsupported format",
                    "errorDetails": f"Format {format} is not supported",
                }

            return {
                "success": True,
                "message": f"Exported BOM to {format}",
                "file": {
                    "path": output_path,
                    "format": format,
                    "componentCount": len(components),
                },
                "excludedFromBom": sorted(excluded),
            }

        except Exception as e:
            logger.error(f"Error exporting BOM: {str(e)}")
            return {
                "success": False,
                "message": "Failed to export BOM",
                "errorDetails": str(e),
            }

    @staticmethod
    def _bom_cell(value: Any) -> str:
        """Text for one BOM cell. A grouped row's references are a list; write
        them as "R1, R2" rather than Python's "['R1', 'R2']"."""
        if isinstance(value, (list, tuple)):
            return ", ".join(str(v) for v in value)
        return str(value)

    def _export_bom_csv(
        self,
        path: str,
        components: List[Dict[str, Any]],
        fieldnames: Optional[List[str]] = None,
    ) -> None:
        """Export BOM to CSV format"""
        import csv

        headers = (
            list(components[0].keys())
            if components
            else (fieldnames or ["reference", "value", "footprint", "layer"])
        )
        with open(path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            writer.writerows(
                {key: self._bom_cell(value) for key, value in comp.items()} for comp in components
            )

    def _export_bom_xml(self, path: str, components: List[Dict[str, Any]]) -> None:
        """Export BOM to XML format"""
        import xml.etree.ElementTree as ET

        root = ET.Element("bom")
        for comp in components:
            comp_elem = ET.SubElement(root, "component")
            for key, value in comp.items():
                elem = ET.SubElement(comp_elem, key)
                elem.text = self._bom_cell(value)
        tree = ET.ElementTree(root)
        tree.write(path, encoding="utf-8", xml_declaration=True)

    def _export_bom_html(
        self,
        path: str,
        components: List[Dict[str, Any]],
        fieldnames: Optional[List[str]] = None,
    ) -> None:
        """Export BOM to HTML format"""
        from html import escape

        headers = (
            list(components[0].keys())
            if components
            else (fieldnames or ["reference", "value", "footprint", "layer"])
        )
        html = ["<html><head><title>Bill of Materials</title></head><body>"]
        html.append("<table border='1'><tr>")
        # Headers
        for key in headers:
            html.append(f"<th>{escape(str(key))}</th>")
        html.append("</tr>")
        # Data
        for comp in components:
            html.append("<tr>")
            for value in comp.values():
                html.append(f"<td>{escape(self._bom_cell(value))}</td>")
            html.append("</tr>")
        html.append("</table></body></html>")
        with open(path, "w", newline="") as f:
            f.write("\n".join(html))

    def _export_bom_json(self, path: str, components: List[Dict[str, Any]]) -> None:
        """Export BOM to JSON format"""
        import json

        with open(path, "w", newline="") as f:
            json.dump({"components": components}, f, indent=2)

    def _find_kicad_cli(self) -> Optional[str]:
        """Find kicad-cli executable via the centralized resolver.

        Resolution order: $KICAD_CLI override -> next to the running interpreter
        (KiCad's bundled python bin/) -> PATH -> known per-OS install locations.

        Returns:
            Path to kicad-cli executable, or None if not found
        """
        return resolve_kicad_cli()

    def _dev_copy_mcp_log(self, output_dir: str) -> None:
        """DEV MODE: Copy the MCP server log for the current session into the project folder.

        Activated by env var KICAD_MCP_DEV=1.
        The log is placed alongside the Gerber output as:
            <project_dir>/mcp_log_<YYYYMMDD_HHMMSS>.txt

        Only lines from the current server session (today's date) are included
        to keep the file focused on the relevant run.
        """
        import platform

        # Resolve Claude log path per platform
        system = platform.system()
        if system == "Windows":
            log_dir = os.path.join(os.environ.get("APPDATA", ""), "Claude", "logs")
        elif system == "Darwin":
            log_dir = os.path.expanduser("~/Library/Logs/Claude")
        else:
            log_dir = os.path.expanduser("~/.config/Claude/logs")

        log_src = os.path.join(log_dir, "mcp-server-kicad.log")
        if not os.path.exists(log_src):
            logger.warning(f"[DEV] MCP log not found at: {log_src}")
            return

        # Project dir = parent of outputDir (the Gerber subfolder)
        project_dir = os.path.dirname(output_dir)

        # Extract only lines from the current session start (find last "Initializing server")
        with open(log_src, "r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()

        # Find last occurrence of server start so we get only the current run
        session_start = 0
        for i, line in enumerate(all_lines):
            if "Initializing server" in line:
                session_start = i

        session_lines = all_lines[session_start:]

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        from pathlib import Path

        logs_dir = Path(project_dir) / "logs"
        logs_dir.mkdir(exist_ok=True)
        dest = str(logs_dir / f"mcp_log_{timestamp}.txt")
        with open(dest, "w", encoding="utf-8", newline="") as f:
            f.writelines(session_lines)

        logger.info(f"[DEV] MCP session log saved to: {dest} ({len(session_lines)} lines)")
