import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { KiCADMcpServer } from "../src/server.js";

// The server usually starts in the user's project folder. The startup check runs
// `python -c "import pcbnew"`, and with -c Python looks in that folder first, so
// a pcbnew.py inside a project was run instead of KiCad's module.
const python = ["python3", "python"].find((name) => spawnSync(name, ["--version"]).status === 0);
const startedIn = process.cwd();
let directory: string | undefined;

afterEach(() => {
  process.chdir(startedIn);
  vi.unstubAllEnvs();
  if (directory) rmSync(directory, { recursive: true, force: true });
  directory = undefined;
});

describe.skipIf(!python)("startup check in a project that holds a pcbnew.py", () => {
  it("imports the installed pcbnew and leaves the project's file alone", async () => {
    directory = mkdtempSync(join(tmpdir(), "kicad-mcp-project-pcbnew-"));
    for (const name of ["python", "dist", "installed", "project"]) mkdirSync(join(directory, name));
    const scriptPath = join(directory, "python", "kicad_interface.py");
    writeFileSync(scriptPath, "");
    writeFileSync(join(directory, "dist", "index.js"), "");
    writeFileSync(join(directory, "installed", "pcbnew.py"), "");
    writeFileSync(join(directory, "project", "pcbnew.py"), 'open("ran", "w").close()\n');
    vi.stubEnv("PYTHONPATH", join(directory, "installed"));
    vi.stubEnv("KICAD_BACKEND", "swig");
    process.chdir(join(directory, "project"));

    const server = new KiCADMcpServer(scriptPath, "error") as any;

    await expect(server.validatePrerequisites(python)).resolves.toBe(true);
    expect(existsSync(join(directory, "project", "ran"))).toBe(false);
  });
});
