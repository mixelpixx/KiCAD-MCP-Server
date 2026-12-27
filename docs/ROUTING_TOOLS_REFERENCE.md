# Routing Tools Reference

Added in: v1.0.0, major expansion in v2.2.0-v2.2.3 (PR #44, @Kletternaut)

This document provides comprehensive documentation for the 13 routing tools available in the KiCAD MCP Server. These tools cover basic trace routing, advanced operations like differential pairs, net management, trace operations, and copper zone management.

## Basic Routing (3 tools)

### add_net

Create a new net on the PCB.

**Parameters:**

| Parameter | Type   | Required | Description    |
| --------- | ------ | -------- | -------------- |
| name      | string | Yes      | Net name       |
| netClass  | string | No       | Net class name |

**Usage Notes:**

- Creates a new net that can be assigned to traces and pads
- If the net already exists, it will be reused
- Net class assignment is optional; defaults to "Default" if not specified

**Example:**

```json
{
  "name": "VCC_3V3",
  "netClass": "Power"
}
```

---

### route_trace

Route a trace segment between two XY points on a fixed layer.

**Parameters:**

| Parameter | Type   | Required | Description                                 |
| --------- | ------ | -------- | ------------------------------------------- |
| start     | object | Yes      | Start position with x, y, and optional unit |
| end       | object | Yes      | End position with x, y, and optional unit   |
| layer     | string | Yes      | PCB layer                                   |
| width     | number | Yes      | Trace width in mm                           |
| net       | string | Yes      | Net name                                    |

**Usage Notes:**

- WARNING: Does NOT handle layer changes
- If start and end are on different copper layers, use `route_pad_to_pad` instead, which automatically inserts a via
- Coordinates use mm by default unless unit is specified
- This is a low-level tool; prefer `route_pad_to_pad` for component-to-component routing

**Example:**

```json
{
  "start": { "x": 100.0, "y": 50.0, "unit": "mm" },
  "end": { "x": 120.0, "y": 50.0, "unit": "mm" },
  "layer": "F.Cu",
  "width": 0.25,
  "net": "GND"
}
```

The standalone Python JSON-RPC server also accepts `points`, an ordered list of two or more `[x, y]` pairs in mm, and an optional `netName`. If you supply both forms, `points` takes precedence over `start` and `end`. A named net must already exist on the board.

Each consecutive pair creates a segment on the same layer. The server rejects the entire path before drawing if a coordinate falls outside KiCad's range (-2147.483648 to 2147.483647 mm) or two consecutive points coincide at nanometre precision. In a live editor one Undo removes the entire route.

```json
{
  "points": [
    [105, 106],
    [112, 106],
    [119, 113],
    [127, 113]
  ],
  "layer": "F.Cu",
  "width": 0.3,
  "netName": "SENSE"
}
```

---

### route_pad_to_pad

PREFERRED tool for pad-to-pad routing. Looks up pad positions automatically, detects the net from the pad, and automatically inserts a via if the two pads are on different copper layers.

**Parameters:**

| Parameter | Type          | Required | Description                                               |
| --------- | ------------- | -------- | --------------------------------------------------------- |
| fromRef   | string        | Yes      | Reference of the source component (e.g. 'U2')             |
| fromPad   | string/number | Yes      | Pad number on the source component (e.g. '6' or 6)        |
| toRef     | string        | Yes      | Reference of the target component (e.g. 'U1')             |
| toPad     | string/number | Yes      | Pad number on the target component (e.g. '15' or 15)      |
| layer     | string        | No       | PCB layer (default: F.Cu)                                 |
| width     | number        | No       | Trace width in mm (default: board default; 0.25 over IPC) |
| net       | string        | No       | Net name override (default: auto-detected from pad)       |

**Usage Notes:**

- This is the PREFERRED tool for routing between component pads
- Automatically looks up pad positions - no need to query them separately
- Auto-detects the net from the source pad
- Critically: if pads are on different copper layers (e.g., one on F.Cu and one on B.Cu), automatically inserts a via at an appropriate position to complete the connection
- Always use this instead of `route_trace` when routing between named component pads
- Via is placed at the start pad's X coordinate to avoid stacking issues with back-to-back mirrored connectors

**Example:**

```json
{
  "fromRef": "U2",
  "fromPad": "6",
  "toRef": "U1",
  "toPad": "15",
  "width": 0.25
}
```

---

## Vias (1 tool)

### add_via

Add a via to the PCB.

**Parameters:**

| Parameter | Type   | Required | Description                               |
| --------- | ------ | -------- | ----------------------------------------- |
| position  | object | Yes      | Via position with x, y, and optional unit |
| net       | string | Yes      | Net name                                  |
| viaType   | string | No       | Via type: only "through" is supported     |

**Usage Notes:**

- Through vias connect all layers (default). Blind, buried and micro vias are
  refused, because neither schema has parameters for their layer pair
- Position coordinates use mm when `unit` is omitted
- A net that does not exist on the board is an error, not a via without a net
- JSON-RPC callers can send `x`, `y` (mm), `diameter`, `drill` and `netName`
  instead

**Example:**

```json
{
  "position": { "x": 110.0, "y": 50.0, "unit": "mm" },
  "net": "GND",
  "viaType": "through"
}
```

---

## Advanced Routing (2 tools)

### route_differential_pair

Route a differential pair as two parallel straight segments.

**Parameters:**

| Parameter   | Type   | Required | Description                                     |
| ----------- | ------ | -------- | ----------------------------------------------- |
| startPos    | object | Yes      | Start of the pair's centreline: `{x, y, unit?}` |
| endPos      | object | Yes      | End of the pair's centreline: `{x, y, unit?}`   |
| layer       | string | Yes      | PCB layer                                       |
| width       | number | Yes      | Trace width in mm                               |
| gap         | number | Yes      | Edge-to-edge gap between the two traces in mm   |
| positiveNet | string | Yes      | Positive net name                               |
| negativeNet | string | Yes      | Negative net name                               |

**Usage Notes:**

- Used for high-speed signals like USB, Ethernet, HDMI, etc.
- Maintains controlled impedance through consistent trace width and gap
- Each trace's centreline is offset (gap + width) / 2 from the path, so the
  copper between them is exactly `gap`
- Looking from `startPos` to `endPos` on the board (y down), the positive trace
  runs on the right and the negative on the left
- The segments are straight and do not end on pads; join them to the pads with
  `route_trace` or `route_pad_to_pad`

**Example:**

```json
{
  "startPos": { "x": 20, "y": 30, "unit": "mm" },
  "endPos": { "x": 45, "y": 30, "unit": "mm" },
  "layer": "F.Cu",
  "width": 0.2,
  "gap": 0.2,
  "positiveNet": "USB_DP",
  "negativeNet": "USB_DN"
}
```

---

### copy_routing_pattern

Copy routing pattern (traces and vias) from a group of source components to a matching group of target components.

**Parameters:**

| Parameter       | Type          | Required | Description                                                                               |
| --------------- | ------------- | -------- | ----------------------------------------------------------------------------------------- |
| sourceRefs      | array[string] | Yes      | References of the source components (e.g. ['U1', 'R1', 'C1'])                             |
| targetRefs      | array[string] | Yes      | References of the target components in same order as sourceRefs (e.g. ['U2', 'R2', 'C2']) |
| includeVias     | boolean       | No       | Also copy vias (default: true)                                                            |
| allowSharedNets | boolean       | No       | Opt in to copying whole nets with pads outside the source group (default: false)          |
| traceWidth      | number        | No       | Override trace width in mm (default: keep original width)                                 |

**Usage Notes:**

- The offset is calculated automatically from the position difference between the first source and first target component
- Useful for replicating routing between identical circuit blocks
- Component arrays must be in matching order (sourceRefs[0] maps to targetRefs[0], etc.)
- The live IPC path requires matching numbered pads at the same relative positions and on the same layers. It maps source nets one-to-one onto target nets. It rejects ambiguous mappings and sources with no connected pads.
- Live IPC skips exact matches on the target nets and returns their count in `skippedExisting`. If all items match, no commit is made.
- Selection is by **entire net**, not a local rectangle. Both backends refuse nets with pads outside the source group unless `allowSharedNets` is explicitly true. This can include power rails.
- KiCad 11 IPC uses `kicad-cli api-server` and two DRC runs on temporary copies with zone refill. New error-level findings block the edit. Existing errors may remain. Inspect `drc`, `netMapping` and `resultingNetCounts`; run DRC on the final board before saving.
- At 499 or more unconnected-item or clearance findings, or 199 or more of any other type, in either report, KiCad may have truncated the list. For unconnected items only, the tool skips that comparison and warns; any other full list blocks the copy.
- After a lost commit reply, the tool checks the new track and via IDs. `committed: true` means the edit landed, even if the resulting nets differ. `committed: false` means no edit was made. With `committed: null`, inspect the board in KiCad before retrying.
- The legacy SWIG file path does not run this preflight or map target nets. It still supports geometric selection for source pads without nets.
- Vias are copied by default unless includeVias is set to false
- Original trace widths are preserved unless traceWidth override is specified

**Example:**

```json
{
  "sourceRefs": ["U1", "R1", "C1"],
  "targetRefs": ["U2", "R2", "C2"],
  "includeVias": true
}
```

---

## Net Management (2 tools)

### get_nets_list

Get a list of all nets in the PCB with optional statistics.

**Parameters:**

| Parameter    | Type    | Required | Description                                               |
| ------------ | ------- | -------- | --------------------------------------------------------- |
| includeStats | boolean | No       | Add per-net track count, total track length and via count |
| unit         | string  | No       | Unit for track lengths: "mm" (default), "mil" or "inch"   |

**Usage Notes:**

- Returns all nets present in the board
- With `includeStats`, each net gets
  `"stats": {"trackCount": 2, "trackLength": 25.4, "viaCount": 1}` and the
  response gets `"unit"`. Nets with no copper report zeros.
- `trackLength` sums straight tracks and arcs (arc length). On the IPC
  backend only straight segments are counted, because the IPC backend's
  `get_tracks()` returns straight segments only.
- An unsupported `unit` is an error rather than silently treated as mm
- Useful for verifying net connectivity and routing completeness

**Example:**

```json
{
  "includeStats": true,
  "unit": "mm"
}
```

---

### create_netclass

Create a new net class with custom design rules.

**Parameters:**

| Parameter   | Type   | Required | Description               |
| ----------- | ------ | -------- | ------------------------- |
| name        | string | Yes      | Net class name            |
| traceWidth  | number | No       | Default trace width in mm |
| clearance   | number | No       | Clearance in mm           |
| viaDiameter | number | No       | Via diameter in mm        |
| viaDrill    | number | No       | Via drill size in mm      |

**Usage Notes:**

- Net classes define design rules for groups of nets
- Common use cases: power nets (wider traces), high-speed signals (controlled impedance)
- Live IPC creates or updates the definition in the open project. New classes start
  from the routing values exposed for Default. Check `persisted: false` and call
  `save_project` explicitly to save the project and any other pending edits.
- KiCad 11 RC1 does not provide an IPC setter for membership or retain microvia
  dimensions sent through `SetNetClasses`. Live calls with nonempty `nets`,
  `uviaDiameter` or `uviaDrill` fail before changing the definition. Save and close
  the board and use file mode for these options or `assign_net_to_class`.
- All measurements in mm

**Example:**

```json
{
  "name": "Power",
  "traceWidth": 0.5,
  "clearance": 0.3,
  "viaDiameter": 0.8,
  "viaDrill": 0.4
}
```

---

## Trace Operations (3 tools)

### delete_trace

Delete traces from the PCB. Can delete by UUID, position, or bulk-delete all traces on a net.

**Parameters:**

| Parameter   | Type    | Required | Description                                                 |
| ----------- | ------- | -------- | ----------------------------------------------------------- |
| traceUuid   | string  | No       | UUID of a specific trace to delete                          |
| position    | object  | No       | Delete trace nearest to this position (x, y, optional unit) |
| net         | string  | No       | Delete all traces on this net (bulk delete)                 |
| layer       | string  | No       | Filter by layer when using net-based deletion               |
| includeVias | boolean | No       | Include vias in net-based deletion                          |

**Usage Notes:**

- Three deletion modes: by UUID (specific), by position (nearest), or by net (bulk)
- Position-based deletion finds the closest trace to the specified coordinates
- Net-based deletion can be filtered by layer
- Vias are excluded from net-based deletion by default unless includeVias is true

**Example (bulk delete):**

```json
{
  "net": "GND",
  "layer": "F.Cu",
  "includeVias": false
}
```

---

### query_traces

Query traces on the board with optional filters by net, layer, or bounding box.

**Parameters:**

| Parameter   | Type   | Required | Description                                                   |
| ----------- | ------ | -------- | ------------------------------------------------------------- |
| net         | string | No       | Filter by net name                                            |
| layer       | string | No       | Filter by layer name                                          |
| boundingBox | object | No       | Filter by bounding box region (x1, y1, x2, y2, optional unit) |
| unit        | string | No       | Unit for coordinates: "mm" or "inch"                          |

**Usage Notes:**

- Returns trace information including UUID, position, width, layer, and net
- Filters can be combined (e.g., specific net on specific layer)
- Bounding box uses rectangular region defined by opposite corners
- Useful for analyzing routing in specific board regions or on specific nets

**Example:**

```json
{
  "net": "VCC_3V3",
  "layer": "F.Cu"
}
```

---

### modify_trace

Modify an existing trace (change width, layer, or net).

**Parameters:**

| Parameter | Type   | Required | Description                 |
| --------- | ------ | -------- | --------------------------- |
| traceUuid | string | Yes      | UUID of the trace to modify |
| width     | number | No       | New trace width in mm       |
| layer     | string | No       | New layer name              |
| net       | string | No       | New net name                |

**Usage Notes:**

- Requires the trace UUID, which can be obtained from `query_traces`
- At least one modification parameter (width, layer, or net) must be provided
- Use with caution when changing nets - ensure electrical correctness
- Width changes are useful for adjusting impedance or current capacity

**Example:**

```json
{
  "traceUuid": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
  "width": 0.5
}
```

---

## Copper Zones (3 tools)

### add_copper_pour

Add a copper pour (ground/power plane) to the PCB.

**Parameters:**

| Parameter | Type          | Required | Description                                                                               |
| --------- | ------------- | -------- | ----------------------------------------------------------------------------------------- |
| layer     | string        | Yes      | PCB layer                                                                                 |
| net       | string        | Yes      | Net name                                                                                  |
| clearance | number        | No       | Clearance in mm                                                                           |
| outline   | array[object] | No       | Array of {x, y} points defining the pour boundary. If omitted, the board outline is used. |

**Usage Notes:**

- Copper pours are typically used for ground and power planes
- If no outline is specified, the pour fills the entire board area
- Custom outlines are defined as arrays of coordinate points
- Clearance defines the minimum distance from other copper features
- After adding a pour, use `refill_zones` to fill it

**Example:**

```json
{
  "layer": "B.Cu",
  "net": "GND",
  "clearance": 0.2,
  "outline": [
    { "x": 10.0, "y": 10.0 },
    { "x": 90.0, "y": 10.0 },
    { "x": 90.0, "y": 60.0 },
    { "x": 10.0, "y": 60.0 }
  ]
}
```

---

### add_copper_keepout

Add a rule area that keeps copper zone fills out of a polygon. Tracks, vias, pads and footprints remain allowed, so this can clear the planes beneath a PCB antenna without blocking its traces.

The named board must be open in KiCad with IPC enabled. The tool validates every requested copper layer against that board, creates the rule area in one undo transaction, reads back its ID, layers, outline and flags, then refills zones. Save the board separately. An `applied_not_refilled` or `applied_readback_mismatch` result means the rule area was created but needs inspection before relying on it.

```json
{
  "boardPath": "/path/to/board.kicad_pcb",
  "name": "Antenna plane clearance",
  "layers": ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"],
  "points": [
    { "x": 10, "y": 10 },
    { "x": 50, "y": 10 },
    { "x": 50, "y": 40 },
    { "x": 10, "y": 40 }
  ]
}
```

The tool does not validate a Freerouting export/import round trip; check that separately if the board will be autorouted.

---

### refill_zones

Refill all copper zones on the board.

**Parameters:**

None

**Usage Notes:**

- WARNING: SWIG path has known segfault risk (see KNOWN_ISSUES.md)
- Prefer using IPC backend (KiCAD open) or triggering zone fill via KiCAD UI instead
- Required after adding or modifying copper pours to calculate the filled areas
- Recalculates all zone fills based on current board state
- May take several seconds on complex boards with many zones

**Example:**

```json
{}
```

---

## Example Workflows

### Point-to-Point Routing with route_pad_to_pad

The simplest and most robust approach for connecting component pads:

```json
// Connect pin 1 of U1 to pin 5 of R1
{
  "tool": "route_pad_to_pad",
  "params": {
    "fromRef": "U1",
    "fromPad": "1",
    "toRef": "R1",
    "toPad": "5",
    "width": 0.25
  }
}
```

This automatically:

- Looks up the exact pad positions
- Detects the net from the pads
- Creates the trace on the appropriate layer
- Inserts a via if the pads are on different copper layers

### Differential Pair Routing (USB, Ethernet)

For high-speed differential signals like USB D+ and D-:

```json
// 1. Create nets if needed
{
  "tool": "add_net",
  "params": {"name": "USB_DP"}
}
{
  "tool": "add_net",
  "params": {"name": "USB_DN"}
}

// 2. Route the differential pair
{
  "tool": "route_differential_pair",
  "params": {
    "startPos": {"x": 20, "y": 30, "unit": "mm"},
    "endPos": {"x": 45, "y": 30, "unit": "mm"},
    "layer": "F.Cu",
    "width": 0.2,
    "gap": 0.2,
    "positiveNet": "USB_DP",
    "negativeNet": "USB_DN"
  }
}
```

### Replicating Routing Patterns

For repeated circuit blocks (e.g., multiple identical LED drivers):

```json
// Route the first instance (U1, R1, C1) manually, then copy to others
{
  "tool": "copy_routing_pattern",
  "params": {
    "sourceRefs": ["U1", "R1", "C1"],
    "targetRefs": ["U2", "R2", "C2"],
    "includeVias": true
  }
}

// Copy the same pattern to a third instance
{
  "tool": "copy_routing_pattern",
  "params": {
    "sourceRefs": ["U1", "R1", "C1"],
    "targetRefs": ["U3", "R3", "C3"],
    "includeVias": true
  }
}
```

### Adding a Ground Plane

```json
// 1. Create the copper pour on bottom layer
{
  "tool": "add_copper_pour",
  "params": {
    "layer": "B.Cu",
    "net": "GND",
    "clearance": 0.2
  }
}

// 2. Fill the zones
{
  "tool": "refill_zones",
  "params": {}
}
```

Note: Use the IPC backend (keep KiCAD open) when using refill_zones to avoid potential segfaults with the SWIG backend.

---

## Source Files

- **TypeScript Tool Definitions**: `src/tools/routing.ts`
- **Python Implementation**: `python/commands/routing.py`
