/**
 * Board management tools for KiCAD MCP server
 *
 * These tools handle board setup, layer management, and board properties
 */

import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";
import { logger } from "../logger.js";
import { addZoneToCopperPour } from "./tool-aliases.js";

// Command function type for KiCAD script calls
type CommandFunction = (command: string, params: Record<string, unknown>) => Promise<any>;

/**
 * Register board management tools with the MCP server
 *
 * @param server MCP server instance
 * @param callKicadScript Function to call KiCAD script commands
 */
export function registerBoardTools(server: McpServer, callKicadScript: CommandFunction): void {
  logger.info("Registering board management tools");

  // ------------------------------------------------------
  // Set Board Size Tool
  // ------------------------------------------------------
  server.tool(
    "set_board_size",
    "Set the PCB board dimensions (width and height) in the specified unit.",
    {
      width: z.number().describe("Board width"),
      height: z.number().describe("Board height"),
      unit: z.enum(["mm", "mil", "inch"]).describe("Unit of measurement"),
    },
    async ({ width, height, unit }) => {
      logger.debug(`Setting board size to ${width}x${height} ${unit}`);
      const result = await callKicadScript("set_board_size", {
        width,
        height,
        unit,
      });

      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  // ------------------------------------------------------
  // Board Origin Tools (aux / grid origin)
  // ------------------------------------------------------
  server.tool(
    "set_board_origin",
    "Set the auxiliary (drill/place) origin and/or grid origin of a .kicad_pcb. " +
      "The aux origin is the datum used by export_drill's drillOrigin:'plot' option and " +
      "by pick-and-place / plot exports with useAuxOrigin. When the board is open in KiCad, " +
      "the board in the editor is changed (save it to write the file); otherwise the " +
      ".kicad_pcb file is edited directly.",
    {
      boardPath: z.string().describe("Path to the .kicad_pcb file"),
      type: z
        .enum(["aux", "grid", "both"])
        .optional()
        .describe("Which origin to set (default: aux)"),
      x: z.number().describe("Origin X coordinate"),
      y: z.number().describe("Origin Y coordinate"),
      unit: z.enum(["mm", "mil", "inch"]).optional().describe("Coordinate unit (default: mm)"),
    },
    async (args) => {
      const result = await callKicadScript("set_board_origin", args);
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  server.tool(
    "get_board_origin",
    "Read back the auxiliary (drill/place) origin and grid origin of a .kicad_pcb in mm.",
    {
      boardPath: z.string().describe("Path to the .kicad_pcb file"),
    },
    async (args) => {
      const result = await callKicadScript("get_board_origin", args);
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  // ------------------------------------------------------
  // Add Layer Tool
  // ------------------------------------------------------
  server.tool(
    "add_layer",
    "Enable copper layers in pairs without reducing the copper count. Live IPC requires a default stackup and canonical signal layer names (e.g. In1.Cu). This change cannot be undone. Check Board Setup and use save_project to persist it.",
    {
      name: z
        .string()
        .describe("Canonical layer name for IPC expansion; custom names require file mode"),
      type: z.enum(["copper", "signal"]).describe("Signal copper layer"),
      position: z.enum(["top", "bottom", "inner"]).describe("Layer position"),
      number: z
        .number()
        .int()
        .min(1)
        .max(30)
        .optional()
        .describe("Inner ordinal: 1 = In1.Cu, not the native layer ID"),
    },
    async ({ name, type, position, number }) => {
      logger.debug(`Adding ${type} layer: ${name}`);
      const result = await callKicadScript("add_layer", {
        name,
        type,
        position,
        number,
      });

      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  // ------------------------------------------------------
  // Set Active Layer Tool
  // ------------------------------------------------------
  server.tool(
    "set_active_layer",
    "Set the active layer of the PCB editor in a running KiCad (IPC backend) by name (e.g. F.Cu, B.Cu). Fails without a live KiCad: the active layer is editor state.",
    {
      layer: z.string().describe("Layer name to set as active"),
    },
    async ({ layer }) => {
      logger.debug(`Setting active layer to: ${layer}`);
      const result = await callKicadScript("set_active_layer", { layer });

      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  // ------------------------------------------------------
  // Get Board Info Tool
  // ------------------------------------------------------
  server.tool(
    "get_board_info",
    "Retrieve general information about the current PCB board (dimensions, layer count, DRC status).",
    {},
    async () => {
      logger.debug("Getting board information");
      const result = await callKicadScript("get_board_info", {});

      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  // ------------------------------------------------------
  // Get Layer List Tool
  // ------------------------------------------------------
  server.tool(
    "get_layer_list",
    "Return the list of all layers defined in the current PCB board.",
    {},
    async () => {
      logger.debug("Getting layer list");
      const result = await callKicadScript("get_layer_list", {});

      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  server.tool(
    "get_stackup",
    "Read the stackup from the board open in KiCad, including unsaved changes, or from the saved board file otherwise. Returns each copper, dielectric, mask, and silk entry with its thickness in millimetres. A thickness the stackup editor has locked is returned as thicknessMm plus thicknessLocked. Layer names are the names stored on the board, so a renamed layer such as 'Top Side' is returned beside the canonical F.Cu name. Pass expected to compare those rows with a recipe in the same call; thicknessToleranceMm defaults to 0.001 mm and epsilonTolerance defaults to 0.01.",
    {
      expected: z
        .array(
          z.object({
            index: z.number().int().nonnegative().optional().describe("Row index from get_stackup"),
            layer: z
              .string()
              .optional()
              .describe("Canonical name such as F.Cu, or the name stored on the board"),
            type: z
              .enum([
                "copper",
                "dielectric",
                "soldermask",
                "solderpaste",
                "silkscreen",
                "undefined",
              ])
              .optional()
              .describe("Expected row type"),
            thicknessMm: z.number().optional().describe("Expected thickness in millimetres"),
            epsilonR: z.number().optional().describe("Expected relative permittivity"),
          }),
        )
        .min(1)
        .optional()
        .describe("Rows to compare. Each row needs index or layer. Omit to only read the stackup"),
      thicknessToleranceMm: z
        .number()
        .nonnegative()
        .optional()
        .describe("Allowed thickness difference in millimetres. Default 0.001"),
      epsilonTolerance: z
        .number()
        .nonnegative()
        .optional()
        .describe("Allowed relative-permittivity difference. Default 0.01"),
    },
    async (args) => {
      logger.debug("Reading board stackup");
      const result = await callKicadScript("get_stackup", args);
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result, null, 2),
          },
        ],
      };
    },
  );

  server.tool(
    "set_stackup_layer",
    "Set the thickness of one stackup row in the board file, and for a dielectric its material, relative permittivity, and loss tangent. Identify the row by index from get_stackup or by a layer name such as F.Cu or the name stored on the board. Only the fields you pass are changed. sublayer selects a dielectric piece and defaults to 0.",
    {
      index: z.number().int().nonnegative().optional().describe("Row index from get_stackup"),
      layer: z
        .string()
        .optional()
        .describe("Canonical name such as F.Cu, or the name stored on the board"),
      sublayer: z
        .number()
        .int()
        .nonnegative()
        .optional()
        .describe("Dielectric sublayer. Defaults to 0"),
      thicknessMm: z
        .number()
        .positive()
        .optional()
        .describe("Thickness of this sublayer in millimetres"),
      epsilonR: z
        .number()
        .positive()
        .optional()
        .describe("Relative permittivity. Dielectric rows only"),
      lossTangent: z
        .number()
        .nonnegative()
        .optional()
        .describe("Loss tangent. Dielectric rows only"),
      material: z.string().optional().describe("Material name. Dielectric rows only"),
    },
    async (args) => {
      logger.debug("Writing one stackup row");
      const result = await callKicadScript("set_stackup_layer", args);
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result, null, 2),
          },
        ],
      };
    },
  );

  // ------------------------------------------------------
  // Add Board Outline Tool
  // ------------------------------------------------------
  server.tool(
    "add_board_outline",
    "Draw the PCB board outline (Edge.Cuts layer) as a rectangle, rounded rectangle, circle or polygon.",
    {
      shape: z
        .enum(["rectangle", "circle", "polygon", "rounded_rectangle"])
        .describe("Shape of the outline"),
      params: z
        .object({
          // For rectangle / rounded_rectangle
          width: z.number().optional().describe("Width of rectangle"),
          height: z.number().optional().describe("Height of rectangle"),
          cornerRadius: z.number().optional().describe("Corner radius for rounded_rectangle (mm)"),
          // For circle
          radius: z.number().optional().describe("Radius of circle"),
          // For polygon
          points: z
            .array(
              z.object({
                x: z.number().describe("X coordinate"),
                y: z.number().describe("Y coordinate"),
              }),
            )
            .optional()
            .describe("Points of polygon"),
          // Position: top-left corner for rectangles/rounded_rectangle, center for circle
          x: z.number().describe("X coordinate of top-left corner for rectangles (default: 0)"),
          y: z.number().describe("Y coordinate of top-left corner for rectangles (default: 0)"),
          unit: z.enum(["mm", "mil", "inch"]).describe("Unit of measurement"),
        })
        .describe("Parameters for the outline shape"),
    },
    async ({ shape, params }) => {
      logger.debug(`Adding ${shape} board outline`);
      // Pass x/y as-is to Python; outline.py treats them as top-left corner
      // and computes the center internally (center = x + width/2, y + height/2).
      const result = await callKicadScript("add_board_outline", {
        shape,
        ...params,
      });

      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  server.tool(
    "clear_board_outline",
    "Delete all Edge.Cuts graphics from the current PCB board.",
    {},
    async () => {
      logger.debug("Clearing board outline");
      const result = await callKicadScript("clear_board_outline", {});
      return { content: [{ type: "text", text: JSON.stringify(result) }] };
    },
  );

  server.tool(
    "replace_board_outline",
    "Replace the current Edge.Cuts board outline with a rectangle, rounded rectangle, circle or polygon.",
    {
      shape: z.enum(["rectangle", "circle", "polygon", "rounded_rectangle"]),
      params: z.object({
        width: z.number().optional(),
        height: z.number().optional(),
        cornerRadius: z.number().optional(),
        radius: z.number().optional(),
        points: z.array(z.object({ x: z.number(), y: z.number() })).optional(),
        x: z.number().optional(),
        y: z.number().optional(),
        centerX: z.number().optional(),
        centerY: z.number().optional(),
        unit: z.enum(["mm", "mil", "inch"]).optional(),
      }),
    },
    async ({ shape, params }) => {
      logger.debug(`Replacing board outline with ${shape}`);
      const result = await callKicadScript("replace_board_outline", { shape, ...params });
      return { content: [{ type: "text", text: JSON.stringify(result) }] };
    },
  );

  server.tool(
    "list_graphics",
    "List PCB graphic/drawing items such as gr_line, gr_arc, gr_rect, gr_text and dimensions.",
    {
      layer: z.string().optional().describe("Optional layer filter, e.g. Edge.Cuts or F.SilkS"),
    },
    async ({ layer }) => {
      const result = await callKicadScript("list_graphics", { layer });
      return { content: [{ type: "text", text: JSON.stringify(result) }] };
    },
  );

  server.tool(
    "delete_graphic",
    "Delete a PCB graphic/drawing item by UUID.",
    {
      uuid: z.string().describe("KiCad UUID of the graphic item"),
    },
    async ({ uuid }) => {
      const result = await callKicadScript("delete_graphic", { uuid });
      return { content: [{ type: "text", text: JSON.stringify(result) }] };
    },
  );

  server.tool(
    "update_graphic",
    "Update common properties of a PCB graphic/drawing item by UUID.",
    {
      uuid: z.string(),
      layer: z.string().optional(),
      width: z.number().optional(),
      unit: z.enum(["mm", "mil", "inch"]).optional(),
      start: z.object({ x: z.number(), y: z.number() }).optional(),
      end: z.object({ x: z.number(), y: z.number() }).optional(),
      center: z.object({ x: z.number(), y: z.number() }).optional(),
      position: z.object({ x: z.number(), y: z.number() }).optional(),
      text: z.string().optional(),
    },
    async (args) => {
      const result = await callKicadScript("update_graphic", args);
      return { content: [{ type: "text", text: JSON.stringify(result) }] };
    },
  );

  // ------------------------------------------------------
  // Add Mounting Hole Tool
  // ------------------------------------------------------
  server.tool(
    "add_mounting_hole",
    "Place a mounting hole (NPTH or PTH) at the specified position on the PCB.",
    {
      position: z
        .object({
          x: z.number().describe("X coordinate"),
          y: z.number().describe("Y coordinate"),
          unit: z.enum(["mm", "mil", "inch"]).describe("Unit of measurement"),
        })
        .describe("Position of the mounting hole"),
      diameter: z.number().describe("Diameter of the hole in mm"),
      padDiameter: z.number().optional().describe("Optional pad diameter in mm"),
      plated: z.boolean().optional().describe("Use a plated through hole (default false)"),
      footprintLibId: z.string().optional().describe("Footprint library:name"),
    },
    async ({ position, diameter, padDiameter, plated, footprintLibId }) => {
      logger.debug(`Adding mounting hole at (${position.x},${position.y}) ${position.unit}`);
      const result = await callKicadScript("add_mounting_hole", {
        position,
        diameter,
        padDiameter,
        plated,
        footprintLibId,
      });

      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  // ------------------------------------------------------
  // Add Text Tool
  // ------------------------------------------------------
  server.tool(
    "add_board_text",
    "Add a text label to a PCB layer (e.g. silkscreen, fab, courtyard).",
    {
      text: z.string().describe("Text content"),
      position: z
        .object({
          x: z.number().describe("X coordinate"),
          y: z.number().describe("Y coordinate"),
          unit: z.enum(["mm", "mil", "inch"]).describe("Unit of measurement"),
        })
        .describe("Position of the text"),
      layer: z.string().describe("Layer to place the text on"),
      size: z.number().positive().describe("Text width and height in position units"),
      thickness: z.number().positive().optional().describe("Stroke width in position units"),
      mirror: z.boolean().optional().describe("Mirror the text"),
      rotation: z.number().optional().describe("Rotation angle in degrees"),
      style: z.enum(["normal", "italic", "bold"]).optional().describe("Text style"),
    },
    async ({ text, position, layer, size, thickness, rotation, style, mirror }) => {
      logger.debug(`Adding text "${text}" at (${position.x},${position.y}) ${position.unit}`);
      const result = await callKicadScript("add_board_text", {
        text,
        position,
        layer,
        size,
        thickness,
        rotation,
        style,
        mirror,
      });

      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  // ------------------------------------------------------
  // Add Zone Tool
  // ------------------------------------------------------
  server.tool(
    "add_zone",
    "Create a copper fill zone (pour) on a PCB layer for a specified net.",
    {
      layer: z.string().describe("Layer for the zone"),
      net: z.string().describe("Net name for the zone"),
      points: z
        .array(
          z.object({
            x: z.number().describe("X coordinate"),
            y: z.number().describe("Y coordinate"),
          }),
        )
        .describe("Points defining the zone outline"),
      unit: z.enum(["mm", "mil", "inch"]).describe("Unit of measurement"),
      clearance: z.number().optional().describe("Clearance value"),
      minWidth: z.number().optional().describe("Minimum width"),
      padConnection: z
        .enum(["thermal", "solid", "none"])
        .optional()
        .describe("Pad connection type"),
    },
    async ({ layer, net, points, unit, clearance, minWidth, padConnection }) => {
      logger.debug(`Adding zone on layer ${layer} for net ${net}`);
      // The Python side has no add_zone command: a zone is a copper pour, so
      // run add_copper_pour, which also brings its IPC path and auto-save.
      const result = await callKicadScript(
        "add_copper_pour",
        addZoneToCopperPour({
          layer,
          net,
          points,
          unit,
          clearance,
          minWidth,
          padConnection,
        }),
      );

      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  // ------------------------------------------------------
  // Copper-fill keepout tool
  // ------------------------------------------------------
  server.tool(
    "add_copper_keepout",
    "Add a live KiCad rule area that excludes copper zone fill on the selected enabled copper layers. " +
      "Tracks, vias, pads and footprints remain allowed. Requires an open PCB editor; save the board separately.",
    {
      boardPath: z.string().min(1).describe("Exact .kicad_pcb path open in the PCB editor"),
      name: z.string().min(1).describe("Name shown for the rule area"),
      layers: z
        .array(z.string())
        .min(1)
        .describe("Exact enabled copper layers, for example F.Cu, In1.Cu, B.Cu"),
      points: z
        .array(z.object({ x: z.number().finite(), y: z.number().finite() }))
        .min(3)
        .describe("Simple polygon vertices in millimetres, without a repeated closing vertex"),
    },
    async ({ boardPath, name, layers, points }) => {
      const result = await callKicadScript("add_copper_keepout", {
        boardPath,
        name,
        layers,
        points,
      });
      return { content: [{ type: "text", text: JSON.stringify(result) }] };
    },
  );

  // ------------------------------------------------------
  // Get Board Extents Tool
  // ------------------------------------------------------
  server.tool(
    "get_board_extents",
    "Return the bounding box (min/max X and Y) of all objects on the current PCB board.",
    {
      unit: z.enum(["mm", "mil", "inch"]).optional().describe("Unit of measurement for the result"),
    },
    async ({ unit }) => {
      logger.debug("Getting board extents");
      const result = await callKicadScript("get_board_extents", { unit });

      return {
        content: [
          {
            type: "text",
            text: JSON.stringify(result),
          },
        ],
      };
    },
  );

  // ------------------------------------------------------
  // Get Board 2D View Tool
  // ------------------------------------------------------
  server.tool(
    "get_board_2d_view",
    [
      "Render a 2D image of the PCB using kicad-cli. Returns PNG, JPG, or SVG.",
      'Use layers to filter — e.g. ["F.Cu","B.Cu","Edge.Cuts"] for copper + outline only.',
      "Use responseMode to choose delivery:",
      '  "inline" (default) — PNG/JPG rendered as an image visible to Claude; SVG returned as text.',
      '  "file" — image written next to the .kicad_pcb as <board>_2d_view.<ext>; filePath is returned.',
      "Use file mode for large boards to avoid MCP message-size limits.",
    ].join(" "),
    {
      pcbPath: z
        .string()
        .optional()
        .describe(
          "Absolute path to the .kicad_pcb file. Falls back to the currently loaded board if omitted.",
        ),
      layers: z
        .array(z.string())
        .optional()
        .describe('Layer names to include, e.g. ["F.Cu","B.Cu","Edge.Cuts"]. Omit for all layers.'),
      width: z.number().optional().describe("Output image width in pixels (default: 1600)"),
      height: z.number().optional().describe("Output image height in pixels (default: 1200)"),
      format: z.enum(["png", "jpg", "svg"]).optional().describe("Output format (default: png)"),
      responseMode: z
        .enum(["inline", "file"])
        .optional()
        .describe(
          '"inline" (default): image returned directly; "file": written to disk, filePath returned',
        ),
    },
    async ({ pcbPath, layers, width, height, format, responseMode }) => {
      logger.debug("Getting 2D board view");
      const result = await callKicadScript("get_board_2d_view", {
        pcbPath,
        layers,
        width,
        height,
        format,
        responseMode,
      });

      if (result.success) {
        // file mode — just return the path as text
        if (responseMode === "file" || result.filePath) {
          return {
            content: [{ type: "text" as const, text: result.message || result.filePath }],
          };
        }
        // inline svg (or fallback svg) — return as text, prepend any notice
        if (result.format === "svg") {
          const parts: { type: "text"; text: string }[] = [];
          if (result.message) parts.push({ type: "text" as const, text: result.message });
          parts.push({
            type: "text" as const,
            text: Buffer.from(result.imageData, "base64").toString("utf-8"),
          });
          return { content: parts };
        }
        // inline png/jpg — return as renderable image
        return {
          content: [
            {
              type: "image" as const,
              data: result.imageData,
              mimeType: result.format === "jpg" ? "image/jpeg" : "image/png",
            },
          ],
        };
      }
      return {
        content: [
          {
            type: "text" as const,
            text: `Failed to get board view: ${result.message || result.errorDetails || "Unknown error"}`,
          },
        ],
        isError: true,
      };
    },
  );

  logger.info("Board management tools registered");

  // Import SVG logo onto PCB layer (silkscreen)
  server.tool(
    "import_svg_logo",
    "Imports an SVG file as filled graphic polygons onto a KiCAD PCB layer (default F.SilkS / front silkscreen). Curves are linearised automatically. Ideal for placing a company or project logo on the board.",
    {
      pcbPath: z.string().describe("Path to the .kicad_pcb file"),
      svgPath: z.string().describe("Path to the SVG logo file"),
      x: z.number().describe("X position of the logo top-left corner in mm"),
      y: z.number().describe("Y position of the logo top-left corner in mm"),
      width: z
        .number()
        .describe("Target width of the logo in mm (height is scaled to preserve aspect ratio)"),
      layer: z
        .string()
        .optional()
        .describe("PCB layer name, e.g. F.SilkS or B.SilkS (default: F.SilkS)"),
      strokeWidth: z
        .number()
        .optional()
        .describe("Outline stroke width in mm (0 = no outline, default 0)"),
      filled: z.boolean().optional().describe("Fill polygons with solid colour (default true)"),
    },
    async (args: {
      pcbPath: string;
      svgPath: string;
      x: number;
      y: number;
      width: number;
      layer?: string;
      strokeWidth?: number;
      filled?: boolean;
    }) => {
      const result = await callKicadScript("import_svg_logo", args);
      if (result.success) {
        return {
          content: [
            {
              type: "text",
              text: [
                result.message,
                `Polygons: ${result.polygon_count}`,
                `Size: ${result.logo_width_mm?.toFixed(2)} × ${result.logo_height_mm?.toFixed(2)} mm`,
                `Layer: ${result.layer}`,
              ].join("\n"),
            },
          ],
        };
      } else {
        return {
          content: [
            { type: "text", text: `SVG import failed: ${result.message || "Unknown error"}` },
          ],
        };
      }
    },
  );
}
