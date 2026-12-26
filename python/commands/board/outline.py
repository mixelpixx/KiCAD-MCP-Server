"""
Board outline command implementations for KiCAD interface
"""

import logging
from typing import Any, Dict

from utils.board_items import delete_board_item
from utils.geometry import point_nm, requested_position, unit_scale

from .outline_geometry import mounting_hole, next_reference, outline_geometry

logger = logging.getLogger("kicad_interface")


# The text styles add_board_text accepts (its zod schema's enum).
TEXT_STYLES = ("normal", "italic", "bold")


class BoardOutlineCommands:
    """Handles board outline operations"""

    def __init__(self, board: Any = None):
        """Initialize with optional board instance"""
        self.board = board

    def add_board_outline(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._change_outline(params, replace=False)

    def clear_board_outline(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._change_outline(None, replace=True)

    def replace_board_outline(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._change_outline(params, replace=True)

    def _change_outline(self, params, replace):
        """Legacy file backend. Construct everything before touching old edges."""
        if not self.board:
            return {"success": False, "message": "No board is loaded"}
        try:
            layer = self.board.GetLayerID("Edge.Cuts")
            old = (
                [item for item in self.board.GetDrawings() if item.GetLayer() == layer]
                if replace
                else []
            )
            new = []
            if params is not None:
                edges, outline = outline_geometry(params)
                new = [self._shape(edge, layer) for edge in edges]
            added = []
            removed = []
            try:
                for item in new:
                    self.board.Add(item)
                    added.append(item)
                for item in old:
                    backup = item.Clone()
                    delete_board_item(self.board, item)
                    removed.append(backup)
            except Exception:
                for item in added:
                    delete_board_item(self.board, item)
                for item in removed:
                    self.board.Add(item)
                raise
            if params is None:
                return {
                    "success": True,
                    "removed": len(old),
                    "message": f"Removed {len(old)} Edge.Cuts item(s)",
                }
            result = {
                "success": True,
                "outline": outline,
                "message": f"Added board outline: {outline['shape']}",
            }
            if replace:
                result.update(
                    cleared=len(old),
                    message=f"Replaced board outline; removed {len(old)} old item(s)",
                )
            return result
        except Exception as e:
            return {
                "success": False,
                "message": "Failed to change board outline",
                "errorDetails": str(e),
            }

    def _shape(self, edge, layer):
        import pcbnew

        item = pcbnew.PCB_SHAPE(self.board)
        start, end = pcbnew.VECTOR2I(*edge.start), pcbnew.VECTOR2I(*edge.end)
        if edge.kind == "arc":
            item.SetShape(pcbnew.SHAPE_T_ARC)
            item.SetArcGeometry(start, pcbnew.VECTOR2I(*edge.mid), end)
        elif edge.kind == "circle":
            item.SetShape(pcbnew.SHAPE_T_CIRCLE)
            item.SetCenter(start)
            item.SetEnd(end)
        else:
            item.SetShape(pcbnew.SHAPE_T_SEGMENT)
            item.SetStart(start)
            item.SetEnd(end)
        item.SetLayer(layer)
        item.SetWidth(0)
        return item

    def list_graphics(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List board drawing items, optionally filtered by layer."""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }
            layer = params.get("layer")
            graphics = []
            for item in self.board.GetDrawings():
                payload = self._graphic_payload(item)
                if layer and payload.get("layer") != layer:
                    continue
                graphics.append(payload)
            return {"success": True, "count": len(graphics), "graphics": graphics}
        except Exception as e:
            logger.error(f"Error listing graphics: {str(e)}")
            return {"success": False, "message": "Failed to list graphics", "errorDetails": str(e)}

    def delete_graphic(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Delete a board drawing item by UUID."""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }
            uuid = params.get("uuid")
            if not uuid:
                return {"success": False, "message": "uuid is required"}
            for item in list(self.board.GetDrawings()):
                if self._item_uuid(item) == uuid:
                    delete_board_item(self.board, item)
                    return {"success": True, "message": f"Deleted graphic {uuid}", "uuid": uuid}
            return {
                "success": False,
                "message": "Graphic not found",
                "errorDetails": f"No board graphic has uuid {uuid}",
            }
        except Exception as e:
            logger.error(f"Error deleting graphic: {str(e)}")
            return {"success": False, "message": "Failed to delete graphic", "errorDetails": str(e)}

    def update_graphic(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Update a board drawing item by UUID."""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }
            uuid = params.get("uuid")
            if not uuid:
                return {"success": False, "message": "uuid is required"}
            item = None
            for candidate in self.board.GetDrawings():
                if self._item_uuid(candidate) == uuid:
                    item = candidate
                    break
            if item is None:
                return {
                    "success": False,
                    "message": "Graphic not found",
                    "errorDetails": f"No board graphic has uuid {uuid}",
                }

            unit = params.get("unit", "mm")
            scale = unit_scale(unit)
            if params.get("layer") is not None:
                item.SetLayer(self.board.GetLayerID(params["layer"]))
            if params.get("width") is not None and hasattr(item, "SetWidth"):
                item.SetWidth(int(float(params["width"]) * scale))
            if params.get("start") and hasattr(item, "SetStart"):
                item.SetStart(self._vec_from_xy(params["start"], scale))
            if params.get("end") and hasattr(item, "SetEnd"):
                item.SetEnd(self._vec_from_xy(params["end"], scale))
            if params.get("center") and hasattr(item, "SetCenter"):
                item.SetCenter(self._vec_from_xy(params["center"], scale))
            if params.get("position") and hasattr(item, "SetPosition"):
                item.SetPosition(self._vec_from_xy(params["position"], scale))
            if params.get("text") is not None and hasattr(item, "SetText"):
                item.SetText(str(params["text"]))
            return {
                "success": True,
                "message": f"Updated graphic {uuid}",
                "graphic": self._graphic_payload(item),
            }
        except Exception as e:
            logger.error(f"Error updating graphic: {str(e)}")
            return {"success": False, "message": "Failed to update graphic", "errorDetails": str(e)}

    @staticmethod
    def _vec_from_xy(data: Dict[str, Any], scale: int):
        import pcbnew

        return pcbnew.VECTOR2I(*point_nm(data, scale))

    def _item_uuid(self, item) -> str:
        for attr in ("m_Uuid", "GetUuid"):
            try:
                value = getattr(item, attr)
                uuid_obj = value() if attr == "GetUuid" and callable(value) else value
                if hasattr(uuid_obj, "AsString"):
                    return uuid_obj.AsString()
                return str(uuid_obj)
            except Exception:
                continue
        return ""

    def _graphic_payload(self, item) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "uuid": self._item_uuid(item),
            "type": type(item).__name__,
        }
        try:
            payload["layer"] = self.board.GetLayerName(item.GetLayer())
        except Exception:
            payload["layer"] = None
        if hasattr(item, "GetShape"):
            try:
                payload["shape"] = str(item.GetShape())
            except Exception:
                pass
        for key, getter in (
            ("start", "GetStart"),
            ("end", "GetEnd"),
            ("center", "GetCenter"),
            ("position", "GetPosition"),
        ):
            if hasattr(item, getter):
                try:
                    p = getattr(item, getter)()
                    payload[key] = {"x": p.x / 1_000_000, "y": p.y / 1_000_000, "unit": "mm"}
                except Exception:
                    pass
        if hasattr(item, "GetText"):
            try:
                payload["text"] = item.GetText()
            except Exception:
                pass
        if hasattr(item, "GetWidth"):
            try:
                payload["width"] = item.GetWidth() / 1_000_000
            except Exception:
                pass
        if hasattr(item, "GetBoundingBox"):
            try:
                bb = item.GetBoundingBox()
                payload["boundingBox"] = {
                    "min_x": bb.GetLeft() / 1_000_000,
                    "min_y": bb.GetTop() / 1_000_000,
                    "max_x": bb.GetRight() / 1_000_000,
                    "max_y": bb.GetBottom() / 1_000_000,
                    "unit": "mm",
                }
            except Exception:
                pass
        return payload

    def add_mounting_hole(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add a mounting hole to the PCB"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            import pcbnew

            (x_nm, y_nm), diameter_nm, pad_diameter_nm, hole = mounting_hole(params)
            plated = hole["plated"]
            module = pcbnew.FOOTPRINT(self.board)
            module.SetReference(
                next_reference({fp.GetReference() for fp in self.board.GetFootprints()})
            )
            module.SetValue(f"MountingHole_{hole['diameter']}mm")
            lib_name, fp_name = hole["footprintLibId"].split(":", 1)
            module.SetFPID(pcbnew.LIB_ID(lib_name, fp_name))

            # Like every footprint in KiCad's MountingHole library, a hole is not
            # a part to buy or place: keep it out of the BOM and the position
            # (pick-and-place) files.
            module.SetAttributes(
                module.GetAttributes()
                | pcbnew.FP_EXCLUDE_FROM_BOM
                | pcbnew.FP_EXCLUDE_FROM_POS_FILES
            )

            # Create the pad for the hole
            pad = pcbnew.PAD(module)
            pad.SetNumber(1)
            pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
            pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH if plated else pcbnew.PAD_ATTRIB_NPTH)
            pad.SetSize(pcbnew.VECTOR2I(pad_diameter_nm, pad_diameter_nm))
            pad.SetDrillSize(pcbnew.VECTOR2I(diameter_nm, diameter_nm))
            pad.SetPosition(pcbnew.VECTOR2I(0, 0))  # Position relative to module

            if not plated:
                # NPTH must not include *.Cu in pad layers. The default LSET
                # for a circular pad is *.Cu + *.Mask; on a NPTH with
                # padDiameter > diameter that produces phantom copper annular
                # rings on every Cu layer, which trip clearance DRC against
                # neighbouring nets.
                mask_only = pcbnew.LSET()
                mask_only.AddLayer(pcbnew.F_Mask)
                mask_only.AddLayer(pcbnew.B_Mask)
                pad.SetLayerSet(mask_only)

            module.Add(pad)

            # Position the mounting hole
            module.SetPosition(pcbnew.VECTOR2I(x_nm, y_nm))

            # Add to board
            self.board.Add(module)

            return {
                "success": True,
                "message": "Added mounting hole",
                "mountingHole": hole,
            }

        except Exception as e:
            logger.error(f"Error adding mounting hole: {str(e)}")
            return {
                "success": False,
                "message": "Failed to add mounting hole",
                "errorDetails": str(e),
            }

    def add_text(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Add text annotation to the PCB"""
        try:
            if not self.board:
                return {
                    "success": False,
                    "message": "No board is loaded",
                    "errorDetails": "Load or create a board first",
                }

            text = params.get("text")
            position = requested_position(params)
            layer = params.get("layer", "F.SilkS")
            size = params.get("size", 1.0)
            thickness = params.get("thickness", 0.15)
            rotation = params.get("rotation", 0)
            mirror = params.get("mirror", False)
            style = params.get("style") or "normal"

            if style not in TEXT_STYLES:
                return {
                    "success": False,
                    "message": f"style must be one of {', '.join(TEXT_STYLES)}, got {style!r}",
                }

            if not text or not position:
                return {
                    "success": False,
                    "message": "Missing parameters",
                    "errorDetails": "text and position (or x and y in mm) are required",
                }

            # Convert to internal units (nanometers)
            scale = (
                1000000
                if position["unit"] == "mm"
                else (25400 if position["unit"] == "mil" else 25400000)
            )  # mm, mil, or inch to nm
            x_nm = int(position["x"] * scale)
            y_nm = int(position["y"] * scale)
            size_nm = int(size * scale)
            thickness_nm = int(thickness * scale)

            # Get layer ID
            layer_id = self.board.GetLayerID(layer)
            if layer_id < 0:
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": f"Layer '{layer}' does not exist",
                }
            if not self.board.IsLayerEnabled(layer_id):
                # GetLayerID knows every layer KiCad supports, In30.Cu included;
                # only the enabled ones exist on this board.
                return {
                    "success": False,
                    "message": "Invalid layer",
                    "errorDetails": f"Layer '{layer}' is not enabled on this board",
                }

            import pcbnew

            # Create text
            pcb_text = pcbnew.PCB_TEXT(self.board)
            pcb_text.SetText(text)
            pcb_text.SetPosition(pcbnew.VECTOR2I(x_nm, y_nm))
            pcb_text.SetLayer(layer_id)
            pcb_text.SetTextSize(pcbnew.VECTOR2I(size_nm, size_nm))
            pcb_text.SetTextThickness(thickness_nm)

            # Set rotation angle - KiCAD 9.0 uses EDA_ANGLE
            try:
                # Try KiCAD 9.0+ API (EDA_ANGLE)
                angle = pcbnew.EDA_ANGLE(rotation, pcbnew.DEGREES_T)
                pcb_text.SetTextAngle(angle)
            except (AttributeError, TypeError):
                # Fall back to older API (decidegrees as integer)
                pcb_text.SetTextAngle(int(rotation * 10))

            pcb_text.SetMirrored(mirror)
            pcb_text.SetBold(style == "bold")
            pcb_text.SetItalic(style == "italic")

            # Add to board
            self.board.Add(pcb_text)

            return {
                "success": True,
                "message": "Added text annotation",
                "text": {
                    "text": text,
                    "position": position,
                    "layer": layer,
                    "size": size,
                    "thickness": thickness,
                    "rotation": rotation,
                    "mirror": mirror,
                    "style": style,
                },
            }

        except Exception as e:
            logger.error(f"Error adding text: {str(e)}")
            return {
                "success": False,
                "message": "Failed to add text",
                "errorDetails": str(e),
            }
