import { describe, it, expect } from "vitest";
import { computePythonPath, WINDOWS_FALLBACK_SITE_PACKAGES } from "../src/python-env.js";

describe("computePythonPath", () => {
  it("leaves PYTHONPATH unset on linux with nothing configured", () => {
    expect(computePythonPath("linux", undefined, undefined)).toBeUndefined();
  });

  it("leaves PYTHONPATH unset on darwin with nothing configured", () => {
    expect(computePythonPath("darwin", undefined, undefined)).toBeUndefined();
  });

  it("uses the env override on linux when set", () => {
    expect(computePythonPath("linux", "/opt/kicad/python", undefined)).toBe("/opt/kicad/python");
  });

  it("falls back to the Windows 9.0 path on win32 with nothing configured", () => {
    expect(computePythonPath("win32", undefined, undefined)).toBe(WINDOWS_FALLBACK_SITE_PACKAGES);
  });

  it("prefers the derived site-packages on win32 over the 9.0 fallback", () => {
    expect(
      computePythonPath("win32", undefined, "C:/Program Files/KiCad/10.0/bin/Lib/site-packages"),
    ).toBe("C:/Program Files/KiCad/10.0/bin/Lib/site-packages");
  });

  it("lets an explicit env override win over the derived path on any platform", () => {
    expect(
      computePythonPath(
        "win32",
        "D:/custom/python",
        "C:/Program Files/KiCad/10.0/bin/Lib/site-packages",
      ),
    ).toBe("D:/custom/python");
    expect(computePythonPath("linux", "/custom/python", "/derived/path")).toBe("/custom/python");
  });
});
