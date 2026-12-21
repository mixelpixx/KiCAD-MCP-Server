# KiCAD IPC Backend Implementation Status

**Status:** Under Active Development and Testing
**Date:** 2026-03-21
**KiCAD Version:** 9.0+
**kicad-python Version:** 0.5.0+

---

## Overview

The IPC backend provides real-time UI synchronization with KiCAD 9.0+ via the official IPC API. When KiCAD is running with IPC enabled, commands can update the KiCAD UI immediately without requiring manual reload.

This feature is experimental and under active testing. The server uses a hybrid
approach: IPC when available, automatic fallback to SWIG when IPC is not
connected, and runtime reconnect when KiCAD becomes available after the MCP
server has already started. Tools with IPC implementations recheck IPC
availability at runtime and reconnect if KiCAD is available, which prevents the
MCP from staying in SWIG for the entire session after an initial failure to
connect to IPC.

## Key Differences

| Feature        | SWIG                   | IPC                      |
| -------------- | ---------------------- | ------------------------ |
| UI Updates     | Manual reload required | Immediate (when working) |
| Undo/Redo      | Not supported          | Transaction support      |
| API Stability  | Deprecated in KiCAD 9  | Official, versioned      |
| Connection     | File-based             | Live socket connection   |
| KiCAD Required | No (file operations)   | Yes (must be running)    |

## Implemented IPC Commands

The following MCP commands have IPC handlers:

| Command                    | IPC Handler                     | Status               |
| -------------------------- | ------------------------------- | -------------------- |
| `route_trace`              | `_ipc_route_trace`              | Implemented          |
| `route_pad_to_pad`         | `_ipc_route_pad_to_pad`         | Implemented          |
| `add_via`                  | `_ipc_add_via`                  | Implemented          |
| `add_net`                  | `_ipc_add_net`                  | Implemented          |
| `delete_trace`             | `_ipc_delete_trace`             | Falls back to SWIG   |
| `query_traces`             | `_ipc_query_traces`             | Implemented          |
| `get_board_origin`         | `_ipc_get_board_origin`         | Implemented          |
| `set_board_origin`         | `_ipc_set_board_origin`         | Implemented          |
| `get_nets_list`            | `_ipc_get_nets_list`            | Implemented          |
| `add_copper_pour`          | `_ipc_add_copper_pour`          | Implemented          |
| `add_copper_keepout`       | `_ipc_add_copper_keepout`       | IPC only             |
| `refill_zones`             | `_ipc_refill_zones`             | Implemented          |
| `add_text`                 | `_ipc_add_text`                 | Implemented          |
| `add_board_text`           | `_ipc_add_text`                 | Implemented          |
| `set_board_size`           | `_ipc_set_board_size`           | Implemented          |
| `get_board_info`           | `_ipc_get_board_info`           | Implemented          |
| `add_board_outline`        | `_ipc_add_board_outline`        | Implemented          |
| `add_mounting_hole`        | `_ipc_add_mounting_hole`        | Implemented          |
| `get_layer_list`           | `_ipc_get_layer_list`           | Implemented          |
| `place_component`          | `_ipc_place_component`          | Implemented (hybrid) |
| `move_component`           | `_ipc_move_component`           | Implemented          |
| `rotate_component`         | `_ipc_rotate_component`         | Implemented          |
| `delete_component`         | `_ipc_delete_component`         | Implemented          |
| `get_component_list`       | `_ipc_get_component_list`       | Implemented          |
| `get_component_properties` | `_ipc_get_component_properties` | Implemented          |
| `get_component_pads`       | `_ipc_get_component_pads`       | Implemented          |
| `save_project`             | `_ipc_save_project`             | Implemented          |

### Implemented Backend Features

**Core Connection:**

- Connect to running KiCAD instance
- Auto-detect socket path (`/tmp/kicad/api.sock`)
- Version checking and validation
- Auto-fallback to SWIG when IPC unavailable
- Runtime reconnect from SWIG to IPC when KiCAD starts after MCP
- Change notification callbacks

**Board Operations:**

- Get board reference
- Get/Set board size
- List enabled layers
- Save board
- Add board outline segments
- Add mounting holes

**Component Operations:**

- List all components
- Place component (hybrid: SWIG for library loading, IPC for placement)
- Move component
- Rotate component
- Delete component
- Get component properties

**Routing Operations:**

- Add track
- Add via
- Get all tracks
- Get all vias
- Get all nets
- Query traces from the live board with net, layer, and bounding-box filters

**Zone Operations:**

- Add copper pour zones
- Get zones list
- Refill zones

**UI Integration:**

- Add text to board
- Get current selection
- Clear selection

**Transaction Support:**

- Begin transaction
- Commit transaction (with description for undo)
- Rollback transaction

## Usage

### Prerequisites

1. **KiCAD 9.0+** must be running
2. **IPC API must be enabled**: `Preferences > Plugins > Enable IPC API Server`
3. A board must be open in the PCB editor

### Installation

```bash
pip install kicad-python
```

### Runtime Backend Selection

At startup, the server attempts IPC first when `KICAD_BACKEND` is `auto` or
`ipc`. If KiCAD is not running yet, `auto` mode falls back to SWIG so file-based
operations can still work.

IPC-capable board tools now retry the IPC connection at runtime. This means the
following workflow can switch from SWIG to IPC without restarting the MCP
server:

1. Start the MCP server before KiCAD is running.
2. Launch KiCAD manually or with `launch_kicad_ui`.
3. Open a board with IPC enabled in KiCAD.
4. Call a normal IPC-capable board tool such as `get_board_info`,
   `get_layer_list`, `get_component_list`, `get_nets_list`, or `query_traces`.

When the reconnect succeeds, tool responses include `_backend: "ipc"` and
`_realtime: true`. If IPC is still unavailable or no board API can be opened,
the server continues to use SWIG and reports `_backend: "swig"` for the result.

Use `check_kicad_ui`, `launch_kicad_ui`, or `get_backend_info` to inspect the
current live backend status. These responses include `backend`,
`realtime_sync`, and `ipc_connected`.

### Session Pinning (issue #223)

Once a project is loaded, its entire lifecycle is **pinned to one backend**
until it is reopened:

- `open_project` pins the session to **ipc** only when the live KiCad GUI
  provably has the _same_ `.kicad_pcb` open (path comparison via the IPC
  open-documents list). Otherwise — including every `create_project`, since
  the GUI cannot have a brand-new board open — the session pins to **swig**.
- A **swig-pinned session never silently upgrades to IPC**, even if KiCad
  starts later and IPC connects. The GUI's in-memory board would be stale
  relative to the MCP's edits, and routing `save_project` through IPC would
  clobber them — the exact lost-edits bug in #223. Affected responses carry a
  `_backend_note` explaining the pin; to adopt the live GUI, open the board in
  KiCad and call `open_project` again.
- An **ipc-pinned session falls back to swig** if the IPC connection drops
  (e.g. the GUI is closed); the board is reloaded from its last on-disk state.
- `get_backend_state` reports the pin as `sessionBackend` /
  `sessionBoardPath`, and its `backend` field reflects the session pin (not
  just connectivity) whenever a project is loaded.
- `get_backend_state` and `is_dirty` report `dirty: null` while IPC owns the
  live board, whether or not the session is pinned (#606): only KiCad knows
  whether it holds unsaved edits.

The runtime-reconnect workflow above still applies when **no project is
loaded** — connectivity upgrades are only restricted once a board is open.

### Component copies

`duplicate_component` copies a live footprint, retaining pad nets but clearing
the schematic link. `reference` and `sourceReference` are aliases. Use `offset`
or flat `offsetX`/`offsetY` in mm, or `position` for one absolute copy.

`place_component_array` accepts `componentId` or `footprint` (`Library:Name`).
For a grid, provide `startPosition`, `rows`, `columns`, `columnSpacing` and
`rowSpacing`. For a circle, use `pattern: circular`, `center`, `count` and
`radius`; the default angle step is 360/count. Flat `startX`/`startY` in mm
also work. Use `startReference` or `referencePrefix` plus `startNumber`.

Both commands allow up to 1000 items per call. Live copies require kicad-python
0.8+ and remain unsaved. Inspect footprint attributes before saving (#569).
Live arrays require a local, versioned `.kicad_mod` in a resolvable KiCad
library and KiCad 11 `kicad-cli api-server`. A short-lived private board
loads the library fields and flips the template for B.Cu before creating the
array in one live commit. No temporary footprints are placed on the live PCB.

### Board Commands Without an IPC Route (issue #606)

Only the commands in `IPC_CAPABLE_COMMANDS` edit the board open in KiCad. The
others work on the server's own copy of the board or on the board file. While
IPC owns the live board (the session is pinned to IPC, or IPC is connected and
KiCad has the board open without an `open_project`):

- a KiCad started after the server counts: unless the session is pinned to
  SWIG, these commands and `is_dirty` connect to it first, as IPC-capable
  commands do.
- a board **edit** with no IPC route is refused before it runs, so neither the
  server's copy nor the file changes. The reply names the IPC-capable tool
  that does the same job where there is one (`move_component` for
  `batch_move_components`,
  `route_trace` for `route_differential_pair`); otherwise, to work on the
  file, save the board, close it in KiCad and call `open_project`. A preview
  (`dryRun`, or `suggest_placement` without `apply`) still runs, as a read.
- a board **read** with no IPC route, exports included, still answers, and its
  `_backend_note` says it reflects the board file (or the server's copy of
  it), not the editor; `save_board` first includes the editor's changes.

`_BOARD_EDITS_WITHOUT_IPC` and `_BOARD_READS_WITHOUT_IPC` in
`kicad_interface.py` list these commands. `tests/test_ipc_live_board_guard.py`
fails when a command is in neither list nor in `IPC_CAPABLE_COMMANDS` and is
not listed there as working off the board.

### Testing

Run the test script to verify IPC functionality:

```bash
# Make sure KiCAD is running with IPC enabled and a board open
./venv/bin/python python/test_ipc_backend.py
```

## Architecture

```
+-------------------------------------------------------------+
|              MCP Server (TypeScript/Node.js)                |
+---------------------------+---------------------------------+
                            | JSON commands
+---------------------------v---------------------------------+
|              Python Interface Layer                         |
|  +--------------------------------------------------------+ |
|  |  kicad_interface.py                                    | |
|  |  - Routes commands to IPC or SWIG handlers             | |
|  |  - IPC_CAPABLE_COMMANDS dict defines routing           | |
|  +--------------------------------------------------------+ |
|  +--------------------------------------------------------+ |
|  |  kicad_api/ipc_backend.py                              | |
|  |  - IPCBackend (connection management)                  | |
|  |  - IPCBoardAPI (board operations)                      | |
|  +--------------------------------------------------------+ |
+---------------------------+---------------------------------+
                            | kicad-python (kipy) library
+---------------------------v---------------------------------+
|          Protocol Buffers over UNIX Sockets                 |
+---------------------------+---------------------------------+
                            |
+---------------------------v---------------------------------+
|              KiCAD 9.0+ (IPC Server)                        |
+-------------------------------------------------------------+
```

## Known Limitations

1. **KiCAD must be running**: Unlike SWIG, IPC requires KiCAD to be open
2. **Project creation**: Not supported via IPC, uses file system
3. **Footprint library access**: Uses hybrid approach (SWIG loads from library, IPC places)
4. **Delete trace**: Falls back to SWIG (IPC API doesn't support direct deletion)
5. **Reconnect still requires IPC prerequisites**: Runtime reconnect only
   succeeds when KiCAD is running with IPC enabled and a board is available
6. **SWIG-pinned sessions stay SWIG**: after `create_project`/`open_project`
   runs on SWIG, the session does not switch to IPC mid-project (see Session
   Pinning above) — reopen the project while it is open in the GUI to use IPC
7. **Footprint updates lose data inside KiCad** (#569): `move_component`,
   `rotate_component`, `set_footprint_type` and `add_component_3d_model` send
   each footprint back with `UpdateItems`, and KiCad rebuilds it from that
   message. It drops what the message does not carry: the `(units ...)`
   pad-to-unit map before KiCad 10.0.8
   ([kicad#25859](https://gitlab.com/kicad/code/kicad/-/issues/25859)), and
   pad fabrication properties such as a heatsink pad and the graphic stroke
   type `default`, which becomes `solid`
   ([kicad#26112](https://gitlab.com/kicad/code/kicad/-/issues/26112)). The
   next save writes the loss to the file. These tools' replies carry a
   `warnings` entry naming the footprints they rewrote; to keep everything,
   make the change with the board closed in KiCad so the file backend edits it.
8. **Some operations may not work as expected**: This is experimental code

## Troubleshooting

### "Connection failed"

- Ensure KiCAD is running
- Enable IPC API: `Preferences > Plugins > Enable IPC API Server`
- Check if a board is open
- If MCP started before KiCAD, call `check_kicad_ui` or retry an IPC-capable
  board tool after KiCAD and the board are ready

### "kicad-python not found"

```bash
pip install kicad-python
```

### "Version mismatch"

- Update kicad-python: `pip install --upgrade kicad-python`
- Ensure KiCAD 9.0+ is installed

### "No board open"

- Open a board in KiCAD's PCB editor before connecting

## File Structure

```
python/kicad_api/
├── __init__.py          # Package exports
├── base.py              # Abstract base classes
├── factory.py           # Backend auto-detection
├── ipc_backend.py       # IPC implementation
└── swig_backend.py      # Legacy SWIG wrapper

python/
└── test_ipc_backend.py  # IPC test script
```

## Future Work

1. More comprehensive testing of all IPC commands
2. Footprint library integration via IPC (when kipy supports it)
3. Schematic IPC support (when available in kicad-python)
4. Event subscriptions to react to changes made in KiCAD UI
5. Multi-board support

## Related Documentation

- [ROADMAP.md](./ROADMAP.md) - Project roadmap
- [REALTIME_WORKFLOW.md](./REALTIME_WORKFLOW.md) - Collaboration workflows
- [kicad-python docs](https://docs.kicad.org/kicad-python-main/) - Official API docs

---

**Last Updated:** 2026-03-21
