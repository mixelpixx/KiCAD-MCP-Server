import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { KiCADMcpServer } from "../src/server.js";

// validatePrerequisites() checks `python -c "import pcbnew"` before the worker
// starts. With KICAD_BACKEND=ipc that import is never used, so a KiCad install
// without the SWIG bindings must still pass startup validation (#681).
let directory: string | undefined;
const savedBackend = process.env.KICAD_BACKEND;

afterEach(() => {
  if (directory) rmSync(directory, { recursive: true, force: true });
  directory = undefined;
  if (savedBackend === undefined) delete process.env.KICAD_BACKEND;
  else process.env.KICAD_BACKEND = savedBackend;
});

function makeServer(): any {
  directory = mkdtempSync(join(tmpdir(), "kicad-mcp-ipc-startup-"));
  const pythonDir = join(directory, "python");
  mkdirSync(pythonDir);
  mkdirSync(join(directory, "dist"));
  writeFileSync(join(directory, "dist", "index.js"), "");
  const scriptPath = join(pythonDir, "kicad_interface.py");
  writeFileSync(scriptPath, "");
  return new KiCADMcpServer(scriptPath, "error");
}

describe("startup validation with KICAD_BACKEND=ipc", () => {
  it("skips the pcbnew import check when KICAD_BACKEND=ipc", async () => {
    const server = makeServer();
    process.env.KICAD_BACKEND = "ipc";
    // Node cannot run `import pcbnew`, so this only passes if the check is skipped.
    await expect(server.validatePrerequisites(process.execPath)).resolves.toBe(true);
  });

  it("still runs the pcbnew import check for other backends", async () => {
    const server = makeServer();
    delete process.env.KICAD_BACKEND;
    await expect(server.validatePrerequisites(process.execPath)).resolves.toBe(false);
  });
});
