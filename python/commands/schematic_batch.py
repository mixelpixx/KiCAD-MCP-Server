"""
Batch schematic authoring commands.

Tools that place / edit / connect many things in one call to avoid per-item round-trips:
  - batch_add_components:            add many components at once
  - batch_edit_schematic_components: edit many components (value/footprint/reference/...)
  - replace_schematic_component:     swap a symbol, preserving position and field values
  - batch_add_no_connects:           add no-connect (X) flags to many pins
  - batch_connect:                   place net labels on many pins (with facing-label wiring)
  - batch_add_and_connect:           place components and wire their nets in one call

The command class is constructed with a reference to the KiCADInterface so it can reuse
existing single-item handlers (add/edit/get_schematic_component) and the footprint library.
"""

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import sexpdata
from commands.dynamic_symbol_loader import DynamicSymbolLoader
from commands.pin_locator import PinLocator
from commands.schematic_text_utils import (
    _extract_property_position,
    _find_facing_label,
    _find_placed_symbol_block,
    _find_project_root,
    _move_property_in_block,
    _property_hidden,
    _straight_ahead,
)
from commands.wire_manager import REPLACE_TOLERANCE_MM, WireManager
from utils.power_reference import resolve_placement_reference
from utils.symbol_instances import add_missing_instances, instance_report

logger = logging.getLogger("kicad_interface")

_GRID = 1.27  # 50-mil KiCad schematic grid (mm)


def _snap(val: float) -> float:
    """Round a coordinate to the nearest 50-mil (1.27mm) schematic grid point."""
    return round(round(val / _GRID) * _GRID, 4)


def _field_positions_for_pins(cx, cy, all_pins):
    """Compute (Reference, Value) field positions from pin axis. Returns list of (name,x,y,angle)."""
    off = 2.54
    if len(all_pins) == 2:
        coords = list(all_pins.values())
        p1x = float(coords[0][0]) if isinstance(coords[0], (list, tuple)) else float(coords[0]["x"])
        p1y = float(coords[0][1]) if isinstance(coords[0], (list, tuple)) else float(coords[0]["y"])
        p2x = float(coords[1][0]) if isinstance(coords[1], (list, tuple)) else float(coords[1]["x"])
        p2y = float(coords[1][1]) if isinstance(coords[1], (list, tuple)) else float(coords[1]["y"])
        if abs(p1y - p2y) > abs(p1x - p2x):  # vertical pin axis -> labels left/right
            return [("Reference", round(cx - off, 4), cy, 0), ("Value", round(cx + off, 4), cy, 0)]
        return [("Reference", cx, round(cy - off, 4), 0), ("Value", cx, round(cy + off, 4), 0)]
    if all_pins:  # multi-pin -> above topmost / below bottommost
        pin_ys = [
            float(c[1]) if isinstance(c, (list, tuple)) else float(c["y"])
            for c in all_pins.values()
        ]
        return [
            ("Reference", cx, round(min(pin_ys) - off, 4), 0),
            ("Value", cx, round(max(pin_ys) + off, 4), 0),
        ]
    return [("Reference", cx, round(cy - off, 4), 0), ("Value", cx, round(cy + off, 4), 0)]


def _bbox_from_pins(all_pins, cx, cy):
    """body_bbox from pin spread (±1.27mm), or center ±2.54mm fallback."""
    try:
        if all_pins:
            xs = [c[0] if isinstance(c, (list, tuple)) else c["x"] for c in all_pins.values()]
            ys = [c[1] if isinstance(c, (list, tuple)) else c["y"] for c in all_pins.values()]
            return {
                "x_min": min(xs) - _GRID,
                "y_min": min(ys) - _GRID,
                "x_max": max(xs) + _GRID,
                "y_max": max(ys) + _GRID,
            }
    except Exception:
        pass
    return {"x_min": cx - 2.54, "y_min": cy - 2.54, "x_max": cx + 2.54, "y_max": cy + 2.54}


class SchematicBatchCommands:
    """Handlers for batch schematic authoring. Holds a back-reference to KiCADInterface."""

    def __init__(self, iface):
        self.iface = iface

    def batch_add_components(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add multiple components to a schematic in a single call."""
        logger.info("Batch adding components to schematic")
        try:
            schematic_path = params.get("schematicPath")
            components = params.get("components", [])
            origin_x = params.get("origin_x", 0) or 0
            origin_y = params.get("origin_y", 0) or 0
            auto_position_fields = params.get("auto_position_fields", True)

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not components:
                return {
                    "success": False,
                    "message": "components list is required and must be non-empty",
                }

            schematic_file = Path(schematic_path)
            project_path = schematic_file.parent
            loader = DynamicSymbolLoader(project_path=project_path)
            locator = PinLocator()

            results: List[Dict[str, Any]] = []
            errors: List[Dict[str, Any]] = []

            for index, comp in enumerate(components):
                symbol = comp.get("symbol", "")
                if ":" not in symbol:
                    errors.append(
                        {
                            "index": index,
                            "symbol": symbol,
                            "reference": comp.get("reference", "?"),
                            "error": "symbol must be 'Library:SymbolName'",
                        }
                    )
                    continue

                library, sym_name = symbol.split(":", 1)
                # Same rule as add_schematic_component (#524): a power symbol
                # without a reference, or with "#PWR?", gets the next free
                # #PWRnn (PWR_FLAG: #FLGnn). Each placement is written before
                # the next is resolved, so a batch of them gets distinct
                # numbers. Any other symbol needs a reference; it used to be
                # placed silently as "X?".
                reference, reference_error = resolve_placement_reference(
                    loader, schematic_file, library, sym_name, comp.get("reference")
                )
                if reference_error is not None:
                    errors.append(
                        {
                            "index": index,
                            "symbol": symbol,
                            "reference": comp.get("reference") or "?",
                            "error": reference_error,
                        }
                    )
                    continue
                assert reference is not None
                value = comp.get("value", sym_name)
                footprint = comp.get("footprint", "")
                pos = comp.get("position", {})
                x = (pos.get("x", 0) if isinstance(pos, dict) else 0) + origin_x
                y = (pos.get("y", 0) if isinstance(pos, dict) else 0) + origin_y
                rotation = comp.get("rotation", 0)
                include_pins = comp.get("includePins", False)
                # Multi-unit parts place one unit per entry, all sharing the
                # reference. Without this the batch could only ever place unit 1,
                # so an FPGA split into five units had to go in one call per unit
                # — exactly the round-trips the batch exists to avoid.
                unit = int(comp.get("unit", 1) or 1)

                try:
                    loader.add_component(
                        schematic_file,
                        library,
                        sym_name,
                        reference=reference,
                        value=value,
                        footprint=footprint,
                        x=x,
                        y=y,
                        unit=unit,
                        angle=rotation,
                        project_path=project_path,
                    )

                    entry: Dict[str, Any] = {
                        "index": index,
                        "reference": reference,
                        "symbol": symbol,
                        "unit": unit,
                        "snapped_position": {"x": _snap(x), "y": _snap(y)},
                    }
                    entry.update(instance_report(loader.placed_instances))

                    if footprint and self.iface.footprint_library.find_footprint(footprint) is None:
                        entry["footprint_warning"] = (
                            f"Footprint '{footprint}' was not found in any registered footprint library "
                            "(validation only — the string WAS written to the Footprint field). "
                            "Use search_footprints to find a valid footprint string."
                        )

                    locator._schematic_cache.pop(str(schematic_file), None)
                    all_pins = locator.get_all_symbol_pins(schematic_file, reference) or {}

                    block_text = None
                    raw_content = schematic_file.read_text(encoding="utf-8")
                    block_text, block_start, block_end = _find_placed_symbol_block(
                        raw_content, reference, unit
                    )
                    # Power symbols keep the library's field layout (their reference is
                    # hidden and their value sits on the symbol's axis); moving a field
                    # keeps its visibility: forcing it visible showed every power
                    # symbol's #PWRnn reference on the sheet.
                    if auto_position_fields and block_text and not str(symbol).startswith("power:"):
                        cx, cy = _snap(x), _snap(y)
                        new_block = block_text
                        for prop, px, py, pa in _field_positions_for_pins(cx, cy, all_pins):
                            new_block, _ = _move_property_in_block(
                                new_block, prop, px, py, pa, not _property_hidden(new_block, prop)
                            )
                        if new_block != block_text:
                            raw_content = (
                                raw_content[:block_start] + new_block + raw_content[block_end + 1 :]
                            )
                            schematic_file.write_bytes(raw_content.encode("utf-8"))
                            block_text = new_block

                    if block_text:
                        ref_pos = _extract_property_position(block_text, "Reference")
                        val_pos = _extract_property_position(block_text, "Value")
                        if ref_pos:
                            entry["ref_position"] = ref_pos
                        if val_pos:
                            entry["value_position"] = val_pos

                    if include_pins:
                        pins_def = locator.get_symbol_pins(schematic_file, symbol) or {}
                        pins = {
                            pin_num: {
                                "x": coords[0],
                                "y": coords[1],
                                "name": pins_def.get(str(pin_num), {}).get("name", str(pin_num)),
                            }
                            for pin_num, coords in all_pins.items()
                        }
                        entry["pins"] = pins
                        if not pins:
                            entry["pins_error"] = (
                                f"Pin extraction returned no data for {reference} ({symbol}). "
                                "Use get_schematic_pin_locations as a follow-up if needed."
                            )

                    entry["body_bbox"] = _bbox_from_pins(all_pins, _snap(x), _snap(y))
                    results.append(entry)

                except Exception as e:
                    logger.error(f"Error adding {reference} ({symbol}): {e}")
                    errors.append(
                        {"index": index, "symbol": symbol, "reference": reference, "error": str(e)}
                    )

            # Placement already writes an instance entry for every use of this
            # sheet (#428). This fills in any symbol already on the sheet that
            # lacks one, and only for this sheet: running the fixer over every
            # parent that names it rewalked each parent's whole subtree.
            # Best-effort.
            try:
                add_missing_instances([schematic_file])
            except Exception as e:
                logger.warning(f"Instance entries for {schematic_file} not checked: {e}")

            placement_bbox = None
            bbs = [r["body_bbox"] for r in results if "body_bbox" in r]
            if bbs:
                placement_bbox = {
                    "x_min": min(b["x_min"] for b in bbs),
                    "y_min": min(b["y_min"] for b in bbs),
                    "x_max": max(b["x_max"] for b in bbs),
                    "y_max": max(b["y_max"] for b in bbs),
                }

            return {
                "success": len(errors) == 0,
                "added": results,
                "errors": errors,
                "added_count": len(results),
                "error_count": len(errors),
                "placement_bbox": placement_bbox,
            }

        except Exception as e:
            logger.error(f"Error in batch_add_components: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return {"success": False, "message": str(e)}

    def batch_edit_schematic_components(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Edit multiple components in one call via the single-component edit handler."""
        logger.info("Batch editing schematic components")
        schematic_path = params.get("schematicPath")
        components = params.get("components")

        if not schematic_path:
            return {"success": False, "message": "schematicPath is required"}
        if not components or not isinstance(components, dict):
            return {
                "success": False,
                "message": "components must be a dict {reference: {footprint?, value?, newReference?}}",
            }

        updated: Dict[str, Any] = {}
        errors: List[Dict[str, Any]] = []
        for reference, props in components.items():
            sub_params = {"schematicPath": schematic_path, "reference": reference, **props}
            result = self.iface._handle_edit_schematic_component(sub_params)
            if result.get("success"):
                updated[reference] = result.get("updated", {})
            else:
                errors.append(
                    {"reference": reference, "error": result.get("message", "Unknown error")}
                )

        return {
            "success": len(errors) == 0,
            "updated_count": len(updated),
            "error_count": len(errors),
            "updated": updated,
            "errors": errors,
        }

    def replace_schematic_component(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Replace a placed symbol with a different symbol, preserving position and fields."""
        logger.info("Replacing schematic component")
        # Set once the old symbol is about to be cut out of the file, so a failure
        # after that point (e.g. newSymbol is in no library) can put it back.
        original: Optional[bytes] = None
        try:
            schematic_path = params.get("schematicPath")
            reference = params.get("reference")
            new_symbol = params.get("newSymbol")
            new_rotation = params.get("newRotation")

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not reference:
                return {"success": False, "message": "reference is required"}
            if not new_symbol:
                return {
                    "success": False,
                    "message": "newSymbol is required (e.g. 'Device:D_Zener')",
                }
            if ":" not in new_symbol:
                return {"success": False, "message": "newSymbol must be in 'Library:Symbol' format"}
            new_library, new_type = new_symbol.split(":", 1)

            sch_file = Path(schematic_path)
            if not sch_file.exists():
                return {"success": False, "message": f"Schematic not found: {schematic_path}"}

            comp_info = self.iface._handle_get_schematic_component(
                {"schematicPath": schematic_path, "reference": reference}
            )
            if not comp_info.get("success"):
                return {
                    "success": False,
                    "message": f"Cannot find component '{reference}': {comp_info.get('message', '')}",
                }

            old_pos = comp_info.get("position", {})
            old_x = old_pos.get("x", 0)
            old_y = old_pos.get("y", 0)
            old_rotation = old_pos.get("angle", 0)
            old_fields = comp_info.get("fields", {})
            use_rotation = new_rotation if new_rotation is not None else old_rotation

            content = sch_file.read_text(encoding="utf-8")
            block_text, block_start, block_end = _find_placed_symbol_block(content, reference)
            if block_text is None:
                return {
                    "success": False,
                    "message": f"Component '{reference}' not found in schematic file",
                }

            trim_start = block_start
            while trim_start > 0 and content[trim_start - 1] in (" ", "\t"):
                trim_start -= 1
            if trim_start > 0 and content[trim_start - 1] == "\n":
                trim_start -= 1
            content = content[:trim_start] + content[block_end + 1 :]
            original = sch_file.read_bytes()
            sch_file.write_bytes(content.encode("utf-8"))

            derived_project_path = _find_project_root(sch_file.parent)
            loader = DynamicSymbolLoader(project_path=derived_project_path)

            def _field_value(name, default):
                fd = old_fields.get(name)
                return (
                    fd.get("value", default)
                    if isinstance(fd, dict)
                    else (fd if fd is not None else default)
                )

            # A power symbol's Value and Description name its net: keep the new ones.
            is_power_swap = new_library.strip().lower() == "power"
            old_value = new_type if is_power_swap else _field_value("Value", new_type)
            old_footprint = _field_value("Footprint", "")

            loader.add_component(
                sch_file,
                new_library,
                new_type,
                reference=reference,
                value=old_value,
                footprint=old_footprint,
                x=old_x,
                y=old_y,
                angle=use_rotation,
                project_path=derived_project_path,
            )

            skip_restore = {"Reference", "Value", "Footprint"}
            if is_power_swap:
                skip_restore.add("Description")
            fields_to_restore = {}
            for fname, fdata in old_fields.items():
                if fname in skip_restore:
                    continue
                fields_to_restore[fname] = (
                    fdata.get("value", "") if isinstance(fdata, dict) else str(fdata)
                )

            if fields_to_restore:
                # Restore the remaining fields through the block-scoped component
                # editor. A plain regex substitution over the whole file (the
                # previous implementation) replaced the FIRST matching
                # (property "<name>" ...) in the file, which for common field
                # names like "Description" lives inside lib_symbols — corrupting
                # an unrelated library symbol definition instead of this
                # component instance.
                restore_result = self.iface._handle_edit_schematic_component(
                    {
                        "schematicPath": schematic_path,
                        "reference": reference,
                        "properties": {
                            fname: {"value": fval} for fname, fval in fields_to_restore.items()
                        },
                    }
                )
                if not restore_result.get("success"):
                    logger.warning(
                        "Could not restore fields %s on %s after replace: %s",
                        sorted(fields_to_restore),
                        reference,
                        restore_result.get("message"),
                    )

            pin_locator = PinLocator()
            pins_raw = pin_locator.get_all_symbol_pins(sch_file, reference) or {}
            pins_def = pin_locator.get_symbol_pins(sch_file, f"{new_library}:{new_type}") or {}
            pins = {
                pin_num: {
                    "x": coords[0],
                    "y": coords[1],
                    "name": pins_def.get(str(pin_num), {}).get("name", str(pin_num)),
                }
                for pin_num, coords in pins_raw.items()
            }

            return {
                "success": True,
                "reference": reference,
                "newSymbol": new_symbol,
                "position": {"x": old_x, "y": old_y, "rotation": use_rotation},
                "pins": pins,
                "message": f"Replaced {reference} with {new_symbol} at ({old_x}, {old_y})",
            }

        except Exception as e:
            logger.error(f"Error replacing schematic component: {e}")
            import traceback

            logger.error(traceback.format_exc())
            message = str(e)
            if original is not None:
                try:
                    if sch_file.read_bytes() != original:
                        sch_file.write_bytes(original)
                except OSError as restore_error:
                    message += (
                        f". Could not put '{reference}' back in {sch_file}"
                        f" ({restore_error}); check the file before retrying"
                    )
            return {"success": False, "message": message}

    def batch_add_no_connects(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add no-connect flags to multiple pins in a single call."""
        logger.info("Batch adding no-connect flags")
        try:
            schematic_path = params.get("schematicPath")
            pins = params.get("pins", [])
            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not pins:
                return {"success": False, "message": "pins list is required and must be non-empty"}

            sch_path = Path(schematic_path)
            locator = PinLocator()
            placed: List[Dict[str, Any]] = []
            failed: List[Dict[str, Any]] = []

            for entry in pins:
                comp_ref = entry.get("componentRef")
                pin_name = entry.get("pinName")
                if not comp_ref or pin_name is None:
                    failed.append(
                        {"entry": entry, "reason": "componentRef and pinName are required"}
                    )
                    continue
                try:
                    pin_loc = locator.get_pin_location(sch_path, comp_ref, str(pin_name))
                    if not pin_loc:
                        all_pins = locator.get_all_symbol_pins(sch_path, comp_ref) or {}
                        if len(all_pins) == 1:
                            pin_loc = next(iter(all_pins.values()))
                        else:
                            avail = sorted(all_pins.keys()) if all_pins else []
                            failed.append(
                                {
                                    "componentRef": comp_ref,
                                    "pinName": str(pin_name),
                                    "reason": f"Pin not found; available: {avail}",
                                }
                            )
                            continue
                    if WireManager.add_no_connect(sch_path, pin_loc):
                        placed.append(
                            {
                                "componentRef": comp_ref,
                                "pinName": str(pin_name),
                                "position": {"x": pin_loc[0], "y": pin_loc[1]},
                            }
                        )
                    else:
                        failed.append(
                            {
                                "componentRef": comp_ref,
                                "pinName": str(pin_name),
                                "reason": "add_no_connect returned False",
                            }
                        )
                except Exception as pin_err:
                    failed.append(
                        {"componentRef": comp_ref, "pinName": str(pin_name), "reason": str(pin_err)}
                    )

            return {
                "success": len(failed) == 0,
                "message": f"Placed {len(placed)} no-connect marker(s), {len(failed)} failed",
                "placed": placed,
                "failed": failed,
            }
        except Exception as e:
            logger.error(f"Error in batch_add_no_connects: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return {"success": False, "message": str(e)}

    def batch_connect(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Place net labels on multiple pins in a single call, with facing-label wiring.

        labelType (default "label") selects the label kind:
          - "label":        sheet-local net label (connects only within this sheet)
          - "global_label": connects across all sheets in the design by name
        Facing-label auto-wiring only applies to local labels; global labels join
        their net by name, so one is placed per pin with no inter-label wiring.
        """
        logger.info("Batch connect: placing net labels on multiple pins")
        try:
            schematic_path = params.get("schematicPath")
            connections = params.get("connections")
            replace = bool(params.get("replace", False))
            # A label straight on the pin end sits over the pin number and name;
            # stubLength draws a short wire out of the pin first and puts the
            # label at its end, the way schematics are normally drawn.
            stub = float(params.get("stubLength") or 0.0)
            label_type = params.get("labelType") or params.get("label_type") or "label"
            if label_type not in ("label", "global_label"):
                return {
                    "success": False,
                    "message": (
                        f"invalid labelType '{label_type}'; expected 'label' or 'global_label'"
                    ),
                }

            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}
            if not connections or not isinstance(connections, dict):
                return {
                    "success": False,
                    "message": "connections must be a dict {ref: {pin: netName}}",
                }

            locator = PinLocator()
            sch_path = Path(schematic_path)

            try:
                from commands.schematic import SchematicLoadError, SchematicManager

                SchematicManager.load_schematic(str(sch_path))
            except SchematicLoadError as parse_err:
                response = parse_err.to_response()
                response["message"] += " All pin operations aborted."
                return response

            placed: List[Dict[str, Any]] = []
            failed: List[Dict[str, Any]] = []
            placed_positions: Dict[tuple, str] = {}
            # Planned edits, applied in one read-modify-write after the loop.
            # Resolving every pin first, while the file is unchanged, keeps the
            # PinLocator cache valid; writing per pin reparsed the whole sheet
            # two or three times per label (about 2.4 s per label on an
            # 11,000-line sheet), so a dozen labels ran past the bridge timeout.
            new_labels: List[tuple] = []  # (net, position, label_type, orientation)
            new_wires: List[tuple] = []  # (start, end)
            to_clear: List[tuple] = []  # (net, position) for replace=True

            def _facing_planned(net_name, position, orientation, proximity_mm=14.0):
                """A label planned earlier in this batch that faces *position*.

                Mirrors _find_facing_label for labels not yet in the file, so a
                pair of facing pins in one batch is still joined by a wire. The
                same _straight_ahead gate applies: a label off the pin's axis
                would get a diagonal wire.
                """
                facing = (int(round(orientation)) % 360 + 180) % 360
                px, py = float(position[0]), float(position[1])
                for net, pos, kind, angle in new_labels:
                    if kind != "label" or net != net_name or angle % 360 != facing:
                        continue
                    if ((pos[0] - px) ** 2 + (pos[1] - py) ** 2) ** 0.5 > proximity_mm:
                        continue
                    if _straight_ahead(position, orientation, pos):
                        return [pos[0], pos[1]]
                return None

            # With replace=True the old labels at this batch's pins (and stub ends)
            # are removed in the same write. _find_facing_label still reads the
            # unchanged file, so it could pick such a label as the wiring target
            # for another pin, and the write then renames it: re-netting R1.2 from
            # X to Y while R2.1 asks for X wired R2.1 onto Y. Collect every
            # position this batch clears first, and skip facing labels there.
            cleared_by_batch: List[Tuple[float, float]] = []
            # replace=True also removes an earlier run's stub: the wire from the
            # pin to a local label, and that label, whatever stub length the
            # earlier run used. Clearing only this call's pin and stub end left
            # the old wire and label, and the pin on both nets.
            remove_wires: List[tuple] = []
            kept_wires: List[tuple] = []  # (ref, pin, net, far end) of wires left alone
            if replace:
                batch_pins: List[tuple] = []  # (ref, pin, net, [x, y])
                for c_ref, c_pins in connections.items():
                    if not isinstance(c_pins, dict):
                        continue
                    for c_pin, c_net in c_pins.items():
                        try:
                            c_pos = locator.get_pin_location(sch_path, c_ref, str(c_pin))
                            if not c_pos:
                                c_all = locator.get_all_symbol_pins(sch_path, c_ref) or {}
                                if len(c_all) != 1:
                                    continue
                                c_pin = next(iter(c_all))
                                c_pos = c_all[c_pin]
                            cx, cy = float(c_pos[0]), float(c_pos[1])
                            cleared_by_batch.append((cx, cy))
                            batch_pins.append((c_ref, str(c_pin), c_net, [cx, cy]))
                            if stub > 0:
                                c_angle = locator.get_pin_angle(sch_path, c_ref, str(c_pin)) or 0
                                c_orient = int(round(c_angle / 90) * 90) % 360
                                dx, dy = {0: (1, 0), 90: (0, -1), 180: (-1, 0), 270: (0, 1)}[
                                    c_orient
                                ]
                                cleared_by_batch.append((cx + dx * stub, cy + dy * stub))
                        except Exception:
                            continue
                if batch_pins:
                    with open(sch_path, "r", encoding="utf-8") as sf:
                        sch_now = sexpdata.loads(sf.read())
                    for w in WireManager.pin_label_wires(sch_now, [p[3] for p in batch_pins]):
                        owner = next(p for p in batch_pins if p[3] == w["pin"])
                        if w["far_is_pin"] or not w["local"]:
                            # A "wired to existing label" wire ends on another
                            # pin, whose label stays; a global or hierarchical
                            # label is not ours to remove. Checked after the loop.
                            kept_wires.append((owner[0], owner[1], owner[2], w["far"]))
                            continue
                        remove_wires.append((w["pin"], w["far"]))
                        if not w["far_shared"]:
                            # Only this pin's stub uses the label: it goes too.
                            # When another wire also ends there, the label
                            # still names that wire's net and stays.
                            to_clear.append((owner[2], w["far"]))
                            cleared_by_batch.append((w["far"][0], w["far"][1]))

            def _cleared_here(pos) -> bool:
                # Same per-axis test and tolerance as the clear in
                # add_labels_and_wires, so the two always agree.
                px, py = float(pos[0]), float(pos[1])
                return any(
                    abs(px - cx) < REPLACE_TOLERANCE_MM and abs(py - cy) < REPLACE_TOLERANCE_MM
                    for cx, cy in cleared_by_batch
                )

            for ref, pin_map in connections.items():
                if not isinstance(pin_map, dict):
                    failed.append({"ref": ref, "reason": "pin_map must be a dict {pin: netName}"})
                    continue
                for pin_id, net_name in pin_map.items():
                    try:
                        resolved_pin = str(pin_id)
                        position = locator.get_pin_location(sch_path, ref, resolved_pin)
                        if not position:
                            all_pins = locator.get_all_symbol_pins(sch_path, ref) or {}
                            if len(all_pins) == 1:
                                resolved_pin = next(iter(all_pins))
                                position = all_pins[resolved_pin]
                            else:
                                avail = sorted(all_pins.keys()) if all_pins else []
                                failed.append(
                                    {
                                        "ref": ref,
                                        "pin": resolved_pin,
                                        "reason": f"pin not found; available: {avail}",
                                    }
                                )
                                continue

                        pos_key = (round(float(position[0]), 2), round(float(position[1]), 2))
                        entry = {
                            "ref": ref,
                            "pin": str(pin_id),
                            "net": net_name,
                            "position": {"x": position[0], "y": position[1]},
                        }
                        if placed_positions.get(pos_key) == net_name:
                            entry["note"] = (
                                "deduped: label already placed at this coordinate for this net"
                            )
                            placed.append(entry)
                            continue

                        # Orient the label along the pin's OUTWARD direction, the
                        # way eeschema does: the label is anchored at the pin
                        # endpoint and its text runs away from the body. KiCad
                        # pairs angle 0/90 with `justify left` (text grows right/
                        # up) and 180/270 with `justify right` (text grows left/
                        # down) — WireManager.add_label follows the same pairing.
                        # Turning the label back on itself (the old 0->180 map)
                        # laid every right-hand pin's net name across the symbol
                        # body, and since `justify` is not separately settable it
                        # could not be corrected without hand-editing the file.
                        raw_angle = locator.get_pin_angle(sch_path, ref, resolved_pin) or 0
                        orientation = int(round(raw_angle / 90) * 90) % 360

                        dx, dy = {0: (1, 0), 90: (0, -1), 180: (-1, 0), 270: (0, 1)}[orientation]
                        stub_end = [
                            round(float(position[0]) + dx * stub, 4),
                            round(float(position[1]) + dy * stub, 4),
                        ]
                        if replace:
                            # Every pin of the batch, whichever branch it takes
                            # below: a pin wired to another pin's label used to
                            # keep its own old label, joining the two nets. This
                            # is also what cleared_by_batch assumed.
                            to_clear.append((net_name, list(position)))
                            if stub > 0:
                                # An earlier stub run left this net's label at
                                # the stub end; without this a re-run stacks a
                                # second label there.
                                to_clear.append((net_name, list(stub_end)))

                        # Facing-label auto-wiring is only meaningful for local labels;
                        # global labels join their net by name (one placed per pin).
                        existing_pos = None
                        if label_type == "label":
                            existing_pos = _find_facing_label(
                                sch_path, net_name, position, orientation
                            )
                            if existing_pos and _cleared_here(existing_pos):
                                existing_pos = None  # replaced by this batch: not a target
                            existing_pos = existing_pos or _facing_planned(
                                net_name, position, orientation
                            )
                        if existing_pos:
                            new_wires.append((list(position), existing_pos))
                            entry["note"] = (
                                f"wired to existing label at ({existing_pos[0]},{existing_pos[1]})"
                            )
                        else:
                            label_at = position
                            if stub > 0:
                                label_at = stub_end
                                new_wires.append((list(position), label_at))
                                entry["label_position"] = {"x": label_at[0], "y": label_at[1]}
                            new_labels.append((net_name, label_at, label_type, orientation))
                        placed.append(entry)
                        placed_positions[pos_key] = net_name
                    except Exception as pin_err:
                        failed.append({"ref": ref, "pin": str(pin_id), "reason": str(pin_err)})

            # Old labels (replace=True) are removed in the same write that adds
            # the new ones: a failed write then leaves the sheet as it was,
            # instead of with the old labels gone and nothing in their place.
            if not WireManager.add_labels_and_wires(
                sch_path,
                new_labels,
                new_wires,
                clear=to_clear,
                tolerance=REPLACE_TOLERANCE_MM,
                remove_wires=remove_wires,
            ):
                failed.extend(dict(e, reason="writing the schematic failed") for e in placed)
                placed = []

            result: Dict[str, Any] = {
                "success": len(failed) == 0,
                "message": f"Placed {len(placed)} label(s), {len(failed)} failed",
                "placed": placed,
                "failed": failed,
            }
            warnings = self._kept_wire_warnings(sch_path, kept_wires) if placed else []
            warnings += self._pwr_flag_warnings(sch_path, locator, placed)
            if warnings:
                result["warnings"] = warnings
            return result

        except Exception as e:
            logger.error(f"Error in batch_connect: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return {"success": False, "message": str(e)}

    @staticmethod
    def _kept_wire_warnings(sch_path, kept_wires) -> List[str]:
        """Warn when replace=True left a pin wired to a label of another net.

        replace does not remove a wire that ends on another pin (that pin's
        label stays) or on a global or hierarchical label. If the label there
        after the write names a different net, the pin is on both nets; say so
        instead of leaving it silent.
        """
        if not kept_wires:
            return []
        out: List[str] = []
        try:
            with open(sch_path, "r", encoding="utf-8") as f:
                data = sexpdata.loads(f.read())
            names: Dict[tuple, List[str]] = {}
            kinds = ("label", "global_label", "hierarchical_label")
            for item in data:
                if not (isinstance(item, list) and len(item) > 1 and str(item[0]) in kinds):
                    continue
                at = next((p for p in item[1:] if isinstance(p, list) and str(p[0]) == "at"), None)
                if at is not None:
                    key = (round(float(at[1]) * 10000), round(float(at[2]) * 10000))
                    names.setdefault(key, []).append(str(item[1]))
            for ref, pin, net, far in kept_wires:
                key = (round(far[0] * 10000), round(far[1] * 10000))
                others = sorted({n for n in names.get(key, []) if n != net})
                if others:
                    out.append(
                        f"{ref}.{pin}: replace kept the wire from this pin to "
                        f"({far[0]}, {far[1]}), where label {', '.join(others)} stays, "
                        f"so the pin is on {net} and {', '.join(others)}. Delete that wire "
                        "if the pin should be on only one net."
                    )
        except Exception as e:
            logger.warning(f"kept-wire check failed: {e}")
        return out

    # Rails a net name can start with: GND_ISO, VDD_IO, VCCA, ... Signals named
    # after a rail they sense (VIN_SENSE, VBUS_DET) start with VIN/VBUS/VBAT, so
    # those three count only as the whole name or with a digit (VIN2).
    _RAIL_PREFIXES = ("GND", "AGND", "DGND", "PGND", "VCC", "VDD", "AVCC")
    _RAIL_EXACT = ("VIN", "VBUS", "VBAT", "PWR", "POWER")
    # +5V, +3V3, +3.3V, +5VA, +3V3A, -12V, +12V_IN; also unsigned 3V3 / 5V.
    _RAIL_VOLTAGE_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?V\d*[A-Z]?(?:$|_)")
    # A rail word followed by one of these is a signal about the rail, not the
    # rail: GND_SENSE, VCC_EN, +5V_PG, VDD_OK.
    _SIGNAL_WORDS = frozenset(
        (
            "SENSE",
            "SNS",
            "EN",
            "ENA",
            "ENABLE",
            "DET",
            "DETECT",
            "GOOD",
            "PG",
            "PGOOD",
            "OK",
            "FB",
            "MON",
            "ADC",
            "CTRL",
            "ON",
            "OFF",
            "FAULT",
            "FLT",
            "ALERT",
        )
    )

    @classmethod
    def _is_power_net_name(cls, name: str) -> bool:
        """Whether a net name reads as a supply rail (+12V, +3V3_A, GND, VDD_IO).

        The old substring test also caught signals that merely contain a rail
        word: LED_PWR, PWR_GOOD, VIN_SENSE.
        """
        n = name.rsplit("/", 1)[-1].upper()
        if any(t in cls._SIGNAL_WORDS for t in n.split("_")[1:]):
            return False
        if cls._RAIL_VOLTAGE_RE.match(n):
            return True
        if any(n.startswith(p) for p in cls._RAIL_PREFIXES):
            return True
        return any(n == e or re.match(rf"^{e}\d+$", n) for e in cls._RAIL_EXACT)

    @staticmethod
    def _sheet_label_nets_at(sch_path, points) -> set:
        """Names of the labels at ``points`` or reached from them along wires.

        Wires join where an end of one lies anywhere on another (a T-junction),
        not only end to end, and a label counts wherever it sits on a reached wire.
        """
        with open(sch_path, "r", encoding="utf-8") as f:
            data = sexpdata.loads(f.read())

        def key(x, y):
            return (round(float(x) * 100), round(float(y) * 100))

        labels: Dict[tuple, List[str]] = {}
        wires: List[tuple] = []
        for item in data:
            if not (isinstance(item, list) and item):
                continue
            kind = str(item[0])
            if kind in ("label", "global_label", "hierarchical_label") and len(item) > 1:
                at = next((p for p in item[1:] if isinstance(p, list) and str(p[0]) == "at"), None)
                if at is not None:
                    labels.setdefault(key(at[1], at[2]), []).append(str(item[1]))
            elif kind == "wire":
                pts = next(
                    (p for p in item[1:] if isinstance(p, list) and str(p[0]) == "pts"), None
                )
                xy = [p for p in (pts or [])[1:] if isinstance(p, list) and str(p[0]) == "xy"]
                if len(xy) == 2:
                    wires.append((key(xy[0][1], xy[0][2]), key(xy[1][1], xy[1][2])))

        def on_wire(pt, wire) -> bool:
            (ax, ay), (bx, by) = wire
            px, py = pt
            if (bx - ax) * (py - ay) != (by - ay) * (px - ax):
                return False
            return min(ax, bx) <= px <= max(ax, bx) and min(ay, by) <= py <= max(ay, by)

        starts = {key(x, y) for x, y in points}
        reached = [i for i, w in enumerate(wires) if any(on_wire(p, w) for p in starts)]
        seen = set(reached)
        todo = list(reached)
        while todo:
            w = wires[todo.pop()]
            for j, other in enumerate(wires):
                if j in seen:
                    continue
                # Either wire's end on the other: end to end, or a T either way round.
                if any(on_wire(e, w) for e in other) or any(on_wire(e, other) for e in w):
                    seen.add(j)
                    todo.append(j)
        hits = set(starts)
        names = set()
        for pt, names_here in labels.items():
            if pt in hits or any(on_wire(pt, wires[i]) for i in seen):
                names.update(names_here)
        return names

    @classmethod
    def _pwr_flag_warnings(cls, sch_path, locator, placed):
        """Warn about power nets that have no PWR_FLAG attached.

        A flag counts wherever it is on the sheet: on a label placed by this
        batch, or on a label an earlier batch placed (at its pin or at the end
        of a stub wire). Checking only this batch's labels warned about every
        flagged rail that a later batch touched.
        """
        try:
            placed_nets = {p["net"] for p in placed}
            power_nets = {n for n in placed_nets if cls._is_power_net_name(n)}
            if not power_nets:
                return []
            pwr_flag_nets: set = set()
            try:
                from skip import Schematic

                sch_obj = Schematic(str(sch_path))
                pwr_flag_refs = [
                    sym.property.Reference.value
                    for sym in getattr(sch_obj, "symbol", [])
                    if "PWR_FLAG" in (sym.lib_id.value if hasattr(sym, "lib_id") else "")
                    and hasattr(sym.property, "Reference")
                ]
                flag_pins = []
                for pref in pwr_flag_refs:
                    ppin = locator.get_pin_location(sch_path, pref, "1")
                    if not ppin:
                        all_p = locator.get_all_symbol_pins(sch_path, pref) or {}
                        ppin = next(iter(all_p.values())) if all_p else None
                    if ppin:
                        flag_pins.append((float(ppin[0]), float(ppin[1])))
                        for pl in placed:
                            if (
                                abs(pl["position"]["x"] - ppin[0]) < 0.5
                                and abs(pl["position"]["y"] - ppin[1]) < 0.5
                            ):
                                pwr_flag_nets.add(pl["net"])
                if flag_pins:
                    pwr_flag_nets |= cls._sheet_label_nets_at(sch_path, flag_pins)
            except Exception:
                pass
            missing = sorted(power_nets - pwr_flag_nets)
            if missing:
                # #523: the old text read as an instruction, and adding a flag
                # silences exactly the "power pin not driven" finding a rail
                # without a source should keep. Say what the flag does and when
                # it is the right tool; a power symbol is what joins a pin to
                # an existing rail.
                return [
                    f"Power nets without PWR_FLAG: {', '.join(missing)}. "
                    "A PWR_FLAG marks a net as driven and silences the "
                    '"power pin not driven" ERC; it belongs only where the rail '
                    "is genuinely supplied from off the sheet (a connector or "
                    "a battery). To tie a pin to an "
                    "existing rail, place that rail's power symbol on the pin."
                ]
        except Exception:
            pass
        return []

    def batch_add_and_connect(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Place multiple components and connect their pins in a single call."""
        logger.info("Batch add-and-connect: placing components and wiring nets")
        try:
            schematic_path = params.get("schematicPath")
            if not schematic_path:
                return {"success": False, "message": "schematicPath is required"}

            raw_components = params.get("components", [])
            if not raw_components:
                return {
                    "success": False,
                    "message": "components list is required and must be non-empty",
                }

            components_for_add = [
                {k: v for k, v in comp.items() if k != "nets"} for comp in raw_components
            ]
            add_params = {k: v for k, v in params.items() if k != "components"}
            add_params["components"] = components_for_add
            add_result = self.batch_add_components(add_params)

            # Nets follow each component by its position in the list, onto the
            # reference it was actually placed as: a power symbol sent as
            # "#PWR?" is placed as #PWRnn, and two of them must not share one
            # entry. A component that failed to place has no nets to wire.
            placed_as = {
                entry["index"]: entry["reference"] for entry in add_result.get("added", [])
            }
            nets_per_ref: Dict[str, Any] = {}
            for index, comp in enumerate(raw_components):
                if comp.get("nets") and index in placed_as:
                    nets_per_ref.setdefault(placed_as[index], {}).update(comp["nets"])

            connect_result: Dict[str, Any] = {
                "placed": [],
                "failed": [],
                "message": "no nets specified",
            }
            if nets_per_ref:
                connect_result = self.batch_connect(
                    {
                        "schematicPath": schematic_path,
                        "connections": nets_per_ref,
                        "labelType": params.get("labelType") or params.get("label_type") or "label",
                        "stubLength": params.get("stubLength") or 0,
                    }
                )

            add_errors = add_result.get("errors", [])
            conn_placed = connect_result.get("placed", [])
            conn_failed = connect_result.get("failed", [])

            return {
                "success": add_result.get("added_count", 0) > 0,
                "message": (
                    f"Placed {add_result.get('added_count', 0)} component(s)"
                    f"{' (' + str(len(add_errors)) + ' failed)' if add_errors else ''}, "
                    f"connected {len(conn_placed)} pin(s)"
                    f"{' (' + str(len(conn_failed)) + ' failed)' if conn_failed else ''}"
                ),
                "added_count": add_result.get("added_count", 0),
                "added": add_result.get("added", []),
                "connected_count": len(conn_placed),
                "connected": conn_placed,
                "placement_bbox": add_result.get("placement_bbox"),
                "errors": add_errors,
                "failed_connections": conn_failed,
                "warnings": connect_result.get("warnings", []),
            }

        except Exception as e:
            logger.error(f"Error in batch_add_and_connect: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return {"success": False, "message": str(e)}

    def update_symbol_from_library(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Refresh lib_symbols cache entries from the symbol library."""
        from commands.update_symbol_from_library import update_symbol_from_library

        try:
            return update_symbol_from_library(params)
        except Exception as e:
            logger.error(f"Error in update_symbol_from_library: {e}")
            import traceback

            logger.error(traceback.format_exc())
            return {"success": False, "message": str(e)}
