"""KiCad commands. Keep file tools and IPC solvers importable without pcbnew."""

from importlib import import_module

_MODULES = {
    "ProjectCommands": "project",
    "BoardCommands": "board",
    "ComponentCommands": "component",
    "RoutingCommands": "routing",
    "DesignRuleCommands": "design_rules",
    "ExportCommands": "export",
}
__all__ = list(_MODULES)


def __getattr__(name: str):
    # Keep the package-level exports without loading the board backend on import.
    if name not in _MODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f".{_MODULES[name]}", __name__), name)
