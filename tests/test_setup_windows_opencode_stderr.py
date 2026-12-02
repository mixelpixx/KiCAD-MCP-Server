"""setup-windows-opencode.ps1 must not stop on a Python check's stderr (#600).

The script runs with ``$ErrorActionPreference = 'Stop'``. In Windows
PowerShell 5.1, ``& python ... 2>&1`` wraps every stderr line in an error
record, and under ``Stop`` the first one ends the script. The IPC connection
test is expected to fail (and print a traceback) when KiCad is closed, so
setup stopped there instead of reaching the branch that turns it into a
warning. The Python checks now go through ``Invoke-NativeCapture``, which
runs the call with ``Continue`` and hands back plain text.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "setup-windows-opencode.ps1"

# A Python check that prints its marker, then a traceback on stderr, then fails.
FAILING_CHECK = (
    "import sys; print('SUCCESS:10.0-test'); "
    "sys.stderr.write('Traceback (most recent call last):' + chr(10)); sys.exit(3)"
)

HARNESS = r"""
Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:SETUP_SCRIPT, [ref]$null, [ref]$null)
$fn = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-NativeCapture' }, $true) | Select-Object -First 1
if (-not $fn) { Write-Output 'NO-FUNCTION'; exit 2 }
. ([scriptblock]::Create($fn.Extent.Text))
$r = Invoke-NativeCapture -FilePath $env:CHECK_PYTHON -ArgumentList @('-c', $env:CHECK_CODE)
Write-Output "EXIT=$($r.ExitCode)"
Write-Output "STDOUT=$($r.Stdout -join '|')"
Write-Output "MATCH=$($r.Output -match 'SUCCESS:(.+)')"
Write-Output "TRACEBACK=$($r.Output -match 'Traceback')"
Write-Output "EAP=$ErrorActionPreference"
Write-Output 'REACHED'
"""


def _windows_powershell():
    if sys.platform != "win32":
        return None
    return shutil.which("powershell.exe")


@pytest.mark.unit
@pytest.mark.skipif(_windows_powershell() is None, reason="needs Windows PowerShell 5.1")
def test_python_stderr_does_not_stop_the_script(tmp_path):
    harness = tmp_path / "harness.ps1"
    harness.write_text(HARNESS, encoding="utf-8")
    env = dict(
        os.environ,
        SETUP_SCRIPT=str(SCRIPT),
        CHECK_PYTHON=sys.executable,
        CHECK_CODE=FAILING_CHECK,
    )
    result = subprocess.run(
        [
            _windows_powershell(),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(harness),
        ],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )
    out = result.stdout
    assert "NativeCommandError" not in result.stdout + result.stderr
    assert "REACHED" in out, result.stdout + result.stderr
    assert "EXIT=3" in out
    # stdout alone, without the stderr line, for callers that read a value.
    assert "STDOUT=SUCCESS:10.0-test" in out
    assert "MATCH=True" in out
    assert "TRACEBACK=True" in out
    # The caller's 'Stop' is unchanged after the call.
    assert "EAP=Stop" in out


@pytest.mark.unit
def test_no_python_check_redirects_stderr_directly():
    """Every Python call that captured ``2>&1`` goes through the helper."""
    source = SCRIPT.read_text(encoding="utf-8")
    direct = [
        line.strip()
        for line in source.splitlines()
        if re.search(r"&\s*\$kicad\.PythonExe\b.*2>&1", line)
    ]
    assert direct == []
    assert source.count("Invoke-NativeCapture -FilePath $kicad.PythonExe") == 5
