# Freerouting Integration Guide

**Added in:** v2.2.3 (PR #68, contributor: @jflaflamme)

Freerouting is an open-source autorouter that can automatically route PCB traces. This integration lets you run Freerouting directly from MCP tools without leaving your AI-assisted design workflow.

---

## How It Works

The autorouter uses the Specctra DSN/SES interchange format:

1. Export the current PCB to Specctra DSN format
2. Run Freerouting CLI on the DSN file
3. Import the routed SES result back into the PCB
4. Save the board

The `autoroute` tool performs all four steps in a single call.

---

## Prerequisites

### Freerouting JAR

Download the Freerouting executable JAR:

```bash
mkdir -p ~/.kicad-mcp
curl -L -o ~/.kicad-mcp/freerouting.jar \
  https://github.com/freerouting/freerouting/releases/download/v2.0.1/freerouting-2.0.1-executable.jar
```

The default location is `~/.kicad-mcp/freerouting.jar`. You can override this with:

- The `freeroutingJar` parameter on any tool call
- The `FREEROUTING_JAR` environment variable

### Java Runtime (Option A -- Direct Execution)

Freerouting 2.x requires Java 21 or higher, and newer releases need more — Freerouting
2.4.x is built for **Java 25**. The integration reads the required version from the JAR
itself, so `check_freerouting` reports it as `java.required_version`.

```bash
# Ubuntu/Debian (use the version check_freerouting reports)
sudo apt install openjdk-21-jre

# macOS (Homebrew's JDK is keg-only, not on PATH — it is still found automatically)
brew install openjdk

# Verify
java -version
```

### Docker or Podman (Option B -- No Java Install Needed)

If you do not have a suitable Java installed, the integration automatically falls back to Docker or Podman using the `eclipse-temurin:<required version>-jre` image (`eclipse-temurin:21-jre` for Freerouting 2.0–2.3, `eclipse-temurin:25-jre` for 2.4.x).

```bash
# Pull the image once: 25-jre for Freerouting 2.4.x, 21-jre for 2.0-2.3
docker pull eclipse-temurin:25-jre

# Or with Podman
podman pull eclipse-temurin:25-jre
```

### Automatic Runtime Detection

The autorouter checks for runtimes in this order:

1. Local Java meeting the JAR's requirement (direct execution, fastest) — checked in
   `JAVA_HOME`, `PATH`, Homebrew's `openjdk`, `/usr/bin/java`, `/usr/local/bin/java`
2. Docker (container execution)
3. Podman (container execution)

If none are available, an error is returned with installation instructions.

---

## Tools Reference

### `check_freerouting`

Verify that prerequisites are installed before running the autorouter.

**Parameters:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `freeroutingJar` | string | No | Path to freerouting.jar to check |

**Returns:** Java availability, version, Docker status, JAR location

**Example:**

```
Check if Freerouting is ready on my system.
```

### `autoroute`

Run the full autorouting workflow (export DSN, route, import SES).

**Parameters:**
| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `boardPath` | string | No | Current board | Path to .kicad_pcb file |
| `freeroutingJar` | string | No | ~/.kicad-mcp/freerouting.jar | Path to freerouting.jar |
| `maxPasses` | number | No | 20 | Maximum routing passes |
| `timeout` | number | No | 300 | Seconds to wait for Freerouting. It is killed after that, and nothing it routed is kept |
| `jobTimeout` | number | No | `timeout` minus 10 % (60–120 s); none when `timeout` < 120 s | Seconds Freerouting may route before it stops by itself and writes what it has (`--router.job_timeout`). Needs Freerouting 2.4 or later (older versions stop but write no session file). `0` passes no budget |
| `routerSettings` | object | No | none | Freerouting settings for this run, e.g. `{"autorouter.priority_net_classes": ["DIFF"], "autorouter.plane_as_priority": true}`. Each is passed as `--router.<name>=<value>`. Freerouting skips a setting it does not know (a typo, or one the installed jar lacks) and keeps routing; those come back in `router_settings_rejected`. `autorouter.priority_net_classes` and `autorouter.plane_as_priority` are on Freerouting master only (merged 2026-11-07), not in a v2 release. With `attempts` above 1 the thread count (`max_threads`, `autorouter.max_threads`, `optimizer.max_threads`) is refused: best-of-N runs single-threaded so the attempts stay comparable |
| `kicadRules` | boolean | No | true | Pass the board's `.kicad_dru` and `.kicad_pro` to Freerouting in `-de` (see below). `false` leaves them out |

**KiCad custom rules.** A DSN carries only the net-class clearances. The board's custom rules
(`.kicad_dru`: isolation between voltage domains, larger or smaller clearances in an area) and
its minimum track width (`.kicad_pro`) are lost on the way, and the KiCad DRC then rejects
copper that Freerouting thought was legal. Freerouting master after 2.5.0 reads both files
itself (freerouting #1121, #1130), so `autoroute` stages copies beside the DSN and names them in
`-de`. The reply's `kicad_rules` reports `applied` and `ignored` files and the rules Freerouting
could only approximate (`warnings`: creepage applied as the same rule's clearance, a condition
it cannot evaluate applied wherever it may match, constraint types it does not translate).
Freerouting 2.2.0 to 2.5.0 log the files as unknown and route on; `kicad_rules.ignored` then
lists them. 2.0.x and 2.1.0 (the 2.0.1 jar linked above among them) read only the argument after
`-de` and skip the rest without a word; `kicad_rules.unconfirmed` lists files the log does not
mention, since without a "Using the KiCad ..." line the router did not use them. Either way the
reply carries a note to check the result with KiCad's DRC.

An explicit `routerSettings: {"neck_width_um": ...}` overrides the `.kicad_pro` minimum track
width: Freerouting ranks every user-given setting above the project file (freerouting #1130). It is
also the way around `connection_width` DRC errors from neck-downs narrower than that minimum on
Freerouting 2.5.0 and earlier. freerouting #1135 (merged 2026-11-16, not yet in a release) makes the
default neck width the larger of the minimum track width and the minimum connection width.

When Freerouting stops at its time budget, the result has `time_budget_reached: true` and the board holds
the partial routing; `run_drc` lists what is still unconnected.

**Example:**

```
Autoroute the current board using Freerouting with a 5-minute timeout.
```

### `export_dsn`

Export the PCB to Specctra DSN format for manual routing workflows.

On KiCad 11, the live route exports a temporary copy of the board and project
with `kicad-cli pcb export specctra`. Unsaved placement and net-class changes
are included. `boardPath` must match the open board in an IPC-pinned session.
Use a `.dsn` destination. The CLI result reports the classes actually emitted;
unused project classes may not appear. A failed live export is not retried on
stale data. An explicit saved board can also be exported without SWIG when no
board is open. This does not add SES import or run FreeRouting.

**Parameters:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `boardPath` | string | No | Path to .kicad_pcb file (default: current board) |
| `outputPath` | string | No | Output DSN file path (default: same directory as board) |

KiCad 11 marks existing unlocked tracks as `protect`, where KiCad 10 wrote
`route`, so a router may leave them as they are.

The KiCad 11 CLI supplies its own edge keepouts. On the KiCad 10 SWIG path,
round holes and cut-outs on Edge.Cuts are written as keepouts enlarged to the board's
copper-to-edge clearance. Freerouting otherwise keeps tracks away from them by the ordinary
track clearance only, which puts routes inside the edge clearance around mounting holes.
`autoroute` exports the DSN the same way.

### `import_ses`

Import a routed Specctra SES file back into the PCB.

**Parameters:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `sesPath` | string | Yes | Path to the .ses file to import |
| `boardPath` | string | No | Path to .kicad_pcb file (default: current board) |

KiCad aborts the whole import when the SES `(placement ...)` block names a reference that
is not on the board, for example after the DSN export renamed duplicate `REF**` references
to `REF**_1`, `REF**_2`. `import_ses` therefore drops the placement entries whose reference
is missing from the board or not unique on it, and lists them in `placementSkipped`; the
other entries still apply, so parts moved in Freerouting's GUI move on the board too.
`autoroute` drops the whole block, since its headless run never moves parts.

If KiCad still rejects the file, the tool returns `success: false`, both here and in
`autoroute`, and saves nothing. A failed import has usually already removed the board's
unlocked tracks in memory, so reopen the board from disk before saving.

**Via drills.** KiCad's SES import keeps each via padstack's drill, except when it equals the
Default netclass's via drill: KiCad stores that one as undefined, and it then resolves through the
via's net's own class. So on a board whose Default via drill is 0.3 mm, a 0.5/0.3 mm via on a net
whose class asks for 0.8/0.4 vias would come back with a 0.4 mm drill and a 0.05 mm annular ring.
Your board is affected only if some net's class has a different via drill from Default and a via
padstack's drill matches Default's. Both `import_ses` and `autoroute` put the drill back from the
padstack's name (`Via[0-5]_500:300_um` is 500 um with a 300 um drill) on every via the import
created, and report it in `viaDrillsRestored` (`{"count": 1, "changes": {"0.5/0.4 -> 0.5/0.3 mm": 1}}`).
Vias KiCad kept right are left alone.

---

## Workflows

### Automated (Recommended)

A single tool call handles everything:

```
1. Open the project
2. Check Freerouting dependencies
3. Run autoroute with max 10 passes
4. Run DRC to verify the result
5. Export Gerbers
```

### Manual DSN/SES Workflow

For advanced users or external autorouters:

```
1. Export the board to Specctra DSN format
2. (Run Freerouting GUI or another autorouter externally)
3. Import the routed SES file
```

This is useful when you want to:

- Use the Freerouting GUI for interactive routing
- Use a different autorouter that supports DSN/SES
- Route the board on a different machine

---

## Configuration

### Environment Variable

Set `FREEROUTING_JAR` in your MCP client configuration to avoid specifying the path on every call:

```json
{
  "mcpServers": {
    "kicad": {
      "command": "node",
      "args": ["/path/to/KiCAD-MCP-Server/dist/index.js"],
      "env": {
        "FREEROUTING_JAR": "/path/to/freerouting.jar"
      }
    }
  }
}
```

---

## Troubleshooting

### "Neither Java 21+ nor Docker found"

The number is the version your Freerouting JAR requires. Install that Java or Docker/Podman. See the Prerequisites section above.

### "Java found but version < 21" (or < 25)

The Freerouting JAR needs a newer Java than the one found. Either:

- Upgrade your Java installation, or point `JAVA_HOME` at a newer one
- Install Docker as a fallback

### Timeout Errors

For complex boards, increase the timeout:

```
Autoroute with timeout 600 and max passes 30.
```

### Routing Quality

If the autorouter does not route all connections:

- Increase `maxPasses` (default: 20)
- Check that your design rules allow the autorouter enough clearance
- Run DRC after autorouting to identify any violations
- Consider routing critical traces manually first, then autorouting the rest

### Docker Permission Errors

If Docker reports permission errors:

```bash
# Add your user to the docker group
sudo usermod -aG docker $USER
# Log out and back in for the change to take effect
```

---

## Source Files

- TypeScript tool definitions: `src/tools/freerouting.ts`
- Python implementation: `python/commands/freerouting.py`
- Tests: `tests/test_freerouting.py`
