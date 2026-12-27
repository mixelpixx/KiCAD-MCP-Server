"""
Tests for platform_helper utility

These are unit tests that work on all platforms.
"""

import os
import platform
import sys
from pathlib import Path

import pytest

# Add parent directory to path to import utils
sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from utils.platform_helper import PlatformHelper, detect_platform


class TestPlatformDetection:
    """Test platform detection functions"""

    def test_exactly_one_platform_detected(self):
        """Ensure exactly one platform is detected"""
        platforms = [
            PlatformHelper.is_windows(),
            PlatformHelper.is_linux(),
            PlatformHelper.is_macos(),
        ]
        assert sum(platforms) == 1, "Exactly one platform should be detected"

    def test_platform_name_is_valid(self):
        """Test platform name is human-readable"""
        name = PlatformHelper.get_platform_name()
        assert name in ["Windows", "Linux", "macOS"], f"Unknown platform: {name}"

    def test_platform_name_matches_detection(self):
        """Ensure platform name matches detection functions"""
        name = PlatformHelper.get_platform_name()
        if name == "Windows":
            assert PlatformHelper.is_windows()
        elif name == "Linux":
            assert PlatformHelper.is_linux()
        elif name == "macOS":
            assert PlatformHelper.is_macos()


class TestPathGeneration:
    """Test path generation functions"""

    def test_config_dir_exists_after_ensure(self):
        """Test that config directory is created"""
        PlatformHelper.ensure_directories()
        config_dir = PlatformHelper.get_config_dir()
        assert config_dir.exists(), f"Config dir should exist: {config_dir}"
        assert config_dir.is_dir(), f"Config dir should be a directory: {config_dir}"

    def test_log_dir_exists_after_ensure(self):
        """Test that log directory is created"""
        PlatformHelper.ensure_directories()
        log_dir = PlatformHelper.get_log_dir()
        assert log_dir.exists(), f"Log dir should exist: {log_dir}"
        assert log_dir.is_dir(), f"Log dir should be a directory: {log_dir}"

    def test_cache_dir_exists_after_ensure(self):
        """Test that cache directory is created"""
        PlatformHelper.ensure_directories()
        cache_dir = PlatformHelper.get_cache_dir()
        assert cache_dir.exists(), f"Cache dir should exist: {cache_dir}"
        assert cache_dir.is_dir(), f"Cache dir should be a directory: {cache_dir}"

    def test_data_dir_exists_after_ensure(self):
        """Test that data directory is created"""
        PlatformHelper.ensure_directories()
        data_dir = PlatformHelper.get_data_dir()
        assert data_dir.exists(), f"Data dir should exist: {data_dir}"
        assert data_dir.is_dir(), f"Data dir should be a directory: {data_dir}"

    def test_data_dir_is_platform_appropriate(self):
        """Test that data directory follows platform conventions"""
        data_dir = PlatformHelper.get_data_dir()

        if PlatformHelper.is_linux():
            # Should be ~/.local/share/kicad-mcp or $XDG_DATA_HOME/kicad-mcp
            xdg = os.environ.get("XDG_DATA_HOME")
            if xdg and Path(xdg).is_absolute():
                expected = Path(xdg) / "kicad-mcp"
            else:
                expected = Path.home() / ".local" / "share" / "kicad-mcp"
            assert data_dir == expected

        elif PlatformHelper.is_windows():
            # Should be %USERPROFILE%\.kicad-mcp\data
            expected = Path.home() / ".kicad-mcp" / "data"
            assert data_dir == expected

        elif PlatformHelper.is_macos():
            # Should be ~/Library/Application Support/kicad-mcp
            expected = Path.home() / "Library" / "Application Support" / "kicad-mcp"
            assert data_dir == expected

    def test_data_dir_ignores_relative_xdg_data_home(self, monkeypatch):
        """Relative XDG_DATA_HOME should be ignored on Linux."""
        monkeypatch.setattr(PlatformHelper, "is_linux", staticmethod(lambda: True))
        monkeypatch.setattr(PlatformHelper, "is_windows", staticmethod(lambda: False))
        monkeypatch.setattr(PlatformHelper, "is_macos", staticmethod(lambda: False))
        monkeypatch.setenv("XDG_DATA_HOME", "relative/data")

        assert PlatformHelper.get_data_dir() == Path.home() / ".local" / "share" / "kicad-mcp"

    def test_config_dir_is_platform_appropriate(self):
        """Test that config directory follows platform conventions"""
        config_dir = PlatformHelper.get_config_dir()

        if PlatformHelper.is_linux():
            # Should be ~/.config/kicad-mcp or $XDG_CONFIG_HOME/kicad-mcp
            if "XDG_CONFIG_HOME" in os.environ:
                expected = Path(os.environ["XDG_CONFIG_HOME"]) / "kicad-mcp"
            else:
                expected = Path.home() / ".config" / "kicad-mcp"
            assert config_dir == expected

        elif PlatformHelper.is_windows():
            # Should be %USERPROFILE%\.kicad-mcp
            expected = Path.home() / ".kicad-mcp"
            assert config_dir == expected

        elif PlatformHelper.is_macos():
            # Should be ~/Library/Application Support/kicad-mcp
            expected = Path.home() / "Library" / "Application Support" / "kicad-mcp"
            assert config_dir == expected

    def test_config_dir_ignores_relative_xdg_config_home(self, monkeypatch):
        """Relative XDG_CONFIG_HOME should be ignored on Linux."""
        monkeypatch.setattr(PlatformHelper, "is_linux", staticmethod(lambda: True))
        monkeypatch.setattr(PlatformHelper, "is_windows", staticmethod(lambda: False))
        monkeypatch.setattr(PlatformHelper, "is_macos", staticmethod(lambda: False))
        monkeypatch.setenv("XDG_CONFIG_HOME", "relative/path")

        assert PlatformHelper.get_config_dir() == Path.home() / ".config" / "kicad-mcp"

    def test_cache_dir_ignores_relative_xdg_cache_home(self, monkeypatch):
        """Relative XDG_CACHE_HOME should be ignored on Linux."""
        monkeypatch.setattr(PlatformHelper, "is_linux", staticmethod(lambda: True))
        monkeypatch.setattr(PlatformHelper, "is_windows", staticmethod(lambda: False))
        monkeypatch.setattr(PlatformHelper, "is_macos", staticmethod(lambda: False))
        monkeypatch.setenv("XDG_CACHE_HOME", "relative/cache")

        assert PlatformHelper.get_cache_dir() == Path.home() / ".cache" / "kicad-mcp"

    def test_python_executable_is_valid(self):
        """Test that Python executable path is valid"""
        exe = PlatformHelper.get_python_executable()
        assert exe.exists(), f"Python executable should exist: {exe}"
        assert str(exe) == sys.executable

    def test_kicad_library_search_paths_returns_list(self):
        """Test that library search paths returns a list"""
        paths = PlatformHelper.get_kicad_library_search_paths()
        assert isinstance(paths, list)
        assert len(paths) > 0
        # All paths should be strings (glob patterns)
        assert all(isinstance(p, str) for p in paths)


class TestDetectPlatform:
    """Test the detect_platform convenience function"""

    def test_detect_platform_returns_dict(self):
        """Test that detect_platform returns a dictionary"""
        info = detect_platform()
        assert isinstance(info, dict)

    def test_detect_platform_has_required_keys(self):
        """Test that detect_platform includes all required keys"""
        info = detect_platform()
        required_keys = [
            "system",
            "platform",
            "is_windows",
            "is_linux",
            "is_macos",
            "python_version",
            "python_executable",
            "config_dir",
            "log_dir",
            "cache_dir",
            "data_dir",
            "kicad_python_paths",
        ]
        for key in required_keys:
            assert key in info, f"Missing key: {key}"

    def test_detect_platform_python_version_format(self):
        """Test that Python version is in correct format"""
        info = detect_platform()
        version = info["python_version"]
        # Should be like "3.12.3"
        parts = version.split(".")
        assert len(parts) == 3
        assert all(p.isdigit() for p in parts)


@pytest.mark.integration
class TestKiCADPathDetection:
    """Tests that require KiCAD to be installed"""

    def test_kicad_python_paths_exist(self):
        """Test that at least one KiCAD Python path exists (if KiCAD is installed)"""
        paths = PlatformHelper.get_kicad_python_paths()
        # This test only makes sense if KiCAD is installed
        # In CI, KiCAD should be installed
        if paths:
            assert all(p.exists() for p in paths), "All returned paths should exist"

    def test_can_import_pcbnew_after_adding_paths(self):
        """Test that pcbnew can be imported after adding KiCAD paths"""
        PlatformHelper.add_kicad_to_python_path()
        try:
            import pcbnew

            # If we get here, pcbnew is available
            assert pcbnew is not None
            version = pcbnew.GetBuildVersion()
            assert version is not None
            print(f"Found KiCAD version: {version}")
        except ImportError:
            pytest.skip("KiCAD pcbnew module not available (KiCAD not installed)")


if __name__ == "__main__":
    # Run tests with pytest
    pytest.main([__file__, "-v"])


class TestAddKicadToPythonPath:
    """Shared system site folders go last; KiCad's own folders go first."""

    SYSTEM = Path("/usr/lib/python3/dist-packages")
    KICAD = Path("/usr/lib/kicad/lib/python3/dist-packages")

    def test_system_site_is_appended_and_kicad_site_prepended(self, monkeypatch):
        monkeypatch.setattr(sys, "path", ["/venv/site-packages"])
        monkeypatch.setattr(
            PlatformHelper,
            "get_kicad_python_paths",
            staticmethod(lambda: [self.KICAD, self.SYSTEM]),
        )

        assert PlatformHelper.add_kicad_to_python_path() is True
        # The venv must stay ahead of the system packages, which are built for
        # the system interpreter (Ubuntu's zstandard broke kipy in CI).
        assert sys.path == [str(self.KICAD), "/venv/site-packages", str(self.SYSTEM)]

    def test_existing_kicad_path_is_repositioned_to_preserve_precedence(self, monkeypatch):
        monkeypatch.setattr(sys, "path", [str(self.SYSTEM), "/venv/site-packages"])
        monkeypatch.setattr(
            PlatformHelper, "get_kicad_python_paths", staticmethod(lambda: [self.SYSTEM])
        )

        assert PlatformHelper.add_kicad_to_python_path() is True
        assert sys.path == ["/venv/site-packages", str(self.SYSTEM)]

    @staticmethod
    def _windows_install(monkeypatch, tmp_path, dll):
        """A stub Windows KiCad install shipping *dll*, as the only install."""
        root = tmp_path / "KiCad" / "10.0"
        site_packages = root / "bin" / "Lib" / "site-packages"
        site_packages.mkdir(parents=True)
        (root / "bin" / "python3.dll").touch()
        if dll:
            (root / "bin" / dll).touch()
        monkeypatch.setattr(PlatformHelper, "is_windows", staticmethod(lambda: True))
        monkeypatch.setattr("utils.kicad_roots.kicad_install_roots", lambda: [root])
        monkeypatch.setattr(sys, "path", ["/venv/site-packages"])
        return str(site_packages)

    def test_windows_install_with_matching_python_is_added(self, monkeypatch, tmp_path):
        dll = f"python{sys.version_info[0]}{sys.version_info[1]}.dll"
        site_packages = self._windows_install(monkeypatch, tmp_path, dll)

        assert PlatformHelper.add_kicad_to_python_path() is True
        assert sys.path == [site_packages, "/venv/site-packages"]

    def test_windows_prefers_install_containing_selected_interpreter(self, monkeypatch, tmp_path):
        old_root = tmp_path / "KiCad" / "9.0"
        new_root = tmp_path / "KiCad" / "10.0"
        roots = [old_root, new_root]
        for root in roots:
            (root / "bin" / "Lib" / "site-packages").mkdir(parents=True)
            (root / "bin" / f"python{sys.version_info[0]}{sys.version_info[1]}.dll").touch()

        monkeypatch.setattr(PlatformHelper, "is_windows", staticmethod(lambda: True))
        monkeypatch.setattr("utils.kicad_roots.kicad_install_roots", lambda: roots)
        monkeypatch.setattr(sys, "executable", str(new_root / "bin" / "python.exe"))
        monkeypatch.setattr(sys, "path", ["/venv/site-packages"])

        assert PlatformHelper.add_kicad_to_python_path() is True
        assert sys.path[:2] == [
            str(new_root / "bin" / "Lib" / "site-packages"),
            str(old_root / "bin" / "Lib" / "site-packages"),
        ]

    def test_windows_install_with_another_python_is_skipped(self, monkeypatch, tmp_path):
        dll = f"python{sys.version_info[0]}{sys.version_info[1] + 1}.dll"
        self._windows_install(monkeypatch, tmp_path, dll)

        assert PlatformHelper.add_kicad_to_python_path() is False
        assert sys.path == ["/venv/site-packages"]

    def test_windows_install_with_unknown_python_is_added(self, monkeypatch, tmp_path):
        site_packages = self._windows_install(monkeypatch, tmp_path, None)

        assert PlatformHelper.add_kicad_to_python_path() is True
        assert sys.path == [site_packages, "/venv/site-packages"]

    @pytest.mark.parametrize(
        "path, shared",
        [
            ("/usr/lib/python3/dist-packages", True),
            ("/usr/lib/python3.12/dist-packages", True),
            ("/usr/local/lib/python3.12/dist-packages", True),
            ("/usr/lib/kicad/lib/python3/dist-packages", False),
            ("/usr/lib/python3.12/dist-packages/kicad", False),
            ("/usr/share/kicad/scripting/plugins", False),
        ],
    )
    def test_is_shared_system_site(self, path, shared):
        assert PlatformHelper.is_shared_system_site(Path(path)) is shared


def test_kipy_still_imports_after_the_kicad_paths_are_added():
    """In a fresh interpreter, the way the server starts: add KiCad's paths, then
    import kipy. With /usr/lib/python3/dist-packages first, kipy picked up the
    system's zstandard (built for the system Python) and failed to import."""
    import subprocess

    python_dir = str(Path(__file__).parent.parent / "python")
    probe = subprocess.run(
        [sys.executable, "-c", "import kipy.board_types"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    if probe.returncode != 0:
        pytest.skip("kipy is not importable in this environment")

    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from utils.platform_helper import PlatformHelper;"
        "PlatformHelper.add_kicad_to_python_path();"
        "import kipy.board_types"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, python_dir],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, result.stderr
