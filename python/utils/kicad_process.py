"""
KiCAD Process Management Utilities

Detects if KiCAD is running and provides auto-launch functionality.
"""

import ctypes
import logging
import os
import platform
import re
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from typing import List, Optional

from utils.subprocess_flags import windows_no_console_flags

logger = logging.getLogger(__name__)


class KiCADProcessManager:
    """Manages KiCAD process detection and launching"""

    @staticmethod
    def _windows_list_processes(*, strict: bool = False) -> List[dict]:
        """List running processes on Windows using Toolhelp API."""
        processes: List[dict] = []
        try:
            TH32CS_SNAPPROCESS = 0x00000002
            try:
                ulong_ptr = wintypes.ULONG_PTR  # type: ignore[attr-defined]
            except AttributeError:
                ulong_ptr = (
                    ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
                )

            class PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ulong_ptr),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * wintypes.MAX_PATH),
                ]

            CreateToolhelp32Snapshot = ctypes.windll.kernel32.CreateToolhelp32Snapshot
            Process32FirstW = ctypes.windll.kernel32.Process32FirstW
            Process32NextW = ctypes.windll.kernel32.Process32NextW
            CloseHandle = ctypes.windll.kernel32.CloseHandle

            snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if snapshot == wintypes.HANDLE(-1).value:
                return processes

            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)

            if Process32FirstW(snapshot, ctypes.byref(entry)):
                while True:
                    processes.append(
                        {
                            "pid": str(entry.th32ProcessID),
                            "name": entry.szExeFile,
                            "command": entry.szExeFile,
                        }
                    )
                    if not Process32NextW(snapshot, ctypes.byref(entry)):
                        if (
                            strict and ctypes.windll.kernel32.GetLastError() != 18
                        ):  # ERROR_NO_MORE_FILES
                            processes.clear()
                        break

            CloseHandle(snapshot)
        except Exception as e:
            logger.error(f"Error listing Windows processes: {e}")
            if strict:
                return []

        return processes

    @staticmethod
    def is_running(*, assume_running_on_error: bool = False) -> bool:
        """
        Check if KiCAD is currently running

        Returns:
            True if KiCAD process found. File writers can treat failed probes as busy.
        """
        system = platform.system()

        try:
            if system == "Linux":
                # Check for actual pcbnew/kicad binaries (not python scripts)
                # Use exact process name matching to avoid matching our own kicad_interface.py
                result = subprocess.run(
                    ["pgrep", "-x", "pcbnew|kicad"],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    creationflags=windows_no_console_flags(),
                )
                if result.returncode == 0:
                    return True
                if assume_running_on_error and result.returncode != 1:
                    return True
                # Also check with -f for full path matching, but exclude our script
                result = subprocess.run(
                    ["pgrep", "-f", "/pcbnew|/kicad"],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    creationflags=windows_no_console_flags(),
                )
                # Double-check it's not our own process
                if assume_running_on_error and result.returncode not in (0, 1):
                    return True
                if result.returncode == 0:
                    pids = result.stdout.strip().split("\n")
                    for pid in pids:
                        try:
                            cmdline = subprocess.run(
                                ["ps", "-p", pid, "-o", "command="],
                                capture_output=True,
                                text=True,
                                stdin=subprocess.DEVNULL,
                                creationflags=windows_no_console_flags(),
                            )
                            if assume_running_on_error and cmdline.returncode != 0:
                                return True
                            if "kicad_interface.py" not in cmdline.stdout:
                                return True
                        except Exception:
                            if assume_running_on_error:
                                return True
                return False

            elif system == "Darwin":  # macOS
                # Match the GUI binaries by exact process name. This server runs on
                # KiCad's bundled Python inside KiCad.app, so a full-command-line
                # match on "KiCad" would always find the server itself.
                result = subprocess.run(
                    ["pgrep", "-x", "kicad|pcbnew|eeschema"],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    creationflags=windows_no_console_flags(),
                )
                return result.returncode != 1 if assume_running_on_error else result.returncode == 0

            elif system == "Windows":
                if assume_running_on_error:
                    processes = KiCADProcessManager._windows_list_processes(strict=True)
                    return not processes or any(
                        p["name"].lower() in {"kicad.exe", "pcbnew.exe", "eeschema.exe"}
                        for p in processes
                    )
                return bool(KiCADProcessManager.get_running_pids())

            else:
                logger.warning(f"Process detection not implemented for {system}")
                return assume_running_on_error

        except Exception as e:
            logger.error(f"Error checking if KiCAD is running: {e}")
            return assume_running_on_error

    @staticmethod
    def get_running_pids() -> set[int]:
        """Return PIDs of running KiCad GUI processes (Windows only)."""
        if platform.system() != "Windows":
            return set()
        names = {"kicad.exe", "pcbnew.exe", "eeschema.exe"}
        pids: set[int] = set()
        for proc in KiCADProcessManager._windows_list_processes():
            if (proc.get("name") or "").lower() not in names:
                continue
            try:
                pids.add(int(proc["pid"]))
            except (TypeError, ValueError):
                pass
        return pids

    @staticmethod
    def get_executable_path() -> Optional[Path]:
        """
        Get path to KiCAD executable

        Returns:
            Path to pcbnew/kicad executable, or None if not found
        """
        system = platform.system()

        # Try to find executable in PATH first
        for cmd in ["pcbnew", "kicad"]:
            result = subprocess.run(
                ["which", cmd] if system != "Windows" else ["where", cmd],
                capture_output=True,
                text=True,
                encoding="mbcs" if system == "Windows" else None,
                errors="ignore" if system == "Windows" else None,
                timeout=5 if system == "Windows" else None,
                stdin=subprocess.DEVNULL,
                creationflags=windows_no_console_flags(),
            )
            if result.returncode == 0:
                exe_path = result.stdout.strip().split("\n")[0]
                logger.info(f"Found KiCAD executable: {exe_path}")
                return Path(exe_path)

        # Platform-specific default paths
        if system == "Linux":
            candidates = [
                Path("/usr/bin/pcbnew"),
                Path("/usr/local/bin/pcbnew"),
                Path("/usr/bin/kicad"),
            ]
        elif system == "Darwin":  # macOS
            # Every installed bundle (DMG layout, /Applications/KiCad.app,
            # ~/Applications variants — #543), then the standalone pcbnew app.
            from utils.kicad_roots import macos_kicad_apps

            candidates = [app / "Contents" / "MacOS" / "kicad" for app in macos_kicad_apps()]
            candidates.append(Path("/Applications/KiCad/pcbnew.app/Contents/MacOS/pcbnew"))
        elif system == "Windows":
            from utils.kicad_roots import kicad_install_roots

            # Every discovered install root first, newest version first: the
            # registry, Program Files and custom roots such as C:\KiCad\<ver>
            # (#286). The fixed locations stay as a last resort.
            candidates = [root / "bin" / "pcbnew.exe" for root in kicad_install_roots()]
            candidates += [
                Path("C:/Program Files/KiCad/10.0/bin/pcbnew.exe"),
                Path("C:/Program Files/KiCad/9.0/bin/pcbnew.exe"),
                Path("C:/Program Files/KiCad/8.0/bin/pcbnew.exe"),
                Path("C:/Program Files (x86)/KiCad/10.0/bin/pcbnew.exe"),
                Path("C:/Program Files (x86)/KiCad/9.0/bin/pcbnew.exe"),
            ]
        else:
            candidates = []

        for path in candidates:
            if path.exists():
                logger.info(f"Found KiCAD executable: {path}")
                return path

        logger.warning("Could not find KiCAD executable")
        return None

    @staticmethod
    def launch(project_path: Optional[Path] = None, wait_for_start: bool = True) -> bool:
        """
        Launch KiCAD PCB Editor

        Args:
            project_path: Optional path to .kicad_pcb file to open
            wait_for_start: Wait for process to start before returning

        Returns:
            True if launch successful, False otherwise
        """
        try:
            # Check if already running
            if KiCADProcessManager.is_running():
                logger.info("KiCAD is already running")
                return True

            # Find executable
            exe_path = KiCADProcessManager.get_executable_path()
            if not exe_path:
                logger.error("Cannot launch KiCAD: executable not found")
                return False

            # Build command
            cmd = [str(exe_path)]
            if project_path:
                cmd.append(str(project_path))

            logger.info(f"Launching KiCAD: {' '.join(cmd)}")

            # Launch process in background
            system = platform.system()
            if system == "Windows":
                # Windows: Use CREATE_NEW_PROCESS_GROUP to detach
                subprocess.Popen(
                    cmd,
                    creationflags=windows_no_console_flags(subprocess.CREATE_NEW_PROCESS_GROUP),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                )
            else:
                # Unix: Use nohup or start in background
                subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    stdin=subprocess.DEVNULL,
                    creationflags=windows_no_console_flags(),
                )

            # Wait for process to start
            if wait_for_start:
                logger.info("Waiting for KiCAD to start...")
                for i in range(10):  # Wait up to 5 seconds
                    time.sleep(0.5)
                    if KiCADProcessManager.is_running():
                        logger.info("✓ KiCAD started successfully")
                        return True

                logger.warning("KiCAD process not detected after launch")
                # Return True anyway, it might be starting
                return True

            return True

        except Exception as e:
            logger.error(f"Error launching KiCAD: {e}")
            return False

    @staticmethod
    def get_process_info() -> List[dict]:
        """
        Get information about running KiCAD processes

        Returns:
            List of process info dicts with pid, name, and command
        """
        system = platform.system()
        processes = []

        try:
            if system in ["Linux", "Darwin"]:
                # Go by the program, not the whole command line: kicad-cli, editors
                # and MCP servers can have a KiCad path in theirs.
                names = {"kicad", "pcbnew", "eeschema"}
                result = subprocess.run(
                    ["ps", "axww", "-o", "pid=", "-o", "stat=", "-o", "ucomm=", "-o", "args="],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    creationflags=windows_no_console_flags(),
                )
                for line in result.stdout.split("\n"):
                    parts = line.split(None, 3)
                    # Z: already exited, only waiting for its parent
                    if len(parts) < 4 or parts[1].startswith("Z"):
                        continue
                    pid, _, ucomm, command = parts
                    # Only ucomm: a path in args can contain spaces. Nix and Guix can
                    # rename a binary to .kicad-wrapped or .kicad-real.
                    if re.sub(r"\.(\w+)-(real|wrap\w*)", r"\1", ucomm) in names:
                        program = command.split()[0]
                        processes.append({"pid": pid, "name": program, "command": command})

            elif system == "Windows":
                for proc in KiCADProcessManager._windows_list_processes():
                    name = (proc.get("name") or "").lower()
                    if "pcbnew" in name or "kicad" in name:
                        processes.append(proc)

        except Exception as e:
            logger.error(f"Error getting process info: {e}")

        return processes


def check_and_launch_kicad(project_path: Optional[Path] = None, auto_launch: bool = True) -> dict:
    """
    Check if KiCAD is running and optionally launch it

    Args:
        project_path: Optional path to .kicad_pcb file to open
        auto_launch: If True, launch KiCAD if not running

    Returns:
        Dict with status information
    """
    manager = KiCADProcessManager()

    is_running = manager.is_running()

    if is_running:
        processes = manager.get_process_info()
        return {
            "running": True,
            "launched": False,
            "processes": processes,
            "message": "KiCAD is already running",
        }

    if not auto_launch:
        return {
            "running": False,
            "launched": False,
            "processes": [],
            "message": "KiCAD is not running (auto-launch disabled)",
        }

    # Try to launch
    logger.info("KiCAD not detected, attempting to launch...")
    success = manager.launch(project_path)

    return {
        "running": success,
        "launched": success,
        "processes": manager.get_process_info() if success else [],
        "message": "KiCAD launched successfully" if success else "Failed to launch KiCAD",
        "project": str(project_path) if project_path else None,
    }
