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
| `route_differential_pair`  | `_ipc_route_differential_pair`  | Implemented          |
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
| `clear_board_outline`      | `_ipc_clear_board_outline`      | Implemented          |
| `replace_board_outline`    | `_ipc_replace_board_outline`    | Implemented          |
| `list_graphics`            | `_ipc_list_graphics`            | Implemented          |
| `update_graphic`           | `_ipc_update_graphic`           | Implemented          |
| `delete_graphic`           | `_ipc_delete_graphic`           | Implemented          |
| `add_mounting_hole`        | `_ipc_add_mounting_hole`        | Implemented          |
| `get_layer_list`           | `_ipc_get_layer_list`           | Implemented          |
| `place_component`          | `_ipc_place_component`          | Implemented (IPC 11) |
| `move_component`           | `_ipc_move_component`           | Implemented          |
| `edit_component`           | `_ipc_edit_component`           | Reference and value  |
| `suggest_placement`        | `_ipc_suggest_placement`        | Implemented          |
| `batch_move_components`    | `_ipc_batch_move_components`    | Implemented          |
| `rotate_component`         | `_ipc_rotate_component`         | Implemented          |
| `delete_component`         | `_ipc_delete_component`         | Implemented          |
| `get_component_list`       | `_ipc_get_component_list`       | Implemented          |
| `get_component_properties` | `_ipc_get_component_properties` | Implemented          |
| `get_component_pads`       | `_ipc_get_component_pads`       | Implemented          |
| `save_project`             | `_ipc_save_project`             | Implemented          |

### Placement on a live board

`suggest_placement` reads the open board, including unsaved edits. Use a dry
run first (the default). With `apply=true`, it checks the board path, rejects
stale snapshots and unresolved overlaps involving movers, and sends one
undoable update. It verifies the result by reading the board after commit.
It never saves the file. If verification fails after commit, inspect the
editor and undo the placement before retrying. An IPC session that loses
its connection refuses placement. File sessions keep their legacy handler.

The solver uses the combined front courtyard box, then the back courtyard
box, then KiCad's own item box if neither exists. Board containment uses
the Edge.Cuts bounding rectangle or an explicit `board_outline`. Cutouts
and concave edges still require a DRC check. Custom rotations can produce
conservative boxes. Use this tool before routing, since tracks do not follow
moved pads. Unsupported geometry or footprint children that kipy cannot
transform safely cause an error. The existing KiCad footprint rewrite
warning (#569) applies even after readback, since IPC cannot verify fields
absent from its messages.

**Real KiCad validation.** Run the following with kicad-python 0.9.3 and
a nightly that supports `api-server`. It starts a private server on a copy
of the test board and sends commands through the Python worker.

```sh
KICAD_PLACEMENT_CLI=/path/to/kicad-cli pytest --no-cov -qs tests/test_real_ipc_placement.py
```

On Linux with 10.99.0 build `4fe1ca2060`, the two movers went from 90° to
180° and −90° to 0°. Pad HPWL fell from 149.5 to 70.0 mm with no overlaps.
Readback confirmed the pad coordinates, net membership, custom field, models,
and unchanged locked and excluded parts. The board file stayed byte-identical.
A separate PCB Editor run confirmed that one Undo restored both placements.

**Offline validation.** `tests/test_suggest_placement.py` exercises the solver
with plain Python data. `tests/test_ipc_placement.py` uses kipy messages and
a mock editor for geometry, targeting, partial updates and commit failures.

### Board outlines and graphics

These commands operate on the live board in IPC sessions and leave saving
to the editor. An explicit `boardPath` or `pcbPath` must match the bound
board. Loss of an IPC session or an unverifiable target stops the operation.
If a connection breaks during commit and rollback cannot be confirmed,
inspect the board before retrying.

- Rectangles use a top-left origin, circles use a center, and polygon
  vertices are absolute. Coordinates support mm, mil and inch. Rounded
  rectangles use tangent lines and three-point arcs on the nanometre grid.
  Invalid or self-intersecting outlines are rejected before editing.
- Replacing an outline creates the new shapes and deletes the old board
  drawings on Edge.Cuts in one undo step. This includes cutouts. Neither
  clearing nor replacing removes footprint children or drilled holes.
- In a file session, `list_graphics` reads the file copy even when the
  board is open in KiCad. Reopen the project over IPC to edit it.
- Graphic edits keep the existing UUID. A polygon's `position` is the first
  vertex of its outer contour. KiCad recalculates dimension labels when
  endpoints move. If KiCad ignores a barcode move, the edit rolls back.
  Run DRC after editing individual edges, since one edit can open a contour.
- Hole and pad diameters are always in mm. NPTH pads use mask layers only.
  PTH pads also include all copper layers. Both use generated footprints.
- Board text and graphics accept enabled layer names, including
  `F.Silkscreen` and `B.Silkscreen` as aliases for `F.SilkS` and `B.SilkS`.
  Custom layer names require board layer lookup support in kipy and KiCad.
  Unknown or disabled layers return an error before editing.
- Text size and thickness use the position unit. For rotated text, the
  handler verifies the serialized angle after commit using a separate
  client with a 60-second timeout. Some KiCad builds report the requested
  angle but save zero. If verification fails, the handler attempts to remove
  the new text by UUID in a second undoable operation and reports the error.
  The drawing API requires the corresponding item types and transaction
  support in both kipy and KiCad. Older IPC versions may lack these.

**Automated contracts** run with `pytest tests/test_ipc_outline.py
tests/test_ipc_mounting_hole_position.py`. They use kipy messages and
mock board calls, including partial creation, rejected deletion, wrong
UUIDs and disconnection.

**Real KiCad** runs separately with
`KICAD_OUTLINE_CLI=/path/to/kicad-cli pytest -s tests/test_real_ipc_outline.py`.
This starts a private API server on a disposable board. A separate worker
exercises all eight commands. The test checks live geometry, injects a
failure before commit, compares restored UUIDs and data, explicitly saves
each outline and runs CLI DRC. Tested with kipy 0.9.3 and KiCad 10.99.0
build 4fe1ca2060. The isolated configuration lacks the MountingHole
library, which produces two library warnings for the generated footprints.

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

`edit_component` changes `newReference` and/or `value` on the PCB, not the schematic. Live edits update only the fields in one transaction. Use `save_project` to persist them. Footprint swaps require file mode; a mixed live request is rejected before either field is changed. If `committed` is `null`, inspect the editor before retrying: seeing the requested fields does not prove that the transaction closed.

- List all components
- Place a library component in one unsaved IPC transaction (KiCad 11 CLI required)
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

`route_differential_pair` creates two straight tracks in one IPC commit. Both
nets must already exist. The Python handler defaults to F.Cu and a 0.2 mm
edge gap. IPC cannot read the editor's current track width, so an omitted
width uses 0.25 mm as in `route_trace`. SWIG uses the board setting.
The tool rejects coordinates outside KiCad's range, including the offsets.
With kicad-python 0.7 or newer it checks the two track IDs after commit.
The reply keeps the requested nets in `diffPair` and adds `warnings` if KiCad
reassigned a net or the check failed. The tracks have already been committed.
The tool does not tune lengths, avoid obstacles or check clearance rules.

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

When multiple KiCad instances are running, set `KICAD_API_SOCKET` to the
intended IPC address (for example, `ipc:///tmp/kicad/second.sock`). An explicit
`connect(socket_path=...)` takes precedence. If the selected socket is
unavailable, the backend does not try another KiCad instance.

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

`batch_move_components` validates all references before moving anything. `dryRun`
does not start a commit. Side changes require kicad-python 0.8+ and KiCad 10.0.6+.
The batch creates one undo step. Side changes use a discarded preview commit
before applying the final placement. File mode saves by default. Live IPC leaves
edits unsaved unless `save: true` is explicit because of #569 below. Saving
includes other unsaved editor edits. If the file cannot be verified against a
snapshot, the moves remain in the editor and `saved` is false.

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
  server's copy nor the file changes. To work on the file, save the board,
  close it in KiCad and call `open_project`. A preview with `dryRun` still
  runs as a read.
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
3. **Footprint library access**: `place_component` accepts `componentId` or `footprint` and either `position` or flat `x`/`y` (`mm`, `inch`, `mil`). Use `Library:Footprint` to disambiguate local modules. A private KiCad 11 `kicad-cli api-server` loads the versioned `.kicad_mod` and flips back-side templates before placement. Missing libraries fail without creating placeholders. KiCad 10 users without this CLI can still use the SWIG file backend with the PCB closed. Live placement never saves or reloads the board. If verification fails after a commit, inspect the editor before retrying.
4. **Delete trace**: Falls back to SWIG (IPC API doesn't support direct deletion)
5. **Reconnect still requires IPC prerequisites**: Runtime reconnect only
   succeeds when KiCAD is running with IPC enabled and a board is available
6. **SWIG-pinned sessions stay SWIG**: after `create_project`/`open_project`
   runs on SWIG, the session does not switch to IPC mid-project (see Session
   Pinning above) — reopen the project while it is open in the GUI to use IPC
7. **Footprint updates lose data inside KiCad** (#569): `move_component`, `batch_move_components`,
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
