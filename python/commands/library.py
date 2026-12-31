"""
Library management for KiCAD footprints

Handles parsing fp-lib-table files, discovering footprints,
and providing search functionality for component placement.
"""

import glob
import logging
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from utils.kicad_roots import kicad_install_roots
from utils.platform_helper import PlatformHelper

logger = logging.getLogger("kicad_interface")


def footprint_name_pattern(pattern: str) -> "re.Pattern[str]":
    """Compile a footprint-name search pattern.

    The pattern matches anywhere in a name, case-insensitively. ``*`` matches
    any run of characters and every other character is literal, so ``3x14+6``
    and ``0.5`` mean what they say and an unbalanced ``(`` is not an error.
    """
    parts = (re.escape(part) for part in pattern.split("*"))
    return re.compile(".*".join(parts), re.IGNORECASE)


class LibraryManager:
    """
    Manages KiCAD footprint libraries

    Parses fp-lib-table files (both global and project-specific),
    indexes available footprints, and provides search functionality.
    """

    def __init__(self, project_path: Optional[Path] = None):
        """
        Initialize library manager

        Args:
            project_path: Optional path to project directory for project-specific libraries
        """
        self.project_path = project_path
        self.libraries: Dict[str, str] = {}  # nickname -> path mapping
        self.footprint_cache: Dict[str, List[str]] = {}  # library -> [footprint names]
        self._load_libraries()

    def _load_libraries(self) -> None:
        """Load libraries from fp-lib-table files"""
        # Load global libraries
        global_table = self._get_global_fp_lib_table()
        if global_table and global_table.exists():
            logger.info(f"Loading global fp-lib-table from: {global_table}")
            self._parse_fp_lib_table(global_table)
        else:
            logger.warning(f"Global fp-lib-table not found at: {global_table}")

        # Load project-specific libraries if project path provided
        if self.project_path:
            project_table = self.project_path / "fp-lib-table"
            if project_table.exists():
                logger.info(f"Loading project fp-lib-table from: {project_table}")
                self._parse_fp_lib_table(project_table)

        logger.info(f"Loaded {len(self.libraries)} footprint libraries")

    def _get_global_fp_lib_table(self) -> Optional[Path]:
        """The global fp-lib-table to read.

        Shares discovery with the table editor: it honours ``KICAD_CONFIG_HOME``,
        ``XDG_CONFIG_HOME`` and ``APPDATA``. Before KiCad has created a user
        table, it falls back to KiCad's stock template table.
        """
        from commands.library_tables import global_table_for_reading

        return global_table_for_reading("footprint")

    def _parse_fp_lib_table(
        self,
        table_path: Path,
        _seen: Optional[Set[str]] = None,
        _vars: Optional[Dict[str, Optional[str]]] = None,
    ) -> None:
        """
        Parse fp-lib-table file

        Format is S-expression (Lisp-like):
        (fp_lib_table
          (lib (name "Library_Name")(type KiCad)(uri "${KICAD9_FOOTPRINT_DIR}/Library.pretty")(options "")(descr "Description"))
        )

        A ``(type "Table")`` row names another table to read in its place.
        KiCad 10's global table is one such row,
        ``${KICAD10_TEMPLATE_DIR}/fp-lib-table``, standing for every stock
        library, so its URI goes through the same variable resolution as a
        library's. ``_seen`` stops a table that includes itself; ``_vars`` is
        the path-variable map, built once for the whole load.
        """
        seen = _seen if _seen is not None else set()
        seen.add(os.path.realpath(table_path))
        path_vars = _vars if _vars is not None else self._path_vars()
        try:
            with open(table_path, "r", encoding="utf-8") as f:
                content = f.read()

            # Simple regex-based parser for lib entries. Name, type, and URI
            # may be quoted or bare; quoted URIs can contain spaces.
            lib_pattern = (
                r"\(lib\s+"
                r'\(name\s+(?:"([^"]+)"|([^"\)\s]+))\)\s*'
                r'\(type\s+(?:"([^"]+)"|([^"\)\s]+))\)\s*'
                r'\(uri\s+(?:"([^"]+)"|([^"\)\s]+))'
            )

            for match in re.finditer(lib_pattern, content, re.IGNORECASE):
                nickname = match.group(1) or match.group(2)
                lib_type = match.group(3) or match.group(4)
                uri = match.group(5) or match.group(6)

                if lib_type.lower() == "table":
                    table_uri = self._resolve_uri(uri, path_vars)
                    if table_uri and os.path.isfile(table_uri):
                        if os.path.realpath(table_uri) in seen:
                            logger.warning(f"  Skipping Table reference already read: {nickname}")
                        else:
                            logger.info(f"  Following Table reference: {nickname} -> {table_uri}")
                            self._parse_fp_lib_table(Path(table_uri), seen, path_vars)
                    else:
                        logger.warning(f"  Could not resolve Table URI: {uri}")
                    continue

                # Resolve environment variables in URI
                resolved_uri = self._resolve_uri(uri, path_vars)

                if resolved_uri:
                    self.libraries[nickname] = resolved_uri
                    logger.debug(f"  Found library: {nickname} -> {resolved_uri}")
                else:
                    logger.warning(f"  Could not resolve URI for library {nickname}: {uri}")

        except Exception as e:
            logger.error(f"Error parsing fp-lib-table at {table_path}: {e}")

    def _path_vars(self) -> Dict[str, Optional[str]]:
        """Every path variable an fp-lib-table URI can reference.

        Computed once per table load and shared by every row: each finder
        reads the filesystem (``load_kicad_env_vars`` and the 3rd-party finder
        both re-read kicad_common.json), and a stock KiCad 10 table has 150+
        rows once its ``(type "Table")`` row is followed.
        """
        footprint_dir = self._find_kicad_footprint_dir()
        third_party_dir = self._find_kicad_3rdparty_dir()
        template_dir = PlatformHelper.find_kicad_template_dir()
        env_vars: Dict[str, Optional[str]] = {
            "KICAD10_FOOTPRINT_DIR": footprint_dir,
            "KICAD9_FOOTPRINT_DIR": footprint_dir,
            "KICAD8_FOOTPRINT_DIR": footprint_dir,
            "KICAD_FOOTPRINT_DIR": footprint_dir,
            "KISYSMOD": footprint_dir,
            "KICAD10_3RD_PARTY": third_party_dir,
            "KICAD9_3RD_PARTY": third_party_dir,
            "KICAD8_3RD_PARTY": third_party_dir,
            "KICAD_3RD_PARTY": third_party_dir,
            "KICAD10_TEMPLATE_DIR": template_dir,
            "KICAD9_TEMPLATE_DIR": template_dir,
            "KICAD8_TEMPLATE_DIR": template_dir,
            "KICAD_TEMPLATE_DIR": template_dir,
        }

        # Merge user-defined env vars from kicad_common.json
        env_vars.update(PlatformHelper.load_kicad_env_vars())

        # Project directory
        if self.project_path:
            env_vars["KIPRJMOD"] = str(self.project_path)
        return env_vars

    def _resolve_uri(
        self, uri: str, path_vars: Optional[Dict[str, Optional[str]]] = None
    ) -> Optional[str]:
        """
        Resolve environment variables and paths in library URI

        Handles:
        - ${KICAD9_FOOTPRINT_DIR} -> /usr/share/kicad/footprints
        - ${KICAD8_FOOTPRINT_DIR} -> /usr/share/kicad/footprints
        - ${KICAD10_TEMPLATE_DIR} -> KiCad's template directory (stock tables)
        - ${KIPRJMOD} -> project directory
        - Relative paths
        - Absolute paths

        ``path_vars`` is the map from ``_path_vars``; table parsing passes one
        map for every row instead of rebuilding it per URI.
        """
        resolved = uri
        env_vars = path_vars if path_vars is not None else self._path_vars()

        # Replace environment variables
        for var, value in env_vars.items():
            if value:
                resolved = resolved.replace(f"${{{var}}}", value)
                resolved = resolved.replace(f"${var}", value)

        # Expand ~ to home directory
        resolved = os.path.expanduser(resolved)

        # Convert to absolute path
        path = Path(resolved)

        # A stock row can point into the bundle KiCad was installed in; once
        # the app moves, re-root the same Contents/... suffix onto an
        # installed bundle (#543).
        if not path.exists():
            from utils.kicad_roots import reroot_kicad_app_path

            for candidate in reroot_kicad_app_path(path):
                if candidate.exists():
                    return str(candidate)

        # Check if path exists
        if path.exists():
            return str(path)
        else:
            logger.debug(f"    Path does not exist: {path}")
            return None

    def _find_kicad_footprint_dir(self) -> Optional[str]:
        """Find KiCAD footprint directory"""
        # Try common locations
        possible_paths = [
            "/usr/share/kicad/footprints",
            "/usr/local/share/kicad/footprints",
        ]

        # Footprints under every installed macOS bundle (DMG layout,
        # /Applications/KiCad.app, ~/Applications variants — #543).
        from utils.kicad_roots import macos_kicad_apps

        possible_paths += [
            str(app / "Contents" / "SharedSupport" / "footprints") for app in macos_kicad_apps()
        ]

        # Prepend Windows install roots from the shared discovery helper (registry
        # + Program Files + custom C:\KiCad roots, newest first) so a relocated
        # install's footprints are found, not just Program Files ones (#286).
        for root in reversed(kicad_install_roots()):
            possible_paths.insert(0, str(root / "share" / "kicad" / "footprints"))

        # Also check environment variable
        if "KICAD10_FOOTPRINT_DIR" in os.environ:
            possible_paths.insert(0, os.environ["KICAD10_FOOTPRINT_DIR"])
        if "KICAD9_FOOTPRINT_DIR" in os.environ:
            possible_paths.insert(0, os.environ["KICAD9_FOOTPRINT_DIR"])
        if "KICAD8_FOOTPRINT_DIR" in os.environ:
            possible_paths.insert(0, os.environ["KICAD8_FOOTPRINT_DIR"])

        for path in possible_paths:
            if os.path.isdir(path):
                return path

        return None

    def _find_kicad_3rdparty_dir(self) -> Optional[str]:
        """Find KiCAD's 3rd party (PCM) libraries directory.

        Shared with the symbol side; see PlatformHelper.find_kicad_3rd_party_dir
        for the resolution order.
        """
        return PlatformHelper.find_kicad_3rd_party_dir()

    def list_libraries(self, search_paths: Optional[List[str]] = None) -> List[str]:
        """Get list of available library nicknames.

        ``search_paths`` adds ``.pretty`` directories that are not registered in
        an ``fp-lib-table``, named by their directory stem, after the table's
        own entries. That covers a library folder KiCad has never been told
        about, which is what the ``search_paths`` tool parameter is for.
        """
        nicknames = list(self.libraries.keys())
        for entry in search_paths or []:
            path = Path(entry)
            if not path.is_dir():
                logger.warning(f"Ignoring search path that is not a directory: {entry}")
                continue
            if path.suffix == ".pretty":
                # entry IS the .pretty directory (e.g. /path/to/MyLib.pretty)
                if path.stem not in self.libraries and path.stem not in nicknames:
                    nicknames.append(path.stem)
            else:
                # entry is a parent directory; discover .pretty subdirectories
                for pretty in sorted(path.glob("*.pretty")):
                    if pretty.stem not in self.libraries and pretty.stem not in nicknames:
                        nicknames.append(pretty.stem)
        return nicknames

    def get_library_path(self, nickname: str) -> Optional[str]:
        """Get filesystem path for a library nickname"""
        return self.libraries.get(nickname)

    def list_footprints(self, library_nickname: str) -> List[str]:
        """
        List all footprints in a library

        Args:
            library_nickname: Library name (e.g., "Resistor_SMD")

        Returns:
            List of footprint names (without .kicad_mod extension)
        """
        # Check cache first
        if library_nickname in self.footprint_cache:
            return self.footprint_cache[library_nickname]

        library_path = self.libraries.get(library_nickname)
        if not library_path:
            logger.warning(f"Library not found: {library_nickname}")
            return []

        try:
            footprints = []
            lib_dir = Path(library_path)

            # List all .kicad_mod files
            for fp_file in lib_dir.glob("*.kicad_mod"):
                # Remove .kicad_mod extension
                footprint_name = fp_file.stem
                footprints.append(footprint_name)

            # Cache the results
            self.footprint_cache[library_nickname] = footprints
            logger.debug(f"Found {len(footprints)} footprints in {library_nickname}")

            return footprints

        except Exception as e:
            logger.error(f"Error listing footprints in {library_nickname}: {e}")
            return []

    def find_footprint(self, footprint_spec: str) -> Optional[Tuple[str, str]]:
        """
        Find a footprint by specification

        Supports multiple formats:
        - "Library:Footprint" (e.g., "Resistor_SMD:R_0603_1608Metric")
        - "Footprint" (searches all libraries)

        Args:
            footprint_spec: Footprint specification

        Returns:
            Tuple of (library_path, footprint_name) or None if not found
        """
        # Parse specification
        if ":" in footprint_spec:
            # Format: Library:Footprint
            library_nickname, footprint_name = footprint_spec.split(":", 1)
            library_path = self.libraries.get(library_nickname)

            if not library_path:
                logger.warning(f"Library not found: {library_nickname}")
                return None

            # Check if footprint exists
            fp_file = Path(library_path) / f"{footprint_name}.kicad_mod"
            if fp_file.exists():
                return (library_path, footprint_name)
            else:
                logger.warning(f"Footprint not found: {footprint_spec}")
                return None
        else:
            # Format: Footprint (search all libraries)
            footprint_name = footprint_spec

            # Search in all libraries
            for library_nickname, library_path in self.libraries.items():
                fp_file = Path(library_path) / f"{footprint_name}.kicad_mod"
                if fp_file.exists():
                    logger.info(f"Found footprint {footprint_name} in library {library_nickname}")
                    return (library_path, footprint_name)

            logger.warning(f"Footprint not found in any library: {footprint_name}")
            return None

    def search_footprints(
        self, pattern: str, limit: int = 20, library: Optional[str] = None
    ) -> List[Dict[str, str]]:
        """
        Search for footprints matching a pattern

        Args:
            pattern: Matched anywhere in the name, case-insensitively; ``*``
                is a wildcard and every other character is literal
            limit: Maximum number of results to return
            library: Only search this library nickname (case-insensitive)

        Returns:
            List of dicts with 'library', 'footprint', and 'full_name' keys
        """
        results = []
        regex = footprint_name_pattern(pattern)

        nicknames = list(self.libraries.keys())
        if library:
            nicknames = [n for n in nicknames if n.lower() == library.lower()]

        for library_nickname in nicknames:
            footprints = self.list_footprints(library_nickname)

            for footprint in footprints:
                if regex.search(footprint):
                    results.append(
                        {
                            "library": library_nickname,
                            "footprint": footprint,
                            "full_name": f"{library_nickname}:{footprint}",
                        }
                    )

                    if len(results) >= limit:
                        return results

        return results

    def get_footprint_info(
        self, library_nickname: str, footprint_name: str
    ) -> Optional[Dict[str, str]]:
        """
        Get information about a specific footprint

        Args:
            library_nickname: Library name
            footprint_name: Footprint name

        Returns:
            Dict with footprint information or None if not found
        """
        library_path = self.libraries.get(library_nickname)
        if not library_path:
            return None

        fp_file = Path(library_path) / f"{footprint_name}.kicad_mod"
        if not fp_file.exists():
            return None

        return {
            "library": library_nickname,
            "footprint": footprint_name,
            "full_name": f"{library_nickname}:{footprint_name}",
            "path": str(fp_file),
            "library_path": library_path,
        }


class LibraryCommands:
    """Command handlers for library operations"""

    def __init__(self, library_manager: Optional[LibraryManager] = None):
        """Initialize with optional library manager"""
        self.library_manager = library_manager or LibraryManager()

    def list_libraries(self, params: Dict) -> Dict:
        """List all available footprint libraries"""
        try:
            # "search_paths" is what the Node tool declares; "searchPaths" is the
            # spelling the symbol side uses, kept so either caller works.
            search_paths = params.get("search_paths") or params.get("searchPaths")
            libraries = self.library_manager.list_libraries(search_paths)
            return {"success": True, "libraries": libraries, "count": len(libraries)}
        except Exception as e:
            logger.error(f"Error listing libraries: {e}")
            return {
                "success": False,
                "message": "Failed to list libraries",
                "errorDetails": str(e),
            }

    def search_footprints(self, params: Dict) -> Dict:
        """Search for footprints by pattern"""
        try:
            # "pattern" is what the Node tool sends, "query" what the JSON-RPC
            # schema declares, and "search_term" an older name.
            pattern = (
                params.get("pattern") or params.get("query") or params.get("search_term") or "*"
            )
            limit = params.get("limit", 20)
            library_filter = params.get("library")

            # Restrict the scan itself: filtering a capped all-library result
            # afterwards dropped every match from libraries listed late in the
            # table (e.g. a user library after the ~150 stock ones).
            results = self.library_manager.search_footprints(pattern, limit, library_filter)

            return {
                "success": True,
                "footprints": results,
                "count": len(results),
                "pattern": pattern,
            }
        except Exception as e:
            logger.error(f"Error searching footprints: {e}")
            return {
                "success": False,
                "message": "Failed to search footprints",
                "errorDetails": str(e),
            }

    def list_library_footprints(self, params: Dict) -> Dict:
        """List the footprints in a library, optionally filtered and capped.

        ``filter`` keeps names containing it, case-insensitively, with ``*`` as
        a wildcard; every other character is literal. ``limit`` caps the list
        after filtering. ``count`` is the number returned and ``total`` the
        number that matched before the cap.
        """
        try:
            library = params.get("library") or params.get("library_name")
            if not library:
                return {"success": False, "message": "Missing library parameter"}

            limit = params.get("limit")
            if limit is not None and (
                isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
            ):
                return {"success": False, "message": "limit must be a positive integer"}

            footprints = sorted(self.library_manager.list_footprints(library), key=str.casefold)

            name_filter = params.get("filter")
            if name_filter:
                regex = footprint_name_pattern(name_filter)
                footprints = [name for name in footprints if regex.search(name)]

            total = len(footprints)
            if limit is not None:
                footprints = footprints[:limit]

            return {
                "success": True,
                "library": library,
                "footprints": footprints,
                "count": len(footprints),
                "total": total,
            }
        except Exception as e:
            logger.error(f"Error listing library footprints: {e}")
            return {
                "success": False,
                "message": "Failed to list library footprints",
                "errorDetails": str(e),
            }

    def get_footprint_info(self, params: Dict) -> Dict:
        """Get information about a specific footprint.

        The Node tool sends ``library_name`` and ``footprint_name``, the
        JSON-RPC schema declares ``library`` and ``footprint``; both are read.
        A footprint given as ``Library:Footprint`` names its own library. With
        no library at all, every library is searched.
        """
        try:
            footprint_spec = params.get("footprint_name") or params.get("footprint")
            if not footprint_spec:
                return {"success": False, "message": "Missing footprint parameter"}

            library = params.get("library_name") or params.get("library")
            if library:
                if ":" not in footprint_spec:
                    footprint_spec = f"{library}:{footprint_spec}"
                elif footprint_spec.split(":", 1)[0] != library:
                    return {
                        "success": False,
                        "message": (
                            f"Footprint {footprint_spec} is not in library {library}; "
                            "pass the footprint name alone, or a matching library"
                        ),
                    }

            result = self.library_manager.find_footprint(footprint_spec)
            if not result:
                return {"success": False, "message": f"Footprint not found: {footprint_spec}"}

            library_path, footprint_name = result
            # Extract library nickname from path
            library_nickname = None
            for nick, path in self.library_manager.libraries.items():
                if path == library_path:
                    library_nickname = nick
                    break

            # Minimal info — always returned even if the parser fails
            info: Dict = {
                "library": library_nickname,
                "name": footprint_name,
                "full_name": f"{library_nickname}:{footprint_name}",
                "library_path": library_path,
            }

            # Attempt to enrich with parsed .kicad_mod data
            try:
                from pathlib import Path as _Path

                from parsers.kicad_mod_parser import parse_kicad_mod

                mod_file = str(_Path(library_path) / f"{footprint_name}.kicad_mod")
                parsed = parse_kicad_mod(mod_file)
                if parsed:
                    # Merge parser output into info; keep our resolved library context
                    info.update(parsed)
                    info["name"] = footprint_name  # entry name wins over in-file name
                    info["library"] = library_nickname
                    info["full_name"] = f"{library_nickname}:{footprint_name}"
                    info["library_path"] = library_path
                else:
                    logger.warning(
                        f"get_footprint_info: parser returned nothing for {mod_file}, using minimal info"
                    )
            except Exception as parse_err:
                logger.warning(
                    f"get_footprint_info: parser error ({parse_err}), using minimal info"
                )

            return {"success": True, "info": info}

        except Exception as e:
            logger.error(f"Error getting footprint info: {e}")
            return {
                "success": False,
                "message": "Failed to get footprint info",
                "errorDetails": str(e),
            }
