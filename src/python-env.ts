/**
 * PYTHONPATH for the Python worker, kept pure so it is unit-testable (see
 * `command-timeout.ts`).
 */

/** Legacy fallback, Windows only: KiCAD 9.0's bundled site-packages. */
export const WINDOWS_FALLBACK_SITE_PACKAGES =
  "C:/Program Files/KiCad/9.0/lib/python3/dist-packages";

/**
 * Env override, then the site-packages derived from the detected KiCAD
 * python, then the 9.0 fallback on Windows. Undefined elsewhere, so the
 * worker gets no PYTHONPATH.
 */
export function computePythonPath(
  platform: string,
  envPythonPath: string | undefined,
  derivedSitePackages: string | undefined,
): string | undefined {
  if (envPythonPath) return envPythonPath;
  if (derivedSitePackages) return derivedSitePackages;
  return platform === "win32" ? WINDOWS_FALLBACK_SITE_PACKAGES : undefined;
}
