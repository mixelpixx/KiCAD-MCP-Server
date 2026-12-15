import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";

export function registerEagleTools(server: McpServer, callKicadScript: Function) {
  server.tool(
    "import_eagle_project",
    "Import an Eagle project (.brd + .sch) and convert it to a KiCad project. " +
      "Converts the PCB layout via kicad-cli and translates the schematic from Eagle XML to KiCad S-expression format, " +
      "then links the board to the schematic (footprint links, schematic net names, Eagle design rules) " +
      "so DRC schematic parity and Update PCB from Schematic work.",
    {
      board_file: z.string().describe("Absolute path to the Eagle .brd board file"),
      schematic_file: z
        .string()
        .optional()
        .describe(
          "Absolute path to the Eagle .sch schematic file (auto-detected from .brd path if omitted)",
        ),
      output_dir: z
        .string()
        .optional()
        .describe(
          "Output directory for the KiCad project (defaults to a subdirectory next to the .brd file)",
        ),
      project_name: z
        .string()
        .optional()
        .describe("KiCad project name (defaults to the .brd filename without extension)"),
      link_board: z
        .boolean()
        .optional()
        .describe(
          "Link the imported board to the schematic: footprint paths and library, schematic net names, " +
            "Eagle design rules, board placed on the drawing sheet (default true)",
        ),
    },
    async (args: {
      board_file: string;
      schematic_file?: string;
      output_dir?: string;
      project_name?: string;
      link_board?: boolean;
    }) => {
      const result = await callKicadScript("import_eagle_project", args);
      return {
        content: [
          {
            type: "text" as const,
            text: JSON.stringify(result, null, 2),
          },
        ],
      };
    },
  );
}
