# Changelog

All notable changes to the KiCAD MCP Server project are documented here.

## [Unreleased]

### New Features

- **Live footprint text (#681).** `move_footprint_text` edits a single field or
  plain text item without rewriting its footprint. Use file mode to change rotation.

- **Live Specctra export (#681).** `export_dsn` uses a copy of the open board and
  project on KiCad 11, including unsaved edits. KiCad 10 keeps its SWIG exporter.

- **Live routing copies (#723).** `copy_routing_pattern` maps target nets, skips
  matching copper and checks a temporary copy before editing the open board.
  It flags truncated DRC reports and verifies new IDs after a lost commit reply.

- **Board text mirroring and rotation checks (#704).** Set `mirror: true` on
  `add_board_text` to mirror the label. If KiCad cannot preserve the requested
  rotation, the IPC backend reports an error and attempts to remove the label.

- **`route_differential_pair` now supports live IPC (#708).** Both tracks
  are created in one undo step. A busy editor leaves the board file untouched.
  The tool rejects out-of-range endpoints after applying the pair offset.

- **`suggest_placement` over IPC** previews placements on the board open in
  KiCad. Set `apply: true` to move and rotate components in one undoable
  commit. Save in KiCad to persist the changes.
- **IPC-only startup** lets the server run with `KICAD_BACKEND=ipc` when
  `pcbnew` is missing or its native module cannot load. A live IPC connection
  is required. Only IPC tools are available in this mode (#681).

- **Live net class definitions (#681).** `create_netclass` edits the open project
  and verifies the result. Save explicitly with `save_project`. Net assignment
  and microvia settings still require file mode.

- **Live PCB groups (#681).** `group_components` groups footprints in one KiCad
  edit, checks membership and leaves saving to the caller.

- **Saved net colors (#681).** `set_net_color` accepts `boardPath` without a
  loaded SWIG board. Close the target project first: KiCad 11 IPC exposes net
  class colors but cannot set individual net overrides.

- **`get_board_extents` and `get_board_2d_view` follow the board open in
  KiCad.** With KiCad running and the board open, extents are read over IPC
  and the preview renders a temporary copy of the board and its project, so
  unsaved edits and project text variables appear. The board file on disk is
  not touched; a `pcbPath` other than the open board still renders that file
  (#692).

- **Live courtyard checks (#703).** `check_courtyard_overlaps` includes unsaved
  placements and Edge.Cuts inside footprints. Live courtyard bounds are approximate.

- **More tools work on the board open in KiCad (#681).** With KiCad running and
  the board open, these now read or edit it over IPC, unsaved changes included:
  - `get_component_list`, `get_component_properties`, `get_component_geometry`
    and `find_component` read footprints. `find_component` also accepts a
    `footprint` filter. Courtyard bounds derived from drawings are marked
    `courtyardApproximate`.
  - `get_pad_position`, `get_pads` and `get_net_pads` read pads. KiCad may not
    send net codes, so filter by net name.
  - `get_ratsnest` and `estimate_airwire_lengths` use live pad positions.
  - `export_3d` exports unsaved board edits to STEP, VRML and, with a compatible
    KiCad CLI, STL. STL is also available for saved boards.
  - `get_layer_list` returns the layer names defined on the board.
  - `query_zones` reads outlines, priority and fill, and accepts `mil`.
  - `check_placement_clearance` checks live footprints.
  - `check_clearance` measures between live items. The live answer is an estimate
    from bounding boxes.
  - `get_design_rules` reads the rules of the project open in KiCad.
  - `run_drc` and `get_drc_violations` check the open board, unsaved edits and
    custom rules included. If KiCad does not answer, they return an error instead
    of checking the saved file.
  - `export_bom` exports live footprints.
  - `export_gerber` requires a new or empty directory for live exports.
    `export_pdf` and `export_svg` use the exact requested filename without
    a board-name prefix. Live PDFs scale to fit the board's paper by default.
  - `batch_move_components`, `align_components`, `duplicate_component` and
    `place_component_array` edit the open board and roll back if a step fails.
    The edits stay unsaved until the board is saved; `batch_move_components`
    can save them with `save: true`.

- **`route_trace` accepts `points`.** The standalone JSON-RPC schema advertised a
  list of waypoints and `netName`, but both were ignored. A route through several
  points now adds connected tracks, over IPC and in file mode. An unknown net is
  refused instead of leaving copper without a net. Out-of-range coordinates
  and consecutive waypoints that would create a zero-length track are
  rejected before any part of the route is drawn.

- **Live stackup (#697).** `get_stackup` reads unsaved changes from the open
  board over IPC and uses the saved file otherwise. Disabled non-copper layers
  no longer prevent reading the rest of the stackup.
- **Live board outlines and graphics (#696).** `add_board_outline`,
  `replace_board_outline`, `clear_board_outline`, `list_graphics`,
  `update_graphic` and `delete_graphic` now work on the open board over IPC.
  Each edit is a single undo step. Save the board to write changes to disk.
  An oversized corner radius now returns an error instead of being reduced
  to fit the board.

- **`add_mounting_hole`** now places a footprint with a plated or non-plated
  through-hole pad over IPC. On both backends the drill and pad diameters
  stay in millimeters even when the position uses inches or mils.

- **`set_board_origin` and `get_board_origin`** now use IPC on the board open
  in KiCad. Save the board to persist changes. For offline boards, both tools
  use the `.kicad_pcb` setup section directly instead of loading it with pcbnew.

- **`add_gnd_stitching_vias`: `verifyWithDrc`.** The placement check knows the
  net-class clearance only, so custom `.kicad_dru` rules (a 0.6 mm
  field-I/O separation, say) were broken by two vias on a real 4-layer board.
  With `verifyWithDrc: true` the tool writes a copy of the board with its
  `.kicad_pro` and `.kicad_dru` to a temporary folder, runs
  `kicad-cli pcb drc --refill-zones` on it and takes back every placed via
  that a clearance-type violation names; `summary.drc_rejected` lists them with the rule. kicad-cli
  lists at most 199 violations of one type, so while a via-related type comes
  back at that limit DRC runs again without the vias already taken back
  (`summary.drc_runs`); a limit filled by older violations is named in
  `summary.drc_note`. On a kicad-cli without `--refill-zones` (before KiCad
  10, probed as `run_drc` does) violations against zone fills are skipped and
  the note says so. A run that writes no report puts kicad-cli's own message
  in the note. The DRC runs get 480 s together; past that the vias still on
  the board stay and the note says to run `run_drc`. The rules come from the
  `.kicad_pro` and `.kicad_dru` on disk, so save the project first if they
  changed in this session. The tool now has the long command timeout on the
  Node side. Default off.
- **`add_gnd_stitching_vias` refuses a via below the board's minimums.** A
  `viaSize`, `viaDrill` or annular ring under Board Setup > Constraints breaks
  a rule at every via at once, so the call fails before placing anything and
  names the minimums. The 0.6/0.3 mm default is refused the same way on a
  board that asks for more.

- **`summarize_vias` and `summarize_net_copper` work over IPC.** With KiCad
  running and the board open, both read the board from KiCad through the IPC
  API and return the same results as the `pcbnew` path. `analysis_geom.py`
  no longer imports `pcbnew` when it loads, one step towards KiCad 11, which
  has no SWIG bindings (#681).

- **`audit_via_nets` no longer needs `pcbnew`.** It compares two saved board
  snapshots, the file on disk and another file or a Git revision, by reading
  the board files directly instead of loading them with `pcbnew.LoadBoard`.
  Boards in KiCad 9's net-code format and KiCad 10's net-by-name format are
  both read; KiCad 5 boards are refused with an error (#681).

- **Live library footprint placement (#681).** `place_component` places a real
  library footprint on the board open in KiCad 11 over IPC, without reloading
  the board, taking `componentId` or `footprint` and either `position` or flat
  `x`/`y`. A missing footprint fails without leaving a placeholder, and live
  placement needs a local library and the KiCad 11 CLI. Save explicitly.

- **Live reference and value edits (#681).** `edit_component` changes a
  footprint's reference and value in one unsaved live edit over IPC, without
  rewriting the footprint: pads, 3D models, position and orientation are left
  untouched. Footprint replacement still requires file mode, and the schematic
  is not updated.

### New Tools

- **`create_footprint_from_image`** converts a PNG or JPEG logo into a reusable
  silkscreen footprint with a specified width in millimetres. It preserves
  holes and excludes the logo from the BOM and position files (#230).

- **`create_footprint_from_image` follow-ups from the #678 review.**
  - The result now carries `pixelSizeMm`, and a `warning` when one image pixel is under 0.1 mm, finer than most fabricators' minimum silkscreen line.
  - A BMP, GIF, WebP or other non-PNG/JPEG file is refused with "Only PNG and JPEG images are supported" instead of Pillow's "cannot identify image file".
  - Failures are now logged in the server log.
  - The `layer` description and the guide explain that `B.SilkS` is for an unflipped footprint, and that flipping an `F.SilkS` logo is the other way to reach the back.
  - The KiCad round-trip test finds the footprint inside the `kicad_footprint_lib` container that KiCad 10.99's `fp upgrade` writes.

### Bug Fixes

- **`KICAD_BACKEND=ipc` skips the `pcbnew` prerequisite check (#681).** The
  server no longer blocks startup on a missing `pcbnew` import when the IPC
  backend is selected, so it runs on a KiCad 11 install without SWIG.

- **`add_schematic_component` accepts a flat `symbol` parameter (#766).** The
  tool declared a top-level `symbol` (with `x`/`y`) that the handler ignored
  unless it was wrapped in `component`. The handler now builds the component
  from the flat parameters, with `Lib:Name` or a bare name defaulting to
  the `Device` library.

- **`list_libraries` honours `search_paths`.** The Node tool declared an
  optional `search_paths` parameter that the Python handler never read, so
  extra footprint library folders were silently ignored. The handler now
  forwards it (accepting the `searchPaths` spelling too) and
  `LibraryManager.list_libraries()` reports `.pretty` directories found there.

- **`edit_footprint_pad` changes only the pad it is asked to.** In a footprint
  that keeps each pad on one line, as KiCad 7 writes them, a new position, size
  or drill also went to the next pad: moving pad 1 put pad 2 on the same spot.
  Adding a drill to such a pad left a file KiCad could not load.
- **`delete_symbol` removes only the named symbol when symbols are on one line.**
  It could delete the next symbol too, or delete nothing and still report success.
  `create_symbol` with `overwrite` had the same problem.

- **`find_wires_crossing_symbols` no longer tells KiCad 11 users that a connected
  pin is unconnected.** KiCad 11 (checked with 11.0.0-rc1) joins a pin to a wire that
  runs through it without a junction; KiCad 10 does not. The pins are still listed
  under `pinsOnWireInterior`, and the text now says what each version does.
- **Newly added library symbols are found without a restart.** `search_symbols`,
  `list_library_symbols` and `get_symbol_info` kept the list from the first time a
  library was read, so a symbol added by KiCad or by a parts plugin stayed
  invisible. The library file, and the `sym-lib-table` files that name the
  libraries, are now checked for changes on every call (#748).
- **Symbols in libraries not written by KiCad can be placed.** A symbol that starts
  behind the previous one's closing parenthesis, or that is written on a single
  line, was listed but could not be added: "Symbol not found in library" (#748).
- **`get_jlcpcb_part` suggests the right footprint for SOT-23-5 and SOT-23-6.**
  Both matched the `SOT-23` entry first and got the 3-pin footprints.
- **`get_board_info` and `get_board_extents` count only Edge.Cuts over IPC.**
  The board size used to include every drawing; it now uses Edge.Cuts shapes
  at board level and inside footprints, as KiCad does (#692).
- **Non-ASCII footprint libraries load on Windows.** `fp-lib-table` was read with
  the locale encoding, so a non-ASCII name or path was garbled, and some characters
  dropped every library in the table. It is now read as UTF-8.
- **Schematic field edits keep values with escaped quotes intact.** Field
  writes matched a quoted value only up to its first escaped quote. Changing a
  field that held one (every power symbol's Description) with
  `edit_schematic_component` spliced the new value into the old one, left the
  `.kicad_sch` unparseable and still reported success. The same writes made
  `replace_schematic_component` fail on a swap from `power:GND` to
  `power:+3V3`, and a label move on such a field did nothing. Field writes now
  match the whole quoted value, `edit_schematic_component` refuses to write a
  file that would not parse, and a power-symbol swap takes the new symbol's
  Value and Description.
- **Schematic field edits keep backslashes.** Editing a field that was already
  there halved every backslash in the new value, so `C:\new` was read back with a
  line break in it. The value is now written as given.
- **Live edits no longer go to the file while KiCad is busy.** When KiCad
  stopped answering for a few seconds, for example behind a dialog, `route_trace`
  and other live-board tools edited the file on disk and reported success. KiCad's
  next save then removed the edit. These tools now stop with an error and work
  again once KiCad answers. The session moves to the file only after KiCad has
  closed the board. An edit is also refused when KiCad has a different board open.
  `set_footprint_type` no longer changes the server's copy when KiCad rejects it.
- **`save_as` on a live board keeps working on the open board.** KiCad saves
  a copy and keeps the original open, but the session recorded the copy as its
  board. The reply now names both; call `open_project` to work on the copy.
- **`align_components` uses the parameters it advertises.** `alignmentType`,
  `spacing` and `referenceComponent` were not honoured in file mode. File mode now
  also saves the result, and refuses to move locked parts or to put two parts on
  the same point.
- **Text added to an open board is visible.** `add_text` and `add_board_text`
  sent no size or line width over IPC, so KiCad drew nothing.
- **`KICAD_API_SOCKET` is respected on Linux and macOS.** The server tried the
  default sockets first and could connect to another open KiCad. If the selected
  socket cannot be reached, it no longer falls back to a different one. The
  error names the address and whether it came from `KICAD_API_SOCKET` or
  the `socket_path` argument.

- **The Python worker gets no Windows `PYTHONPATH` on Linux and macOS.** With
  `PYTHONPATH` unset, the server set it to KiCad 9.0's Windows site-packages
  path on every platform, and each KiCad that `launch_kicad_ui` started
  inherited it. Only Windows gets that fallback now; elsewhere the variable
  stays unset.

- **Windows: two KiCad versions side by side no longer stop the server from
  starting.** Every install's `site-packages` was put in front of `sys.path`,
  so with KiCad 10 and 11 installed one Python loaded the other's compiled
  packages and failed with `cannot import name '_imaging' from 'PIL'`. An
  install is now added only when its bundled Python has the same major.minor
  as the running one; if that cannot be told, it is added as before.

- **Windows: the "No KiCAD Python paths found" warning says why.** When the only
  installs found were built for another Python, the warning now names each one
  with its Python version and the version the server runs on. The reason was only
  logged at info level before.

- **A failed `replace_schematic_component` keeps the component.** It removed
  the old symbol from the file before it looked up the new one, so a misspelled
  `newSymbol` answered "Failed" with the component already gone, along with its
  value, footprint and custom fields. The file is now put back as it was when a
  later step fails.

- **`import_eagle_project`: the schematic matches the board.** Eagle maps one
  symbol pin to several pads with a space-separated list (`pad="1 1_B"` on QFN
  parts with split pads), and the importer wrote that as one pin `1 1_B`,
  which matches no pad on the board kicad-cli imports. It now writes one
  stacked pin per pad, as KiCad's own Eagle importer does. The Footprint field
  is the footprint kicad-cli put on the board for that reference (it was
  empty); library (technology) and part attributes such as `MPN` become
  symbol fields; multi-gate parts are added to the project symbol library, so
  ERC no longer reports them missing; and ERC runs after the project file
  exists, so it can find that library.

- **`import_eagle_project`: values are the ones Eagle shows.** A part with no
  value took its gate symbol's name (`M` for a connector pin). It now takes
  the device name Eagle shows: the technology replaces `*` in the deviceset
  name (or is appended), then the package variant replaces `?` (or is
  appended), so `74*00` with technology LS and variant N is `74LS00N`.

- **`import_eagle_project`: named nets keep their name, and split nets stay
  connected.** Eagle connects every segment of a net by its name, with or
  without a `<label>`; KiCad needs a label. A net the user named but never
  labelled became an auto-named net (`GND` came out as `Net-(C1-Pad2)`), and
  the segments of a net drawn in pieces came apart. The importer now puts a
  small label on each such segment, as KiCad's own Eagle importer does: for
  every net with a user-given name and every net with more than one segment.
  A segment of a supply net (GND, +5V) without a supply symbol gets a global
  label, so it joins the supply symbol's net.

- **`import_eagle_project` links the board to the schematic.** A new step
  (`link_board`, default true) does what "Update PCB from Schematic" would:
  each footprint is linked to its symbol, takes the schematic's value and
  extra fields (`MPN`, ...), and points at a footprint in the new project
  library `<project>.pretty`; the board's Eagle nets (`N$1`, `GND`) take the
  schematic's names, and pads the schematic leaves unconnected get their
  `unconnected-(...)` net; the Eagle design rules (clearance, minimum track
  and drill, copper to edge) go into the project; and zones are refilled. The
  result reports a DRC summary with schematic parity. No SWIG: the files are
  edited as text. On KiCad 11 the footprint library is the one
  `kicad-cli pcb import` writes (`<project>-import-fps`); on KiCad 10 it is
  built by `kicad-cli fp upgrade` from the Eagle libraries in the `.brd`, so
  its footprints match the board's copies (rotated and bottom-side parts
  included). A package
  name that two Eagle libraries share gets the library name as a suffix
  (`0603_rcl`, `0603_alt`), so each footprint points at its own pads. On a
  24-part, 4-layer Eagle design the result has 0 schematic parity issues and
  0 footprint-library mismatches in kicad-cli 10.0.8.

- **`add_sheet_pin` puts the pin name inside the sheet box.** It wrote the
  text justification the wrong way round for pins on the right, left and
  bottom edges. KiCad then drew those names outside the box, on top of the
  wire that connects to the pin. KiCad itself writes right-edge (angle 0)
  and top-edge (angle 90) pins with `justify right`, and left-edge (angle
  of 180) and bottom-edge (angle 270) pins with `justify left`, so the text
  runs from the pin into the box. The tool now does the same. Connectivity
  is unchanged. Pins written before this fix keep the old justification
  until they are edited in KiCad or added again.

- **`add_gnd_stitching_vias`: no via on top of an existing drill.** A GND via
  is no copper obstacle for a GND stitching via, but its drill is: a new via
  could land on an existing GND fan-out via, two drills 0 mm apart. New vias
  now keep the board's hole-to-hole minimum from every existing hole, same-net
  vias and through-hole pads included.

- **`export_bom` leaves out footprints marked "Exclude from bill of
  materials".** Mounting holes, logos, test points and other footprints with
  that attribute were listed in every format, while KiCad's own BOM leaves them
  out. They are now skipped before grouping, and the reply's
  `excludedFromBom` lists their references. On the KiCad 10 demo boards the
  BOM now matches `kicad-cli sch export bom`.

- **`export_bom` writes a grouped row's references as text.** With
  `groupByValue` (the default), the CSV, XML and HTML files held Python list
  syntax such as `['C2', 'C3']`, which a spreadsheet or a fab-house BOM upload
  reads as one designator. They now read `C2, C3`. HTML cells are escaped, so a
  value such as `<1R` no longer breaks the table. JSON keeps `references` as a
  list.

- **`set_design_rules` keeps the default track width and via size after a
  save.** They were written only to the editor's custom track and via size,
  which KiCad never saves, so a reopened board was back to its old defaults.
  They now also go to the Default net class, both in the open board and in
  the `.kicad_pro`, which is what a reopen in KiCad, kicad-cli or a new server
  process reads. If either half can't be applied, the reply says so in a new
  `warnings` list.

- **Board tools refuse layers the board doesn't have.** `add_copper_pour`,
  `route_trace`, `route_arc_trace`, `route_differential_pair`, `add_board_text`
  and `set_active_layer` accepted any layer name KiCad knows, so on a
  two-layer board a pour, track or text on `In1.Cu` reported success and was
  saved on a layer the board doesn't have. They now refuse a layer that isn't
  enabled on the board, user layers such as `User.1` included, with an error
  that says so.

- **KiCad's default layer names work over IPC before KiCad 10.0.6.** Names such as
  `F.Courtyard` and `User.Drawings` were refused as unknown layers there, because
  only `F.Silkscreen` and `B.Silkscreen` were translated to the short form.

- **`add_mounting_hole` keeps holes out of the BOM and position files.** Its
  holes were listed as parts in pick-and-place files and BOMs. They now carry
  the same "exclude from BOM" and "exclude from position files" attributes
  as every footprint in KiCad's `MountingHole` library.

- **`check_courtyard_overlaps`: virtual rotations turned the wrong way.** A
  `[x, y, rot]` placement rotated the courtyard clockwise on screen, but KiCad
  turns footprints counter-clockwise, so a courtyard that is not centred on its
  anchor (a connector with pin 1 at the origin, a fuse clip, an axial part)
  was checked on the wrong side of the anchor: real overlaps were missed and
  false ones reported. The comment claimed the direction did not matter.

- **`create_netclass` / `assign_net_to_class`: bare names find root-sheet
  nets.** A local label on the root sheet (the `batch_connect` default) gives
  the board net `/NAME`, so `nets: ["GND"]` assigned nothing ("nets not on the
  board"). A name that is not on the board now resolves to `/NAME` when that
  exists; the result lists the board names, each once even when both `GND`
  and `/GND` were passed.

- **`autoroute`: tracks along the board edge kept the copper-to-edge
  clearance.** The exported DSN grew hole keepouts by the board's
  copper-to-edge clearance but left the outer boundary as is, so Freerouting
  routed tracks within the track clearance of the outline and DRC reported
  `copper_edge_clearance`. A convex outline (rectangle, rounded rectangle) is
  now inset by the difference; a concave one (an L-shaped board), or one with
  a pad inside that band (card-edge fingers, castellated holes), is left to
  the DRC as before.

- **`add_gnd_stitching_vias`: vias next to pad corners and in rounded board
  corners.** Pads were modelled as a circle of half their longer side, which
  leaves the corners of a rectangular pad outside it, so vias were placed
  0.1 mm from them. They now use half the diagonal. The edge guard used only
  the outline's bounding box, so a via could land inside a rounded corner;
  candidates are now also checked against the real Edge.Cuts outline.
  `edgeMargin` is now the gap from the via's copper to the edge (it was
  measured to the via centre), so both checks use the same distance and the
  outer grid row is kept on a real outline.

- **`batch_connect`: PWR_FLAG warning on flagged rails and on signals.** The
  warning matched flags only against labels of the current batch, so a rail
  flagged in an earlier batch (or through a stub wire) was reported again by
  every later batch. A flag now counts wherever it sits on the sheet, joined
  by wires end to end or through a T-junction. Rails are recognised by name
  shape (`+12V`, `+3V3_A`, `+5VA`, `GND_ISO`, `VDD_IO`, `VIN`) instead of a
  substring test that also caught `LED_PWR` or `VIN_SENSE`; a rail name
  followed by a signal word (`GND_SENSE`, `VCC_EN`, `+5V_PG`) is a signal.

- **`batch_add_components`: placed power symbols showed their `#PWRnn`.** Field
  auto-placement moved Reference/Value with `visible=True`, which removed the
  library's `(hide yes)`; every power symbol's reference appeared on the
  sheet (79 on one board). Moving a field now keeps its visibility, and power
  symbols keep the library's field layout.

- **`add_gnd_stitching_vias`: vias renamed to +12V / +3V3 on a 4-layer board.**
  A via with no track takes the net of the zone fill it sits in when KiCad
  rebuilds connectivity, unless it is a "free" via. Placed into the existing
  fill of an inner power plane, a GND stitching via became a +12V via on the
  next save (81 of 199 on one board). Stitching vias are now free, as KiCad's
  own via stitching makes them.

- **`add_gnd_stitching_vias`: vias inside keep-outs.** Rule areas that forbid
  vias (antenna or module keep-outs) were ignored, and DRC reported "items not
  allowed". Candidates inside such an area are skipped, including the rule
  areas that come with a footprint (such as `RF_Module:ESP-12E`'s antenna
  keep-out).

- **`move_component` accepts the flat `x`/`y` its schema declares.** The tool
  schema sends `x` and `y` at the top level, but the handler only read a
  nested `position`, so every move made that way was refused, and a `position`
  without a `unit` failed with `KeyError: 'unit'`. Both forms now work, with
  `unit` defaulting to millimetres. With KiCad running, a move that gave no
  position no longer lands the part at (0, 0) and reports success: it is
  refused.

- **`export_bom` writes CSV and HTML for a board with nothing to list.** A board
  whose footprints are all excluded from the BOM, or that has none, failed with
  "list index out of range". The file is now written with the same column
  headers a non-empty export has.

- **`export_pdf` reports a plot that produced nothing.** Asking only for layers
  that don't exist returned success with an empty PDF. It now fails with "No
  layer was plotted", and a failed plot step is reported instead of ignored.
  An output name such as `board.PDF` is no longer turned into `board_PDF.pdf`.

- **`run_drc` fails when the text report can't be written.** The report step's
  result was ignored, so a `reportPath` that couldn't be written still came
  back as success with no report. It now fails with the reason, and the
  report's folder is created if it doesn't exist.

- **`connect_to_net` connects a sub-sheet pin to a global net.** It always
  placed a local label, so a pin on a sub-sheet connected to a net that the
  project names with a global label ended up alone on a sheet-local net (for
  example `/RP2040/in2`), and KiCad's ERC reported `same_local_global_label`.
  When any schematic in the project folder already has a global label of that
  name, it now places a global label. The reply's new `label_type` field says
  which kind was used.

- **`rotate_component`'s JSON-RPC description says the angle is absolute.** It
  said the rotation was added to the current one, while both backends set the
  angle outright: a part at 90° with `angle: 45` ends at 45°, not 135°.

- **`add_board_text` and `place_component` accept the flat `x`/`y` their
  JSON-RPC schemas declare.** Both handlers only read a nested `position`, so a
  call with `x` and `y` was refused. `place_component` also reads the
  `footprint` parameter, and over IPC `componentId` is now the footprint to
  load, as the tool schema says, instead of being used as the reference. The
  IPC `add_board_text` refuses an unknown unit instead of reading it as mm.

- **A `boundingBox` in mil is read as mil.** `query_zones` read any unit other
  than mm as inch, and the IPC `query_traces` read mil as mm, so the box was
  1000 or 39.37 times too large.

- **`set_active_layer` works over IPC and explains itself on SWIG.** The SWIG
  board has no active layer, so the call always failed with an attribute
  error. It is now sent to the PCB editor over IPC, and without the editor it
  says that the board has to be open in KiCad with the IPC API enabled.

- **The IPC `add_mounting_hole` reads `position: {x, y, unit}`.** It ignored
  the position's unit and its nested form.

- **Routing between pads finds the pads.** Pad-based route points called
  `FindPadByName`, which KiCad's footprints don't have, so they always failed.
  A missing component or pad is now named in the error.

- **kipy loads on Linux systems with their own Python packages installed.**
  The server put `/usr/lib/python3/dist-packages` ahead of its own packages,
  so on Ubuntu with `python3-zstandard` installed, kipy picked up the system's
  copy and failed with "No module named 'zstandard.backend_c'", and the IPC
  backend couldn't load. The system's shared package folders now come last;
  pcbnew is still found there.

- **`create_project` with a `template` works, and copies the design
  rules.** It called `BOARD.SetLayerStack`, which pcbnew doesn't have, so
  every call with a template failed. MCP clients also couldn't send `template`,
  because the tool schema didn't declare it. The copper layers, layer names and
  layer types are now copied from the template board. The design rules and net
  classes are copied from the `.kicad_pro` next to it, where KiCad keeps them;
  DRC exclusions and a `.kicad_dru` are not copied.

- **Symbol search reads folder libraries.** `search_symbols`,
  `list_library_symbols` and `get_symbol_info` found nothing in a library that
  is a folder of `.kicad_sym` files (KiCad 10's unpacked `.kicad_symdir`
  format), because the folder was opened as a file. Each file in the folder is
  now read, and editing one is picked up on the next call.

- **The IPC `modify_trace` can pick a trace by `position`.** With KiCad running,
  only `traceUuid` was accepted, although the JSON-RPC schema also declares
  `position`. It now takes the nearest track or via within 1 mm, the same as
  the SWIG handler and `delete_trace`.

- **The IPC `route_arc_trace` reads each point's unit and draws on the
  requested layer.** With KiCad running, every point was read as mm, so a
  point in mil landed 39.37 times too far out. A missing point became (0, 0)
  and the call still reported success. Any layer other than F.Cu, B.Cu, In1.Cu
  and In2.Cu was drawn on F.Cu. Points now use their own unit, a missing point
  or an unknown unit is refused, and In3.Cu to In30.Cu are drawn where asked; a
  non-copper or unknown layer is refused.

- **`place_component` and `move_component` work on boards with renamed copper
  layers.** Both decided the side by comparing names with "F.Cu" and "B.Cu",
  but a board can rename them (KiCad's `pic_programmer` demo uses `top_layer`
  and `bottom_layer`). Placing on `bottom_layer` marked the footprint as back
  but left its pads and silkscreen on the front. Moving a part to `F.Cu` on such
  a board flipped it to the back, and moving it to `B.Cu` twice flipped it
  twice. The side is now resolved by layer ID, so either name works. A layer
  other than the front or back copper is refused, and a refused move leaves
  the part where it was.

- **The JLCPCB catalog import reads a table whose name contains `]`.** When
  choosing which table of a downloaded catalog to import, the name went into
  the query inside `[...]` without escaping. A table with `]` in its name failed
  to count and was skipped, and a crafted name could change which table was
  chosen, though it could not write to the catalog or run a second statement.
  Table names are now quoted and escaped.

- **`batch_move_components` works on boards with renamed copper layers.** It
  had the bug `move_component` had before: it decided the side by comparing
  layer names with "F.Cu" and "B.Cu". On KiCad's `pic_programmer` demo, which
  names them `top_layer` and `bottom_layer`, a batch move of a front part to
  `F.Cu` flipped it to the back, and moving a part to `B.Cu` twice flipped it
  twice. Any other layer, including the board's own names, was silently
  ignored. The side is now resolved by layer ID, so either name works. A layer
  other than the front or back copper refuses the whole batch, `dryRun`
  included, before anything moves. When a batch fails after a part was flipped,
  the rollback now restores its rotation too; before, it came back mirrored (30
  degrees became 150).

- **The IPC `route_trace` reads each point's unit and draws on the requested
  layer.** With KiCad running, every point was read as mm, and a missing point
  or coordinate became 0 while the trace was still drawn. Any layer other than
  F.Cu, B.Cu, In1.Cu and In2.Cu was drawn on F.Cu. Points now use their own
  unit, and a missing point or an unknown unit is refused. Any copper layer the
  board has is drawn where asked, by KiCad's name or the board's own (KiCad
  10.0.6+). A non-copper layer or one the board doesn't have is refused.

- **The IPC `route_arc_trace` checks the layer against the board, like
  `route_trace`.** With KiCad running, it only accepted KiCad's own copper
  layer names, so it refused the board's own name for a layer (for example
  `top_layer`), and it drew on an inner layer the board doesn't have. The
  board's own names now work (KiCad 10.0.6+), and a layer the board doesn't
  have is refused before anything is drawn.

- **`connect_to_net` uses a power symbol for a power net.** When the project
  names a net only with power symbols (`+3V3`, `GND`), a pin on a sub-sheet
  still got a local label and ended up alone on a sheet-local net. That power
  symbol is now placed, with its definition copied from a sheet that has it when
  the library isn't available, and the reply's `label_type` is `power_symbol`.
  If it still can't be placed, the call falls back to a local label with a
  warning and leaves no stray wire. Local power symbols (`(power local)`) are
  not reused on other sheets (#634).

- **`route_pad_to_pad` adds the via between a front and a back pad on boards
  with renamed copper layers.** It compared the pads' layer names with `F.Cu`
  and `B.Cu`, so on a board that calls them, say, `top_layer` and
  `bottom_layer`, it drew one front-side trace with no via, the pads stayed
  unconnected, and it still reported success. The sides are now compared by
  layer ID.

- **`get_component_geometry` returns `silk_bbox`, so `check_placement_clearance`
  reports silkscreen overlaps.** The silkscreen drawings were looked up by the
  names `F.SilkS` and `B.SilkS`, but KiCad names those layers `F.Silkscreen`
  and `B.Silkscreen`, so `silk_bbox` was always empty and `silk_overlap` was
  never reported. Silkscreen and fab drawings are now found by layer ID, which
  also covers boards that rename those layers; there, `fab_bbox` and so
  `body_bbox` now come from the fab outline.

- **The IPC `add_copper_pour` pours on the requested layer.** With KiCad
  running, any layer other than F.Cu, B.Cu and In1.Cu to In4.Cu was poured on
  F.Cu while the reply still named the requested layer. Any copper layer the
  board has is now used, by KiCad's name or the board's own (KiCad 10.0.6+). A
  non-copper layer or one the board doesn't have is refused before anything is
  added. `add_zone` runs `add_copper_pour`, so it is fixed too.

- **The IPC `move_component` flips the part when `layer` names the other
  side.** It ignored `layer` and still reported success. It now flips with
  KiCad's flip command, as the SWIG handler does. That command needs KiCad
  10.0.6 or later; on older versions the move is refused and the part stays
  where it was. A layer other than the front or back copper is refused before
  anything moves.

- **The IPC `place_component` puts a part on the back when given the board's
  own name for the back copper.** It compared the layer with "B.Cu", so
  `bottom_layer` on KiCad's `pic_programmer` demo placed the part on the front.
  A layer other than the front or back copper is now refused. The placeholder
  footprint used when the library footprint can't be loaded also failed every
  time; it now builds the kind of footprint a board holds.

- **After `create_project` with a `template`, the template's design rules stay
  in effect for the rest of the session.** Once the project was opened again,
  `get_design_rules` returned KiCad's defaults (minimum clearance 0, minimum
  via 0.5 mm) and the template's net classes were missing, although the
  `.kicad_pro` on disk was correct. pcbnew keeps one project per path for the
  whole process. `create_project` saved the board before writing the project
  file, so that in-memory project was built from defaults. The project file is
  now written first and the board is created from it. The files
  `create_project` writes are unchanged (#655).

- **`import_svg_logo` reads compact arc flags and draws smooth curves right.**
  SVG lets an arc's two flags run into the next number (`a6 6 0 0112 0`), as
  minified files often write them, and the import refused such paths. `S`
  after `C` and `T` after `Q` started from the current point instead of the
  reflection of the previous control point, so the curve had a different
  shape while the import reported success. Both now follow the SVG path
  grammar.

- **`import_svg_logo` keeps the first corner of a subpath that continues after
  `z`.** Without an `M` after `z`, the next subpath starts where the closed one
  did. The import left that point out, so an open subpath lost a corner, and
  one made of a single line was dropped.

- **`import_svg_logo` no longer hangs on a number after `z`, and accepts an arc
  that ends where it starts.** A path such as `M0 0L1 1z5 5` is invalid, but the
  parser looped on it forever and blocked the server. The import now fails with
  a message that names the number. An arc such as `a5 5 0 0 1 0 0` failed the
  import with "division by zero". It is now left out, as the SVG specification
  says.

- **Project footprint libraries are found after `open_project`,
  `create_project` and `open_board`.** Only symbol libraries were refreshed,
  so `place_component`, `get_footprint_info`, `search_footprints` and
  `list_library_footprints` answered "Footprint not found" for parts in the
  project's own `.pretty` libraries.

- **`add_layer` keeps the copper layer count even.** Enabling `In3.Cu` on a
  4-layer board left 5 copper layers, and KiCad and kicad-cli then refused the
  saved file ("5 is not a valid layer count"). The paired inner layer is now
  enabled too, and the reply says so.

- **`place_component_array` accepts the parameters its schema sends.** The
  schema sends `rows`, `columns`, `rowSpacing`, `columnSpacing` and
  `startReference`, but the handler required other names, so every call
  failed. Both sets of names now work.

- **`duplicate_component` works on KiCad 10.** It failed with "'PAD' object
  has no attribute 'Copy'" and ignored `offset` and `count`. Copies now get
  fresh UUIDs and no schematic link, are moved by `offset`, and are named
  after `newReference` or the next free reference.

- **PCB plot exports work without `layers`.** `export_pcb_pdf`,
  `export_pcb_svg` and `export_pcb_dxf` failed with "At least one layer must
  be specified"; they now plot copper, silkscreen and `Edge.Cuts` by default.
  kicad-cli failures report kicad-cli's own message, which it writes to
  stdout, instead of an empty one.

- **`export_gerber_single` works on KiCad 10.** kicad-cli 10 has no
  `pcb export gerber`, so the tool now runs `pcb export gerbers` with the
  first layer as the plotted layer and the others as common layers, which
  puts all requested layers in the one file it writes to `outputPath`.

- **`cross-spawn` updated to 7.1.2, and the startup checks no longer go
  through a shell.** The lock file pinned `cross-spawn` 7.0.6, which has
  command and argument injection flaws on Windows (CVE-2026-137197,
  CVE-2026-137198, CVE-2026-137199, fixed in 7.1.1). The Python version and
  `pcbnew` import checks built a shell command from `KICAD_PYTHON`; they now
  pass it to `execFile` as the program, so a value with quotes or `&` is
  looked up as a file name instead of being run (#712).

- **`check_kicad_ui` no longer counts other programs as KiCad on Linux and
  macOS.** Any process with a KiCad path in its command line counted, such as
  `kicad-cli`, another script on KiCad's Python, or an editor with a file from
  a `kicad` folder, so it could say KiCad was running when it was closed. Now
  only `kicad`, `pcbnew` and `eeschema` themselves count.

## [2.10.0] - 2026-12-02

### New Tools

- **KiCad 10 assembly variants: a `variants` toolbox.** No tool could work
  with KiCad 10's named design variants. Five new tools:
  - `list_variants` reads the variants named in the `.kicad_pro`;
    `create_variant` registers one, optionally with a description.
  - `get_component_variant` shows one reference's override in one variant;
    `set_component_variant` sets its DNP status or field overrides for that
    variant only, leaving the base component and other variants alone. A
    `null` field value removes that override; `reset: true` removes the
    reference's whole override.
  - `export_variant_bom` has kicad-cli write a variant's BOM to CSV;
    `excludeDnp` leaves out unfitted parts.
  - Overrides belong to the placed instance. The tools edit saved files, so
    close the schematic in KiCad before an edit and reopen it after; re-save
    an older schematic in KiCad 10 first. The PCB is not touched (no
    footprint swaps or per-variant fabrication files). The project-settings
    guard keeps the variants stored in the `.kicad_pro`. `list_variants` and
    `get_component_variant` are available in `readonly` mode, and
    `export_variant_bom` in manufacturing mode. See
    `docs/DESIGN_VARIANTS.md`.

- **`set_schematic_paper`: sheet paper size.** New schematics were always A4
  and no tool could change it, so a design that outgrew the sheet ran off the
  page. Sets size (A5-A0, A-E, USLetter, USLegal, USLedger, any case) and
  orientation on an existing sheet, rewriting only the root `(paper ...)`
  token; an unknown size is an error that lists the valid ones and leaves the
  file unchanged. `create_project` and `create_schematic` take the same
  `paper` and `portrait` options, checked before any file is written. The
  paper sizes now live in one table, so `check_schematic_legibility` frames
  USLetter, USLegal and USLedger sheets at their own size instead of A4.

- **`uninstall_gui_driver`: remove the deployed GUI-driver helper.** The
  mirror of `install_gui_driver` — deletes
  `<kicad-data>/<ver>/3rdparty/plugins/com_github_rossvonfange_kicad-gui-driver/`
  for every KiCad version found where `install_gui_driver` deployed it, and
  leaves other plugins alone (a copy installed through KiCad's plugin manager,
  which has no `HELPER_VERSION` marker, is reported as skipped); a helper
  already loaded in a running KiCad keeps running until restart (#412).

- **`check_schematic_legibility`: what a reader trips over.** ERC and a
  netlist prove a sheet is connected; they say nothing about whether a person
  can read it. This boxes every symbol body, visible reference and value,
  label and free text, and reports: text over text (a symbol's own fields
  included); text across a drawn line of another symbol (its outline or a
  pin stub) or in the middle of its outline; a symbol's own field across a
  drawn line of its body (inside an IC's rectangle or beside a capacitor's
  plates is fine, as KiCad's own `Device:R` places its value); bodies on top
  of each other (their drawn lines cross, or one lies inside the other; pin
  stubs left out, including a stub drawn as a line, as `power:GND` draws
  it); a wire through a text (a label's own wire only touches its edge);
  items on KiCad's default title block or outside the frame; and a field
  stored upside down (at 180 degrees; KiCad draws free text upright at any
  angle). A free text is boxed along its angle (a note at 90 degrees runs
  bottom to top). Each problem comes with its box in sheet mm.
  - Calibrated against renders of a released three-sheet design: text
    advance 0.95 x size per character; a field's angle and justification are
    in the symbol's frame and go through its rotation, then its mirror. On
    that design it reports 16 problems and each was confirmed on the render
    (a value printed over a label, values struck by body outlines, a riser
    through a resistor value, a note over a diode);
    `find_overlapping_elements` reports 0 on the same sheets, since it
    compares positions, not the space text takes.
  - Text is measured as KiCad draws it: escapes such as `{slash}` are decoded
    and `~{...}` overbar, `^{...}` and `_{...}` markup is stripped first
    (`VPP{slash}MCLR` is 8 characters wide, not 14).
  - The text-size model (`schematic_text_metrics`) is now shared with
    `suggest_schematic_declutter` and `autoplace_schematic_fields`, so the
    three tools agree on how much room a label takes. **Their output
    changes:** field boxes are about 60 % wider than those tools assumed
    before, and label boxes taller, so they move fields and labels further
    apart than they used to.
  - Read-only; available in `readonly` mode.

### New Features

- **Batch labelling tools point to `autoplace_schematic_fields`.** Labels that
  `batch_add_and_connect` and `batch_connect` put on pins can cover the
  Reference/Value text placed earlier; both descriptions now say to run
  `autoplace_schematic_fields` afterwards.

- **`autoroute` passes the board's KiCad rules to Freerouting: `kicadRules`.**
  A DSN carries only net-class clearances; the board's `.kicad_dru` (custom
  rules such as isolation between voltage domains) and the `.kicad_pro`'s
  minimum track width were lost, so the KiCad DRC rejected copper Freerouting
  thought was legal. Freerouting master after 2.5.0 reads both files given in
  `-de` (freerouting #1121, #1130). `autoroute` now stages copies beside the
  DSN and passes them (default on; `kicadRules: false` leaves them out). The
  reply's `kicad_rules` lists the files `applied`, `ignored` (2.2.0 to 2.5.0
  log them as unknown and route on) and `unconfirmed` (2.0.x and 2.1.0 skip
  them without a word, so the log does not mention them), and the rules
  Freerouting could only approximate. A failed run, single or best-of-N,
  names the files and how to leave them out, and each failed attempt carries
  `rules_log`: the first log line naming a rule file. An explicit
  `routerSettings: {"neck_width_um": ...}` overrides the `.kicad_pro`
  minimum track width.

- **`autoroute` passes Freerouting settings: `routerSettings`.** An object of
  setting name to value, by the names in Freerouting's `docs/settings.md` under
  `router`. Each is passed as `--router.<name>=<value>`; a list is joined with
  commas. This reaches what the router already offers and `autoroute` had no
  parameter for, e.g. `autorouter.priority_net_classes` (classes routed first
  and not ripped by other nets), `autorouter.plane_as_priority` (one via per
  plane pad into its plane) and `autorouter.ignore_net_classes`; the first two
  are on Freerouting master only (merged 2026-11-07), not in a v2 release. Keys
  must be plain setting names; `max_passes` and `job_timeout` are refused in
  favour of `maxPasses` and `jobTimeout`, and with `attempts` above 1 the thread
  count (`max_threads`, `autorouter.max_threads`, `optimizer.max_threads`) is
  refused, since best-of-N runs single-threaded. Freerouting does not refuse a setting
  it cannot apply (a typo, or one the installed jar lacks): it logs a warning
  and keeps routing. The result lists the options passed as `router_settings`
  and the ones Freerouting reported it could not apply as
  `router_settings_rejected`.

- **`autoroute` keeps what Freerouting routed when time runs out.** Freerouting
  writes its session file only when it ends, so a run that reached `timeout`
  was killed and returned nothing, however much it had routed. `autoroute` now
  passes `--router.job_timeout`, by default `timeout` minus a tenth of it (at
  least 60 s, at most 120 s; Freerouting waits up to 30 s for the router to stop), and none
  when `timeout` is under 120 s: the router stops by itself, writes the partial
  result, and it is imported as usual. The result reports
  `job_timeout_seconds` and `time_budget_reached`. New parameter `jobTimeout`
  sets the budget in seconds; `0` passes none. Needs Freerouting 2.4 or later:
  older versions stop at the budget but write no session file.

- **`add_copper_keepout` creates a copper-fill rule area through live KiCad IPC.**
  It requires the board to be open in KiCad with the IPC API enabled, keeps
  zone fills out while allowing tracks, vias, pads, and footprints, and refills
  the zones after creation. Save the board afterwards with `save_project`.
- **`sync_schematic_to_board` can replace changed footprints and delete
  removed ones** (`replaceFootprints`, `deleteUnusedFootprints`), KiCad F8's
  two opt-in options. Until now a footprint whose library ID changed in the
  schematic was only reported, and a part deleted from the schematic stayed
  on the board, so revising an existing board meant finishing the job by
  hand.
  - `replaceFootprints` loads the new footprint and keeps the old one's
    reference, value, fields, symbol link, position, rotation, side and
    lock, and the board's text layout: each field keeps its position, size,
    layer and visibility, as KiCad's F8 does (replacing 53 parts on a real
    board without this reset every reference to the library spot and put
    every MPN on the silkscreen: 199 silk violations). The new pads get
    their nets in the same sync.
  - `deleteUnusedFootprints` removes footprints with no symbol. Board-only
    footprints (mounting holes, logos) are kept, as KiCad keeps them, and so
    are locked ones, which are reported.
  - Footprints are matched to symbols by symbol path (UUID) before
    reference, as KiCad does: after a re-annotation (R203 renamed to R299,
    same symbol) the footprint is renamed in place and listed in
    `footprints_renamed`, instead of being reported missing and, with
    `deleteUnusedFootprints`, deleted. A footprint whose symbol path is a
    schematic symbol's is never deleted, nor one whose symbol UUID matches a
    symbol with no footprint at its own path. The UUID alone is not enough:
    every instance of a reused sheet shares it, so a deleted instance's
    footprints are deleted, not kept as the live instance's parts.
  - Both options are refused while the board is open in KiCad (session
    pinned to IPC), except under `dryRun`: the tool writes the board file
    underneath the GUI, and KiCad's next save would overwrite the swaps and
    deletions.
  - Both work with `dryRun`, and the reply lists `footprints_replaced` and
    `footprints_deleted`.

- **`sync_schematic_to_board` can preview (`dryRun: true`).** The sync
  overwrites board values and fields with the schematic's and moves pads to
  the schematic's nets, as KiCad's F8 does. On a board edited after its last
  sync that discards data, and until now the list of changes came back only
  after they were saved. With `dryRun` the same list comes back and nothing
  is written (the board file is byte-identical afterwards). The auto-save
  that follows every board-mutating command is skipped for a preview: it
  used to write the loaded board, unsaved edits and all, and leave a
  backup, under a reply that said nothing was saved. A preview of a loaded
  board that has no file name is refused (save it first, or pass
  `boardPath`) instead of running the sync on it in memory.
  - New in every reply: `pads_changed`, only the pads whose net actually
    changes (for example `U6/1: 'Net-(U6-A)' -> 'unconnected-(U6-NC-Pad1)'`),
    plus `pads_changed_count` and `dryRun`. `pads_assigned` still
    counts every matched pad, so an up-to-date board reports many assigned
    and 0 changed.
  - On a real 107-part board, the preview showed 39 value changes, 107
    field updates and one pad that the sync would disconnect from a routed
    net. The pad came from a symbol that defines pin 1 differently in two
    units.

- **`find_wires_crossing_symbols`** (#522) — the reply now also lists symbol pins
  that lie on the middle of a wire without being connected to it, under
  `pinsOnWireInterior` with `pinsOnWireInteriorCount`. KiCad joins a pin to a
  wire only where the wire ends or where a junction sits on the pin, so a wire
  drawn through a pin leaves it unconnected while the drawing suggests
  otherwise. A label or no-connect flag on the pin does not connect it to the
  wire and is still reported. Power pins are included. `collisions` and `count`
  keep their meaning.

- **Schematic rectangles: `list_schematic_rectangles` and
  `set_schematic_rectangle`** (#525). A titled box around a group of parts is
  a `(rectangle ...)` on the sheet, and until now the only way to add, move or
  resize one was editing the file by hand. `list_schematic_rectangles` returns
  each rectangle's uuid, corners, stroke and fill, and skips the rectangles
  inside symbol bodies. `set_schematic_rectangle` creates one when no `uuid` is
  given and returns its uuid, changes only the given fields of an existing one,
  and with `delete: true` removes it. An unknown uuid is an error that lists the
  rectangles on the sheet. Edits rewrite only the changed fields, so the rest of
  the file, including a uuid KiCad left unquoted, keeps its bytes. The corner
  radius that KiCad 10 can write is read and kept but never written, because
  KiCad 9 cannot load it. The list tool stays available in read-only mode.

### Bug Fixes

- **Through-hole pads list only the board's copper layers.** KiCad gives a
  through-hole pad every copper layer it supports, so `get_pads`,
  `get_net_pads` and `get_ratsnest` listed `In1.Cu` to `In30.Cu` for it even
  on a two-layer board. Pad layers are now limited to the layers the board
  has enabled, as `get_layer_list` and the exporters already did. SMD pads
  are unchanged.

- **`check_courtyard_overlaps` agrees with KiCad's DRC on touching
  courtyards.** Courtyard boxes included the courtyard's line width
  (0.05 mm in the stock libraries) on every side, while KiCad's DRC tests the
  outline itself. Two courtyards 0.05 mm apart were reported as overlapping,
  and real overlaps came out 0.1 mm too large. The boxes now follow the
  outline, so stock footprints at the same gaps give the same answer as
  `kicad-cli pcb drc`. `suggest_placement` uses the same boxes, so it packs
  parts up to 0.05 mm per side closer. Courtyards that are not rectangles are
  still compared as boxes.

- **`find_wires_crossing_symbols` no longer reports a wire that leaves a pin
  away from the body.** KiCad 10's `Device:LED` draws its emission arrows
  past pin 1, so its bounding box reached beyond the pin and an LED wired
  the usual way was reported as crossed, at any rotation or mirroring. A wire
  that leaves a pin straight away from the symbol body is now treated as a
  connection; a wire that runs through the body is still reported.

- **`batch_connect` explains PWR_FLAG instead of recommending one (#523).**
  For a power net with no `PWR_FLAG`, the warning told the caller to add one.
  On a sheet where a rail is left undriven on purpose, that hides the "power
  pin not driven" ERC finding the sheet is meant to keep. The warning, and the
  `batch_connect` description, now say a `PWR_FLAG` belongs only where the
  rail really comes from off the sheet (a connector or a battery), and that
  tying a pin to an existing rail takes that rail's power symbol. This also
  applies to `batch_add_and_connect`.

- **The GUI-driver listener bounds its connections (#412).** A client that
  connected and sent nothing held a listener thread for as long as KiCad ran,
  and the number of connections had no limit. Each connection now closes
  after 300 s idle, and at most 16 are open at once (one more gets
  `too many simultaneous connections`); both are parameters of `start()`. A
  rejected token is logged with the peer address only, never the token, and
  the token file and socket are released when KiCad's Python exits. Normal
  use by `kicad_gui_*` tools is unchanged.

- **`dirty` is `null`, not `false`, for a live board that was never opened
  with `open_project` (#606).** With the board open in KiCad and IPC
  connected but no `open_project` call, the session is not pinned, so
  `get_backend_state` and `is_dirty` skipped the "live IPC-owned board" case
  and reported `dirty: false` ("No board is loaded") while KiCad held unsaved
  edits made over IPC. An agent could read that as safe to close or reload.
  The dirty check now uses the same "IPC owns the live board" test as the
  board-command guard, so that state reports `dirty: null` with the existing
  reason, as a pinned session does. `is_dirty` first connects to a KiCad
  started after the server, as `get_backend_state` already did.

- **Board commands with no IPC route no longer report success on a board
  KiCad does not show (#606).** While IPC owned the live board, a board
  command with no entry in `IPC_CAPABLE_COMMANDS` ran its SWIG handler on the
  server's own copy of the board (or wrote the board file underneath KiCad)
  and replied `success: true`, with nothing to say the editor never got the
  change and KiCad's next save would overwrite it (#553 and #597 were two
  such commands). IPC owns the live board when the session is pinned to IPC,
  or when IPC is connected and KiCad has the board open without an
  `open_project`; unless the session is pinned to SWIG, such a command first
  connects to a KiCad started after the server, as IPC-capable commands do.
  In that state such an **edit** is now refused before it runs, so neither
  the server's copy nor the file changes and no auto-save runs; the reply
  names the IPC-capable tool for the same job where there is one
  (`move_component`, `place_component`, `route_trace`), and otherwise says to
  save the board, close it in KiCad and call `open_project` to work on the
  file. A preview (`dryRun`, or `suggest_placement` without `apply`) still
  runs. Such a **read**, exports included, still answers, with a
  `_backend_note` saying it reflects the board file (or the server's copy of
  it), not the editor, and that `save_board` first includes the editor's
  changes. Commands that do not work on the board (schematic, libraries,
  parts catalogues, project open/save/close, the GUI driver) are unaffected,
  and so is every command when KiCad is not running or the session is pinned
  to SWIG. A test fails when a new command is not classified.
  `sync_schematic_to_board` without `dryRun` is now refused as a whole in that
  state, not only with `replaceFootprints` or `deleteUnusedFootprints`.

- **`setup-windows-opencode.ps1` no longer stops on a Python check's stderr
  (#600).** The script runs with `$ErrorActionPreference = 'Stop'`, and in
  Windows PowerShell 5.1 `& python ... 2>&1` turns each stderr line into an
  error record, so the first one ended setup with `NativeCommandError`. The
  IPC connection test prints a traceback whenever KiCad is closed or its API
  server is off, so setup stopped there instead of warning and carrying on.
  The five Python checks (pcbnew, user site, dependencies, kipy, IPC) now run
  through `Invoke-NativeCapture`, which makes the call with `Continue` and
  returns the exit code and output as plain text.

- **`suggest_placement` rotates parts the way KiCad does (#607).** The
  optimizer predicted pad and courtyard positions after a rotation with a
  y-up formula, while KiCad's board Y points down and a positive orientation
  turns a part counter-clockwise on screen. 180 degrees came out right, but
  90 and 270 were swapped: a part the optimizer meant to turn toward its
  partner could be applied facing away, and the overlap check after a
  quarter turn used a mirrored courtyard centre. Rotation now uses the same
  sense as KiCad's `RotatePoint`, and the test stub's pad positions match it.

- **IPC component, zone and selection lists return bare UUIDs (#599).**
  Over IPC, `get_component_list` returned each footprint's `id` as protobuf
  text (`value: "<uuid>"\n`), since `str()` of a KIID message prints the
  message, so an agent could not match or pass the id on. The zone list and
  the selection list did the same. All three now return `id.value`, as tracks
  and vias have since #515.

- **`save_board` over IPC no longer lets the stale SWIG copy overwrite the
  saved file (#598).** After a plain (not Save As) IPC save, `save_board`
  recorded the new file's signature without reloading the server's own SWIG
  copy of the board, which still held the pre-IPC state. The overwrite guard
  then passed, and the next SWIG-path mutation's auto-save wrote that stale
  copy over the file KiCad had just saved, dropping the IPC edits. The SWIG
  copy is now reloaded from the saved file before the signature is recorded,
  as Save As already did; if it cannot be reloaded it is cleared and the
  reply carries a warning. `save_project` and `ipc_save_board` did not reset
  the signature after an IPC save and are unchanged.

- **`route_pad_to_pad` and `get_component_pads` use the live KiCad board in
  realtime mode (#597).** Neither was IPC-capable, so with IPC live they read
  the server's own SWIG copy of the board: `get_component_pads` returned pad
  positions from before a `move_component`, and `route_pad_to_pad` drew its
  track from those positions on that copy only, where KiCad never showed it,
  while replying `success: true`. Both now read the pads from the live board
  over IPC, and `route_pad_to_pad` adds its tracks and via through the IPC
  `route_trace` and `add_via` handlers, with the same parameters and reply
  fields as before. A cross-layer route whose via or either track KiCad does
  not add is now an error that names the missing part (the SWIG version
  ignored the via result). Without a `width` the IPC route uses `route_trace`'s
  IPC default of 0.25 mm, not the board's current track width. Over IPC a
  pad's `netCode` is `null` when KiCad does not send one (KiCad 10 deprecates
  net codes in its API). With no board open in KiCad, `get_component_pads`
  answers from the board file, as `get_component_properties` does.

- **Windows: no console window flashes when the server runs a console program**
  (#577). The server is started by an MCP client with piped stdio, so neither
  the Node process nor the Python worker owns a console, and Windows opened a
  new, visible console window for every child process — most visibly
  `kicad-cli` during `run_drc`, `run_erc` and the export tools. Python
  subprocess calls now pass `CREATE_NO_WINDOW` through the new
  `utils.subprocess_flags.windows_no_console_flags` helper (a no-op off
  Windows, guarded by a source-scan test), and the Node `spawn`/`exec`/
  `execSync` calls pass `windowsHide: true`.

- **Destructive-label seed list is now read from its file, not duplicated in
  code** (#412, item 7). `DESTRUCTIVE_SEED_LABELS` in `gui_driver.py`
  duplicated `docs/gui_destructive_seed.txt` and the two could drift; the file
  now lives at `python/resources/gui_destructive_seed.txt`, next to the code,
  and the list is loaded from it at runtime, so the file is the single source.
  A test fails if the runtime list and the file ever disagree. A missing or
  unreadable file no longer stops the Python worker at startup: the error is
  logged and `kicad_gui_tree` replies with a warning that destructive flagging
  is unavailable. A UTF-8 BOM in the file is ignored.

- **`export_gerber` reads the `includeDrillFiles` its JSON-RPC schema
  declares** (#407). The handler read only `generateDrillFiles`, so a
  JSON-RPC client could not turn the drill files off. `generateDrillFiles`
  still wins when both are sent.

- **macOS: KiCad is found when installed as `/Applications/KiCad.app`** (#543).
  Every lookup hard-coded the DMG layout (`/Applications/KiCad/KiCad.app`),
  so dragging the app straight into `/Applications` broke `kicad-cli`
  discovery and hid the stock footprint and symbol libraries. A new
  `macos_kicad_apps()` helper in `utils/kicad_roots.py` returns the installed
  bundles — the one holding the running interpreter first, then the DMG
  layout, `/Applications/KiCad.app` and the `~/Applications` variants — and
  all the call sites use it. Table URIs pointing into a moved bundle are
  re-rooted onto the installed one, so the global stock tables keep working
  after the app moves.

- **The test suite no longer runs against a KiCad you have open.** With KiCad
  running, the interface's runtime IPC switch connected to it and tests ran
  against the live session; two failed on macOS. `tests/conftest.py` now
  defaults `KICAD_BACKEND` to `swig`; tests that exercise IPC already patch it.

- **`export_pdf` reads the `colorMode` its JSON-RPC schema declares**
  (#407). The handler read only `blackAndWhite`, so a JSON-RPC client always
  got a colour PDF. `colorMode: "black_white"` now plots black and white,
  any value other than `color` or `black_white` is refused, and
  `blackAndWhite` still wins when both are sent.

- **`batch_add_components` and `batch_add_and_connect` resolve references like
  `add_schematic_component`.** After #570 the single tool numbered power
  symbols and refused a non-power symbol without a reference, but the batch
  tools still wrote `#PWR?` literally and placed a missing reference as `X?`.
  Both now share `utils/power_reference.py`: a power symbol without a
  reference, or with `#PWR?`, gets the next free `#PWRnn` (`PWR_FLAG`:
  `#FLGnn`), each one in a batch its own number, and a non-power symbol
  without one is a per-component error. `batch_add_and_connect` wires each
  component's nets to the reference it was placed as (by list position), so
  two power symbols sent as `#PWR?` no longer share one entry, and the nets of
  a multi-unit part's units are merged instead of the last unit's replacing
  the others. Both replies now list the placed references.

- **`validate_schematic` names items nested inside `(sheet_instances ...)` (#524).**
  A symbol pasted into the block -- the reproduction is a copy of a power
  symbol hand-edited in -- is syntactically balanced, so the structure scan
  passed it, and kicad-cli refused the file with a bare
  `Failed to load schematic` and no position. `validate_schematic` now reports
  each such item as an error with its line number, and warns when a placed
  symbol's Reference property matches none of the references on the instance
  paths its own project's hierarchy reaches for it -- only the current
  project's `(project ...)` block counts, and only on paths the hierarchy
  reaches, so a sheet used twice (a reference per use by design) or another
  project's instance block no longer warns. Both checks have regression
  tests: the nested-symbol fixture is built exactly as the maintainer
  reproduced it, and a stale-Reference fixture covers the warning.

- **`add_schematic_component` auto-picks the next free `#PWR` reference for power symbols (#524).**
  Placing a power symbol (`power:GND`, …) without a reference, or with the
  `#PWR?` placeholder, wrote the literal placeholder into the schematic,
  so every power symbol placed that way ended up with the same unannotated
  reference `#PWR?` — cloning a power symbol by hand was the only
  workaround. (A lone `#PWR?` loads in KiCad; the duplicate references are
  the problem.) The tool now allocates the next unused `#PWRnn` in the
  project, counting every sheet and every instance path, writes it on the
  Reference property and every instance entry, and reports it as
  `component_reference`. `power:PWR_FLAG` gets the next free `#FLGnn`
  instead. A non-power symbol placed without a reference is now an error:
  the optional reference exists only so power symbols can omit it. An
  explicit reference other than the placeholder behaves exactly as before.

- **IPC tools that rewrite a footprint warn that KiCad drops data from it**
  (#569). `move_component`, `rotate_component`, `set_footprint_type` and
  `add_component_3d_model` send each footprint back to KiCad with
  `UpdateItems`, and KiCad rebuilds it from the message, losing what the
  message does not carry: the `(units ...)` map before KiCad 10.0.8
  (kicad#25859), pad fabrication properties such as a heatsink pad, and the
  stroke type `default`, which becomes `solid` (kicad#26112). The next save
  wrote the loss to the file with no sign of it. The loss happens inside
  KiCad, so the server cannot restore it; these replies now carry a
  `warnings` entry naming the rewritten footprints and what can be lost, and
  name the units map only on the KiCad versions that drop it. The version is
  read from the running KiCad: the IPC backend's reported version is the one
  kicad-python was built against.

- **Windows: files keep LF line endings, `KICAD_CONFIG_HOME` is the only
  config root when set, the board file keeps its on-disk name, and no child
  process gets the server's stdin.** Found on Windows 11 / KiCad 10.0.1 by
  Tristan Lewis.
  - Text-mode writes (`open`, `os.fdopen`, `NamedTemporaryFile`) pass
    `newline=""`, so an edit no longer turns a whole `.kicad_sch`,
    `.kicad_dru` or `.kicad_pro` into CRLF. `tests/test_lf_writes.py` scans
    the source for all three forms.
  - Every `subprocess` call under `python/` passes `stdin=subprocess.DEVNULL`.
    The Python half reads its JSON-RPC commands on stdin, so a child that
    inherits it can read the server's input, and on Windows it fails with
    WinError 6 (netlist export, DRC, via audit, the Eagle import check).
    `tests/test_subprocess_stdin.py` keeps it that way.
  - Tests that use `kicad-cli` as an oracle find it the way the server does
    (PATH, then the install directories) and warn when it is missing, instead
    of skipping silently.

- **`delete_schematic_wire` says why a delete missed** (#521). A delete removes
  one wire segment whose stored end points are both within 0.5 mm of `start`
  and `end`; a run that KiCad split at a junction or a T is not matched as a
  whole, and the reply was a bare "No matching wire found". It now lists the
  segments that end at or pass through each point, with their stored
  coordinates (`wiresAtStart`, `wiresAtEnd`), and the tool description
  documents the tolerance and the per-segment match.
  `get_schematic_pin_locations` rounds to 0.0001 mm, so `439.42` no longer
  reads as `439.41999999999996`.

- **`set_voltage_clearance_rules` loads in Codex CLI** (#566). Its `[min, max]`
  voltages (`classes[].voltage`, `otherNetsVoltage`) were zod tuples, which
  reach `tools/list` as a JSON Schema `items` array with one schema per
  position. Codex CLI reads `items` as a single schema, so it left the tool out
  of every turn and logged "failed to build tool spec: invalid type: map,
  expected a string". They are now arrays of two numbers (`minItems` and
  `maxItems` 2), which accept the same input.

- **An SES import keeps each via's drill.** KiCad's `ImportSpecctraSES`
  keeps a via padstack's drill, except when it equals the Default netclass's
  via drill: `makeVIA` stores that one as undefined, and it then resolves
  through the via's net's own class. So on a board whose Default via drill is
  0.3 mm, a 0.5/0.3 mm via (`Via[0-5]_500:300_um`) on a net whose class asks
  for 0.8/0.4 mm vias came back as 0.5 mm with a 0.4 mm drill: a 0.05 mm
  annular ring, below any fab's minimum. On a 6-layer board this left 22 such
  vias after every Freerouting pass. `autoroute` and `import_ses` now give
  every via the import created the drill its padstack's name gives (KiCad
  names them `Via[a-b]_<diameter>:<drill>_um`), and report what they changed
  in `viaDrillsRestored`. Vias KiCad kept right, vias that were on the board
  before the import, and diameters that two padstacks give different drills
  are left alone.

- **`set_schematic_property_position`, `batch_set_schematic_property_positions`,
  and `autoplace_schematic_fields` handle symbol rotation and mirror correctly
  (#520).** KiCad stores a field's angle and justification in the symbol's own
  frame, swapping horizontal and vertical on 90°/270° symbols and flipping
  justification on 180° or mirrored symbols. Previously `angle` was written
  verbatim (and defaulted to `0` when omitted, turning horizontal labels on
  rotated symbols vertical), and `autoplace_schematic_fields` always wrote
  stored angle `0` (and crashed on a missing `text_height` reference).
  `set_schematic_property_position` and `batch_set_schematic_property_positions`
  now interpret `angle` as a sheet-absolute drawn angle (`0` = horizontal,
  `90` = vertical), reject values that are not multiples of 90° (fields are
  only drawn horizontal or vertical), convert valid angles into the symbol's
  local frame, preserve the existing stored angle when `angle` is omitted
  (removing the Zod `.default(0)` override too), and return the full JSON
  object with `stored_angle`, `drawn_angle`, `effective_justify`,
  `stored_justify`, `symbol_rotation`, and `symbol_mirror` instead of a
  single-line message.
  `autoplace_schematic_fields` now converts its horizontal target (`0°`) per
  symbol rotation so 90°/270° parts store `90` and render horizontally.

- **`delete_trace` deletes from the live KiCad board in realtime mode (#553).**
  Its IPC handler called the SWIG `delete_trace`, which removed the track from
  the server's own copy of the board while KiCad kept it, and the reply still
  said `success: true`, `_backend: "ipc"`, `_realtime: true`. A move done as
  delete + `route_trace` (which does go over IPC) left the old copper in place
  and shorted nets on the live board. `delete_trace` now removes the items
  through kicad-python in one undo step, with the same parameters as the SWIG
  tool (`traceUuid` for a track, arc or via, `position` for the nearest one
  within 1 mm, `net` with `layer` / `includeVias` for bulk delete), and takes
  the UUIDs `query_traces` returns. kicad-python does not report whether
  KiCad deleted each item, so the board is read back afterwards and anything
  still there is an error instead of a success. The dispatcher also no longer
  stamps `_realtime: true` on an IPC handler's reply that the handler tagged
  `_backend: "swig"`: `set_footprint_type`'s SWIG fallback already tagged
  itself and was relabelled, and a rectangle `add_board_outline` (delegated to
  SWIG) now reports `_realtime: false` with a `_backend_note`. In a realtime
  session `run_drc` now warns that kicad-cli checked the board file on disk,
  not the board open in KiCad (`checkedSource: "file"`), because a clean
  report said nothing about unsaved live edits.

- **`autoroute` works on the board named by `boardPath`.** The path was
  accepted and then ignored: with nothing loaded the call refused with "No
  board is loaded", and with a different board loaded it routed that board
  and saved it over `boardPath`. A `boardPath` given to `autoroute`,
  `export_dsn` or `import_ses` that is not the loaded board is now loaded
  first, through `open_board`'s steps (every command handler, the disk
  signature, the project path and symbol libraries, the session pin), so the
  whole session moves to that board; the reply says so (`sessionBoardPath`,
  `boardSwitchWarning`). A path that only differs in spelling (case on
  Windows, `..` segments) is the same board and does not reload. The switch
  is refused while the loaded board holds changes that are not on disk (save
  them first, or reload to discard them), and a session pinned to the board
  open in KiCad refuses a different `boardPath` and asks for `open_project`
  first.

- **New `.kicad_sym` libraries match the project's schematic format (#420).**
  `create_symbol`, `export_symbol` and the Eagle importer wrote a hardcoded
  KiCad 9 header (`20241209` / `"9.0"`) into every new library, which KiCad 10
  reports as an older format and prompts to migrate on every open. All three
  writers now share `symbol_lib_header(project_dir)`: the KiCad 10 header
  (`20251024` / `"10.0"`) is written only when the project's root schematic
  declares a KiCad 10 format (`(version 20260101)` or later, the same
  threshold as `dynamic_symbol_loader`), and the KiCad 9 header — which loads
  everywhere the server supports — is the fallback for KiCad 9 projects,
  global libraries and projects without a schematic. Which KiCad is
  installed plays no part, so several versions side by side cannot force the
  newest format on a project still on an older one. Existing libraries keep
  their header untouched.

- **`find_orphaned_wires` recognizes bus entries and no-connect flags**
  (#506). The tool previously reported live wires as orphaned on the KiCad demo
  designs (e.g. 171 to 135 on `interf_u` where the remaining 135 are real
  unconnected endpoints per KiCad ERC, 110 to 0 on `expansion_connector`,
  50 to 0 on `csi`, and 13 to 0 on `usb` where 3 wires end on no-connect
  flags). Wire endpoints meeting `bus_entry` anchors or `no_connect` flags
  were not included in connection points. Both `bus_entry` and `no_connect`
  endpoints are now counted as connection anchors.

- **Schematic text edits preserve line endings and are atomic.** Component,
  label, and wire edits now avoid truncated files after an interrupted write
  and avoid rewriting LF schematics as CRLF on Windows. Finding the end of
  the `lib_symbols` block now skips parentheses inside quoted strings, so a
  property value containing `(` or `)` no longer cuts the block in the wrong
  place.

- **The Windows setup scripts no longer stop at "Detecting KiCAD Installation"**
  (#534). `setup-windows-opencode.ps1` runs under `Set-StrictMode`, and it read
  `DisplayName` from every program's uninstall entry in the registry. Many
  entries have no `DisplayName`, so PowerShell stopped with "The property
  'DisplayName' cannot be found on this object" on most machines. Both setup
  scripts now look the value up, and do the same for `InstallLocation` and
  `DisplayIcon`, which are also often missing.

- **Net classes and their nets reach KiCad, and the replies say what was
  written.** Checked with KiCad's own DRC on 9.0.9 and 10.0.8.
  - `create_netclass` with `nets` replied with the requested nets and
    `persisted: true` while assigning none of them. The in-memory call was
    `SetClass`, which KiCad 8 renamed to `SetNetClass`, and membership was
    never written to the project. It now writes membership to the
    `.kicad_pro` like `assign_net_to_class` does. It replies with
    `netsAssigned` (written) and `netsNotAssigned` (not on the board, or not
    writable), and `netClass.nets` lists only the assigned nets.
  - On KiCad 9, `pcbnew.SaveBoard` rewrites the `.kicad_pro` from the board's
    in-memory settings, so the next board save erased every class and
    assignment the server had written to the file. Classes and memberships
    are now also registered in those in-memory settings (`SetNetclass`, plus a
    pattern assignment on the net name made literal for KiCad's matcher (see
    #517), since KiCad reads a pattern as a regular expression and a raw `D+`
    would also claim `D` and `DD`).
    `SetNetclassPatternAssignment` appends, so the in-memory list is rebuilt
    from the project file on each assignment; moving a net from class A to B
    leaves it in B, not in the composite `A,B`.
  - KiCad 8 has no `SetNetclassPatternAssignment`, and its `SaveBoard` also
    rewrites the `.kicad_pro` from memory, which Python cannot reach there.
    The membership is written to the project file, but the next board save
    on KiCad 8 overwrites it; the reply says so in a `warning`.
  - `assign_net_to_class` right after `create_netclass` in the same session
    failed with "Net class not found", because the class was added to a copy
    of the class map. It now finds it.
  - `add_net` with `netClass` reported "Failed to add net" after adding the
    net (the same `SetClass` error). It now applies and persists the class,
    reports `classPersisted`, and warns about an unknown class instead of
    claiming it.
- **`assign_net_to_class` membership now survives Update PCB from Schematic**
  (#517). The tool wrote only `net_settings.netclass_assignments`, which KiCad
  derives from the schematic's net-class directives and rewrites on a sync; a
  schematic without directives emptied it, every rule keyed on those classes
  stopped matching, and DRC passed (a pour 0.21 mm from a 600 V net on a real
  board). The tool now also records the net in `netclass_patterns`, which a
  sync leaves alone. The pattern is the name with KiCad's regex characters
  made literal (`\` before `\ . ^ | ? * + ( ) [ ]`, and `{`, `}`, `$` as
  `[{]`, `[}]`, `[$]`), because KiCad reads a pattern as an anchored regular
  expression: a raw `HV+` also put `HV` and `HVV` in the class. (`re.escape`
  is not usable: KiCad's engine does not read `\{...\}` as literal braces, so
  an overbar name such as `~{RESET}` matched nothing.) The project loader behind `export_dsn` and
  `autoroute` had the same gap and now escapes the names from
  `netclass_assignments` too. Assignments made with an earlier version were
  lost on the first sync after they were made, so redo them (call
  `assign_net_to_class` again for each net) after upgrading.

- **Backend failures reach the client as MCP errors.** Most tools return the
  backend's JSON as it is, so a `{"success": false, ...}` reply went out as a
  normal result and an agent carried on as if the call had worked. Every
  tool registration is now wrapped once: a reply whose JSON says
  `success: false` is sent with `isError: true`. Replies that already set
  `isError`, and non-JSON content, are unchanged. A partial success is not
  flagged: when a batch tool (`batch_add_components`, `batch_connect`,
  `batch_add_no_connects`, `connect_passthrough`, `backannotate_footprints`,
  ...) reports applied work, an added, connected, placed or updated count
  above zero or a non-empty list of applied items, the reply stays a normal
  result with its list of failures, so `isError` means nothing happened and
  the call is safe to retry. `batch_connect` and `batch_add_no_connects`,
  which build their own reply text, follow the same rule.

- **Schematic batch edits no longer time out half-written.** `batch_connect`
  (and `batch_add_and_connect`, which uses it) wrote the file once per pin,
  re-parsing and re-serialising the whole sheet two or three times per
  label. On a real 11,000-line sheet that was about 2.4 s per label, so a
  12-pin part ran past the bridge's 30 s timeout. The bridge then restarted
  the worker mid-batch: only some of the labels were written, and the caller
  was told the call had failed, so a retry would duplicate the ones that
  landed.
  - Every pin is now resolved first, while the file is unchanged, and all
    labels and wires are written in one read-modify-write. Four labels on
    that sheet went from 9.6 s to 4.2 s, and the cost no longer grows with
    the number of labels.
  - Facing pins in the same batch are still joined by a wire, under the same
    straight-ahead rule as a label already in the file: a planned label off
    the pin's axis gets no diagonal wire.
  - With `replace`, the old labels are removed in the same write that adds
    the new ones, so a failed write leaves the sheet as it was instead of
    with the old labels gone. `replace` also clears the net's label at the
    stub end, and a stub wire already in the file is not added twice, so
    re-running a `stubLength` batch does not stack a second label and wire.
    A label this batch replaces is never the wiring target for another pin:
    the facing-label lookup reads the file before the write, and re-netting
    R1.2 from X to Y while R2.1 asked for X used to wire R2.1 onto Y.
  - `replace` also removes an earlier run's stub, whatever its length: the
    wire from the pin to a local label, and that label when no other wire
    uses it. A run with `stubLength` followed by a `replace` run without one
    (or with another length) left the old stub and label, and the pin on
    both nets. A wire that ends on another pin, or on a global or
    hierarchical label, is kept, and the reply warns when that leaves the
    pin on a second net. The "cleared by this batch" check now uses the
    clear's 0.5 mm tolerance, so a label a little off a pin is not both
    removed and used as a wiring target. A pin wired to another pin's label
    loses its own old label too, instead of joining the two nets.
  - `batch_move_components` and `batch_set_schematic_property_positions` also
    get the long timeout, so a very large sheet can't be cut off part-way.

- **`run_drc` reads the `includeWarnings` its JSON-RPC schema declares**
  (#407). It was never read, so warnings were always reported. With
  `includeWarnings: false`, kicad-cli is run with `--severity-error`, so the
  counts, the violations file and the text report hold errors only. The
  default is unchanged.

- **`list_library_footprints` reads the `filter` and `limit` its schema
  declares** (#407). Both were ignored, so a client asking for the first 10
  QFN footprints got the whole library. `filter` keeps names containing the
  text, case-insensitively, with `*` as a wildcard and every other character
  literal. `limit` caps the list after filtering and must be a positive
  integer. The list is now sorted by name, ignoring case, and the reply adds
  `total`, the number of matches before the cap, next to `count`. The
  JSON-RPC schema declares both parameters too. Node clients get the zod
  default of 100 when they pass no `limit`; when the list was cut, the reply
  says "showing N of M" and how to get the rest.

- **`add_component_annotation` is removed** (#407). It was registered but no
  Python command answered it, so every call failed with "unknown command",
  and KiCad has no per-component annotation it could map to. Text on the
  board is `add_board_text`.

- **`edit_component` is auto-saved like other board edits.** It was missing
  from `_BOARD_MUTATING_COMMANDS`, so a footprint swap or value change (also
  through `replace_component`) reported success but reached the board file
  only on an explicit `save_project`, unlike `place_component` or
  `delete_component`.

- **`add_board_text` applies its `style`** (#407). The schema offers
  `normal` / `italic` / `bold` and the Node tool sends it, but neither the
  SWIG nor the IPC handler read it, so every text came out regular. It now
  sets bold or italic on both paths, and any other value is refused.

- **`get_footprint_info` reads the library and footprint both schemas
  declare** (#407). The Node tool sends `library_name` and `footprint_name`,
  the JSON-RPC schema declares `library` and `footprint`, and the handler
  read only `footprint_name`. So the library was ignored (a name in two
  libraries came back from whichever was listed first), and a JSON-RPC call
  always failed with "Missing footprint parameter". A footprint that wasn't
  found now says "Footprint not found: ..." instead of failing with a Python
  error, and a `Library:Footprint` name in another library than `library` is
  refused.

- **`group_components` works: it creates a PCB group** (#407). The tool was
  registered but no Python command answered it, so every call failed with
  "unknown command". It now creates a `PCB_GROUP` named `groupName` holding
  the given footprints, and the board is auto-saved like other board edits.
  Nothing is created when a reference isn't found (the reply names it) or a
  footprint is already in a group, since KiCad allows only one (an unnamed
  group is named by its uuid).

- **`search_footprints` reads `+`, `.`, `(` and other characters literally,
  like `list_library_footprints`.** It only turned `*` into a wildcard and
  read the rest of the pattern as a regex, so `3x14+6` found nothing (`+`
  meant "one or more 4"), `.` matched any character, and an unbalanced `(`
  failed with "missing ), unterminated subpattern". Both tools now share one
  helper: substring, case-insensitive, `*` as a wildcard, everything else
  literal. The "did you mean" suggestions in `place_component` use it too.

- **`search_footprints` reads the `query` its JSON-RPC schema declares**
  (#407). The handler only read `pattern` (sent by the Node tool) and
  `search_term`, so a JSON-RPC client that sent the required `query` searched
  for `*` and got the first 20 footprints, whatever it asked for. `pattern`
  still takes precedence, then `query`, then `search_term`.

- **`replace_component` works: it is now an alias of `edit_component`**
  (#407). The tool was registered but no Python command answered it, so every
  call failed with "unknown command". It now sends `edit_component`: the
  footprint is `newFootprint`, or `newComponentId` when that is in
  `Library:Footprint` form, and `newValue` becomes the value. Any other
  `newComponentId` without `newFootprint` is refused with a message instead
  of being guessed at. A blank `newFootprint` or `newValue` counts as absent.

- **`add_library_symbol_property` no longer breaks the schematic when it
  updates a property** (#379). The update matched the old property with a
  pattern that stopped at the first `)`, the one closing `(at x y angle)`, so
  the old `(effects ...)` lines and one closing paren were left behind and
  the file no longer parsed. The tool now uses the `add_symbol_property`
  write path from #362: it replaces the whole property block, keeps the
  field's position, font, justification and hidden state unless the call
  sets them, ignores same-named properties inside units, adds a new property
  before the symbol's units in every layout, and refuses to write when the
  edit would unbalance the file or leave the property outside the symbol.

- **macOS: KiCad process detection no longer matches this server.** The server
  runs on KiCad's bundled Python inside `KiCad.app`, so `pgrep -f "KiCad|pcbnew"`
  always found the server itself and `is_running()` was True with KiCad
  closed. It now matches the `kicad`, `pcbnew` and `eeschema` processes by
  exact name, as the Linux branch does.

## [2.9.0] - 2026-11-11

### New MCP Prompt

- `pdn_dc_review` — Checklist for a DC power-distribution review using
  `get_stackup`, `summarize_vias`, `summarize_net_copper`, `query_traces`, and
  `query_zones`. It does not ask for a copper solve or an impedance curve this
  server cannot produce. Target impedance is the allowed ripple divided by the
  load's transient step.
- `emc_shield_review` — Checklist for a shield review from the board geometry
  (`get_component_list`, `get_stackup`, `summarize_vias`). It does not assume a
  near-field solver. A caller may paste a comparison; the prompt does not
  invent one.

### New Tools

- **`set_voltage_clearance_rules`** (#490, @dp-web4) — clearance and creepage rules graded by
  the working voltage between net classes, written as a managed block at the
  end of the board's `.kicad_dru` (a re-run replaces the block; hand-written
  rules stay). Each class gets its potential against a shared reference, a
  number for a fixed node or `[min, max]` for one that swings; the working
  voltage of a pair is the largest difference their ranges can show, and
  `pairs` sets it directly for classes in separate domains. The `spacing`
  table (working voltage to clearance and optional creepage) comes from the
  user's standard; the tool supplies no values, refuses a table whose spacing
  falls as voltage rises or that drops creepage in a higher row, and refuses a
  working voltage above the table's last row. The write is refused when the
  rest of the `.kicad_dru` does not parse, because KiCad silently ignores
  every rule in a file it cannot parse. `excludeUnconnectedNets` (default
  off) leaves KiCad's `unconnected-(...)` nets out of the "other nets" rules.
  Needs KiCad 9 or newer (`creepage`, `hasNetclass()`); on KiCad 8 the tool
  refuses and writes nothing.

- **`get_stackup`** (#457, #462, @karu2003) reads the stackup from the saved
  board file: every copper, dielectric, mask and silk row with its thickness in
  millimetres, a thickness locked in the stackup editor, and the board's own
  layer names beside the canonical ones. Pass `expected` to compare the rows
  with a recipe in the same call (tolerances 0.001 mm and 0.01 for
  permittivity by default).
- **`set_stackup_layer`** (#461, @karu2003) sets one stackup row's thickness,
  and for a dielectric its material, relative permittivity and loss tangent.
  The row is named by index or layer name, and only the fields passed change.
- **`summarize_vias`** (#458, @karu2003) counts vias without listing them: the
  total, how many run F.Cu to B.Cu, a drill histogram and the layer spans,
  filtered by net, rectangle, drill or layer. A stitched ground net can hold
  thousands of vias, too many to list in a reply.
- **`summarize_net_copper`** (#460, @karu2003) summarizes one net's copper
  without listing it: the track, via and zone counts, the layers, the bounding
  box, and a shape (`vias_only`, `tracks_only`, `zones_only`, `empty` or
  `mixed`). An unknown net is an error rather than an empty result.

### New Features

- **`audit_via_nets`: compare every via's net with a reference board**
  (#493, @dp-web4). KiCad can change a via's net when it saves a board, with
  no error. DRC doesn't flag it, because the board stays self-consistent,
  just wrong. Seen on KiCad 10 on a real board: a via inside a zone of
  another net took the zone's net, and after an autorouter import a GND via
  came back on ISENSE_ADC and two VBAT vias came back as GND. The reliable
  check is a via-by-via comparison with a known-good version.
  - The reference is a `.kicad_pcb` file or a git revision of the same file
    (`HEAD`, `HEAD~1`, a sha). The board compared is the saved file, since
    the change happens on save. A revision is resolved to a commit with
    `git rev-parse --verify --end-of-options` before anything is read, and
    one starting with `-` is refused, so the tool never hands git an option
    (`--output=X` would have made `git show` write a file).
  - Vias are matched by UUID, then by position and layer pair, since an
    import can give vias new UUIDs.
  - The reply lists each via whose net changed (position, layers, old and
    new net, how it was matched), plus a count per transition such as
    `"VBAT -> GND": 2`, and the vias added, removed and moved.
  - Read-only, so it is available in `readonly` mode.
- **`autoroute` can route a chosen set of nets** (`routeNets`, `excludeNets`,
  names or globs such as `/HV PWR/*`). Freerouting routes every net in the
  DSN; the selection is applied to the DSN copy, so nets left out keep their
  pads and copper on the board as obstacles but get no routing. That lets an
  isolated high-voltage board be routed one domain at a time (pack-side nets
  inside their region, then the logic nets) and leaves high-current nets for
  hand-drawn pours. The left-out nets' existing tracks, arcs and vias become
  keepouts in the DSN (Freerouting drops the wires of nets it does not know)
  and are locked for the session import, which KiCad keeps locked tracks
  through, so routing in passes keeps the earlier passes with the same
  objects, UUIDs and groups. The reply lists `netsLeftOut`.
- **`autoroute` keeps tracks off plane layers: `signalLayers` and
  `layerTraceCosts`.** KiCad exports every copper layer as `(type signal)`,
  so Freerouting ran tracks across the inner planes of a 4-layer board and cut
  one into seven islands. `signalLayers` (e.g. `["F.Cu", "In2.Cu", "B.Cu"]`)
  marks the other copper layers `(active off)` in a Freerouting rules file
  passed with `-dr`: no tracks there, vias still pass through.
  `layerTraceCosts` (e.g. `{"In1.Cu": 5}`) keeps a layer usable but prices
  tracks on it, for a plane that may carry the odd track where nothing else
  fits. Names may be canonical or the board's own (a renamed F.Cu is found
  either way, since the DSN uses the board's names); a name the board lacks
  is refused rather than ignored. The file holds only what was asked for, so
  Freerouting's own per-layer defaults stay in force elsewhere. The reply
  lists the restricted layers by the board's names in `tracksKeptOffLayers`.
  A board-sized wire keepout was tried first and is the wrong tool: Freerouting
  then places no vias at all (0 vias, 111 unrouted against fanout escaping
  244/304 pins on the same DSN).

- **Operating modes: a readonly mode for review agents, and a manufacturing
  mode** (#443 and #444, @b0gdaniy). `KICAD_MCP_OPERATING_MODE=readonly`
  leaves only the tools that cannot change the design, the project, libraries
  or KiCad's settings, nor drive its GUI. `manufacturing` adds the export
  tools. Unset, or `write`, nothing changes.
  - The mode names and the idea are from #443. The implementation differs in
    two ways. Each read-only tool is on an explicit list, checked against its
    handler, instead of being picked out by a `get_`/`list_`/`find_` name
    prefix, so a new tool stays hidden until someone reviews it. And
    disallowed tools are removed from the tool list through the same switch
    toolboxes use, instead of being listed and then refused.
  - A value the server doesn't recognise counts as `readonly`.
  - The mode combines with `KICAD_MCP_TOOLBOXES`, and read-only tools carry
    MCP's `readOnlyHint` annotation in every mode.

- **`get_component_list` filters by region** (#459, @karu2003).
  `boundingBox` keeps the footprints whose anchor lies inside a rectangle;
  `matchPadCenter` also keeps one when any pad centre is inside, and
  `includePads` adds each pad's number, net and position.

### Bug Fixes

- **`autoroute`, `import_ses` and `refill_zones` no longer make the next
  auto-save refuse.** All three write the board file themselves but did not
  record that write, so the session still held the file's signature from
  before the command. The auto-save after the next board edit (and
  `refill_zones`' own) then found the file changed, reported "the on-disk PCB
  file's contents changed externally", and left the edit only in memory, as
  it did for every later edit until the project was reopened. They now record
  the file after a successful save of the session's own board. A save that
  fails, or that goes to a different file, records nothing, so a real external
  edit is still refused.

- **A sheet with exactly one hierarchical label no longer breaks board
  creation.** kicad-skip returns a collection for two or more hierarchical
  labels (or no-connects), but the bare element when there is exactly one.
  `getattr(sch, kind, None) or []` then raised "`__bool__` should return bool,
  returned str", so `create_board_from_schematic` and
  `sync_schematic_to_board` failed on such a project. Iterating the bare
  element would also have walked its children instead of the items. A new
  `utils.skip_items.skip_items(sch, kind)` always returns a list of items.
- **`batch_connect` no longer draws diagonal wires to a "facing" label.** A pin
  was joined by a wire to any label of its net within 14 mm whose orientation
  was opposite its own, wherever that label was. A label 9 mm across and 10 mm
  down got a diagonal wire, and a label behind the pin got a wire back across
  the symbol body. A label now counts as facing only when it lies straight out
  in front of the pin, on the pin's axis; otherwise the pin gets its own label.
- **Library listing and search find KiCad's global tables wherever KiCad
  keeps them, and on a fresh install.** `list_symbol_libraries`,
  `list_libraries`, `search_symbols` and the loader behind
  `add_schematic_component` each had their own list of `~/.config/kicad/<ver>`
  paths, so with `KICAD_CONFIG_HOME` set (KiCad's own override, and how a
  user-space or CI install keeps its configuration), or with `XDG_CONFIG_HOME`
  or `%APPDATA%` elsewhere, they reported 0 libraries while
  `list_library_table` showed the table. They now share the table editor's
  discovery, and before KiCad has created a user table they read KiCad's
  stock `template/sym-lib-table` and `fp-lib-table`, so the bundled libraries
  are listed on a fresh install too. The writers still only use a table the
  user already has. One behaviour change: the symbol loader used to read
  every `8.0`, `9.0` and `10.0` global table it found; it now reads only the
  newest version's table, as KiCad does, so a library registered only in an
  older version's table has to be added to the current one.
- **`add_via` keeps the net it was given inside another net's zone.** It
  created a non-free via, and KiCad 10 gives a non-free via the net of the
  copper it touches when the board is saved. A via placed inside a filled
  zone of another net, before anything of its own net reached it, was written
  to the file on the zone's net, while the reply named the requested one: on a
  battery board with a plane in every cell, a CMGND via came back as the
  cell's supply net and shorted. `add_via` now makes a free via, as KiCad's
  Add Free-Standing Via does, and reports the net the via has.
- **STM32 and other symbols with parentheses in pin names load again.** KiCad
  writes a `(` inside a quoted string as is, so the stock STM32 libraries have
  pin names like `"PA13(JTMS"`. Twenty block scanners counted every `(` and
  `)`, including those inside strings, so a single quoted `(` threw them off
  to the end of the file. `list_symbol_pins`, `add_schematic_component` and
  `import_symbol` failed on every `MCU_ST_STM32H5` symbol. Once such a symbol
  was in a schematic, adding any other symbol type failed with "No
  lib_symbols section found". The same miscount affected datasheet
  enrichment, library property edits, symbol removal, `replace_instance_lib_ids`,
  sheet lookups, `add_sheet_pin`, footprint pad and 3D-model edits, the
  footprint parser and `.kicad_dru` rule lookup. They all use the string-aware
  `match_paren` now, plus a new `paren_delta` for the scanners that read line
  by line. (The matcher in `schematic_handlers` was already string-aware;
  this brings every other scanner in line with it.)
- **Every schematic tool that takes a `position` accepts `[x, y]` and
  `{"x": .., "y": ..}`.** `add_schematic_text`, `add_schematic_hierarchical_label`
  and `add_sheet_pin` took a list; a dict passed their length check and then
  failed with "Failed to add text annotation". `delete_schematic_net_label`
  took a dict; a list raised. Either shape now works everywhere, in the MCP
  schemas as well as the Python handlers, and a malformed one is refused with
  a message naming both shapes. `delete_schematic_net_label` refuses a
  position that is present but malformed instead of treating it as absent,
  which would have deleted the only label of that name.
- **`search_footprints` with `library` searches that library.** The filter was
  applied after a search of every library that stopped at `limit * 10`
  matches, so a library listed late in the table returned nothing once earlier
  libraries had used up that budget. With the stock tables, `P2.54mm` in
  `Connector_PinSocket_2.54mm` came back empty although the library has 278
  matches, and a user library added after the `KiCad` row was hardly ever
  reached. The search now scans only the requested library.
- **`sync_schematic_to_board` and `create_board_from_schematic` take nets from
  KiCad's own netlist.**
  - **Before.** Pad nets came from a built-in walker that followed wires and
    labels geometrically. It disagreed with KiCad whenever a net changed name
    across a sheet boundary or a label sat mid-wire, and it wrote flat names
    (`SWDIO`, not `/MCU/SWDIO`). On a real 77-part, 9-sheet board, 304 of 333
    pads ended up on a net KiCad disagrees with, and KiCad's parity check
    reported 349 issues, while the tool said success.
  - **Now.** Nets come from `kicad-cli sch export netlist`, read in the
    S-expression format because the XML writer unescapes names (`ADC7/PB6`
    instead of KiCad's `ADC7{slash}PB6`). Each footprint is linked to its
    symbol by path, and symbol values, fields and the BOM/DNP flags are carried
    over, as KiCad's Update PCB does. The same board now has 0 pads that
    disagree with KiCad and 3 parity issues, all in the design itself.
  - **Also reported.** The reply says `netSource`. Pads that aren't pins of
    their symbol have their net cleared (`pads_cleared`). Footprints that
    differ from the symbol's, in name or in library, are listed in
    `footprint_changes_pending`, not swapped; only a footprint with no
    library nickname at all (what older versions of this tool wrote) gets
    the symbol's nickname. New fields are created hidden on the Fab layer,
    as KiCad does. Field values with line breaks come through intact: the
    netlist reader maps KiCad's `\n`, `\r` and `\t` escapes back.
  - **Fallback.** Without kicad-cli the built-in walker is still used, with a
    warning.
- **`autoroute` keeps every outline of a keepout.** KiCad's Specctra export
  writes only the first outline of a rule area, so a keepout drawn as several
  polygons reached Freerouting as one. On a real high-voltage board a keepout
  built from many voltage halos lost all but one, and Freerouting put logic
  vias 0.4 mm from 400 V pads that needed 1.5 mm. The missing outlines are
  now appended to the DSN in the form KiCad writes the first (`keepout`,
  `wire_keepout` or `via_keepout` per the area's flags). Holes are still not
  exported, which keeps copper out rather than letting it in.

- **`import_eagle_project` no longer replaces a schematic that is open in
  KiCad.** It writes `<output_dir>/<project_name>.kicad_sch` without checking
  whether that file exists, so re-importing into an open project overwrote it
  the way `create_project` did before #473. It is now refused like the other
  schematic writers. The test that keeps the guarded list current scans every
  tool file instead of only the schematic ones, so a writer added elsewhere
  fails it until it is guarded or listed as not writing a schematic.
- **Saves after `sync_schematic_to_board` are no longer refused as an
  external change.** The sync writes the board file itself but did not record
  that write, so the auto-save that follows it, and every later one in the
  session, reported the file as "changed externally" and kept the change in
  memory only. `create_board_from_schematic` followed by another sync hit the
  same refusal.
- **`add_zone`, `export_position_file` and `export_vrml` work.** They were
  listed and documented, but every call failed with "Unknown command". They
  now run `add_copper_pour`, `export_pos` and `export_3d_cli` with translated
  parameters.
- **`add_copper_pour`** reports an unknown net as an error instead of adding a
  zone with no net, exposes `priority`, `fillType`, `minWidth` and a new
  `padConnection` (`thermal`/`solid`/`none`), and works over IPC: that handler
  read `points` while the tool sends `outline`. The IPC path now applies the
  same checks as SWIG: point units are converted to mm, an unknown net is an
  error, and `padConnection` is written to the zone.
- **Schematic batches no longer time out on large symbols.** Placing one STM32
  symbol took longer than the 30 s default, and the abandoned batch left a
  schematic that would not load. The batch schematic commands,
  `create_board_from_schematic` and `run_erc` get the long allowance, and
  `KICAD_MCP_COMMAND_TIMEOUT_MS` raises the floor for every command.

- **A wire ending on the middle of another wire now gets its junction, and
  keeps one it already has.** KiCad connects such a T only with a junction at
  the meeting point. KiCad's editor splits the through-wire there, but wires
  written by a tool usually aren't split. `sync_junctions` counted wire ends
  only, so it added no junction (KiCad left the T open, and ERC reports
  `unconnected_wire_endpoint`). Worse, it deleted a junction that was
  already there, cutting a working connection. It runs on every `add_wire`,
  `delete_wire`, move and rotate, so one edit anywhere on a sheet could
  disconnect a T elsewhere on it.
  - The through-wire now counts as two connections, as its halves would
    if split.
  - A pin sitting mid-wire is still not dotted: KiCad treats it as
    unconnected, and a junction would change the netlist.
  - A plain crossing is still not dotted.
- **No-connect flags and junctions now work on hierarchical child sheets.**
  A child sheet has no `(sheet_instances)` block. `add_no_connect` returned
  False there ("No sheet_instances section found"), so
  `batch_add_no_connects` failed for every pin of every part below the root
  sheet. `sync_junctions` skipped its insert, so no junction a child sheet
  needed was ever written, and a tool-drawn T on a child sheet stayed open.
  Both now append at the end of the sheet, as `add_label` and `add_wire`
  already did. KiCad's ERC confirms a no-connect placed on a child sheet
  clears that pin's `pin_not_connected`.
- **`find_orphaned_wires` no longer reports wires to sheet pins as orphaned.**
  On a real 3-sheet design whose ERC shows no dangling wire, the root sheet
  came back with 38 "orphaned" wires: every wire to a hierarchical sheet pin.
  Pruning them, the natural next step, deleted live wires back through
  whole nets (93 on that sheet before nothing was left to remove). Sheet pins
  and hierarchical labels now count as connections, as does a wire end on
  another wire's interior at a junction (KiCad connects such an unsplit T).
  The same design now reports 0 on every sheet, matching ERC.

- **`add_via` reads the parameters its schemas declare** (#407). The SWIG
  handler indexed `position["unit"]`, so a call without the optional `unit`
  failed with `'unit'`. JSON-RPC calls (`x`, `y`, `diameter`, `netName`) were
  refused as `Missing position`, and the IPC handler took `x`/`y` as mm
  whatever their unit. Both handlers now share one parameter reader: `unit`
  defaults to mm, the JSON-RPC names are accepted, a net that does not exist
  is reported instead of leaving the via unconnected, and a `viaType` other
  than `through` is refused instead of quietly adding a through via.
- **Autoroute with several attempts no longer crashes with `PermissionError`
  on a rootful Docker engine** (#477). The best-of-N restore step copied the
  winning SES over the existing file with `shutil.copy2`, which needs write
  permission on that file; on a rootful Docker engine the file is still
  owned by the container. It now writes to a sibling path and renames over
  the existing file instead, which only needs write permission on the
  directory.
- **Schematic edits are refused while the schematic is open in KiCad** (#472).
  KiCad keeps its own copy of an open schematic and does not reload it when
  the file changes on disk, so saving there silently overwrote what the
  schematic tools wrote. Commands that edit a schematic now ask KiCad over IPC
  which schematic is open and refuse if it belongs to the same project. Tools
  that write only on request (`lint_offgrid` with `fix`, `dryRun: false`,
  `apply`) are refused only then, and previews (`dryRun`/`dry_run`) pass.
  Every file `update_symbol_from_library` would write is checked,
  `backannotate_footprints` without `schematicPath` checks the board's
  schematic, and `create_schematic` and `create_project` no longer replace an
  open schematic with an empty one. Set
  `KICAD_ALLOW_OPEN_SCHEMATIC_EDITS=true` to allow them anyway; the opt-in
  Windows reload (`KICAD_INTERACTIVE_SCHEMATIC`) is unaffected.
- **`run_drc` reports unconnected items and schematic-parity issues, and
  refills zones first on KiCad 10.** kicad-cli's JSON report keeps three
  lists, and only `violations` was read, so missing connections
  (`unconnected_items`) and schematic mismatches (`schematic_parity`) were
  never reported: a board with unrouted nets could come back with no errors.
  All three are read now, the summary counts them `by_category`, and each
  violation in the saved file keeps its `category` and the `items` it names
  (description, uuid, position). `get_drc_violations` uses `run_drc`, so its
  counts now include unconnected items too.
  - With KiCad 10 kicad-cli, DRC refills zones before checking, as the DRC
    dialog does by default; on a 13-cell battery board with stale fills,
    about 400 of 584 reported violations were clearance errors against old
    fill copper. The refill is not saved: the reply says
    `zonesRefilled: true` and notes that exports plot the saved fills.
    `refillZones` set to false turns it off. KiCad 8 and 9 have no
    `--refill-zones`, so there the check runs on the saved fills and says so
    (`zonesRefilled: false`).
  - `schematicParity` set to true adds the schematic check, with a warning
    when kicad-cli could not load the schematic.
  - A failed kicad-cli run reports stdout's last lines when stderr is empty.
- **`export_svg` writes the SVG it reports** (#467). It plotted without
  opening a plot file first, the same mistake #456 fixed in `export_gerber`,
  so no file was written while the reply said success. It now writes one SVG
  with the requested layers and returns the file KiCad actually wrote, which
  is named `<board>-<name>.svg` like the PDF export. Both `export_svg` and
  `export_pdf` now take that name from KiCad and fail if the file is missing,
  instead of reporting a path nobody checked.
- **Board tools keep working after an image render** (#479).
  `get_board_2d_view` and the schematic view rasterize with pymupdf, which,
  like pcbnew, is a SWIG module. On builds where both use the same SWIG
  runtime version, they share one type table, and pymupdf loading after pcbnew
  replaced pcbnew's iterator class. Every later loop over board drawings,
  tracks or footprint graphics then failed with
  `'SwigPyIterator' object has no attribute 'next'` until the server
  restarted; `list_graphics` was the most visible casualty. If you never saw
  that error, your build keeps the tables separate and was not affected (seen
  with KiCad 9.0.8 from Ubuntu 26.04 and pymupdf 2.1). The server now imports
  pymupdf before pcbnew, and both view tools re-register pcbnew's iterator
  class after loading pymupdf, so the import order no longer matters.
- **Prompts include the arguments you pass** (found while reviewing #470).
  Every prompt's text marks its arguments with `{{name}}`, but no handler
  filled them in, so the model received the literal `{{requirements}}` and the
  user's text was dropped. All 18 prompts now substitute their arguments; an
  optional one left out reads "(not provided)".

- **`modify_trace` applies its changes on the IPC backend** (#515, @rmskkn).
  It compared track ids in protobuf text form (`value: "..."`) with plain
  UUIDs, so it never found the track, and it accepted only F.Cu and B.Cu. It
  now matches on the UUID, accepts all 32 copper layers, and changes a via's
  diameter too. `query_traces` ids now feed straight into it.
- **Project libraries survive a move** (#488, @dp-web4).
  `register_symbol_library` and `register_footprint_library` with
  `scope="project"` wrote absolute paths, so a project broke when it was moved
  or cloned. A library inside the project is now written as
  `${KIPRJMOD}/...`, as KiCad's own library manager does. One outside it stays
  absolute, and an existing absolute row still counts as registered.

### Tooling

- **CI jobs time out instead of hanging for six hours.** No job in
  `ci.yml` set `timeout-minutes`, so GitHub's 360-minute default applied. On
  2026-11-06 a KiCad 10 integration leg on the #505 merge train sat in the
  KiCad PPA install step for over 25 minutes (normally under 2) until it was
  cancelled by hand, and the required `CI passed` check stayed pending the
  whole time. Every job now has a limit of about 3x its slowest successful run
  on `main` (10 minutes at least; 35 for the integration tests). The KiCad
  install step also has its own 25-minute limit, apt drops a connection that
  sends nothing for 60 seconds and retries the file, and each apt command is
  retried up to 3 times. A timed-out job counts as failed, so `CI passed`
  fails with it.

- **MCP SDK 1.32.1, and `npm audit` clean again** (#463, @rmskkn). Clearing
  the remaining advisories also dropped the unused `@types/glob`
  devDependency, whose old `@types/minimatch` broke `tsc` (the error in #15).
- **Vitest 4** for the TypeScript tests (#512, @TimChild).

## [2.8.3] - 2026-10-25

### New Features

- **Linux setup helper**: `setup-linux.sh` detects KiCad's Python bindings,
  verifies runtime dependencies, previews Claude Desktop configuration, and
  merges its server entry while preserving unrelated settings and backing up
  the original file. Generated paths keep virtual-environment packages ahead
  of system modules to avoid mixed CFFI versions. `--verify` and `--apply`
  reject missing or broken dependencies in the generated environment.
- **Toolboxes: start with a core of tools and open the rest by category**
  (#446). The server offers 247 tools, every definition a client loads costs
  context, and VS Code Copilot refuses more than 128. With
  `KICAD_MCP_TOOLBOXES=core`, a client starts with 37 tools: the 33 core tools,
  `search_tools`, and three new controls, `list_toolboxes`, `open_toolbox` and
  `close_toolbox`. Each tool category is a toolbox. Naming toolboxes instead,
  as in `KICAD_MCP_TOOLBOXES=schematic,drc`, opens them from the start. Without
  the setting nothing changes.
  - Opened tools are ordinary tools with their real schemas. The server
    enables them and sends one `notifications/tools/list_changed`, and the
    client reads the list again; nothing is called indirectly. The
    `execute_tool` dispatcher of the first design was removed because the
    model invented arguments for tools it had never been shown.
  - Claude Code and VS Code Copilot can use opened tools from the user's next
    message. Claude Desktop does not re-read the tool list until it restarts,
    so there the toolboxes go in the setting.
  - The 60 tools that were in no category now have one, so `search_tools`
    finds every tool and every tool belongs to a toolbox (#345). Three new
    categories hold some of them: `footprint` (footprint creation and 3D
    models), `import` (Eagle and other vendor formats; `import_pcb` moves
    here from `board`) and `jlcpcb` (the JLCPCB catalog and LCSC datasheets).
    `save_as` joins the core tools.

### Bug Fixes

- **Tool calls during server start-up wait instead of failing** (#453,
  reported by @ToThePointTechDev). The server connects the MCP transport first
  and then checks that pcbnew imports, which takes from 100 ms to a few
  seconds, before it starts the Python worker. A tool call in that window found
  no worker and no restart in progress, and failed with "Python process for
  KiCAD scripting is not running". supergateway sends its first call right
  after initializing and hit this every time. Calls now queue from the moment
  start-up begins and run once the worker is ready; if start-up fails, they are
  rejected with the start-up error instead of waiting forever.
- **`download_jlcpcb_database` completes, and says why when it doesn't**
  (#454, reported by @ToThePointTechDev). Both sources download and convert
  fine; three things around them failed.
  - The command ran under the 30-second default timeout, which a catalog
    download always exceeds, so the worker was restarted part way through and
    the files were cut short. It now has an hour.
  - The failure message was fixed text ("install a 7z CLI…"), even when 7z was
    installed; the real exception went only to the worker log. The message now
    leads with each source's error, mentions 7z only when it is missing, and
    the tool reports an error instead of a normal result.
  - yaqwsx republishes its split archive daily with volumes of identical size,
    and the cache kept any volume over 1000 bytes. Volumes from an older or
    interrupted download mixed with a new `cache.zip` gave an archive 7z
    rejected. The cache now records which build it holds and starts over when
    upstream has rebuilt, and keeps a volume only at its published size,
    resuming a shorter one.
  - The size hints were corrected: CDFER is about 400 MB, yaqwsx about 230 MB.
- **`export_gerber` writes the Gerber files it reports** (#455 and #456,
  @cornellana). On the SWIG backend it plotted each layer without opening a
  plot file first, so no file was written, and it still listed every layer as
  exported. Each layer now gets its own file, closed properly, with the names
  `kicad-cli pcb export gerbers` uses. A KiCad demo board went from 0 files to 20. `export_gerbers` and `export_gerber_single` use kicad-cli and were not
  affected.
- **Courtyard checks see multi-outline courtyards** (#406 reported by
  @joseluu, #452 by @YORROY123). A footprint whose courtyard is several
  separate outlines, such as an M.2 or MCU header module, was tested as one
  box around all of them, so `check_courtyard_overlaps` and placement saw
  collisions in the gaps between the outlines. Each outline is now tested as
  its own box.
- **`route_differential_pair` works from Node, and its gap is the gap** (#407,
  #450 by @YORROY123). The zod schema declared `positivePad`, `negativePad`, `positiveNet` and
  `negativeNet`; the handler read `startPos`, `endPos`, `netPos` and `netNeg`,
  so every call from a Node-fronted client answered "Missing parameters". The
  JSON-RPC schema declared a third set (`positiveName`, `negativeName`,
  `points`). Two pads cannot describe a segment anyway, so both schemas now
  declare what the handler routes, a centreline from `startPos` to `endPos`,
  and the handler reads `positiveNet` / `negativeNet`, keeping `netPos` /
  `netNeg` for existing callers. Once calls got through, a second fault showed:
  each trace was offset by `gap / 2`, which spaces the centrelines by `gap` and
  leaves only `gap - width` of copper between them. With the README's own
  example (0.2 mm width, 0.15 mm gap) the two traces overlapped by 0.05 mm,
  shorting the pair. The offset is now `(gap + width) / 2`, so `gap` is the
  edge-to-edge spacing KiCad's differential pair rules mean by it.
- **`get_nets_list` returns the statistics it advertises, and `get_net_pads`
  answers in the unit asked for** (#407, #451 by @YORROY123). `get_nets_list`
  declared `includeStats` and `unit`, and this reference documented the track count,
  via count and total length they would add, but the handler read neither and
  never returned statistics. With `includeStats` each net now carries
  `stats` (`trackCount`, `trackLength`, `viaCount`) with lengths in `unit`.
  The IPC handler reports the same fields from the live board. `get_net_pads`
  declared `unit` and always answered in mm. Positions, sizes, drill sizes and
  bounding boxes now follow it. Both tools reject an unknown unit instead of
  quietly using mm. Calls without these parameters return exactly what they
  did before.

### Tooling

- **Release runs for the same tag no longer race.** Pushing the v2.8.2 tag
  started two identical Release runs a second apart. The second found the
  release already published and `stable` already moved, so nothing went wrong.
  If the two had overlapped, both would have tried to create the release;
  GitHub accepts only one, so the other run would have failed on a good
  release. Runs for the same tag now wait for each other.
- **MCP SDK 1.31.0, and `npm audit` is clean for production dependencies.**
  The SDK moves from 1.29.0 to 1.31.0, the newest release of the 1.x line.
  For a stdio server like this one, the changes are clearer messages when a
  tool call's arguments fail validation, a fix for zod 3.25 literals, and a
  10 MB limit on a single incoming message (the largest batch requests are far
  below it). `npm audit fix` then updated ten packages within their allowed
  ranges, which clears all six advisories in production dependencies. Those
  were in the SDK's HTTP server support and in Express, none of which this
  server runs. The development-only packages with non-breaking fixes were
  updated the same way. The five advisories left are in the test toolchain and
  need a vitest major upgrade, so they wait for a change of their own.

## [2.8.2] - 2026-09-25

### Bug Fixes

- **KiCad 10: the stock symbol and footprint libraries were not found** (#438
  and #439, @zerthimon). KiCad 10's global `sym-lib-table` and `fp-lib-table`
  hold a single `(type "Table")` row that points to a second table listing
  every stock library. The loaders followed that row only when its URI was
  already an absolute path. KiCad can also write it as
  `${KICAD10_TEMPLATE_DIR}/sym-lib-table`, a variable KiCad defines internally,
  and then `search_symbols` found none of the stock libraries,
  `list_library_symbols` failed for `Device`, and the warning before removing
  the row said it stood for 0 libraries. The row's URI is now resolved like
  any other, the template directory is found from the KiCad install, and a
  table already read is skipped, so a table that includes itself cannot loop.
  The 223 stock symbol and 155 footprint libraries are found on KiCad 10.0.6
  on Linux and on KiCad 10.0.5 on Windows. The path variables are now built
  once per table load instead of once per row, which took a table load from
  about 460 ms to 4 ms.
- **`add_hierarchical_sheet` wrote a sheet block KiCad rewrites** (#436 and
  #437, @zerthimon). The block used the property names `Sheet name` and
  `Sheet file`, where KiCad writes `Sheetname` and `Sheetfile`, and the page
  number went into the root's `(sheet_instances ...)`, where KiCad keeps only
  page 1. KiCad 10 flagged the block when the project was opened and rewrote
  it on save. The block now carries its own `(instances ...)` entry under the
  project name, with one path and page for each use of the parent sheet, and
  page numbers are unique across the project instead of within the parent
  file. The parent's uuid is read when quoted, as KiCad writes it. A parent
  without `(sheet_instances ...)`, which is every sub-sheet KiCad saves, no
  longer fails with "Could not find (sheet_instances in schematic". Files
  with either spelling are still read.
- **A line break in a value made KiCad drop the whole sheet** (found through
  @zerthimon's report in #423). Values the server writes into a quoted token
  went through `escape_sexpr_string`, which escaped only the backslash and the
  quote. KiCad writes a line break as `\n` and reads a file line by line, so a
  raw line break left the token unterminated. A multi-line Description set
  with `edit_schematic_component`, a sheet property or a library symbol
  property made a root schematic fail to load. In a sub-sheet it left the
  whole sheet out of the design without an error: on KiCad's
  complex_hierarchy demo, one such value took the netlist from 68 components
  to 10 while kicad-cli still exited 0. Line feeds and carriage returns are
  now escaped the way KiCad writes them and decoded the way KiCad reads them.
  - Hierarchical label and sheet pin names, and the name and value
    `add_library_symbol_property` writes, were not escaped at all.
  - `get_schematic_component` read field values with a pattern that stopped
    at an escaped quote, so a field such as `power:GND`'s Description went
    missing from its result. It now returns every field, decoded.

### Tooling

- **Release staging: protected `main`, a `stable` branch, and release
  automation.** Changes were merged by pushing to `main`, which had no branch
  protection. Every install path in the README cloned `main`, so each merge
  reached users as soon as it landed. Releases were cut by hand, and the version
  number lives in nine places that drifted (the README citation said 2.3.0 for
  five releases).
  - `main` now requires a pull request whose `CI passed` check succeeds and
    which is up to date with `main`. `CI passed` is a new CI job that succeeds
    only when every other job did, so the rule survives matrix changes.
  - A new `stable` branch holds the latest release, and the README install
    steps clone it.
  - `npm run release -- <version>` writes the version everywhere, sets the
    citation year and cuts the CHANGELOG.
  - Pushing a `v*` tag runs a Release workflow. It checks the tag, publishes
    the GitHub release with notes from the README's "What's New" section
    (`npm run release:notes`) and moves `stable`.
  - `tests-ts/release-tooling.test.ts` fails CI when a version string disagrees
    with `package.json`.

  The process is described in `docs/RELEASING.md`.

## [2.8.1] - 2026-09-23

### Bug Fixes

- **KiCad 10: global library tables and PCM paths** (#425). Three lookups still
  assumed KiCad 9's configuration directory, and on a machine with only KiCad 10
  they failed without an error:
  - `register_footprint_library` and `register_symbol_library` with
    `scope: "global"` searched only `kicad/9.0`. With no table there they created
    one and reported success, but KiCad 10 never reads it. With `APPDATA` unset,
    as on Linux and macOS, the first candidate was even a relative `kicad/9.0`
    under the server's working directory. Both now add to the newest KiCad
    version's existing table, and fail when there is none. KiCad sets up its
    stock libraries on first start only when that table is missing, so a
    created table holding one row would hide all of them.
  - `${KICAD10_3RD_PARTY}` (libraries installed by the Plugin and Content
    Manager) did not resolve at its default location unless it was set in the
    shell, because the footprint side read only the 9.0 configuration and
    defaulted to 9.0. The symbol and footprint managers now share one lookup:
    the shell, then the newest configuration's own variable, then that version's
    default location. The symbol side also gains the Linux default,
    `~/.local/share/kicad/<version>/3rdparty`.
  - The Windows `cairo-2.dll` preload looked only in `Program Files\KiCad\9.0`
    and `8.0`. It now tries the `bin` directory of every discovered KiCad
    install, newest first, so a server running from a venv finds KiCad 10's
    DLL.

  `KICAD_CONFIG_HOME` is honoured when set. The "Could not find KiCad 3rd party
  directory" message is now debug-level. It was logged four times for every
  footprint-table row, 85,568 times in one worker log on the machine this was
  tested on.

- **Parts on a sheet used more than once, or kept in a subdirectory, get
  KiCad's instance paths** (#428). A placed symbol records its reference once
  per use of its sheet, each under a path from the root sheet. Three cases were
  still wrong after #424:
  - A sheet used more than once got one entry, for its first use only. With
    KiCad 10.0.5 the netlist then lists the part twice and `kicad-cli` warns
    about annotation errors, while ERC reports nothing. Each use now gets its
    own entry and its own reference: the requested one in the first use, the
    first free number with the same prefix in each other use, shared by all
    units of one part. `add_schematic_component` and `batch_add_components`
    list them under `instances` so the caller does not reuse them.
  - A sheet in a subdirectory of the project never found the root and got a
    one-level path. The root is now looked for up to three directories up; KiCad's
    royalblue54L_feather demo keeps every sub-sheet in `sch/`.
  - `fix_subsheet_instances`, which runs when `add_hierarchical_sheet` links a
    sheet, matched only the `Sheet file` spelling and not the `Sheetfile` KiCad
    writes. It built its path from the parent alone, which is wrong below the
    second level, copied the existing reference into a second use of a sheet,
    and skipped the sheets below the one linked. It now uses the same path
    logic as placement.

  The paths were checked against KiCad's own demo projects: for all 111 demo
  sheets that hold symbols, they are the paths KiCad wrote. When one directory
  holds two projects, the project name recorded with them is now the project
  whose root reaches the sheet.

- **`annotate_schematic` gave duplicate references in a hierarchy** (#432). It
  wrote one number into every use of a sheet placed more than once, and it took
  the used numbers from the one file being annotated, so it reused numbers taken
  on other sheets. On KiCad's complex_hierarchy demo, `kicad-cli` then listed
  the part two or three times and warned about annotation errors. Each use now
  gets its own number, and numbers are unique across the project. The units of a
  multi-unit part share one number, where each unit used to get its own. Power
  symbols get KiCad's leading zero (#PWR01). A use with no instance entry yet
  gets one. The file is edited in place instead of being rewritten by
  kicad-skip, which also crashed on a symbol without instance data. The tool's
  output lists the reference in each use of the sheet.

## [2.8.0] - 2026-09-23

### New Tools

- **GUI driver: drive the live KiCad GUI** (#333, @rossvonfange) — eleven tools
  that reach what the IPC and file APIs cannot: menus, AUI toolbars, dialogs and
  action-plugin buttons. `kicad_gui_tree` lists menus and toolbar tools by name,
  `kicad_gui_click` activates one, `kicad_run_action_plugin` triggers an
  External Plugins entry, `kicad_gui_wait_for` waits for a window,
  `kicad_gui_screenshot` captures a frame, and three playbooks build on them
  (`kicad_pcb_snapshot`, `kicad_reload_and_open_plugin`, `kicad_run_drc`, which
  scrapes the DRC dialog's results). On Linux, `kicad_gui_tree_atspi` and
  `kicad_gui_click_atspi` read the accessibility bus with no code inside KiCad.

  It is opt-in twice: `install_gui_driver` deploys a small helper plugin into
  KiCad's plugin directory (nothing is installed as a side effect), and the
  helper opens its channel only when `KICAD_GUI_DRIVER_ENABLE=1` is set in
  KiCad's environment. The channel is TCP on 127.0.0.1 only, and every request
  must carry a per-session token the helper writes to a file in the user's
  KiCad configuration directory (mode 0600 on POSIX; on Windows the file is
  under `%APPDATA%`, whose profile ACL keeps other users out). Request lines are
  capped at 64 KiB before the token is checked, and a screenshot path must be an
  absolute `.png` in an existing directory. `kicad_gui_tree` marks destructive
  menu items, but `kicad_gui_click` does not gate them: it runs whatever it is
  asked to. Hardening follow-ups are tracked in #412.

- **Digi-Key Product Information V4 integration** (#368, @karu2003) — `digikey_search_parts`,
  `digikey_check_library_availability` and `digikey_test_connection`. The server
  had six JLCPCB tools and nothing for Digi-Key, so every stock check, lifecycle
  check and replacement hunt happened in one-off scripts outside it.

  `digikey_search_parts` searches by part number, MPN, or a parametric phrase and
  returns stock, price, lifecycle status, every packaging variation and the
  parametric table. `digikey_check_library_availability` sweeps a `.kicad_sym`
  and reports which parts are obsolete, out of stock, unfindable, not orderable,
  or carry no part number at all — searching by distributor number first and MPN
  second, because retired Digi-Key numbers are the common failure and the MPN
  usually still resolves. Part numbers are read under any of the property
  spellings real libraries use. A symbol whose lookup fails is marked
  `state: "error"` and the sweep continues, so one transient 500 does not throw
  away the lookups already paid for; five consecutive failures stop it, because a
  revoked key fails identically for every remaining symbol. The sweep costs up to
  two rate-limited requests per symbol, so `maxSymbols` defaults to 25 and the
  command is granted the extended Node-side timeout in `src/command-timeout.ts` —
  on the 30 s default the timer fires mid-sweep and the caller loses every lookup
  the sweep had already paid for.

  Three things the API makes easy to get wrong:
  - The locale headers are mandatory. Without `X-DIGIKEY-Locale-Site` and its two
    companions a search returns **404**, which reads like a wrong URL. The client
    always sends them; the values are configurable.
  - The Digi-Key part number is not on the product. It lives on each entry of
    `ProductVariations`, so the reel and the cut tape have different numbers.
    `preferPackaging` picks which one is quoted and matches localized packaging
    names. A product with no variations at all is reported as `not_orderable`
    rather than available, since there is no number to put on an order.
  - `ProductStatus.Status` is localized, so comparing it against `"Active"`
    reports every part as a problem once the account is not set to English.
    Lifecycle is read from `ProductStatus.Id`.

  **Credentials never enter the source tree.** They are read from
  `DIGIKEY_CLIENT_ID` and `DIGIKEY_CLIENT_SECRET` in the environment, optionally
  via the already-gitignored `.env`, and are deliberately absent from every tool
  schema — a key passed as a tool argument would be recorded in the conversation,
  in the MCP log, and in anything replaying the call. Absent from the schema means
  such an argument is _ignored_, not rejected: the MCP layer strips unknown keys,
  so the tools now return a `warnings` entry naming the argument and telling the
  caller to rotate the value, which is the honest description of what happened.
  Everything leaving the module passes through a redaction step, and a non-JSON
  response body or a hostile `Retry-After` is converted into a redacted error
  rather than escaping as an unfiltered traceback. Tests assert all of it,
  including that the schemas contain no credential-shaped field, that `.env` is
  gitignored, and that `.env.example` carries names without values.

  Nothing here has been exercised against the live Digi-Key service: there were no
  working credentials available (the token endpoint answers
  `401 invalid_client`), so every test drives a mocked transport and the
  German-language strings in the fixtures are constructed illustrations of the
  localization hazard rather than captured responses. `ACTIVE_STATUS_ID = 0` is
  documented in the source as an assumption to confirm on first real use.

### New Features

- **`set_net_color`** (#375, @JMcordobamendez): set or clear an individual net's display color
  override — the PCB editor's "Net colors" panel, previously not reachable
  by any tool. `net_settings.net_colors` has no SWIG counterpart
  (`NETINFO_ITEM` has no color getter/setter), so this is pure `.kicad_pro`
  JSON persistence, same read/modify/write-atomically shape already used by
  `assign_net_to_class`. Accepts a `#RRGGBB` hex color, or `clear: true` to
  remove the override and revert to the automatic/class color. Cosmetic
  only — does not affect routing or design rules.

- **`batch_add_components` accepts `unit`** (#391, @komar3456). `add_schematic_component` had it,
  the batch did not, so a five-unit FPGA had to be placed one call per unit —
  the round-trips the batch exists to avoid. Each entry now names its unit;
  entries sharing a reference are the units of one part.

### Bug Fixes

- **IPC `place_component` places the library footprint again on KiCad 10**
  (takes over #378 by @AlloyPlane). With the KiCad GUI open, placement went
  through two calls that no longer exist in the form the code used:
  `pcbnew.GetGlobalFootprintLib()`, which KiCad 10 removed, and
  `get_open_documents()` without a document type, which kipy rejects. Both
  failures were caught and logged, and the component fell through to the
  placeholder path instead. Footprints are now resolved through the same
  fp-lib-table parsing the file-based path uses, including the project's own
  table, and the board file comes from the kipy board the call is bound to.
  #378's hard-coded `D:\kicad` search paths, its extra command timeouts and its
  `ping()` replacement were not carried over.
- **`connect_to_net` and `connect_passthrough` no longer place labels where a
  moved pin used to be** (#427). Both use one PinLocator kept for the life of the
  worker, and PinLocator cached the parsed schematic, its S-expression and the
  pin definitions by file path alone, never refreshing them. After a component
  was moved or rotated (or its library symbol updated) in the same session,
  they kept computing pin positions from the old file, so the net label and
  wire stub landed at the old position: a floating label, reported as success.
  The caches are now dropped whenever the file's modification time or size
  changes.
- **`list_schematic_nets` and `generate_netlist` no longer take minutes on a
  large schematic** (takes over #394 by @markszente). Net connectivity was
  recomputed from scratch for every net: each per-net query re-parsed the
  schematic (dozens of `sexpdata.loads` calls per net), rebuilt the wire graph
  and re-located every component pin through a fresh `PinLocator`. On a flat
  119-component, 44-net schematic `list_schematic_nets` took over 90 seconds.
  Nets are now resolved in one pass per sheet (`get_connections_for_nets`):
  each sheet is parsed, wired and pin-located once per call and shared by every
  net, and `get_connections_for_net` is a single-net wrapper over it. That
  schematic now lists in under 3 seconds with identical results. The parse
  cache and the per-symbol pin memo live for one call only, so an edit between
  two tool calls is always seen. Netlist nets now come out sorted by name.
- **Symbols placed on a linked sub-sheet get KiCad's hierarchical instance
  path** (#423 and #424, @zerthimon). The instance-path builder treated any
  schematic carrying `(sheet_instances ...)` as the root, and
  `create_schematic` writes that block into every new file, so a part placed
  on a sub-sheet created through the server got a one-level
  `/<sub-sheet-uuid>` path instead of the `/<root-uuid>/<sheet-block-uuid>`
  path KiCad writes. Sub-sheets of a root saved by KiCad fell back to one
  level too, because the sheet-tree walk matched only the property spelling
  `Sheet file` while KiCad writes `Sheetfile`. The hierarchy is now resolved
  first, both spellings are accepted, and without a `.kicad_pro` every
  unreferenced candidate root is tried until one reaches the sheet. On KiCad
  10.0.5 a one-level path on a single-instance sheet still resolves through
  the Reference field, so the netlist loss in the report did not reproduce
  here. A sheet used more than once still gets only its first instance's
  path (#428).
- **`launch_kicad_ui` and `list_footprint_libraries` find KiCad 10 and
  relocated installs on Windows** (#416, @DieterMayerOSS). Both kept their own
  fixed Program Files lists that stopped at 9.0, so with KiCad 9 and 10 side by
  side the launcher opened the KiCad 9 GUI while the server ran on KiCad 10,
  footprint discovery read the 9.0 libraries, and an install under a custom root
  such as `C:\KiCad\10.0` was not found at all. Both now consult the shared
  install-root discovery (registry, Program Files and custom roots, from #286)
  before the fixed locations, and the library listing lets the newest install
  win a library-name clash.
- **IPC `move_component` no longer strips 3D models when a rotation is passed**
  (#422, @Putpluto). kipy's `FootprintInstance.orientation` setter
  (kicad-python 0.7.1 and 0.8.0) rotates the footprint's fields, pads, text,
  zones and shapes, then rebuilds `definition.items` from only those types —
  every `Footprint3DModel` is dropped, even when the angle is unchanged.
  `move_component` (and `rotate_component`, which goes through it over IPC)
  pushed that instance back with `update_items`, so each rotated move on a live
  board left the part with no 3D model. The orientation is now set through
  `_set_orientation_keep_models`, which re-attaches the models the setter
  removed, and an unchanged angle is no longer assigned at all. Text boxes,
  dimensions and barcodes inside a footprint are still dropped when the angle
  really changes; that needs the upstream fix (kicad-python ca8af42f, not yet
  released). A tripwire test skips with a pointer once an installed kipy
  carries it.
- **`autoroute` and `import_ses` no longer report success when nothing was
  imported** (#417, @outstanda). `ImportSpecctraSES` and `ExportSpecctraDSN`
  return `False` on failure, and the check `result is not True and result != 0`
  let that through because `False == 0` in Python. Worse, a failed import has
  already cleared the board's unlocked tracks in memory, and both tools then
  saved that board and answered `success: true`. Failures are now reported,
  nothing is saved, and the message says to reload the board before saving.
  One cause this used to hide is fixed alongside: `ImportSpecctraSES` aborts
  the whole import when the SES `(placement ...)` block names a reference that
  is not on the board, which the reporter hit on KiCad 10.0.6 when the DSN
  export renamed duplicate `REF**` references to `REF**_1`, `REF**_2`.
  `autoroute` drops the placement block, since a headless run never moves
  parts. `import_ses` drops only the entries whose reference is missing from
  the board or not unique on it, so moves made in Freerouting's GUI still
  apply.
- **Freerouting runs on the Java the JAR actually needs, and finds it on macOS
  and Windows** (#418, @outstanda).
  The runtime check accepted any Java 21+, but Freerouting 2.4.x is compiled for
  Java 25, so a Java 21 install passed `check_freerouting` and then every run died
  with `UnsupportedClassVersionError`. The required release is now read from the
  JAR's class-file version; the direct-run check, the error messages and the Docker
  fallback image (`eclipse-temurin:<version>-jre`) all follow it, and
  `check_freerouting` reports it as `java.required_version` (`java_21_ok` is kept
  and now means "meets the JAR's requirement"). Java lookup also no longer stops at
  the first `java` it sees: on macOS `/usr/bin/java` is a stub that exists without
  any JRE, and Homebrew's `openjdk` is keg-only, so a working JDK was never found.
  `JAVA_HOME`, `PATH`, Homebrew's `openjdk`, `/usr/bin/java` and `/usr/local/bin/java`
  are now tried in order, and the first one new enough wins. `JAVA_HOME` is
  resolved through PATHEXT, so `java.exe` under it is found on Windows too.
- **`autoroute` keeps tracks out of the copper-to-edge clearance around board
  holes** (#419, @outstanda).
  KiCad exports internal Edge.Cuts circles (mounting holes, round cut-outs) to the
  Specctra DSN as plain keepouts, and Freerouting clears those by the ordinary track
  clearance only — 0.2 mm against KiCad's default 0.5 mm edge clearance — so routed
  tracks ran ~0.2 mm from mounting holes and DRC flagged every one (8 violations on a
  190 x 37 mm test board; Freerouting's own `router.copper_to_edge_clearance_um` gives
  a byte-identical result). `autoroute` and `export_dsn` now grow circular keepouts
  by the difference, sized so the polygon's edges — not just its vertices — clear the
  hole; other keepouts are left alone. Same board afterwards: 0 edge violations.
  The growth is measured against the default net class's clearance, so a net
  class with a smaller clearance can still come slightly closer than the edge
  clearance.
- **`edit_component`'s footprint swap now actually replaces the footprint** (#399,
  reported by @joseluu). Passing a new `footprint` rewrote the FPID library-ID
  string via `SetFPID` and stopped there, so the pads, courtyard and silkscreen
  stayed whatever the old footprint had. KiCad then reports `lib_footprint_mismatch`
  plus unconnected pads once the pad counts differ. The handler now loads the new
  footprint from the library and exchanges it in place, matching KiCad's own
  `PCB_EDIT_FRAME::ExchangeFootprint()`: reference, value, position and orientation
  carry over, and each new pad picks up the net of the old pad with the same
  number.
- **A missing kicad-skip no longer kills every tool at startup** (#389, @AmirF194).
  Six modules imported `from skip import Schematic` at their own top level.
  Two of them sit on the import chain `kicad_interface` -> `schematic_handlers`
  -> `library_schematic`/`schematic`, which runs before the process reaches
  its own try/except import guard, so a missing kicad-skip raised an
  unhandled `ModuleNotFoundError` at startup instead of the intended clean
  JSON error. Three of the six modules never actually used the import and
  had it removed; the other three guard it now. `create_schematic` and
  `load_schematic`, the two tools that genuinely need kicad-skip, raise a
  `SchematicLoadError` naming the exact `pip install kicad-skip` command
  instead of taking the rest of the server down with them.
- **`setup-windows.ps1` / `setup-windows-opencode.ps1`** (#356, @LiJoeAllen): find
  KiCad on any drive. The registry uninstall keys (HKLM, WOW6432Node, HKCU) and the
  installer's `KICAD<ver>_*` environment variables are probed before the hard-coded
  `C:\Program Files` paths, and the version root is derived from `DisplayIcon` by
  walking up out of `bin\`, so a `D:\KiCad\10.0` install no longer ends in "KiCAD
  not found". The generated config now pins `KICAD_PYTHON` to the bundled
  interpreter, so the server runs KiCad's own Python rather than whichever one is
  first on PATH - the v10 failure mode where `pcbnew` imports in one interpreter
  and not the other. The two scripts' probing logic is kept in sync by
  cross-reference comments, since both carry a copy of `Get-KiCadInfo`.
- **`modify_trace` reachable by UUID, `add_net` honours `netClass`** (#403,
  reported by @joseluu): the tool's zod schema declares `traceUuid` but the
  handler read `uuid`, so the documented UUID path always answered "Missing
  trace identifier" and only the position fallback worked. `add_net` had the
  same shape - schema `netClass`, handler `class` - so the net class was
  silently dropped. Both handlers now read the schema's name and keep the old
  key for JSON-RPC callers. The slip had recurred often enough (#392 found five
  more in the JSON-RPC schema) that a new ratcheting test,
  `tests/test_schema_param_names.py`, compares every tool's declared parameter
  names against the keys its Python handler actually reads, on both schema
  layers, and checks that every TypeScript tool has a Python route. What it
  found on first run is frozen as known lists that may only shrink - 12 tools
  with an ignored Node-facing parameter, 16 with a stale JSON-RPC one, and six
  tools whose command has no route at all - and tracked in #407. Also fixes
  the `microViaD iameter` typo in the JSON-RPC schema for `set_design_rules`.
- **No more `PCB_VIA::GetWidth` assert dialog on KiCad 9/10, and KiCad 8 works
  again** (#398, @scorp508): KiCad 9 moved vias onto per-layer padstacks, so the
  no-argument `GetWidth()` a via inherits pops a modal wxWidgets assert, once per
  via, when listing traces or stitching a ground plane. Two earlier call sites had
  dodged the dialog with `GetWidth(pcbnew.F_Cu)`, which does not exist on KiCad 8.
  A `_via_front_width()` shim now prefers `GetFrontWidth()` where it exists and
  falls back to the bare call on KiCad 8. Also fixes a MagicMock test double that
  had the stitching-via tests running with 1 nm vias.
- **Discovery tools no longer tell clients to call the deleted `execute_tool`**
  (#397, @scorp508): `execute_tool` was removed in May, but `list_tool_categories`,
  `get_category_tools` and `search_tools` still said to use it, sending models
  after a tool that does not exist. The text now says what is true: every tool is
  callable directly by name. A test checks the runtime output for stale names.
- **KiCad launched from PATH is detected on Linux** (#401, @famez): the process
  probe required `/kicad` or `/pcbnew` with a leading slash in the `ps` line, so a
  KiCad started from a desktop launcher or a terminal (bare `argv[0]`) reported
  "not running". An exact basename match is accepted as well; the Windows branch
  is untouched.
- **Five JSON-RPC schema parameters renamed to what the handlers read** (#392,
  @karpovantonme): `set_active_layer` takes `layer`, `add_net` takes `name`,
  `add_copper_pour` takes `net`, `export_gerber` takes `outputDir`, `delete_trace`
  takes `traceUuid`. This is the schema the standalone JSON-RPC path's `tools/list`
  returns (`python/schemas/tool_schemas.py`); the zod schemas Node clients see
  already used these names. `add_net` keeps `netClass`, which the handler reads
  since #403.

- **`sync_schematic_to_board` reads only the design's own sheets, and wires an
  unlabeled net instead of dropping it** (#400 reported by @SinanTufekci; #402
  reported by @joseluu, with the fix for the unlabeled case taken from #358 by
  @davidwesternall-oss). The pad-to-net map was built from every `.kicad_sch`
  under the project directory, so KiCad's own `.history/` snapshots, this
  server's `.mcp-backups/` copies and hand-made backup folders were read as live
  sheets, and whichever sorted last silently overwrote the live nets (25 wrong
  pad nets on one real board). The map now follows `(sheet ...)` references from
  the root, through the walker `backannotate_footprints` already used, promoted
  to `python/utils/sheet_tree.py`. Separately, a net formed only by a wire
  between two pins, with no label or power symbol, was named by nothing, so its
  pads reached the board with no net at all. Such a net now gets the name KiCad
  itself would give it, `Net-(REF-PadN)`, built from the pad number and taking
  the candidate that sorts lowest as a plain string; both details were checked
  against kicad-cli 10.0.0. `PWR_FLAG` symbols no longer seed a bogus `PWR_FLAG`
  net. The response lists every unmatched pad (`unmatched_pads`, with a
  warning) and the sheets read (`sheets_scanned`) instead of a ten-entry
  sample. The unused `skip` imports in this function and in
  `get_connections_for_net` are gone, so a missing kicad-skip now surfaces the
  loader's `SchematicLoadError` message there too (#393 follow-up).
- **Placing a symbol no longer writes KiCad 10-only attributes into KiCad 8 or 9
  schematics, and `add_schematic_component` honours `angle` and `mirrorY`**
  (#351 by @Rotario, taken over; the orientation fix was also in #358 by
  @davidwesternall-oss). `create_component_instance` wrote `(body_style 1)` and
  `(in_pos_files yes)` into every placed symbol regardless of the file's
  declared format. Neither token exists in a KiCad 8 (20231120) or KiCad 9
  (20250114) file, and KiCad's parser refuses tokens it does not know, so a
  KiCad 8 or 9 user got "Failed to load schematic" from a file this server had
  just edited; four of the five shipped templates declare 20250114. Both tokens
  are now emitted only into files whose `(version ...)` is 20260101 or later,
  and a file with no version token keeps the KiCad 10 output. KiCad 10 itself
  accepts a v9 file either way (checked with kicad-cli 10.0.0). Separately, the
  TypeScript layer nests the documented `angle` and `mirrorY` inside `component`
  and the Python handler never read them, so every symbol landed unrotated and
  callers had to follow up with `rotate_schematic_component`; both are read
  now. The escaping half of #351 had already landed in #354.

- **Placed symbols lost the library's field visibility** (#391, @komar3456). `Reference` and
  `Value` were written visible unconditionally, ignoring the `(hide yes)` the
  library symbol carries. Power symbols hide `Reference` by convention — a
  `#PWR101` designator tells a reader nothing — so every ground and rail symbol
  placed through the API printed one. A sheet with 26 grounds came out with 26
  stray designators over the wiring, and the only way back was hand-editing the
  file. Visibility is now read from the injected `lib_symbols` definition
  alongside the position and effects that were already inherited. The marker is
  matched as a token, so a field whose _value_ contains the word "hide" is not
  mistaken for a hidden field.

- **Net labels snapped to a pin faced the wrong way** (#391, @komar3456). KiCad pairs label angle
  0/90 with `justify left` and 180/270 with `justify right`; a label anchored at
  a pin endpoint has to run along the pin's outward direction or its text lies
  across the symbol body. `add_schematic_net_label` defaulted to angle 0
  regardless of the pin, and `batch_connect` went further and turned the label
  around (a right-facing pin got 180), which put the net name over the body on
  every right-hand pin of every part. Since `justify` is not separately
  settable through the API, callers could not repair it without editing the
  file. Both now orient the label along the pin's outward bearing, snapped to
  the four orientations KiCad allows. An explicit `orientation` still wins.

- **Dragging a component broke its routing and left its no-connect flags
  behind** (#391, @komar3456). Moving or rotating a symbol updated only the wire endpoint touching
  each pin. A trace routed pin → corner → corner → pin is a chain of separate
  two-point segments, so the first segment came out diagonal and its bend landed
  off-grid — reported afterwards as `endpoint_off_grid` on a trace nobody
  touched. A no-connect flag on a moved pin stayed at the old coordinate,
  turning into a dangling flag plus an unconnected pin.

  `move_schematic_component` and `rotate_schematic_component` now carry the
  neighbouring bend along with the pin, cascading through the chain until the
  routing settles, and move no-connect flags with the pins they mark. A corner
  is left alone — and the segment left diagonal — when an explicit junction, a
  fork of three or more segments, or another component's pin holds it: moving
  those would drag unrelated wiring or tear a connection apart. The response
  counts both outcomes (`wiresStraightened`, `wiresLeftDiagonal`,
  `noConnectsMoved`); `straightenWires: false` opts out.

- **A single unit of a multi-unit part could not be addressed** (#391,
  @komar3456). Every unit of
  a multi-unit symbol is placed as its own `(symbol ...)` block under one shared
  reference, so `move_schematic_component`, `rotate_schematic_component` and
  `delete_schematic_component` acted on whichever block came first in the file —
  not predictable from the outside — and `delete` took the whole part. All three
  now accept an optional `unit`. Naming a unit that is not placed reports which
  ones are, rather than failing as "not found". Wire dragging follows: pins are
  filtered to the moved unit, and the part's other units count as stationary,
  so their wiring is left where it is.

- **One bad command no longer kills the Python worker for the rest of the
  session** (#405, reported by @joseluu). The worker's stdin loop caught only
  invalid JSON per request. Anything else that escaped while a response was
  being built or written (a handler result holding a value the JSON encoder
  rejects, a request whose JSON is valid but is not an object) fell through
  to the outer handler, which exited with code 1; every later tool call then
  failed with "Python process for KiCAD scripting is not running" until the
  server was restarted. The loop now answers such a request with an error
  frame that still carries its request id (a JSON-RPC error for JSON-RPC
  requests) and keeps serving.

  The same report showed log rotation failing on Windows for two days: the
  rename that `RotatingFileHandler` performs raises WinError 32 while any
  other process holds the file open, and the stock handler then drops every
  record behind a "--- Logging error ---" traceback. Per-process log files
  (2.7.0, #373) removed the collision between sibling servers; the handler
  now also treats a failed rollover as best effort, keeps writing to the
  current file, warns once on stderr, and retries a minute later.

- **The Python worker is restarted when it exits or wedges** (#390, @siddolo;
  closes the respawn half of #405). Once the worker process had died, or a
  command had hung inside pcbnew past its timeout, every later tool call
  failed with "Python process for KiCAD scripting is not running" (or timed
  out behind the wedged one) until the MCP server was restarted by hand. The
  bridge now rejects the in-flight request with the exit or timeout error,
  kills the worker if it is still there, spawns a replacement, and resumes
  the queue once the new worker reports ready. Two limits keep this from
  hiding a broken setup: a worker that dies before its ready handshake during
  the initial start fails the start instead of being respawned, and a worker
  that needs restarting more than three times in five minutes stays down,
  with the reason logged, until the server itself is restarted. A restarted
  worker starts empty, so the next board or schematic call reports that
  nothing is loaded and the project has to be opened again.
- **`add_schematic_wire` said "success" for a wire that connected nothing**
  (#404, reported by @andersresen). With `snapToPins` on (the default), an
  endpoint that was not within `snapTolerance` of any pin was left where it
  was and the response did not say so, which is how a wire drawn from a
  miscalculated pin position ends up floating next to the pin. The response
  now reports, for the start and end points, whether they snapped, the
  nearest pin and its distance, and carries a warning (also appended to the
  message) when an endpoint is outside the tolerance of every pin.

  The report's own numbers turned out to be the y-up/y-down mistake: KiCad
  library symbols are drawn y-up and sheets are y-down, so a rotation-0
  instance at (x, y) puts a library pin (px, py) at (x + px, y - py), which
  is what `get_schematic_pin_locations` returns and what kicad-cli netlists
  confirm. Two linting helpers in `schematic_analysis.py` did have that bug
  and more: `_compute_pin_positions_direct` (behind
  `find_wires_crossing_symbols` and `get_elements_in_region`) never flipped y
  and rotated the wrong way, so its pin positions were wrong at every
  rotation, and `_transform_local_point` (symbol body boxes) was wrong at 90
  and 270 degrees. Both now delegate to the netlist-verified transform in
  `WireDragger.pin_world_xy`, pinned by a test whose expected coordinates are
  the verified formulas rather than the code under test.

### Tooling

- **Documentation trued up to the shipped server, and the tool inventory is now
  generated and gated in CI** (#396, @scorp508): the inventory listed 137 tools
  while the server registers 233 (173 of them indexed by `search_tools`); other
  documents still described the tool-gating design removed a year ago, and two
  documented tools did not exist. A generator script now derives
  `docs/TOOL_INVENTORY.md` from the tool sources and the registry, preserving
  hand-written descriptions, and `npm run docs:tools:check` runs in the
  TypeScript CI job so the inventory cannot drift again. Around twenty documents
  corrected.
- **One implementation of the KiCad text-file helpers** (#395, @kkkhs, closes
  #380): the four private `_read_text` / `_write_text` copies in
  `add_symbol_property`, `backannotate_footprints`, `library_tables` and
  `set_symbol_pin_type` are replaced by `python/utils/file_io.py`
  (newline-preserving read, atomic write). Two of the four gain temp-file cleanup
  on a failed write, which the other two already had.

## [2.7.0] - 2026-08-20

### New Tools

- **`find_duplicate_symbols`** — group symbols in a `.kicad_sym` that are the
  same part stored twice under different names. Libraries collect these the
  moment more than one source feeds them: an Eagle import lands a part the
  curated library already had, a SnapEDA download arrives under the vendor's
  naming, someone re-adds a part because search did not find the existing name.
  KiCad reports nothing, because the names differ — which is also why grepping
  for the name does not find it.

  Matches on manufacturer part number, distributor part number, Value +
  Footprint, an identical drawn body, or names differing only in separators. The
  MPN match normalises property names first, because a real library holds that
  field as `MPN`, `MP`, `MANUFACTURER PART NUMBER` and `PART NUMBER` depending on
  which importer wrote it, and a plain group-by therefore finds nothing. A value
  that only marks a field as unfilled — `N/A`, `TBD`, `-`, KiCad's `~` — is never
  a key, since grouping on one collects every part the importer knew nothing
  about. Each group reports which strategy and which property produced it, and
  groups are merged by connected component, so no symbol is reported twice and
  the redundant-symbol count cannot exceed what the library holds.

  `schematicPaths` counts instances per symbol across the project's sheets,
  which turns the report into a decision: the duplicate nothing places is the
  one to retire. `suggestedKeep` names it and says why. Counting is attributed
  to _this_ library by lib_id nickname — resolved from the file name and from
  the `sym-lib-table` beside each scanned sheet, overridable with
  `libraryNicknames` — because a bare `R` or `LED` collides with `Device:` and
  `power:` constantly, and crediting another library's placements here
  recommends keeping the copy nothing uses. A sub-sheet instantiated four times
  counts four times, autosave sheets and backup/history folders are skipped
  because they duplicate sheets already being counted, and a `schematicPaths`
  entry that does not exist is reported in `missingPaths` instead of leaving the
  report to claim that nothing is used.

  `graphics` is off by default. Verified against a 489-symbol library: matching
  on the drawn body alone put 78 resistor symbols spanning 53 distinct values
  into one group, because every resistor shares one drawing. It stays available
  for hunting a custom part copied under a new name, and is documented as
  evidence rather than verdict. With the defaults, and 20 sheets of the same
  project scanned, that library reports 78 groups covering 107 redundant
  symbols, 61 of which no schematic places — including five symbols for one TI
  transceiver, of which one is in use. Nickname attribution changed the advice
  for three of those groups: each recommended keeping a symbol this library
  never places, because a same-named symbol in an Eagle-import library was being
  counted towards it, and for one of them the symbol it proposed to retire had
  the only two real placements.

- **`set_symbol_pin_type`** — set the electrical type, and optionally the
  graphic style, of pins in a `.kicad_sym` library, filtered by symbol, pin
  number, pin name, or current type. The server could read pins
  (`list_symbol_pins`, `batch_list_symbol_pins`) but not write them, so bulk
  fixes were done with `sed` over the library file.

  That is unsafe in ways that are easy to miss. A blind substitution also
  rewrites the words it matches inside symbol names, `Description` properties
  and `(alternate "SPI_CLK" output line)` pin functions; it cannot tell which
  symbol it is standing on, so "only the shield pins" is not expressible; and
  nothing validates the replacement token, which matters because KiCad refuses
  to load a library containing a pin type it does not recognise and reports the
  file rather than the pin. This tool checks the token against KiCad's sets
  before touching the file, and rewrites only the pin head.

  The usual reason to need it: symbols converted from Eagle or pulled from
  SnapEDA arrive with every pin `unspecified` or `bidirectional`, and ERC then
  reports conflicts on nets that are electrically fine, burying the real errors.
  `fromType` makes that a one-liner, and `dryRun` shows the list first.

  Nothing that can be mistyped fails silently. An unrecognised `type`, `style`
  or `fromType` is refused before the library is opened, and a `symbols`,
  `pinNumbers` or `pinNames` entry that matched nothing comes back in
  `missingSymbols`, `missingPinNumbers` or `missingPinNames`. A _derived_
  symbol is told apart from a typo: `(extends "R_Small")` means the symbol has
  no pins of its own, so it is reported in `symbolsWithoutOwnPins` with a
  pointer to the parent rather than as a name absent from the library.

  The library is replaced atomically -- the new text is built in a sibling
  temporary file that is renamed over the original, the same guarantee `sed -i`
  gives -- so a failed or interrupted write cannot leave a truncated part
  library behind. A timestamped copy also goes into a sibling `.mcp-backups/`
  directory (the convention `_auto_save_board` already uses for boards, and
  already covered by `.gitignore`) and its path is returned in `backupPath`,
  because the rename only protects against a crash: omitting `symbols` is the
  natural way to call this tool and flattens every pin in the library, and that
  edit succeeds. The backup is best effort and never blocks the edit. The
  file's existing line endings are preserved, which is what keeps a 32-pin edit
  to a 32-line diff rather than rewriting every line of a library checked out
  with LF endings on a Windows host. Because a whole-library pass changes
  thousands of pins and this is an MCP tool whose response is spent from the
  model's context window, `changes` carries at most 200 per-pin records and sets
  `changesTruncated`; `changeCount`, `alreadyCorrect` and `symbolsChanged`
  always describe the whole run. The edits are spliced into the file in one
  pass, because rebuilding it per pin copies the whole library once for every
  pin changed -- ~440 GB of copying and a 169-second call on KiCad's own 16 MB
  `MCU_ST_STM32H7` (28191 pins), against ~8 seconds spliced once.

  Verified on a 2.2 MB library: 2279 pins across 472 symbols walked correctly,
  32 pins changed, paren balance unmoved, `kicad-cli sym upgrade` accepted the
  result, and a second pass was a no-op.

### New Features

- **`list_library_table`, `remove_library_table_entry`, `set_library_table_uri`**
  — the read, delete and repoint counterparts to `register_symbol_library` and
  `register_footprint_library`. Registering a library was the only table
  operation the server could do, so cleaning up after a library migration meant
  hand-editing `sym-lib-table` / `fp-lib-table`. The obvious way to do that in
  a script — `content.replace(")", ...)` on the closing paren — corrupts a
  table whose last entry ends on the same line.

  These work on parsed `(lib ...)` spans: rows are located as the direct
  children of the table — never by scanning raw text for `(lib`, so an ordinary
  Eagle-import description like `(descr "Caps (X7R), see (lib old)")` cannot
  invent a phantom row — the edit slices exactly that span, and **the result is
  re-parsed before it is written**. A rewrite that would leave the table
  unbalanced is refused and the file is left alone. Multi-line rows (which newer
  KiCad writes) are handled, and batch removal cuts from the back so earlier
  offsets stay valid.

  `scope="global"` resolves to the machine-wide table in KiCad's user config,
  which every project on the machine loads, so writes are made through a
  temporary file and `os.replace` rather than truncating in place, keep the
  file's existing newline style instead of rewriting all 200-odd lines to CRLF,
  and copy the previous contents into a sibling `.mcp-backups/` directory first.
  Both mutating tools accept `dryRun` to report the edit without performing it.
  `tablePath` is checked against the table's root element, so it cannot be aimed
  at an unrelated `.kicad_pcb` that happens to contain a matching `(lib ...)`.

  `list_library_table` also resolves each URI through `${KIPRJMOD}`, KiCad's
  built-in library directories, the path variables configured in
  `kicad_common.json`, and the environment, then reports whether the file is
  actually there. The built-in directories matter: KiCad defines
  `KICAD10_SYMBOL_DIR` and its siblings internally, so they appear in neither
  `kicad_common.json` nor the environment, and resolving from those two sources
  alone reports every row of a stock table as pointing at a missing file — 225
  of 226 on a default install. They are resolved against the discovered KiCad
  install, reusing the same finders `commands.library_symbol` and
  `commands.library` already use. A variable that genuinely nothing defines is
  still reported as missing rather than treated as a literal path. This is what
  turns "ERC reports hundreds of `footprint_link_issues`" into "this one row
  points at a library that moved".

  KiCad 10's `(type "Table")` rows are recognised as indirections rather than
  libraries: the stock global table is a single row named `KiCad` standing for
  200+ libraries, so listing reports how many each one covers and removing one
  says how many libraries that unregisters.

### New Tools

- **`backannotate_footprints`** — copy footprint assignments from a `.kicad_pcb`
  back into the schematic's `Footprint` fields. The server had
  `sync_schematic_to_board` (F8) but nothing in the reverse direction, so after
  a layout pass — where footprints get swapped in pcbnew — the schematic kept
  stale values, and every ECO run pushed them back onto the board. Imported
  projects have the same problem from day one: the schematic-side fields never
  matched the placed parts.

  Matches by reference designator, updates all units of a multi-unit symbol, and
  skips virtual references starting with `#` (power and ground symbols carry no
  footprint). Instances with no `Footprint` field get one added unless
  `addMissing` is false; `dryRun` reports the diff without writing. The
  `lib_symbols` cache is left alone — instance fields override it, and rewriting
  the cache is a different tool.

  The designators come from each symbol's `(instances ...)` block, which is
  where KiCad 7+ keeps one per sheet instance; the `(property "Reference" ...)`
  holds only one of them. A sub-sheet placed twice therefore contributes both
  designators, and because those instances share a single `Footprint` field,
  nothing is written when the board disagrees between them — the references and
  the differing footprints go into `conflicts` instead. A reference the board
  carries on two footprints is refused the same way. Footprints placed on the
  board with no matching symbol — the mounting holes and test points added
  directly in pcbnew — are listed under `notInSchematic` rather than dropped.

  Updating a field rewrites _only_ the quoted value token, so `hide`,
  `show_name`, `unlocked`, justification, font and the field's exact layout are
  left byte-for-byte alone: the file stays what eeschema would have written. Only
  the `addMissing` insertion path builds a field from scratch, because there is
  no existing state to keep. Writes are atomic and preserve each file's existing
  line endings, so a one-field edit is a one-line diff on an LF checkout.

  Sheets are found by walking the real sheet tree from the root schematic beside
  the board, so `.history` snapshots, backup copies, unrelated projects in the
  same directory and orphaned sheets are never rewritten. Every sheet is planned
  before any is written, and a write that fails lands in `failures` with the rest
  of the report intact instead of leaving earlier sheets edited.

  Parsing is structural rather than regex-based, which matters for two real
  cases: footprint names containing parentheses (`HRS_U.FL-R-SMT-1(10)` is a
  stock Hirose connector) and board files whose indentation does not track
  nesting. Verified end to end on copies of two real projects: on a 251-footprint
  board it rewrote 263 stale fields in the one sheet of the design, left the
  `.history` copy and a second project in the same directory untouched, reported
  four board-only mounting holes, and `kicad-cli sch upgrade` accepted the
  result; on a 244-footprint hierarchical board already in sync it reported no
  changes, walked 9 of the 10 `.kicad_sch` files (the tenth is referenced by
  nothing) and flagged one genuine duplicate board reference. Both second passes
  were byte-for-byte no-ops.

  The s-expression walkers this needed (`match_paren`, `iter_child_offsets`) live
  in `utils/sexpr_format.py` so later tools can share them instead of carrying
  another private paren counter.

### New Features

- **`validate_schematic` and `validate_symbol_library`** — locate structural
  damage in `.kicad_sch` / `.kicad_sym` files. `kicad-cli` answers whether a
  file loads, but not why: one misplaced paren in a 40 000-line library
  produces `Unable to load library` and nothing else, leaving a manual bisect
  as the only way forward. These tools report the line and column of each
  fault.

  A single string-aware pass catches unbalanced parens, unterminated strings
  and trailing content — parens inside quoted values such as
  `"Ceramic (X7R) 50V"` are text, so the naive `count("(") - count(")")` check
  that gives false positives on real libraries is not used. On top of that:
  - **Orphaned fragments.** A `(property ...)`, `(effects ...)` or `(at ...)`
    sitting directly under `(kicad_sch ...)` — or, in a `.kicad_sym`, an
    `(effects ...)`, `(at ...)`, `(hide ...)`, `(font ...)` or `(justify ...)`
    directly inside a `(symbol ...)` — is what a truncated property rewrite
    leaves behind. It is balanced, so nothing that counts parens notices, and
    KiCad refuses to open the file — kicad-cli 10.0.4 answers
    `Unable to load library` for a perfectly balanced library with either
    fragment misplaced. The `.kicad_sym` rule is deliberately not applied to
    `.kicad_sch`, where `(at ...)` is a legal child of a placed `(symbol ...)`.
  - **Stale unit names.** Renaming a symbol without renaming its `NAME_0_1`
    sub-symbols makes the _whole library_ unloadable — confirmed against
    kicad-cli 10.0, which is why this is graded an error rather than a warning.
  - **Escaped units.** A dropped paren promotes a unit to the top level, where
    its name still says which symbol it came from. Graded a _warning_, because
    the library does still load (kicad-cli returns 0) — it just loads wrong:
    KiCad reads the unit as a symbol of its own, so the parent keeps none of
    those graphics or pins and `symbolCount` comes out too high.
  - **Duplicate symbol names**, where KiCad silently keeps one.

  When the paren structure is _unbalanced_, every node past the break nests one
  level too deep, so the name checks are skipped rather than reporting hundreds
  of consequences of the one real problem: on a real 487-symbol library a single
  deleted `)` went from 489 reported errors to 2. Since `unclosed_form` can only
  ever blame the outermost form (line 1), an indentation heuristic — KiCad writes
  one tab per level — points at the first line where nesting stops matching
  indentation, which is where the paren actually went missing. That heuristic
  runs on every tab-indented file, not only when something else already failed,
  because the case it is needed for most is a paren fault that _nets to zero_ —
  one dropped and a later one spare, which is what a bad slice-and-splice edit
  produces. Nothing counts its way to that fault and kicad-cli reports no
  position for it, so the indentation is the only evidence there is.

  `kicad-cli` then runs on a throwaway copy as the authoritative answer, so a
  file that passes the scan but not KiCad is still reported. The copy is not
  optional: `upgrade` rewrites in place, and a validator must not modify the
  file it is validating. Pass `runKicadCli: false` for a structure-only check
  or when KiCad is not installed.

### Bug Fixes

- **IPC sessions are no longer silently pinned to SWIG** (#369 by
  @Vikrammel). `get_open_board_path` predated kipy's DocumentSpecifier shape,
  so the IPC probe always failed and the session fell back to the SWIG
  backend without saying so. It now reads `get_open_documents(DOCTYPE_PCB)`
  and resolves the path from `board_filename` plus the project path.

- **Symbol property values containing an escaped quote were silently
  truncated** (#336). KiCad escapes a quote inside a double-quoted token as
  `\"`. Readers using the obvious `"([^"]*)"` stop at that escaped quote, so
  the value came back as a lone backslash — and emitting that back out escapes
  the closing quote, running the token on and swallowing the rest of the file.

  This was not theoretical: **419 of the 22,712 stock KiCad 10 symbol files**
  across 13 libraries have a Description wrapped in escaped quotes, including
  every `Connector_Generic` part. Reading one returned `\` rather than the
  description.

  Reading and writing now share one escape-aware implementation in
  `utils.sexpr_format` (`QUOTED_VALUE`, `escape_sexpr_string`,
  `unescape_sexpr_string`), replacing five ad-hoc readers and three writers.
  The three writers escaped quotes but not backslashes, which is a no-op on
  precisely the values that break — order matters, and they had it wrong.

- **`add_gnd_stitching_vias` treated arcs as their chord** (#192). Since
  `route_arc_trace` landed, `board.GetTracks()` can return `PCB_ARC` items. The
  obstacle loop distinguished only `PCB_VIA` from everything else, so an arc
  was recorded as the straight chord between its endpoints — under-stating the
  region it occupies. A candidate via sitting in the bulge between chord and
  arc passed the clearance check and could short the trace.

  Measured on a 10 mm-radius quarter arc against real KiCad: a point lying
  exactly on the arc read as **2.93 mm** from the chord, so any via within that
  bulge was waved through.

  Arcs are now sampled into a chain of chords. The sampling radius is inflated
  so the chain circumscribes the arc rather than cutting inside it —
  over-approximating an obstacle is safe, under-approximating is the bug.

  Thanks to @NiNjA-CodE, whose analysis in the issue identified the exact
  branch and consequence.

- **The MCP transport connects before Python starts, not up to two minutes
  after** (#377). Python + pcbnew/wxApp initialisation takes 55-125 s, and
  the transport only connected afterwards -- so every request a client sent
  in that window sat unread on the server's stdin. Clients stack one drain
  listener per unresolved send, which is exactly the reported
  `MaxListenersExceededWarning (count: 11)` crash in opencode, and is also
  why clients could hit their connect timeout outright. Tools, resources and
  prompts are registered in the constructor and need no Python, so
  `initialize`/`tools/list`/`prompts/get` now answer immediately; tool
  _calls_ queue behind a ready gate so their timeouts do not run against
  Python's own startup, and the explicit warm-up skips itself when a queued
  command is already exercising the backend.
- **`sync_schematic_to_board` no longer duplicates footprints when reference
  designators diverge** (#250, reported by @Dewieinns). Sync matched purely on
  reference strings, so a schematic re-annotated after layout made every
  component look "missing" and added a second copy of the whole board at the
  origin. Board footprints are now also matched by their schematic symbol
  UUID (the last segment of `GetPath()`, which kicad-cli's netlist reports as
  `<tstamps>` -- format verified against real KiCad 10): a comp whose UUID is
  already bound to a board footprint under a different name is skipped with
  an explanatory reason instead of duplicated. Reused-sheet instances share a
  symbol UUID; each unmatched comp claims one unclaimed footprint.
- **An unwritable JLCPCB data directory no longer crashes the whole server**
  (#264 by @fage2022). `JLCPCBPartsManager` raised `PermissionError` at
  construction -- which happens at import time, so one broken directory took
  down all tools with `ModuleNotFoundError`-adjacent startup failures. The
  manager now disables itself with a logged warning and every operation
  returns an empty result. Taken from PR #264 with credit; that PR's
  unrelated `_fix_perms.py` helper and `sys.path` change are deliberately
  not included.
- **`get_schematic_view` renders always have a working SVG-to-PNG converter**
  (#274 by @stefangordon, adjusted per review). The converter chain had no
  declared dependency, so a stock install silently fell back to the raw
  full-sheet SVG -- which ignores the requested width/height and easily
  exceeds an MCP client's inline size cap. `pymupdf` is now declared in
  requirements.txt as the first-priority converter (binary wheels on all
  three platforms; cairosvg, the PR's original choice, needs a native cairo
  runtime that stock Windows lacks), with cairosvg second and the
  Inkscape/ImageMagick fallbacks unchanged. Regression tests pin the
  stock-install invariant.
- **`autoroute` no longer litters the project directory or trusts stale
  output** (#249, scope defined by @Dewieinns' traces). Every run staged its
  `.dsn`/`.ses`/`_best.ses` in the board directory with no cleanup on any of
  its twelve failure exits -- and a leftover `.ses` from an earlier run could
  satisfy the output check and be imported as if freshly routed. Artifacts now
  stage in a per-run temporary directory removed on every exit
  (`keepArtifacts: true` copies them next to the board for debugging), each
  attempt deletes its predecessor's SES before launching so an attempt that
  exits cleanly without writing cannot re-score the previous file, a killed
  subprocess is reported as "terminated externally" instead of raw
  `exit code 4294967295`, and Freerouting's own shared DEBUG log is truncated
  past 5 MB after each run.
- **Python bridge responses are now correlated to their requests by ID**
  (#373, root cause diagnosed exactly by the reporter; implementation adapted
  from @kerby2000's #371). The Node-Python protocol was a single-slot,
  ID-free pipeline: when a request timed out and the next one dispatched, the
  late response resolved the _wrong_ handler -- command B silently received
  command A's result, and every response after that was off by one until the
  next timeout. The reported "no pending request" drops were the visible
  second-order symptom. Requests now carry a bridge-local `requestId` that
  Python echoes back as `_requestId`; stale responses are discarded with a
  log line instead of being delivered to whoever is pending. Timeout
  callbacks only abandon their own request, and partial frames left by a
  timed-out command complete and are discarded by ID rather than corrupting
  the next response.

- **Each server process writes its own log file** (#373, second finding).
  Multiple concurrent servers shared one `kicad_interface.log` through
  rotating handlers; on Windows the rotation collides with the sibling's
  open handle (`WinError 32`). Logs are now per-PID
  (`kicad_interface-<pid>.log`), with a best-effort sweep of logs older than
  seven days so the per-PID naming cannot accumulate without bound.
- **Placed schematic instances inherit the library symbol's Footprint**
  (#300, implementation by @stefangordon in #278). `create_component_instance`
  wrote the caller's `footprint` argument verbatim, defaulted to `""`, so a
  symbol with a perfectly good default footprint placed with an empty one and
  the value survived only in the `lib_symbols` cache. Datasheet and
  Description already inherited two lines above; Footprint now follows the
  same pattern, an explicit argument still wins, and the value flows through
  the escape-aware extractor (#348) and writer (#324) so a footprint
  containing a quote inherits intact.

- **`add_symbol_property` corrupted `.kicad_sym` libraries**. Every call dropped
  one closing paren, so the library stopped loading in eeschema. Eight defects,
  all in the same write path:
  - The rewritten symbol was spliced back as
    `content[:start] + block + content[end + 1:]`, but `block` was sliced
    `[start:end]` — excluding the symbol's closing paren that `end + 1` then
    skipped over. One `)` disappeared per call.
  - The insertion point was matched with `\n\t\t\t(symbol "`, a nesting level
    that does not occur in a `.kicad_sym` file (units sit at two tabs, not
    three). The match never fired, so every new property took the fallback path
    and landed **inside the last unit** instead of on the symbol.
  - Updating an existing property matched `\(property "Name".*?\)` non-greedily,
    which stops at the first `)`. On the multi-line layout eeschema writes, that
    is the `(at ...)` line — the old `(hide yes)` and `(effects ...)` lines were
    left behind as orphans under the symbol.
  - Parens inside quoted values (`"Ceramic (X7R) 50V"`) were counted as
    structure, mis-locating the end of the block.
  - Rewriting a property regenerated a template
    `(effects (font (size 1.27 1.27)))`, discarding the field's real font size,
    thickness, bold/italic and `(justify ...)`. Worse, KiCad 8 and 9 write
    `(hide yes)` _inside_ `(effects ...)`, and only the property's direct
    children were searched — so every hidden field in a KiCad 8/9 library was
    reported visible and un-hidden on the next value edit. On the bundled
    `Simulation_SPICE_minimal.kicad_sym`, updating `Footprint` took the file
    from 16 `(hide yes)` to 15 and updating `Reference` from 5 `(justify ...)`
    to 4.
  - A new property was written _outside_ the symbol when the insertion anchor
    sat on the line that opens the symbol — a compact
    `(symbol "R" (symbol "R_0_1" ...))` or a bare `(symbol "EMPTY")`. The line
    start was computed with `block.rfind("\n", 0, anchor) + 1`, which is 0 when
    there is no preceding newline, and index 0 is the symbol's own `(`. The
    property became a sibling of the symbol; the call reported success and
    `kicad-cli sym upgrade` then exited 2 with `Unable to load library`.
  - An existing property was silently moved to the origin when its `(at ...)`
    used a tab or newline separator (`(at\t5 6 90)`). The test was for the
    literal string `"(at "`, but any whitespace is legal there.
  - The library was read with `Path.read_text` and written with
    `write_text`. Both apply universal-newline translation, so on Windows a
    one-property edit rewrote every line ending in the file; and `write_text`
    truncates in place, so a failure part-way through a multi-megabyte library
    destroyed it.

  Block boundaries are now found by string-aware paren matching, properties are
  resolved and inserted at the symbol's own nesting level (so a unit's
  `Reference` is never mistaken for the symbol's), and values are escaped with
  `escape_sexpr_string`. Indentation is copied from the file being edited rather
  than hardcoded to tabs. Rewriting a property keeps every child it already had
  — its `(at ...)` verbatim, its whole `(effects ...)` block, and its hidden
  state whether that was spelled on the property, nested in `(effects ...)` as
  KiCad 8/9 do, or written as KiCad 7's bare `hide` token — unless `position` or
  `hide` is passed to override it. Writes go to a temporary file that is then
  renamed over the original, preserving the file's existing line-ending style.
  Two guards run before anything reaches disk: the file's paren balance may not
  move, and the property must re-locate as a direct child of the intended symbol
  (balance alone is blind to a well-formed insert at the wrong nesting depth).
  Verified against a 487-symbol library: before the fix, 25 calls left a paren
  balance of +12 and `kicad-cli sym upgrade` reported `Unable to load library`;
  after, the balance is 0 and the library loads. Verified per-property against
  KiCad 10.0.4: round-tripping `Simulation_SPICE_minimal.kicad_sym` through
  `kicad-cli sym upgrade` before and after an edit now yields byte-identical
  output apart from the changed value.

- **JLCPCB yaqwsx source decodes the new `source-db-v2` schema** (#352,
  fixed by @stefanobaldo in #353). Upstream changed the published
  `cache.sqlite3` layout; every part converted with `price_json '[]'` and
  `basic_parts 0`. The converter now reads `jlc_components` joined to
  `lcsc_components`, derives the Basic flag from `library_type = 'base'`,
  and parses the `qFrom-qTo:unitPrice` price encoding, including open-ended
  breaks. Pre-migration caches should be deleted and re-downloaded.

- **`setup-macos.sh --verify` now actually verifies the server can start**
  (#350, fixed by @francisrath in #370). It previously validated `pcbnew`
  but never the Python requirements, so a server that died on
  `import sexpdata` before the MCP handshake still showed all-green.
  `--verify` now import-checks all nine requirements with the same
  interpreter the generated config points at, and `--apply` offers to
  install them. Behavior change: `--verify` exits 1 on missing
  requirements where it previously always exited 0.

- **Instance property writes are now escaped too** (#324, diagnosed by
  @PaulHubiss). The escape-aware _reading_ landed in #348, but the matching
  write side did not: `dynamic_symbol_loader` emitted instance properties raw.

  The two interact badly. Before #348 the reader truncated `power:GND`'s
  Description to a lone backslash; afterwards it correctly returns the real
  value — **with a live quote in it** — which the unescaped writer then emitted
  verbatim. Reading a real stock symbol and writing it back produced **11
  s-expression atoms where there should be 3**, and the value was lost.

  `(property ...)`, `(reference ...)`, `(lib_id ...)` and `(project ...)` on
  written instances, plus the `Sheet name` / `Sheet file` properties in
  `schematic_hierarchy`, all escape through the shared helper now. The
  hierarchy's sheet lookup matches the escaped form as well, so a sheet named
  `Foo "Bar"` is still findable by its plain name.

- **`add_layer` could not add inner copper layers, and corrupted an unrelated
  layer trying** (#222). Four defects, of which the reported one — changes
  never reaching disk — was the least damaging:
  - `add_layer` was missing from the auto-save set, so it reported success and
    wrote nothing.
  - The layer was resolved as `In1_Cu + (number - 1)`, but KiCad's copper layer
    IDs step by **2** (`F.Cu`=0, `B.Cu`=2, `In1.Cu`=4, `In2.Cu`=6). Asking for
    a second inner layer resolved to id 5 — `F.SilkS` — and **renamed the front
    silkscreen layer** to `In2.Cu`. Confirmed against a real KiCad 10.0 install.
  - The copper-layer count was computed as `2 + number`, turning a request for
    two inner layers into six, then eight.
  - `tool_schemas.py` documented a different tool entirely (`layerName` /
    `layerType`) from the one that exists (`name` / `type` / `position` /
    `number`).

  Inner layers are now derived from `SetCopperLayerCount`, which enables and
  canonically names them; a custom name is stored alongside, exactly as KiCad
  writes it (`(4 "In1.Cu" signal "PWR")`). `number` is documented as the
  inner-layer ordinal (1 = In1.Cu) and the response echoes the resolved
  `canonicalName` and `id`, so the interpretation is visible at the call site.
  Non-copper `type` values are now rejected rather than silently retyping
  `F.Cu` — KiCad's technical and user layers are a fixed set.

### Tooling

- **15 symbol-library tools joined the `search_tools` registry** (#345
  progress, @AmirF194 in #359). A new `symbol_library` category registers
  `search_symbols`, `create_symbol`, `add_symbol_property` and 12 more,
  shrinking the frozen unregistered set from 75 to 60. The
  registry-completeness ratchet enforces that the set only shrinks.

## [2.6.0] - 2026-07-28

A minor bump: **10 new tools** take the registry from 136 to 146, and #343
changes how schematic tools report an unparseable sheet. The headline fix is
#247 — deleting anything from a board used to break the session.

### Breaking Changes

- **Schematic tools now fail loudly on an unparseable schematic** (#343,
  @rossvonfange). Tools that previously returned partial or empty results
  when kicad-skip could not parse a sheet now return a structured error:

```json
{
  "success": false,
  "error": "schematic_load_failed",
  "flatSymbols": ["LIB:PART"],
  "message": "Schematic load failed for ...: embedded flat lib symbols [...]"
}
```

Affected: `find_orphaned_wires`, hierarchical net traversal, and
`sync_schematic_to_board` among others. This is deliberate — silently
skipping a broken sheet produced an incomplete pad-to-net map reported as
success, which is worse than an error. `flatSymbols` names the offending
symbols, and `repair_flat_symbols` fixes the common cause. See
`docs/KNOWN_ISSUES.md` section 7.

### New Features

- **`import_pcb`**: wraps KiCad 10's native `kicad-cli pcb import` so any MCP
  consumer can convert a vendor PCB file (PADS, Altium, Eagle, CADSTAR,
  Fabmaster, P-CAD, SolidWorks PCB, or a binary Cadence Allegro `.brd`) into
  a `.kicad_pcb` file, with an optional structured import report
  (`reportFormat: "json"|"text"`). Verified against a real 10 MB binary
  Cadence Allegro `.brd` (581 footprints, thousands of net occurrences).
  Binary Allegro `.brd` files must use `format: "auto"` — the CLI's
  `--format` enum has no `"allegro"` literal, auto-detection by magic is the
  only supported path. This tool imports PCB/layout data only; kicad-cli has
  no Concept HDL / OrCAD schematic importer.

- **Hierarchical schematic tools** (#342, @rossvonfange):
  `remove_hierarchical_sheet` (the inverse of `add_hierarchical_sheet` —
  removes the `(sheet ...)` block and its `sheet_instances` page entry, but
  never deletes the sub-sheet file), `set_sheet_property` /
  `get_sheet_properties` for custom sheet metadata, and `hierarchical_place`,
  which arranges footprints by schematic hierarchy using a vendored HierPlace.

- **Schematic authoring and lint tooling** (#343, @rossvonfange):
  `repair_flat_symbols` rewrites SnapEDA/SamacSys symbols that put pins
  directly under the top-level `(symbol ...)` with no `_1_1` sub-unit — legal
  for KiCad, fatal for kicad-skip. `lint_offgrid` reports and optionally snaps
  off-grid connection geometry; a single off-grid endpoint can poison junction
  placement for a whole sheet, because KiCad's connection grid is fixed at
  50 mil and junction matching is exact. `lint_schematic_cosmetic` hides
  duplicate pin names and orients labels away from symbol bodies.

  Both writers default to reporting only (`fix` / `dryRun`), splice bytes
  rather than reformatting the file, and re-parse before writing. Verified
  against a real KiCad 10.0 install: `kicad-cli` still parses the rewritten
  schematic, line counts are unchanged, and a second pass is a no-op.

- **`set_board_origin` / `get_board_origin`** (#341, @rossvonfange) for the
  auxiliary and grid origins.

- **Global labels in batch wiring** (#343, @rossvonfange): `batch_connect` and
  `batch_add_and_connect` take `labelType: "global_label"` for nets that span
  sheets, instead of only sheet-local labels.

### Performance

- **`sync_schematic_to_board` loads each distinct footprint once** (#248).
  The footprint loop called `pcbnew.FootprintLoad` per component with no
  memoization anywhere downstream, so a board with thirteen identical
  resistors paid for thirteen identical disk reads. Each distinct
  `(library, footprint)` is now loaded once and cloned per component.

  On the reporter's measured component mix, warm cache: 29 loads to 6, and
  the loop runs roughly twice as fast. The saving is larger cold, where a
  first read of an untouched `.pretty` dominated everything else.

  Cloning is version-tolerant: `Duplicate()` gained a required argument in
  KiCad 10, and it returns a `BOARD_ITEM` that SWIG does not down-cast, so
  the result is passed through `Cast_to_FOOTPRINT`. Verified against a real
  KiCad 10.0 install.

  Thanks to @Dewieinns for the instrumented per-library timing table, which
  is what showed repeated loads into the same library costing the same as
  the first.

### Bug Fixes

- **`.kicad_pro` net settings survive a board save** (#341, @rossvonfange).
  In a long-lived backend, pcbnew reuses a stale in-memory project model:
  `LoadBoard` does not re-read a hand-edited `.kicad_pro`, and the next save
  serialized that stale model over the file, reverting custom net classes and
  `netclass_patterns` to Default-only. Board saves are now wrapped in a guard
  that restores the on-disk `net_settings` and any dropped top-level keys.
  Opening a project no longer rewrites the file at all — it is a read.

  The guard preserves KiCad's own key order rather than alphabetising, so
  #220's byte-faithful project file survives a restore.

- **`export_schematic_svg` picks the right page** (#343, @rossvonfange).
  kicad-cli emits one SVG per page named after the sheet, and the previous
  code took whichever the filesystem listed first — so a multi-sheet project
  could get an arbitrary sheet back.

- **`delete_schematic_component` can clean up its labels** (#343,
  @rossvonfange). With `deleteAttachedLabels`, net labels sitting on the
  deleted component's pins are removed too, unless still attached to a wire or
  another pin. Orphaned labels otherwise produce `label_dangling` ERC errors.
  Defaults to false, since delete-then-re-add workflows rely on labels
  surviving.

- **Deleting anything from a board no longer breaks the session** (#247).
  `delete_component` worked exactly once. The next board operation — even a
  pure read like `get_component_list` — failed with an `AttributeError`
  naming a raw `SwigPyObject`, and recovery needed a full `close_project`
  then `open_project` cycle.

  The cause was an ownership bug, not a lifetime one. KiCad's SWIG wrapper
  documents that `BOARD.Remove()` _transfers C++ ownership to the Python
  wrapper_ (`item.thisown = 1`) — it is for detaching an item you intend to
  keep or re-add. Six handlers called it to delete and then dropped the
  reference, so the interpreter ran the C++ destructor on an object KiCad
  still pointed at. Reproduced against a real KiCad 10.0 install: the damage
  is **process-wide**, corrupting SWIG's type registry so that even
  `pcbnew.FootprintLoad` degrades to a raw `SwigPyObject` — and on some
  builds the process segfaults outright.

  All deletion now goes through `utils.board_items.delete_board_item()`,
  which uses `BOARD.Delete()` (ownership stays in C++). This fixes
  `delete_component`, `delete_trace` (all three deletion paths),
  `clear_board_outline` and `delete_graphic` — the same defect was present
  in every one. A static test fails the build if bare `board.Remove()` is
  reintroduced.

  Thanks to @Dewieinns for the instrumented trace that made this findable:
  the two errors named _different_ methods (`thisown` on the board path,
  `GetPosition` on the read path), which is what pointed at child proxies
  rather than the board.

- **Board health checks can now see this class of damage** (#247). The
  `_is_board_healthy()` probe tested only BOARD-level methods, so a board
  that dispatched fine while handing back dead child items passed — which is
  precisely why the existing post-save auto-recovery never fired here. It
  now samples a child item as well.

## [2.5.0] - 2026-07-26

A minor bump rather than a patch: **20 new board-lifecycle and geometry tools**
(#311) take the surface from 124 to 143. The rest is the formatting and
tooling groundwork that #334 deliberately deferred.

### New Features

- **PCB editing interface tools** (#311): 20 tools covering board lifecycle,
  graphics editing and geometry queries — `open_board`, `reload_board`,
  `save_board`, `save_as`, `is_dirty`, `discard_or_reload`,
  `create_board_from_schematic`; `clear_board_outline`,
  `replace_board_outline`, `list_graphics`, `delete_graphic`,
  `update_graphic`, `move_footprint_text`; and `batch_move_components`,
  `get_component_geometry`, `get_pads`, `get_net_pads`, `get_ratsnest`,
  `estimate_airwire_lengths`, `check_placement_clearance`.

  All of them respect backend session pinning (#223), which took three
  rounds to get right and is the reason this landed as carefully as it did.
  `create_board_from_schematic` re-pins after swapping the board, so
  `session_board_path` can no longer point at the previous file;
  `save_board`/`save_as` route through the command dispatcher rather than
  calling the save handler directly, so the dispatcher stays the single
  owner of the pinning decision; and `save_as` additionally realigns both
  the SWIG fallback and the session pin when an IPC save changes the board's
  identity, dropping the stale board outright if that reload fails rather
  than retaining it under the new path. `batch_move_components` refuses in
  an IPC-owned session and points at `move_component`, since the IPC
  BoardAPI exposes only single-component moves.
  `tests/test_backend_session_pinning.py` grew to 32 tests covering each of
  those paths on both backends.

- **Search-tool role distinction** (#338): `search_parts_registry` and
  `search_jlcpcb_parts` now each say when to prefer the other — a verified
  existing footprint/symbol/3D bundle versus JLCPCB sourcing data (price,
  stock, assembly tier). Both were "find me a part" entry points with
  nothing to disambiguate them.

### Tooling

- **Formatting is normalized repo-wide and enforced** (#339): the deferred
  half of #334. `pre-commit run --all-files` (black, isort, prettier,
  flake8, mypy, eslint, whitespace) is now a real gate in CI, which is what
  `CONTRIBUTING.md` has always claimed while nothing checked it. The
  normalization itself touched 31 files — almost entirely `tests/` and
  `src/tools/`, which the old `black --check python/` gate never covered —
  and was verified formatting-only by AST-comparing every changed Python
  file against its predecessor: 16 identical, 5 differing only in import
  order, 0 semantic changes.

  Four latent problems surfaced in the process. The pre-commit mypy hook
  could not resolve `dotenv` (its isolated venv never listed
  `python-dotenv`). `npm run lint` ran `black` in **write** mode against
  whatever `black` was on `PATH` — a global 25.1.0 here, while pre-commit
  pins 26.3.1 — so "linting" silently rewrote the working tree with a
  formatter that disagrees with CI; it now checks only, via `python -m`, with
  `format:py` as the write path and `lint:all` delegating to pre-commit. Two
  more `|| echo`-swallowed gates in the `code-quality` job were replaced with
  real ones. And `mixed-line-ending`'s `--fix=lf` had been in permanent
  conflict with `.gitattributes`' `*.ps1 text eol=crlf` — the hook rewriting
  to LF, git checking back out as CRLF, forever; invisible on Windows because
  `core.autocrlf` masks it, and unfixable on Linux. `.gitattributes` now owns
  line endings for Windows-native scripts.

- **The README's tool count self-corrects** (#338):
  `tests-ts/readme-counts.test.ts` asserts the headline "N tools across M
  categories" matches `getRegistryStats()`. The number had already drifted
  twice. It caught #311 within the hour — `expected 124 to be 143` — which
  is exactly the point.

## [2.4.1] - 2026-07-26

Eight merges since v2.4.0. The headline is infrastructural: **CI had never
once passed in this repository's history** — 32 failed runs, 0 successes, and
GitHub Actions disabled repo-wide since January — so seven months of merges
landed with no automated gating whatsoever. That is fixed (#334), and it paid
for itself on the first real run by surfacing a live bug: every `create_zone`
call over the IPC backend had been raising `AttributeError`.

Three tools that were registered but had no backend at all now work
(`assign_net_to_class`, `check_clearance`, `set_layer_constraints`), found by
a documentation-coverage audit rather than by anyone using them. Two more
fixes remove silent failures on paths users cannot easily diagnose:
`autoroute` was being abandoned at 30 s while Freerouting was still working,
and `get_board_2d_view` produced no file at all when the caller omitted
`layers`.

Note for anyone tracking `assign_net_to_class`: it did not work on any real
project as first written, because a freshly written `.kicad_pro` carries
`"netclass_assignments": null` and the writer assumed an empty dict. Caught by
a round-trip test across the boundary it shares with #302's DSN exporter —
both sides had green suites that never crossed it.

### New Features

- **Open parts-registry lookup** (#329, closes #297): `search_parts_registry`,
  `get_registry_part` and `download_registry_part` search an open parts
  registry, inspect a part, and fetch its footprint / symbol / 3D files to
  disk — so a verified existing part can be reused instead of generating one
  from scratch with `create_footprint` / `create_symbol`. Downloads are
  host-allowlisted (the API host and its subdomains, or an explicit
  `PARTS_REGISTRY_ASSET_HOSTS` list), extension-checked against the requested
  format, and capped at 50 MB, so a hostile or compromised index cannot
  redirect a fetch to an arbitrary host or dictate an arbitrary filename.

- **Real-time JLCPCB part lookup via the Open Platform API** (#326):
  `get_jlcpcb_part` now returns live stock, tiered pricing and library type
  when `JLCPCB_APP_ID` / `JLCPCB_API_KEY` / `JLCPCB_API_SECRET` are configured
  (see `.env.example`). Credentials are optional: without them — or on any API
  error — the tool falls back to the existing local snapshot database, and the
  response carries `source: "live-api" | "local-db"` so callers can tell which
  path answered. Part _search_ remains local-only.

### Tooling

- **CI actually gates the Python suite now** (#334): the `python-tests` job had
  been a no-op in four independent ways — every gate ended in
  `|| echo "... not configured yet"`, `pytest python/` pointed at the source
  tree so it collected 7 tests instead of the ~1477 in `tests/`, no JRE was
  installed for the freerouting suites, and GitHub Actions was disabled
  repo-wide so the workflow never ran at all (32 failed runs, 0 successes,
  switched off in January). Format and type checks now run once on a pinned
  interpreter rather than once per matrix entry, because `pip install black`
  resolves a different build per Python version (black >=25.12 requires
  > =3.10, so the 3.9 runner silently got 25.1.0 and disagreed on three files).

### Bug Fixes

- **Saving to the board's own path was silently treated as a Save As, and
  failed on the IPC backend**: `save_board` accepts an optional `boardPath`, and
  callers routinely echo the currently loaded path back into it. That path was
  forwarded unconditionally as `save_params["filename"]`, so `_ipc_save_project`
  saw a `destination` and called `ipc_backend.save_project(path, overwrite=False)`
  → `board.save_as(current_path, overwrite=False)`. The KiCad IPC API separates
  `save()` from `save_as(filename, overwrite=False)`, where `save_as` targets a
  _new_ file and refuses a destination that already exists unless `overwrite` is
  set — and the board's own file always exists, so an ordinary save could fail.
  SWIG never hit this because it compared `filename` against the board's current
  path and fell through to a plain `SaveBoard`, which made the identical call
  succeed on one backend and fail on the other. The destination is now compared
  against the authoritative board path before dispatch and dropped when they
  name the same file, with the same collapse repeated defensively inside
  `_handle_save_project` and `_ipc_save_project`. Real Save As to a different
  path is unchanged, including its `overwrite` gate.
- **Save As path comparison could misjudge the same file on Windows**:
  `ProjectCommands.save_project()` compared `os.path.abspath(os.path.expanduser(...))`
  strings directly. On Windows `C:\Project\Board.kicad_pcb` and
  `c:\project\board.kicad_pcb` name one file but compare unequal, so a
  differently cased spelling of the loaded board was classified as a Save As and
  then rejected because the destination existed and `overwrite` defaulted to
  False. Comparisons now go through a new `commands.project.normalize_fs_path`
  helper (`normcase` + `realpath` + `abspath`, matching the normalization
  `KiCADInterface` already used for session paths), which also resolves symlinks
  and `..` segments. Normalization is used only for comparing; the path actually
  written is still the board's own, so symlinks stay intact. Unlikely to show up
  in Linux CI, but it affected real Windows users.

- **`assign_net_to_class` and `check_clearance` now actually work — both were
  registered MCP tools with no backend** (#315): found while auditing
  DRC/design-rule documentation coverage. Both had a full Zod schema in
  `design-rules.ts` and were listed in the router's `drc` category, but neither
  had an entry in `kicad_interface.py`'s command dispatch table, so every call
  silently returned `{"success": false, "message": "Unknown command: ..."}`.
  `assign_net_to_class` now assigns an existing net to an existing net class,
  mirroring `create_netclass`'s dual-write shape (best-effort in-memory
  `NETINFO_ITEM.SetClass` plus a durable write to the project's
  `net_settings.netclass_assignments`, since KiCad 7+ keeps net-class
  membership in `.kicad_pro`, not the board — same reasoning as #302, and the
  same key `utils/project_netclasses.py` already reads back for DSN export).
  `check_clearance` resolves two items by UUID (or reference, for components)
  and measures the gap between their bounding boxes against the board's
  minimum clearance — the same AABB approximation `check_courtyard_overlaps`
  already uses, not a substitute for a full `run_drc`. Also removed the dead
  duplicate `add_net_class` tool (it overlapped with the already-working
  `create_netclass`, which had more capability than its own TS schema exposed —
  `create_netclass` now also accepts `uviaDiameter`, `uviaDrill`,
  `diffPairWidth`, `diffPairGap`, and `nets`).

- **`set_layer_constraints` now actually works — it was a registered MCP tool
  with no backend**: found during the same DRC-tool audit as
  `assign_net_to_class`/`check_clearance`. Had a full Zod schema in
  `design-rules.ts` and was listed in the router's `drc` category, but had no
  entry in `kicad_interface.py`'s command dispatch table, so every call
  silently returned `{"success": false, "message": "Unknown command: set_layer_constraints"}`.
  Unlike the other two DRC gaps, there is no pcbnew SWIG API for per-layer
  constraints at all (confirmed against the real KiCad 10 bindings) — real
  per-layer minimums in KiCad 9+ live in a project-scoped
  `.kicad_dru` custom-rules text file (S-expression DSL), sibling to the
  `.kicad_pcb`, which `kicad-cli pcb drc` auto-discovers with no flag needed.
  New `python/utils/kicad_dru.py` does a surgical text edit — insert or
  replace a `(rule "mcp_layer_constraint_<layer>" ...)` block by name,
  leaving any other rules, comments, and formatting in the file untouched —
  rather than a full parse/reserialize. Verified against real KiCad 10
  (`kicad-cli pcb drc` on a real demo board with a deliberately strict rule):
  all four constraint types (`track_width`, `clearance`, `via_diameter`,
  `hole_size`) are recognized and enforced, with violations citing the rule
  by name.

- **IPC `create_zone` assigned a read-only property** (found by #334 on its
  first real run): kipy's `Zone.fill_mode` is a read-only property — its getter
  reads `_proto.copper_settings.fill_mode` and there is no setter — so
  `zone.fill_mode = ...` raised `AttributeError` and every `create_zone` call
  over the IPC backend failed. It stayed hidden because kipy is absent from a
  bare dev environment, where mypy types `Zone` as `Any`; CI installs
  `requirements.txt`, sees the real type, and flags it. Now writes through the
  proto, the same way the zone outline already did.

- **`autoroute` no longer times out at 30 s** (#251): `autoroute` was missing
  from the Node bridge's long-running command list, so the call was abandoned
  after the 30 s default while the Python side was still working through its
  own 300 s budget — on any board past ~20 nets the tool reported failure
  against a `.ses` that existed and was valid. Its timeout is now derived from
  the caller's own parameters (`attempts × timeout` plus overhead, floored at
  the blanket allowance) rather than a fixed ceiling, since `timeout` is
  per-attempt and best-of-N multiplies it. The policy moved to
  `src/command-timeout.ts` as a pure function so it is unit-testable.

- **`get_board_2d_view` always passes `--layers`** (#235): the flag was omitted
  entirely when the caller specified no layers, and KiCad 9+ then refuses the
  export — verified against real KiCad 10, which prints "At least one layer
  must be specified" and writes no file, so the tool silently produced nothing.
  Defaults to copper + both silkscreens + `Edge.Cuts`. (Cherry-picked from
  #277, authored by Stefan Gordon.)

- **Two Windows-only test assertions made genuinely cross-platform**: a
  `normcase` case-folding assumption and a hardcoded `\` path separator, both
  of which could never pass on Linux runners.

- **`replace_schematic_component` no longer corrupts `lib_symbols` while
  restoring fields**: the post-replace field restore ran a `count=1` regex
  substitution over the whole file, so the first matching
  `(property "<name>" ...)` in the document was rewritten — for common field
  names like `Description` that is a library symbol definition inside
  `lib_symbols`, not the replaced component (observed corrupting an unrelated
  `Conn_01x04` entry and tripping ERC library-mismatch warnings on every
  instance). Restoration now delegates to the block-scoped
  `edit_schematic_component` path, which also creates fields that the new
  symbol does not carry yet instead of silently dropping them.

- **`delete_schematic_net_label` refuses ambiguous bare-name deletes**:
  without a `position`, `WireManager.delete_label` silently removed the first
  label matching the name — dangerous when the same net name appears many
  times (and easy to trigger, since misspelled top-level `x`/`y` arguments are
  stripped by schema validation and arrive as `position=None`). A bare-name
  delete of a name that occurs more than once now fails with the full list of
  candidate positions so the caller can disambiguate; unique names and
  position-qualified deletes behave as before.

## [2.4.0] - 2026-07-22

Eighteen merges since v2.3.1. Four new tool families land — symbol library
management, symbol property editing, `lib_id` replacement for library
migration, and update-from-library refresh — alongside a process-wide caching
layer for symbol discovery that removes repeated multi-MB library re-reads.
Two fixes restore basic operation for whole classes of users: every
`.kicad_sym` and schematic write was broken on the project's declared Python
3.9 floor (#328), and JLCPCB part search could not find hyphenated MPNs
(#327). Eagle import now writes KiCad 10 headers (#330), closing the last of
the stale-format leftovers from the #221 scaffolding work.

### Performance

- **Module-level caches for symbol library discovery, resolution, and
  extraction** (#299): a fresh `DynamicSymbolLoader` is created for every
  `add_schematic_component` call and a fresh `SymbolLibraryManager` (with its
  warm-up thread) for every `KiCADInterface`, so instance-level caches never
  survived — each component add re-scanned the sym-lib-table and re-read
  multi-MB `.kicad_sym` files, and each interface construction re-parsed all
  installed libraries on its own thread (super-linear cost across the test
  suite). Library directories, resolved library paths, extracted symbol
  blocks, and parsed symbol lists are now cached process-wide. Staleness
  guards, because libraries are NOT immutable mid-session (`create_symbol`,
  `delete_symbol`, `add_symbol_property`, `register_symbol_library`):
  resolution misses are never cached, resolved paths are revalidated with
  `exists()`, block/list entries carry the source file's `mtime_ns`, and the
  mutating write paths explicitly clear the caches. Tests can skip the
  speculative warm-up via `KICAD_SKIP_SYMBOL_WARMUP=1`.

### New Features

- **Library management tools: `import_symbol`, `export_symbol`,
  `rename_symbol`** — copy a symbol between `.kicad_sym` libraries (with
  optional rename/overwrite; target created if missing), extract one symbol
  to a standalone file, and rename a symbol including its sub-symbol shards
  and any `(extends ...)` references from derived symbols in the same
  library. Deletion deliberately stays with the existing `delete_symbol`
  tool — one tool per capability. All three writes invalidate the
  module-level symbol caches, and new/exported files reuse SymbolCreator's
  header token so every `.kicad_sym` this server writes carries the same,
  oldest-supported format version.

- **`replace_instance_lib_ids` tool** — library-migration primitive: swaps
  `lib_id` references in schematic symbol instances per an explicit
  old-to-new mapping (values used verbatim, so one migration may target
  several libraries), with automatic angle correction for the Eagle
  importer's mirror-variant suffixes (`__m0`/`__m90`/`__m180`/`__m270`).
  Instances only — the `lib_symbols` section is preserved;
  `update_symbol_from_library` refreshes definitions afterwards. Matching
  logic (which symbol replaces which) deliberately stays with the caller.

- **Symbol property tools** (#308): `add_symbol_property` adds or updates a
  custom property (Manufacturer, MPN, LCSC, ...) on a symbol in a
  `.kicad_sym` library file — the durable, library-wide path for BOM fields.
  `add_library_symbol_property` does the same on a symbol definition in a
  schematic's `lib_symbols` cache; note those cache edits are overwritten by
  a later `update_symbol_from_library` refresh, so the tool descriptions
  steer callers to the library-file tool first.

- **`update_symbol_from_library` tool** (#291): refresh the cached
  `lib_symbols` definitions in one schematic, a list of schematics, or every
  project under a directory from the current `.kicad_sym` library — the
  programmatic equivalent of KiCad's Update Symbol from Library. Placed
  instances are preserved (per-pin uuids, references, `instances` blocks);
  power symbols have their `(power)` wrapper flattened to the schematic
  layout; mirror-cache symbols (`__m0`, `__m90`, ...) are skipped, with an
  optional `repairMirrorFromBackup` to restore them from a pre-update
  backup. Writes go through the canonical formatter.

### Tooling

- **pathlib migration, first slice**: `kicad_interface.py` and
  `schematic_handlers.py` now use `pathlib.Path` for file-path handling
  (`os.path.normcase` remains in `_normalize_board_path` — it has no pathlib
  equivalent). Values crossing into JSON responses and subprocess argv stay
  `str`. Also strips a stray UTF-8 BOM from `commands/export.py` and bumps
  mypy's `python_version` to 3.10 — required by current mypy, which dropped
  the 3.9 target (note: the project's declared `requires-python = ">=3.9"`
  floor is therefore no longer verified by the type checker). `export.py`
  and the remaining `os.path` call sites are follow-up slices.

- **Interface construction smoke test**: a new test constructs
  `KiCADInterface` with the stubbed pcbnew and asserts every
  `command_routes` entry is callable, every schema-listed tool has a route,
  and recently-added tools are present. A route entry referencing a renamed
  or un-imported handler function passes every module-level test but
  crashes the server at startup with `NameError` (#308 shipped exactly
  that); this makes the class unshippable.

### Bug Fixes

- **Eagle import writes KiCad 10 schematic headers** (#330, closes #321): the
  Eagle importer still stamped the KiCad 9 token `(version 20250114)` on every
  `.kicad_sch` it generated — the same stale token #221 removed from the
  project scaffolding path, left behind because the importer has its own
  writer. Generated schematics now carry the canonical KiCad 10 header,
  byte-identical to the string `python/commands/schematic.py` and
  `python/commands/project.py` already write, and the Eagle symbol-library
  writer reuses `KICAD9_SYMBOL_LIB_VERSION` from `symbol_creator.py` rather
  than a third hardcoded literal, so every `.kicad_sym` this server emits now
  tracks one constant. Verified against real `kicad-cli` 10.0 rather than
  string assertions alone: the importer's output exports to PDF and passes
  ERC. The now-unused `KICAD9_FORMAT_VERSION` constant and a broken standalone
  `ComponentManager` demo block are removed. Seed templates under
  `python/templates/` intentionally keep `20250114` — their header is
  rewritten at write time, and existing tests assert the stale token never
  reaches written output.

- **`.kicad_sym` and schematic writes work again on Python 3.9** (#328): the
  library-management (`import_symbol`/`export_symbol`/`rename_symbol`), Eagle
  prettify, and symbol-schematic writers introduced with the recent tooling
  wrote files via `Path.write_text(content, newline="\n")`, but
  `Path.write_text` did not accept the `newline` keyword until Python 3.10 —
  so on the project's declared `>=3.9` floor every one of those calls raised
  `TypeError: write_text() got an unexpected keyword argument 'newline'`. Each
  site now opens the file handle explicitly with an `open("w", ...)` call that
  passes `newline="\n"` and writes through it, preserving the forced LF line
  ending (so the files stay byte-identical on Windows rather than emitting
  CRLF) while running on 3.9.

- **JLCPCB part search finds hyphenated MPNs** (#327): `search_parts` built
  its FTS5 `MATCH` query by appending `*` to each whitespace term, so a real
  manufacturer part number like `SHT41-AD1F-R2` became `SHT41-AD1F-R2*` — and
  FTS5 reads `-` as a column/NOT operator, raising
  `sqlite3.OperationalError: no such column: AD1F`. `search_parts` wraps the
  query in a broad `except` that returns `[]`, so searching by an exact MPN
  silently found nothing instead of erroring. Each term is now emitted as a
  quoted prefix phrase (`"term"*`) with any embedded double quote doubled, so
  hyphens and other FTS punctuation are matched as literal text; plain prefix
  matching (`SHT41` still matches the full MPN) is unchanged. A regression test
  builds a tiny in-schema FTS database and pins both the pre-fix crash and the
  fixed lookup.

- **`add_schematic_component` snaps the placement origin to the 1.27 mm
  (50 mil) schematic connection grid** (#299): library pins sit at integer
  multiples of 1.27 mm from the symbol origin, so an off-grid origin leaves
  every pin off-grid — wires and net labels cannot bind electrically, ERC
  reports `endpoint_off_grid`, and the netlist comes up empty. The snap is
  always on; the handler response reports the actual `placed_at` position
  (looked up by reference, so multiple instances of the same symbol report
  correctly) plus `snapped: true` and `requested_at` when the coordinates
  were adjusted. Snapped values are written with at most two decimals —
  exact for every multiple of 1.27 — instead of raw float products.

- **`sync_schematic_to_board` no longer re-parses the fp-lib-table on every
  call** (#248): `_add_missing_footprints_from_schematic` built a fresh
  `LibraryManager` — re-parsing the global and project `fp-lib-table` files,
  recursively following any `Table` references — on every single invocation.
  In an iterative rebuild flow (call `sync_schematic_to_board`, tweak the
  schematic, call it again), that overhead was paid again each time even
  though the project hadn't changed. The interface now caches the
  `LibraryManager` via `_get_project_library_manager`, keyed on the project
  directory plus the mtimes of the fp-lib-table files it parses, so the
  cache is reused across repeat calls but rebuilds automatically when a
  table changes (e.g. `register_footprint_library`, or a KiCad GUI edit
  mid-session).

- **Fixed a test-suite state leak that caused spurious pin-position failures
  when test files ran in combination** (#287): `tests/test_rotate_schematic_mirror.py`
  installed a throwaway `MagicMock` at `sys.modules["commands.pin_locator"]`
  via `sys.modules.setdefault(...)` at module-collection time, with no
  teardown. Any later-collected file relying on the real
  `commands.pin_locator` (e.g. `WireDragger.get_pin_defs`, via
  `commands.wire_dragger`) silently got empty pin data instead of an error —
  iterating a bare `MagicMock()` is a no-op by default. A `teardown_module`
  now undoes the stub, and `test_rotate_handler_no_crash`'s stubbed
  `kicad_interface.py` exec additionally evicts any `commands.*` submodule it
  imported for the first time while `pcbnew`/`skip` were mocked, so later
  tests get a clean re-import instead of a module bound to a discarded mock.
  Test-only change; no production code touched.

- **`import_ses` no longer creates phantom slashless nets — routed tracks bind
  to the real board nets** (#246): KiCad global-label nets are named with a
  leading `/` (e.g. `/GND`), but a Specctra DSN round-trip through Freerouting
  can drop that prefix. `ImportSpecctraSES` then fails its exact-string net
  lookup and creates a _new_ slashless net (`GND`), leaving `/GND` unconnected
  and every routed track flagged by DRC. `import_ses` now reconciles the SES
  before import: a pure `_reconcile_ses_net_names` re-adds the `/` to any
  `(net "NAME" …)` token that matches a board net only when prefixed (idempotent;
  names that genuinely have no slash on the board are left untouched), and the
  repaired copy is imported. Any reconciliation error falls back to importing the
  original file unchanged; the response reports `netsRemapped`.

- **`add_sheet_pin` finds sheets regardless of line formatting; sheet/text
  insertion no longer splices mid-line** (#298): `add_hierarchical_sheet`
  and the wire/label/text insert helper located their insertion point with
  `content.rfind(...)` — a raw character offset — so on files where the
  marker does not start its own line (sexpdata-written schematics keep
  several forms on one line) the new block landed mid-line. `add_sheet_pin`
  then scanned line-by-line for `(sheet` at the start of a line and could
  never find such a sheet, failing with "sheet not found" on a sheet that
  plainly existed. Insertions now snap to a line boundary (breaking the
  line when the marker shares it), and `add_sheet_pin` scans by character
  with paren matching, so it also works on files already written with
  mid-line sheets and on fully minified single-line schematics.

- **`export_dsn`/`autoroute` no longer drop `.kicad_pro` net classes — power
  nets keep their width** (#302): net-class definitions live in the project
  file on KiCad 7+, which the headless `pcbnew.LoadBoard()` path never reads,
  so `ExportSpecctraDSN` exported every net under a single `kicad_default`
  class at Default width/clearance. The one-call `autoroute` tool re-exports
  internally, so a 2.0 mm power net was silently handed to Freerouting at
  0.2 mm signal width. Both tools now rebuild the board's `NET_SETTINGS` from
  `.kicad_pro` (`net_settings.classes`, `netclass_patterns`, and
  `netclass_assignments`, via a new `python/utils/project_netclasses.py`)
  before exporting, so KiCad's own exporter natively emits per-class
  `(class ...)` blocks, rules, and via padstacks — verified against real
  KiCad 10 to match a project-loaded GUI export. The tool result now carries
  a `netClasses` report (`applied` classes, or a `warning` when no project
  file is found or the classes cannot be applied), so a dropped class is
  loud instead of silent.

## [2.3.1] - 2026-07-05

Eight merges since v2.3.0: the entire June scaffolding cluster (#220/#221/
#242/#243) is closed, KiCad install discovery is unified across all Windows
code paths, derived symbols in `.kicad_symdir` libraries resolve correctly,
and three new feature areas land (Eagle import, 3D model tools, interactive
schematic reload). A critical compatibility fix ensures generated schematics
load on every KiCad 10.0.x build.

### New Features

- **Eagle schematic import** (#285): `import_eagle_schematic` converts Eagle
  `.sch` XML designs to KiCad `.kicad_sch` format — symbol mapping, net
  wires, labels, junctions, multi-gate parts (combined into multi-unit KiCad
  symbols). Dangling-wire pruning trims isolated stubs; a ground-truth ERC
  check via `kicad-cli` reports the real error/warning counts so callers see
  KiCad's numbers, not the importer's internal model.

- **3D model tools** (#263): `add_component_3d_model` and
  `remove_component_3d_model` attach/detach STEP/WRL 3D models to footprints
  with offset, rotation, and scale. Respects backend session pinning.

- **Opt-in interactive schematic reload on Windows** (#208): set
  `KICAD_INTERACTIVE_SCHEMATIC=1` and schematic-writing tools will
  auto-confirm KiCad's "file changed — reload?" dialog so the editor stays
  in sync. PID-scoped, title-keyword-matched (not generic "Confirmation"
  dialogs), and never clicks Discard/Unsaved buttons.

- **User environment variables from `kicad_common.json`** (#292): the
  `${VARIABLE}` placeholders KiCad users define in Preferences are now
  resolved when expanding library paths, so custom env-var-based library
  setups work out of the box.

### Bug Fixes

- **`get_wire_connections` locates pins correctly on rotated symbols**:
  `_find_pins_on_net` computed pin world coordinates with a local transform
  that applied mirror before rotation, diverging from `WireDragger.pin_world_xy`
  (the shared transform corrected in #259) for 90 and 270 degree rotations. Pins
  on rotated symbols were placed at the wrong coordinate and dropped from their
  own net's pin list (observed on an LM324 whose gates are placed rotated 90:
  eight of its pins went missing from their nets). `_find_pins_on_net` now calls
  `pin_world_xy` so pin geometry matches eeschema everywhere. Single-unit and
  unrotated parts are unaffected.

- **`get_wire_connections` no longer reports phantom cross-unit pins** (#293):
  `_find_pins_on_net` transformed every unit's pins against every placed
  instance of a multi-unit component, so a sibling unit's pin whose library
  offset matched could land on this instance's wire and be reported as a
  false member of the net (e.g. an LM358's pin 7 appearing on unit A's
  output net alongside pin 1). `_parse_symbol_instances_sexp` now records
  each instance's `(unit N)`, and `_find_pins_on_net` filters the pin
  definitions to that unit (plus unit 0, common to all units) before
  transforming them. Complements #272, which fixed the query-coordinate side
  of the same multi-unit gap; the pin `unit` tags it added are what this fix
  consumes. Single-unit parts are unaffected.

- **KiCad install discovery is unified and finds relocated Windows installs**
  (#286): `kicad-cli` resolution, symbol/python-path discovery, and footprint-dir
  lookup each independently assumed KiCad lived under `C:\Program Files\KiCad`, so
  a custom install root (the installer allows any; short roots like
  `C:\KiCad\10.0` are common) got degraded discovery in three different ways. A
  new shared helper `python/utils/kicad_roots.py` yields KiCad install roots
  newest-version first from the Windows registry uninstall keys
  (`InstallLocation`, authoritative for wherever the user installed), the
  `C:\Program Files\KiCad\*` / `(x86)` globs, and common custom roots
  (`C:\KiCad\*`), de-duplicated and cached per-process. `utils/kicad_cli.py`,
  `utils/platform_helper.py`, `commands/library.py` (footprints), and
  `commands/library_symbol.py` (symbols) now build their Windows paths from it, so
  discovery
  can no longer drift apart (the same unification #267 did for the three
  `kicad-cli` resolvers). macOS/Linux behavior is unchanged.

- **Derived symbols in KiCad 10 `.kicad_symdir` libraries now inline their parent**
  (#282): in the sharded directory format each symbol is its own
  `<Symbol>.kicad_sym` file, so a symbol using `(extends "Parent")` has its parent
  in a _sibling_ shard. `extract_symbol_from_library` handed only the child's shard
  to the inliner, so the parent was never found and the `(extends)` clause was
  stripped — producing a symbol shell with no parent pins/graphics (e.g.
  `Device:Filter_EMI_C`, which extends `C_Feedthrough`). A new
  `_resolve_symdir_extends` reads the parent shard, resolves it recursively (a
  parent may itself extend a grandparent in another shard), and merges it via the
  existing single-level inliner; a missing parent shard still degrades gracefully
  (strips + warns, keeping the file loadable). Single-file `.kicad_sym` libraries
  are unaffected.

- **New projects and schematics start blank instead of seeding `_TEMPLATE_*`
  symbols** (#221, #243): `create_project` and `create_schematic` copied
  `template_with_symbols_expanded.kicad_sch` / `template_with_symbols.kicad_sch`,
  which pre-seeded `Device:R/C/LED` `lib_symbols` and placed `_TEMPLATE_*`
  instances into every new file. Those symbols existed only as clone sources for
  the legacy `ComponentManager.add_component` path; the live
  `add_schematic_component` tool synthesizes its own `lib_symbols` via the
  dynamic loader (and the legacy fallback was removed in #288), so the seeds only
  leaked into user files. Both tools now copy a new blank KiCad 10 template
  (`python/templates/blank.kicad_sch`: `(version 20260101) (generator "eeschema")`,
  empty `lib_symbols`, no placed symbols).
  `template_with_symbols.kicad_sch` is kept unchanged in-repo as a test fixture.
  A regression test asserts a created schematic contains no `_TEMPLATE_`
  references and no seeded `lib_symbols` entries.

- **Generated schematics use format version `20260101`, not `20260306`, so
  every KiCad 10.0.x can open them**: KiCad refuses to load files that claim
  a format version newer than the running build, and `20260306` is a later
  10.0.x token — KiCad 10.0.0 (whose `kicad-cli sch upgrade` writes
  `20260101`) reported "Failed to load schematic" on our output. All
  templates, fallback writers, and test fixtures now use `20260101`, which
  loads on every 10.0.x (newer builds silently upgrade on save). This also
  makes `tests/fixtures/canonical_schematic.kicad_sch` loadable by
  `kicad-cli`, which it previously was not.

- **`create_project` writes a conformant KiCad 10 `.kicad_pro`** (#220): the
  project file was a hand-rolled 122-byte stub containing only
  `board.filename` and a `sheets` entry with the literal id `"root"`, so
  KiCad regenerated defaults on open and discarded any intended
  configuration. A new writer (`python/utils/kicad_project.py`) emits the
  full structure KiCad 10 itself produces for a new project — captured from
  pcbnew's own `SETTINGS_MANAGER.SaveProject()` output (`meta.version 3`,
  all twelve sections, the stock Default net class) — with `sheets` carrying
  the real schematic root-sheet UUID. Verified against real KiCad 10:
  `SETTINGS_MANAGER.LoadProject` opens the generated file, and project ERC
  runs clean.

## [2.3.0] - 2026-07-03

The first tagged release. Highlights: both KiCad 10 schematic-corruption
mechanisms are fixed (incomplete instance blocks and minified single-line
writes — #256), the SWIG/IPC backend is pinned per loaded project so edits
can no longer be lost to silent backend switching (#223), saves refuse to
clobber external file edits (#244), and the entire cli-tool family works on
stock Windows installs where KiCad is not on PATH.

Behavior changes to note when upgrading from 2.2.3: `rotate_component`
treats `angle` as an absolute target (previously additive over IPC);
`save_project` can now return `success: false` with
`diskChangedExternally: true` instead of overwriting (pass `force: true`
for the old behavior); and a session loaded on SWIG stays on SWIG even when
the KiCad GUI connects later (reopen the project to adopt IPC).

### Tooling

- **TypeScript test scaffolding (Vitest)**: `npm run test:ts` now runs a real
  Vitest suite instead of the placeholder echo. Starter coverage lives in
  `tests-ts/` and exercises the pure-function modules `src/tools/registry.ts`
  (categories, direct vs. routed classification, search, and stats invariants)
  and `src/tools/tool-response.ts` (`formatKicadResult` success/error shaping).
  Use `npm run test:ts:watch` for the watch-mode REPL. The CI `typescript-tests`
  job now invokes the suite directly instead of swallowing failures.

- **Version sync**: `package.json` now reports `2.2.3`, matching the released
  version documented in this changelog and in `docs/ROADMAP.md`. Previously it
  was stuck at `2.1.0-alpha`.

### Bug Fixes

- **Placed symbols get complete KiCad 10 instance blocks — no more crash on
  drag/edit** (#256, first half): `create_component_instance` was rewritten
  into a full KiCad 10 instance writer. Components placed via
  `add_schematic_component` / `batch_add_components` now carry the real
  project name (from the `.kicad_pro`), the real root-sheet uuid path instead
  of `(path "/")`, per-pin `(pin "N" (uuid ...))` entries (also fixes #241 —
  ERC can bind wires to pins), and the complete field set in canonical order.
  Verified structurally identical to eeschema's own output by round-tripping
  through `kicad-cli sch upgrade`. Previously the incomplete blocks made
  KiCad crash when a placed symbol was dragged or edited.

- **Schematic writes emit KiCad's canonical multi-line format, never a
  minified single line** (#256, second half): every schematic write tool
  serialized through `sexpdata.dumps()`, which emits the whole file as one
  line — producing unreviewable diffs, whole-file churn against eeschema
  saves, and in the worst reports unrecoverable projects. A faithful port of
  KiCad's `Prettify()` (`python/utils/sexpr_format.py`) now formats all tool
  writes byte-identically to eeschema's "Save"; every write re-parses its own
  output and falls back to the exact compact form on any mismatch, so the
  formatter can never corrupt data. `scripts/kicad_sch_reformat.py` repairs
  files minified by older versions.

- **Dragging/rotating a symbol now carries coincident net labels with the
  moved pins**: labels sitting exactly on a moved pin were left behind and
  could silently re-net onto a neighbouring signal (invisible until the
  netlist diverged). `drag_wires` gains a third pass that relocates
  `label`/`global_label`/`hierarchical_label` with the same tolerance used
  for wire endpoints; move/rotate responses report `labelsMoved`.

- **Pin positions and wire-stub angles are correct for rotated+mirrored
  symbols**: `pin_world_xy` applied mirror before rotation, and the outward
  pin angle was hand-derived in a way that was 180° wrong for horizontal
  pins. Both are fixed and locked in by a netlist oracle that validates the
  full rotation × mirror matrix against real eeschema output.

- **KiCad 10 sheet-rename compatibility**: the sheet-rename path only matched
  the KiCad 7–9 file format ("Sheetname" property, tab indentation), so it
  was a silent no-op on KiCad 10 schematics; the matcher now accepts both
  formats. NC template phantom pins are also cleaned up.

- **KiCad 10 `.kicad_symdir` sharded symbol libraries are discovered**
  (Windows/Linux/macOS): symbol search and schematic placement now resolve
  libraries stored in KiCad 10's directory-sharded format, not just
  monolithic `.kicad_sym` files.

- **`kicad-cli` is resolved robustly instead of failing when not on PATH**:
  KiCad's Windows installer does not add its `bin` to PATH, so every
  cli-backed tool (exports, ERC/DRC, netlist, board views) failed with a bare
  "kicad-cli not found in PATH". A centralized resolver
  (`python/utils/kicad_cli.py`) now tries `$KICAD_CLI` (fails loudly if set
  but invalid), the running interpreter's directory, PATH, and known per-OS
  install locations — and failures list every location tried. The three
  drifted `_find_kicad_cli` copies are unified onto it.

- **7-Zip is resolved the same way, and the yaqwsx JLCPCB download works on a
  stock install**: the split-archive volume count is auto-detected (the
  hardcoded cap of 30 silently truncated newer archives), and the 7z CLI is
  found via `$SEVEN_ZIP`/PATH/known install dirs instead of PATH-only.

- **File-answerable reads fall back to SWIG when the live KiCad has no
  document open**: `get_board_info`/`get_component_properties` routed to the
  realtime IPC backend even when the GUI had nothing loaded, returning
  misleading "not found" results or a false-success zeroed payload with an
  embedded error. Such reads are now re-served from the on-disk board and
  tagged `_backend: "swig"` with an explanatory note; genuine misses are
  distinguished from the no-document case.

- **SWIG pcbnew is imported even when IPC connects at startup**: an
  IPC-connected session that later downgraded to SWIG (GUI closed or busy)
  hit "name 'pcbnew' is not defined", surfaced as a bogus "dehydrated SWIG
  proxy" error. pcbnew is now imported whenever it isn't explicitly disabled,
  and a missing pcbnew is fatal only when there is no working IPC backend.

- **IPC connect attempts are bounded** (default 5s, `KICAD_IPC_CONNECT_TIMEOUT`):
  kipy dials with no timeout, so a busy KiCad GUI (modal dialog, library
  reload) could hang connects for minutes; they now fail fast and fall back
  to SWIG. The underlying IPC socket is also closed explicitly on disconnect,
  stopping a file-descriptor leak in long-lived reconnecting sessions.

- **`save_project` no longer silently clobbers external file edits** (#244):
  the explicit save wrote `pcbnew.SaveBoard` unconditionally, so a direct edit
  to the `.kicad_pcb` made after the MCP loaded the board (e.g. a manual
  net-name patch after a Freerouting import) was destroyed without warning —
  and the dispatcher then re-recorded the disk signature, blessing the
  clobber. The explicit path now applies the same content-hash divergence
  check the auto-save path already had: a diverged file refuses the save with
  `diskChangedExternally: true` and instructions (reload via `open_project`,
  or pass `force=true` to overwrite). Saving to a different `filename` is an
  explicit destination choice and is never blocked. `close_project`'s
  save-before-close routes through the same guard.

- **Legacy `ComponentManager.add_component` no longer silently loses
  components via dynamic template injection** (#221, part B): when no placed
  `_TEMPLATE_*` donor existed, the legacy clone path used to call
  `DynamicSymbolLoader.load_symbol_dynamically`, which wrote a template
  instance into the _file_ mid-call and cloned onto a locally reloaded
  object — so callers following the normal add-then-save pattern saved
  their stale in-memory schematic, discarding the new component and
  leaving `_TEMPLATE_*` clutter behind. That branch is removed: template
  lookup is now read-only (`find_template`), a schematic without donors
  gets a clear error pointing at the production `add_schematic_component`
  path (which works on any file), and the fixture-based clone path is
  unchanged. `add_component` is deprecated for general use; the
  remove/update/get/search helpers are unaffected.

- **Pin locations respect the owning unit of multi-unit symbols** (#239):
  `get_schematic_pin_locations` / `get_pin_location` located every pin against
  whichever placed `(symbol)` instance appeared first in file order, so for a
  multi-unit part (e.g. a dual op-amp placed as separate units at different
  positions) all pins collapsed onto that one unit's coordinates. Pins are now
  tagged with their owning unit while parsing `lib_symbols` (the
  `<name>_<unit>_<body>` sub-symbol), and each pin is located against the placed
  instance carrying the matching `(unit N)` — with rotation/mirror read from that
  same instance. Single-unit parts are unaffected (they fall back to the first
  instance as before).

- **Fallback schematic writer emits the KiCad 10 header** (#221, partial): the
  template-missing fallback in `create_schematic` and `create_project` wrote the
  stale KiCad 9 header `(version 20250114) (generator "KiCAD-MCP-Server")`. It
  now writes `(version 20260306) (generator "eeschema") (generator_version "10.0")`,
  matching what eeschema writes for a new file. This covers only the
  fallback path; the main templates (which still carry the KiCad 9 version and
  the `_TEMPLATE_*` clone-source instances used by `add_schematic_component`)
  are tracked separately because rewriting them touches the component-cloning
  system.

- **`create_project` returns paths with a single separator** (#224): the
  returned `path`/`boardPath`/`schematicPath` were built with `os.path.join`,
  which on Windows mixed separators when the caller passed a forward-slash path
  (e.g. `C:/.../EspDinIoT\EspDinIoT.kicad_pro`). The reported paths are now
  normalized to forward slashes; the on-disk writes still use OS-native paths.

- **`create_schematic` accepts a full `.kicad_sch` path in `path`** (#242):
  passing a complete file path (e.g. `path="/foo/bar/V4.kicad_sch"`) previously
  treated it as a directory and appended the name again, producing
  `/foo/bar/V4.kicad_sch/V4.kicad_sch` and failing with "No such file or
  directory". The path is now used as-is when it already ends in `.kicad_sch`,
  in both `SchematicManager.create_schematic` and the `_handle_create_schematic`
  save step; passing a directory still works as before.

- **Backend is now pinned per loaded project (SWIG vs IPC)** (#223): commands
  on a single loaded project previously ran on whichever backend happened to
  be reachable per call — `create_project`/`open_project`/`add_layer` on SWIG
  while `save_project` silently upgraded to IPC, saving the live GUI's (stale)
  board and losing the SWIG-side edits. Now `open_project` pins the session to
  IPC only when the GUI provably has the same `.kicad_pcb` open; otherwise the
  whole lifecycle (including `save_project`) stays on SWIG, with a
  `_backend_note` on responses explaining why IPC wasn't used. IPC-pinned
  sessions fall back to SWIG (reloading from disk) if the GUI connection
  drops. `get_backend_state` gains `sessionBackend`/`sessionBoardPath`, and
  its `backend` field reflects the session pin while a project is loaded.

- **`rotate_component` now treats `angle` as an absolute target rotation**,
  matching its schema description. Previously the IPC backend added the
  supplied angle to the current rotation, so two consecutive
  `rotate_component(angle=90)` calls would rotate the part to 180° instead
  of leaving it at 90°. Workflows that relied on the additive behavior will
  need to be updated.

- **Project-scope `sym-lib-table` is now visible to symbol-discovery tools**:
  `search_symbols`, `list_symbol_libraries`, `list_library_symbols`, and
  `get_symbol_info` previously only consulted the global `sym-lib-table`. A
  library registered with project scope (i.e. an entry in
  `<project>/sym-lib-table`) was therefore invisible — even right after
  `open_project` succeeded — making `add_schematic_component` the only tool
  that could see it. Two changes:
  1. `open_project` and `create_project` now rebuild the
     `SymbolLibraryManager` against the project directory so subsequent
     search/list/info calls see project-scope libraries automatically.
  2. The four discovery tools also accept an optional `projectPath`
     parameter (a project directory, `.kicad_pro`, `.kicad_pcb`, or
     `.kicad_sch` path) for stateless callers, so project libraries can be
     resolved without first calling `open_project`.

- **IPC backend runtime reconnect**: MCP no longer stays on SWIG for the
  entire process when it starts before KiCAD. IPC-capable board tools now retry
  the IPC connection when KiCAD is running, refresh the live board API when a
  board becomes available, and report `_backend: "ipc"` when they actually use
  the IPC path. `check_kicad_ui`, `launch_kicad_ui`, and `get_backend_info`
  now include live backend status instead of only reflecting startup state.

- **Windows KiCAD Python discovery**: Windows startup now scans per-user KiCAD
  installs under `%LOCALAPPDATA%\Programs\KiCad` in addition to machine-wide
  installs under `C:\Program Files\KiCad` and `C:\Program Files (x86)\KiCad`,
  so user-scope installs no longer require a manual `KICAD_PYTHON` override.

- **IPC board size on KiCAD 10**: `get_board_info` now handles KiCAD 10 IPC
  `Box2` objects that expose `pos` / `size` instead of `min` / `max`, avoiding
  a zero-size board result with an attribute error.

- **Schematic symbol lookup**: `get_schematic_component`,
  `edit_schematic_component`, `set_schematic_component_property`,
  `remove_schematic_component_property`, and `delete_schematic_component`
  no longer fail with `Component '<ref>' not found in schematic` when the
  placed symbol uses KiCad's rescued / locally-customised serialisation
  form `(symbol (lib_name "...") (lib_id "...") ...)`. The block-matching
  regex now accepts any opening paren after `(symbol`, and the
  parent-position lookup uses the first `(at ...)` inside the symbol
  block, so newly-added properties anchor to the symbol origin instead of
  silently falling back to `(0, 0)`. Added 7 regression tests reproducing
  the failure on a real-world user schematic.

### New MCP Tools

- `suggest_placement` — Connectivity-driven footprint placement optimizer for
  the PCB: clusters components by netlist affinity, legalizes overlaps, and
  proposes (or with `apply: true`, applies) positions/rotations that shorten
  the ratsnest. Dry-run by default — it never mutates the board unless asked;
  deterministic, so the preview matches the applied result. Reports
  half-perimeter wirelength before/after.

- `suggest_schematic_declutter` — Re-orients overlapping net/global labels in
  a schematic for readability, holding every label anchor fixed so
  connectivity cannot change. Dry-run by default, like `suggest_placement`.

- `close_project` (#225) — Symmetric counterpart to `open_project` /
  `create_project`. Optionally saves the board (`save`, default `true`), then
  drops the in-memory board (SWIG + IPC) and clears all per-project session
  state (session-backend pin, disk signature, project paths). Lets an agent
  hand control back so the user — or the agent itself — can edit project files
  directly without a later MCP save clobbering those changes, which previously
  required manual open/close choreography. If `save=true` and the save fails,
  the close is refused so work is never silently lost; if `save=false` on a
  board with unsaved changes, the close proceeds with a warning.

- `add_gnd_stitching_vias` — Drop GND stitching vias across the board with
  collision checking against every non-GND segment, via, and pad on every
  copper layer. PTH vias penetrate the full stackup, so an F.Cu-only check
  (the most common shortcut) silently creates shorts on inner / B.Cu
  copper — this implementation explicitly walks all layers.

  Combines three placement strategies, freely composable:
  - `grid` — regular grid across the board interior.
  - `around_refs` — densify around named footprints (good for tucking
    extra ground under MCUs, switching regulators, or RF parts).
  - `in_zones` — restrict candidates to points inside the filled
    polygons of GND copper zones, so each new via actually stitches
    real ground polygons together rather than floating on silkscreen.

  Also supports per-via geometry control (`viaSize`, `viaDrill`,
  `clearance`, `edgeMargin`), an `maxVias` cap for incremental work,
  auto-detection of the GND net (tries `GND` / `GROUND` / `VSS` /
  `/GND`), and a `dryRun` mode that returns the placements that
  _would_ be made without modifying the board — useful for previewing
  before committing.

  Returns `{ placed: [{x, y, unit}, ...], summary: {placed_count, candidates_evaluated, skipped_by_zone_membership, skipped_by_collision, ...} }`.

  Approach ported from
  [morningfire-pcb-automation](https://github.com/NiNjA-CodE/morningfire-pcb-automation)
  (`scripts/ground/add_gnd_vias.py`). The original parses the PCB
  text with regex and writes new vias by string concatenation; this
  port reads obstacles via the pcbnew API so it handles rotated
  footprints correctly, integrates with the in-memory board (two
  sequential calls see each other's placements), picks up net codes
  from the live board, and adds the `in_zones` strategy + the
  `maxVias` cap + dry-run.

- `check_courtyard_overlaps` — Detect courtyard overlaps between footprints
  and (optionally) flag courtyards that extend past the board outline.
  Returns overlap pairs with intersection extents (mm), per-component
  boundary violations, and a placement summary. Accepts a `positions` dict
  of hypothetical placements (with optional rotation) so an AI agent can
  validate a proposed `move_component` / `place_component` before
  committing it — closing the feedback loop that previously required
  writing the move, running DRC, parsing violations, and reverting.

  Approach ported from
  [morningfire-pcb-automation](https://github.com/NiNjA-CodE/morningfire-pcb-automation)
  (`scripts/placement/check_overlaps.py`). The original uses a static
  per-footprint-type courtyard lookup table; this implementation reads
  the real courtyard polygons (or pad bounding box fallback) from the
  loaded board for accuracy on custom and rotated footprints, and adds
  virtual placement + clearance margin support.

- `query_zones` — Query copper zones (filled pours) on the board with optional
  filters by net, layer, or bounding box. Returns one entry per zone with its
  net, layers, priority, fill state, min thickness, bounding box, and filled
  area. Complements `query_traces`, which only reports tracks/vias and silently
  omits power-plane and GND pours — making layer-usage audits incomplete on any
  board that uses copper zones.

- `set_schematic_component_property` — Add or update a single custom property
  (BOM / sourcing field) on a placed schematic symbol. Convenience wrapper
  around `edit_schematic_component` for the common case of attaching one MPN /
  Manufacturer / DigiKey_PN / LCSC / JLCPCB_PN / Voltage / Tolerance /
  Dielectric value at a time. Newly created properties default to hidden so
  they do not clutter the schematic canvas.

- `remove_schematic_component_property` — Delete a custom property from a
  placed schematic symbol. The four built-in fields (Reference, Value,
  Footprint, Datasheet) are protected and cannot be removed; clear them by
  setting their value to `""` via `edit_schematic_component` instead.

### Tool Enhancements

- `autoroute`: best-of-N support. New optional parameters `attempts`,
  `targetNets`, and `passSchedule`. When `attempts > 1`, Freerouting is
  invoked multiple times with varied `--max-passes` values, each result
  is scored by `(nets_routed * 1000) + segments` plus a 50,000-point
  bonus when every `targetNets` entry is routed, and the winning SES is
  imported into the board. Single-attempt behaviour is unchanged when
  `attempts` is omitted, so existing callers don't need updates.

  Motivation: on dense boards a single Freerouting run routinely leaves
  1–7 nets unrouted. Cycling through a few `-mp` values typically drives
  the unrouted count to zero. Empirically, 3 attempts is usually enough
  for 4-layer designs; 5–8 for stubborn cases.

  The scoring approach and the default `passSchedule` are ported from
  [morningfire-pcb-automation](https://github.com/NiNjA-CodE/morningfire-pcb-automation)
  (`scripts/routing/freeroute_runner.py`). The MCP version adds:
  cleaner per-attempt result reporting, automatic single-thread
  optimisation (`-mt 1`) during scored attempts so the multi-threaded
  optimiser's known clearance-violation bug doesn't distort the
  comparison, and graceful degradation when one attempt errors out
  (the run continues and the best of the remainder wins).

- `edit_schematic_component`: extended with two new optional parameters that
  promote arbitrary custom properties to first-class citizens:
  - **`properties`** — map of property name to either a string value or a full
    spec object `{ value, x?, y?, angle?, hide?, fontSize? }`. Adds the
    property if it does not yet exist on the symbol, otherwise updates the
    existing value (and optionally its label position / visibility). Lets a
    single tool call attach an entire BOM / sourcing payload to a component:
    `properties: { MPN: "RC0603FR-0710KL", Manufacturer: "Yageo", Tolerance: "1%" }`.
  - **`removeProperties`** — list of custom property names to delete in the
    same call.
  - String values written through any of the property paths are now properly
    backslash-escaped so descriptions containing `"` or `\` no longer
    corrupt the .kicad_sch file.

- `get_schematic_component`: clarified description — it already returns every
  field on the symbol (built-in + custom). The tool description now spells
  this out explicitly so agents know they can use it to inspect MPN,
  Manufacturer, Distributor PN and other BOM fields without a separate call.

- `query_traces`: added to the IPC-capable board command path so trace reads
  can use live KiCAD board data when IPC is connected.

### New MCP Prompt

- `component_sourcing_properties` — Guides the LLM through attaching BOM and
  sourcing metadata (MPN, Manufacturer, distributor part numbers, parametric
  fields like Voltage / Tolerance / Dielectric) to schematic components. Lists
  the conventional property names recognised by downstream BOM tooling and the
  recommended call sequence (`list_schematic_components` →
  `get_schematic_component` → `set_schematic_component_property` /
  `edit_schematic_component`).

### Tests

- `tests/test_schematic_component_properties.py`: 32 new tests covering custom
  property add / update / remove (single + batched), full spec dicts, position
  defaults, `(hide yes)` defaulting, protected built-in field rejection,
  no-op removal, special-character escaping, UUID preservation, and the two
  new convenience tools.

- `tests/test_backend_metadata.py`: regression coverage for backend metadata,
  runtime IPC reconnect after KiCAD starts, IPC-backed `query_traces`, and
  KiCAD 10 IPC `Box2` board-size compatibility.

### Removed

- `add_schematic_junction` MCP tool has been removed. Junctions are now
  inserted and removed automatically via `WireManager.sync_junctions` whenever
  wires are added, deleted, or moved.
- Junction placement is pin-aware: `sync_junctions` consults component pin
  positions so that T-junctions at component pins are correctly recognised.

---

## [2.2.3] - 2026-03-11

### Merged: PR #57 (Kletternaut/demo/rpiCSI-videotest → main)

This release incorporates 28 commits developed and live-tested during a full
Raspberry Pi CSI adapter PCB design session. All tools listed below were validated
end-to-end using Claude Desktop + KiCAD 9 on Windows.

### New MCP Tools

- `connect_passthrough` — Schematic-only tool that wires all pins of one connector
  directly to the matching pins of another (e.g. J1 pin N → J2 pin N). Creates nets
  named with a configurable prefix (`netPrefix`). Designed for FFC/ribbon cable
  passthrough adapters. **Schematic only — do not call for PCB routing.**

- `sync_schematic_to_board` — Imports all net/pad assignments from the schematic
  into the open PCB file. Required after `connect_passthrough` before routing can
  start. Returns `pads_assigned` count for verification.

- `snapshot_project` — Saves a named checkpoint of the entire project folder into a
  `snapshots/` subdirectory inside the project. Allows resuming from a known-good
  state without redoing earlier steps. Accepts `step`, `label`, and optional `prompt`
  parameters.

- `run_erc` — Runs KiCAD's Electrical Rules Check on the schematic and returns
  violations as structured JSON.

- `import_svg_logo` — Converts an SVG file to PCB silkscreen polygons and places
  them on a specified layer.

### Bug Fixes

- `route_pad_to_pad`: **Critical fix for B.Cu footprints in KiCAD 9.** `pad.GetLayerName()`
  always returned `F.Cu` for SMD pads on flipped footprints (KiCAD 9 SWIG bug).
  Fix: use `footprint.GetLayer()` instead, which correctly reflects the placed layer
  after `Flip()`. Without this fix, no vias were inserted for back-to-back connectors.

- `route_pad_to_pad`: Via was placed at the geometric midpoint between the two pads.
  For back-to-back mirrored connectors (J1 F.Cu / J2 B.Cu) this caused all 15 vias
  to stack at the same X coordinate (board center). Fix: via is now placed at the
  X coordinate of the start pad (`via_x = start_pos.x`), producing 15 parallel
  vertical traces.

- `place_component` (B.Cu footprints): `Flip()` was called before `board.Add()`,
  causing KiCAD 9 to hang for ~30 seconds. Fix: `board.Add()` first, then `Flip()`.

- `add_board_outline`: Three separate bugs fixed — incorrect cornerRadius fallback,
  wrong top-left origin default, and broken arc delegation for IPC rounded rectangles.

- `snapshot_project`: Snapshots were saved one level above the project directory,
  cluttering the parent folder. Fix: snapshots now go into `<project>/snapshots/`.

- MCP server log timestamp was always UTC/ISO. Fix: now uses local system time.

- `search_tools` (router pattern): direct tools like `snapshot_project` were invisible
  to the router. Fix: direct tool names added to the router's known-tool list.

### Developer Mode (`KICAD_MCP_DEV=1`)

Set the environment variable `KICAD_MCP_DEV=1` in your Claude Desktop config to
enable developer features:

```json
"env": {
  "KICAD_MCP_DEV": "1"
}
```

**What it does:**

- `export_gerber` automatically copies the current MCP session log into the project's
  `logs/` subdirectory as `mcp_log_<timestamp>.txt`.
- `snapshot_project` copies the MCP session log into `logs/` at every checkpoint as
  `mcp_log_step<N>_<timestamp>.txt`.
- If a `prompt` parameter is passed to `snapshot_project`, it is saved as
  `PROMPT_step<N>_<timestamp>.md` alongside the log.

**Purpose:** Makes it easy to include the full tool call history when filing a bug
report or GitHub issue — just attach the log file from the project's `logs/` folder.

> ⚠️ **Privacy warning:** The MCP session log contains the **complete conversation
> history** between Claude and the MCP server, including all tool parameters and
> responses. When sharing a project directory (e.g. as a ZIP attachment in a GitHub
> issue), **review or delete the `logs/` folder first** to avoid accidentally
> disclosing sensitive file paths, component names, or design details.

### Snapshot Logging (always active)

Regardless of dev mode, `snapshot_project` now always saves a copy of the current
MCP session log into `<project>/logs/` at each checkpoint. This means every project
automatically retains a traceable record of which tools were called and in what order.

> ⚠️ **Same privacy note applies:** the `logs/` directory inside your project folder
> contains tool call history. Do not share it publicly without reviewing its contents.

---

## [2.2.2-alpha] - 2026-03-01

### New MCP Tools

- `route_pad_to_pad` – Convenience wrapper around `route_trace` that looks up pad positions
  automatically. Accepts `fromRef`/`fromPad`/`toRef`/`toPad` instead of raw XY coordinates.
  Auto-detects net from pad assignment (overridable via `net` param). Saves ~2 tool calls per
  connection (~64 calls for a full TMC2209 board compared to the 3-step get_pad_position flow).
  Live tested: ESP32 ↔ TMC2209 STEP/DIR traces routed without prior coordinate lookup. ✅

- `copy_routing_pattern` – Now registered as MCP tool in TypeScript layer (`routing.ts`).
  Was previously implemented in Python but missing from the MCP tool registry.
  Parameters: `sourceRefs`, `targetRefs`, `includeVias?`, `traceWidth?`.

### Bug Fixes

- `add_schematic_component` / `DynamicSymbolLoader`: ignored project-local `sym-lib-table`.
  `find_library_file()` only searched global KiCAD install directories, causing "library not
  found" errors for any symbol in a project-local `.kicad_sym` file. Fix: added `project_path`
  parameter; reads project `sym-lib-table` first via new `_resolve_library_from_table()` helper
  before falling back to global dirs. `project_path` is auto-derived from the schematic path.

- `place_component`: ignored project-local `fp-lib-table`. `FootprintLibraryManager` was
  initialised once at server start without a project path, so self-created `.kicad_mod`
  footprints were never found. Fix: new `boardPath` parameter in TypeScript + Python;
  `_handle_place_component` wrapper recreates `FootprintLibraryManager(project_path=…)` whenever
  the active project changes (cached to avoid redundant recreation).

- `copy_routing_pattern`: copied 0 traces when pads had no net assignments. The filter
  `track.GetNetname() in source_nets` always returned empty when pads were placed without net
  assignment. Fix: geometric fallback using bounding box of source footprint pads ±5mm
  tolerance. Response includes `filterMethod` field indicating which mode was used
  (`"net-based"` or `"geometric (pads have no nets)"`).

- `template_with_symbols.kicad_sch`, `template_with_symbols_expanded.kicad_sch`: restored
  format version `20250114` (KiCAD 9) after upstream commit `2b38796` accidentally downgraded
  both files to `20240101`. KiCAD 9 rejects schematics with outdated version numbers.

- **CRITICAL: `template_with_symbols_expanded.kicad_sch`**: removed 7 invalid `;;` comment
  lines introduced by upstream commit `b98c94b`. KiCAD's S-expression parser does not support
  any comment syntax — it expects every non-empty, non-whitespace line to start with `(`.
  The comments (`;; PASSIVES`, `;; SEMICONDUCTORS`, `;; INTEGRATED CIRCUITS`, `;; CONNECTORS`,
  `;; POWER/REGULATORS`, `;; MISC`, `;; TEMPLATE INSTANCES (...)`) caused KiCAD 9 to reject
  every schematic created from this template with a hard parse error:

  > `Expecting '(' in <file>.kicad_sch, line 8, offset 5`
  > **Action required for existing projects:** delete every line beginning with `;;` from any
  > `.kicad_sch` file created between upstream commit `b98c94b` and this fix.

- `add_schematic_component` / `inject_symbol_into_schematic`: symbol definition in
  `lib_symbols` was never refreshed after editing via `create_symbol` / `edit_symbol`.
  If the symbol was already present in the schematic's embedded `lib_symbols` section,
  the function returned immediately — `delete + re-add` still pulled in the stale cached
  definition. Fix: always read the current definition from the `.kicad_sym` file; if a
  stale entry exists in `lib_symbols`, remove it first, then inject the fresh one.
  Verified live. ✅

- `template_with_symbols_expanded.kicad_sch`: removed 13 legacy `_TEMPLATE_*` offscreen
  instances (`_TEMPLATE_R`, `_TEMPLATE_C`, `_TEMPLATE_U`, etc.) that were placed at
  `x=-100` as clone-sources for the old `ComponentManager` approach. `DynamicSymbolLoader`
  (the current implementation) injects symbols directly and never needs these placeholders.
  They appeared as dangling reference designators in KiCAD's component navigator and in
  the schematic canvas when zoomed far out.

### Maintenance

- `.gitignore`: added `*.kicad_pcb.bak`, `*.kicad_pro.bak` alongside existing `-bak` variants;
  consolidated personal/local files under `myContribution/`.

---

## [2.2.1-alpha] - 2026-02-28

### New MCP Tools

- `edit_schematic_component` – Update properties of a placed symbol in-place (footprint,
  value, reference rename). More efficient than delete + re-add: preserves position and UUID.

### Bug Fixes

- `add_schematic_component`: `footprint` parameter was accepted but silently ignored – the
  value was never passed through to `DynamicSymbolLoader.add_component()` /
  `create_component_instance()`. All newly placed symbols always had an empty Footprint
  field. Fix: added `footprint: str = ""` to both functions and threaded it through every
  call site including the TypeScript tool schema.

- `delete_schematic_component`: only deleted the first matching instance when duplicate
  references existed (e.g. after an aborted add attempt). Root cause: loop used `break`
  after the first match. Fix: collect all matching blocks first, then delete them all back-
  to-front (to preserve line indices). Response now includes `deleted_count`.

- `templates/*.kicad_sch`, `project.py`, `schematic.py`: Update KiCAD schematic format
  version from `20230121` (KiCAD 7) to `20250114` (KiCAD 9). The MCP server targets
  KiCAD 9 exclusively (`pcbnew.pyd` compiled for KiCAD 9.0, Python 3.11.5) – generating
  files in an outdated format caused a spurious "This file was created with an older
  KiCAD version" warning on every newly created schematic.

- `template_with_symbols_expanded.kicad_sch`: Remove 13 corrupt `_TEMPLATE_*` placed-symbol
  blocks with `(lib_id -100)` – an integer caused by old sexpdata serializer (same bug
  PR #40 fixed for the add path). KiCAD crashed with a null-pointer when selecting these
  symbols. They appeared as grey `_TEMPLATE_R?`, `_TEMPLATE_U_REG?` etc. labels far
  outside the sheet boundary (~5000mm off-sheet).

  **Discovered via:** live testing on a real JLCPCB/KiCAD 9 project.
  **Affected users:** schematics created from this template before this fix contain the
  same corrupt blocks – remove all `(symbol (lib_id -100) ...)` blocks whose Reference
  starts with `_TEMPLATE_`.

---

---

## [2.2.0-alpha] - 2026-02-27

### New MCP Tools (TypeScript layer – previously Python-only)

**Routing tools:**

- `delete_trace` - Delete traces by UUID, position or net name
- `query_traces` - Query/filter traces on the board
- `get_nets_list` - List all nets with net code and class
- `modify_trace` - Modify trace width or layer
- `create_netclass` - Create or update a net class
- `route_differential_pair` - Route a differential pair between two points
- `refill_zones` - Refill all copper zones ⚠️ SWIG segfault risk, prefer IPC/UI

**Component tools:**

- `get_component_pads` - Get all pad data for a component
- `get_component_list` - List all components on the board
- `get_pad_position` - Get absolute position of a specific pad
- `place_component_array` - Place components in a grid array
- `align_components` - Align components along an axis
- `duplicate_component` - Duplicate a component with offset

### Bug Fixes

- `routing.py`: Fix SwigPyObject UUID comparison (`str()` → `m_Uuid.AsString()`)
- `routing.py`: Fix SWIG iterator invalidation after `board.Remove()` by snapshotting `list(board.Tracks())`
- `routing.py`: Add `board.SetModified()` + `track = None` after `Remove()` to prevent dangling SWIG pointer crashes
- `routing.py`: Per-track `try/except` in `query_traces()` to skip invalid objects after bulk delete
- `routing.py`: Add missing return statement (mypy)
- `library.py`: Fix `search_footprints` parameter mapping (`search_term` → `pattern`)
- `library.py`: Fix field access (`fp.name` → `fp.full_name`)
- `library.py`: Accept both `pattern` and `search_term` parameter names
- `library.py`: Fix loop variable shadowing `Path` object (mypy)
- `design_rules.py`: Add type annotation for `violation_counts` (mypy)

### New MCP Tools (cont.)

**Datasheet tools:**

- `get_datasheet_url` - Return LCSC datasheet PDF URL and product page URL for a given
  LCSC number (e.g. `C179739` → `https://www.lcsc.com/datasheet/C179739.pdf`).
  No API key required – URL is constructed directly from the LCSC number.
- `enrich_datasheets` - Scan a `.kicad_sch` file and write LCSC datasheet URLs into
  every symbol that has an `LCSC` property but an empty `Datasheet` field. After
  enrichment the URL appears natively in KiCAD's symbol properties, footprint browser
  and any other tool that reads the standard KiCAD `Datasheet` field.
  Supports `dry_run=true` for preview without writing.
  Implementation: `python/commands/datasheet_manager.py` (text-based, no `skip` writes)

**Schematic tools:**

- `delete_schematic_component` - Remove a placed symbol from a `.kicad_sch` file by
  reference designator (e.g. `R1`, `U3`).

### Bug Fixes (cont.)

- `schematic.ts` / `kicad_interface.py`: Fix missing `delete_schematic_component` MCP tool.

  **Root cause (two separate issues):**
  1. No MCP tool named `delete_schematic_component` existed. Claude had no way to call
     it, so any "delete schematic component" request fell through to the PCB-only
     `delete_component` tool, which searches `pcbnew.BOARD` and always returned
     "Component not found" for schematic symbols.
  2. `component_schematic.py::remove_component()` still used `skip` for writes.
     PR #40 rewrote `DynamicSymbolLoader` (add path) to avoid `skip`-induced schematic
     corruption, but `remove_component` (delete path) was not touched by that PR.

  **Fix:**
  - Added `delete_schematic_component` to the TypeScript tool layer (`schematic.ts`)
    with clear docstring distinguishing it from the PCB `delete_component`.
  - Implemented `_handle_delete_schematic_component` in `kicad_interface.py` using
    direct text manipulation (parenthesis-depth tracking, same approach as PR #40).
    Does not call `component_schematic.py::remove_component()` at all.
  - Error message explicitly guides the user when the wrong tool is used:
    _"note: this tool removes schematic symbols, use delete_component for PCB footprints"_

### Additional Bug Fixes

- `connection_schematic.py` / `kicad_interface.py`: Fix `generate_netlist` missing
  `schematic_path` parameter – without it `get_net_connections` always fell back to
  proximity matching which only returns one connection per component (first wire hit,
  then `break`). PinLocator was never invoked. Fix: added `schematic_path: Optional[Path]`
  to `generate_netlist` signature and threaded it through to `get_net_connections`,
  and updated `_handle_generate_netlist` in `kicad_interface.py` to pass `schematic_path`.
- `server.ts`: Fix KiCAD bundled Python (3.11.5) not being selected on Windows – the
  detection condition `process.env.PYTHONPATH?.includes("KiCad")` was fragile and failed
  in some environments, causing System Python 3.12 to be used instead. Since `pcbnew.pyd`
  is compiled for KiCAD's Python 3.11.5, this resulted in `No module named 'pcbnew'`.
  Fix: removed the condition, KiCAD bundled Python is now always preferred on Windows
  when it exists at `C:\Program Files\KiCad\9.0\bin\python.exe`.
  Also added `KICAD_PYTHON` to `claude_desktop_config.json` as explicit override.
- `pin_locator.py`: Fix `generate_netlist` timeout – `get_pin_location` and
  `get_all_symbol_pins` called `Schematic(schematic_path)` on every single pin lookup,
  causing O(nets × components × pins) schematic file loads (e.g. 400+ loads for a
  medium schematic). Fix: added `_schematic_cache` dict to `PinLocator.__init__`,
  schematic is now loaded once per path and reused.

---

## [2.1.0-alpha] - 2026-01-10

### Phase 1: Intelligent Schematic Wiring System - Core Infrastructure

**Major Features:**

- Automatic pin location discovery with rotation support
- Smart wire routing (direct, orthogonal horizontal/vertical)
- Net label management (local, global, hierarchical)
- S-expression-based wire creation
- Professional right-angle routing

**New Components:**

- `python/commands/wire_manager.py` - S-expression wire creation engine
- `python/commands/pin_locator.py` - Intelligent pin discovery with rotation
- Updated `python/commands/connection_schematic.py` - High-level connection API
- `docs/SCHEMATIC_WIRING_PLAN.md` - Implementation roadmap

**MCP Tools Enhanced:**

- `add_schematic_wire` - Create wires with stroke customization
- `add_schematic_connection` - Auto-connect pins with routing options (NEW)
- `add_schematic_net_label` - Add labels with type and orientation control (NEW)
- `connect_to_net` - Connect pins to named nets (ENHANCED)

**Technical Implementation:**

- Rotation transformation matrix for pin coordinates
- S-expression injection for guaranteed format compliance
- Pin definition caching for performance
- Orthogonal path generation for professional schematics

**Testing:**

- End-to-end integration test: 100% passing
- MCP handler integration test: 100% passing
- Pin discovery with rotation: Verified working
- KiCad-skip verification: All wires/labels correctly formed

---

### Phase 2: Power Nets & Wire Connectivity - COMPLETE

**Major Features:**

- Power symbol support (VCC, GND, +3V3, +5V, etc.) via dynamic loading
- Wire graph analysis for net connectivity tracking
- Geometric wire tracing with tolerance-based point matching
- Accurate netlist generation with component/pin connections
- Critical template mapping bug fixes

**Updates:**

- `connect_to_net()` - Migrated to WireManager + PinLocator
- `get_net_connections()` - Complete rewrite with geometric wire tracing
- `generate_netlist()` - Now uses wire graph analysis for connectivity
- `get_or_create_template()` - Fixed special character handling, auto-reload after dynamic loading
- `add_component()` - Fixed template lookup with symbol iteration

**Bug Fixes:**

- CRITICAL: Template mapping after dynamic symbol loading
- Special character handling in symbol names (+ prefix in +3V3, +5V)
- Schematic reload synchronization after S-expression injection
- Multi-format template reference detection

**Wire Graph Analysis Algorithm:**

1. Find all labels matching target net name
2. Trace wires connected to label positions (point coincidence)
3. Collect all wire endpoints and polyline segments
4. Match component pins at wire connection points using PinLocator
5. Return accurate component/pin connection pairs

**Technical Implementation:**

- Tolerance-based point matching (0.5mm for grid alignment)
- Multi-segment wire (polyline) support
- Rotation-aware pin location matching via PinLocator
- Fallback proximity detection (10mm threshold)
- Template existence checking via symbol iteration (handles special characters)

**Testing:**

- Power symbols: 4/4 loaded (VCC, GND, +3V3, +5V)
- Components: 4/4 placed
- Connections: 8/8 created successfully
- Net connectivity: 100% accurate (VCC: 2, GND: 4, +3V3: 1, +5V: 1)
- Netlist generation: 4 nets with accurate connections
- Comprehensive integration test: 100% PASSING

**Commits:**

- `c67f400` - Updated connect_to_net to use WireManager
- `b77f008` - Fixed template mapping bug (critical)
- `a5a542b` - Implemented wire graph analysis

**Addresses:**

- Issue #26 - Schematic workflow wiring functionality (Phase 2)

---

### Phase 2: JLCPCB Integration Complete

**Major Features:**

- ✅ Complete JLCPCB parts integration via JLCSearch public API
- ✅ Access to ~100k JLCPCB parts catalog
- ✅ Real-time stock and pricing data
- ✅ Parametric component search
- ✅ Cost optimization (Basic vs Extended library)
- ✅ KiCad footprint mapping
- ✅ Alternative part suggestions

**New Components:**

- `python/commands/jlcsearch.py` - JLCSearch API client (no auth required)
- `python/commands/jlcpcb_parts.py` - Enhanced with `import_jlcsearch_parts()`
- `docs/JLCPCB_INTEGRATION.md` - Comprehensive integration guide

**MCP Tools Available:**

- `download_jlcpcb_database` - Download full parts catalog
- `search_jlcpcb_parts` - Parametric search with filters
- `get_jlcpcb_part` - Part details + footprint suggestions
- `get_jlcpcb_database_stats` - Database statistics
- `suggest_jlcpcb_alternatives` - Find similar/cheaper parts

**Technical Improvements:**

- SQLite database with full-text search (FTS5)
- Package-to-footprint mapping for standard SMD packages
- Price comparison and cost optimization algorithms
- HMAC-SHA256 authentication support (for official JLCPCB API)

**Testing:**

- All integration tests passing
- Database operations validated
- Live API connectivity confirmed
- End-to-end MCP tool testing complete

**Documentation:**

- Complete API reference with examples
- Package mapping tables (0402, 0603, 0805, SOT-23, etc.)
- Best practices guide
- Troubleshooting section

---

## [2.1.0-alpha] - 2025-11-30

### Phase 1: Schematic Workflow Fix

**Critical Bug Fix:**

- ✅ Fixed completely broken schematic workflow (Issue #26)
- Created template-based symbol cloning approach
- All schematic tests now passing

**Root Cause:**

- kicad-skip library limitation: cannot create symbols from scratch, only clone existing ones

**Solution:**

- Template schematic with cloneable R, C, LED symbols
- Updated `create_project` to create both PCB and schematic
- Rewrote `add_schematic_component` to use `clone()` API
- Proper UUID generation and position setting

**Files Modified:**

- `python/commands/project.py` - Now creates schematic files
- `python/commands/schematic.py` - Uses template approach
- `python/commands/component_schematic.py` - Complete rewrite

**Files Created:**

- `python/templates/template_with_symbols.kicad_sch`
- `python/templates/empty.kicad_sch`
- `docs/SCHEMATIC_WORKFLOW_FIX.md`

**Testing:**

- Created comprehensive test suite
- All 7 tests passing
- KiCad CLI validation successful

---

## [2.0.0-alpha] - 2025-11-05

### Router Pattern & Tool Organization

**Major Architecture Change:**

- Implemented tool router pattern (70% context reduction)
- 12 direct tools, 47 routed tools in 7 categories
- Smart tool discovery system

**New Router Tools:**

- `list_tool_categories` - Browse available categories
- `get_category_tools` - View tools in category
- `search_tools` - Find tools by keyword
- `execute_tool` - Run any routed tool

**Benefits:**

- Dramatically reduced AI context usage
- Maintained full functionality (64 tools)
- Improved tool discoverability
- Better organization for users

---

## [2.0.0-alpha] - 2025-11-01

### IPC Backend Integration

**Experimental Feature:**

- KiCad 9.0 IPC API integration for real-time UI sync
- Changes appear immediately in KiCad (no manual reload)
- Hybrid backend: IPC + SWIG fallback
- 20+ commands with IPC support

**Implementation:**

- Routing operations (interactive push-and-shove)
- Component placement and modification
- Zone operations and fills
- DRC and verification

**Status:**

- Under active development
- Enable via KiCad: Preferences > Plugins > Enable IPC API Server
- Automatic fallback to SWIG when IPC unavailable

---

## [2.0.0-alpha] - 2025-10-26

### Initial JLCPCB Integration (Local Libraries)

**Features:**

- Local JLCPCB symbol library search
- Integration with KiCad Plugin and Content Manager
- Search by LCSC part number, manufacturer, description

**Credit:**

- Contributed by [@l3wi](https://github.com/l3wi)

**Components:**

- `python/commands/symbol_library.py`
- Basic library search functionality

---

## [1.0.0] - 2025-10-01

### Initial Release

**Core Features:**

- 64 fully-documented MCP tools
- JSON Schema validation for all tools
- 8 dynamic resources for project state
- Cross-platform support (Linux, Windows, macOS)
- Comprehensive error handling
- Detailed logging

**Tool Categories:**

- Project Management (4 tools)
- Board Operations (9 tools)
- Component Management (8 tools)
- Routing (6 tools)
- Export & Manufacturing (5 tools)
- Design Rule Checking (4 tools)
- Schematic Operations (6 tools)
- Symbol Library (3 tools)
- JLCPCB Integration (5 tools)

**Platform Support:**

- Linux (KiCad 7.x, 8.x, 9.x)
- Windows (KiCad 9.x)
- macOS (KiCad 9.x)

**Documentation:**

- Complete README with setup instructions
- Platform-specific guides
- Tool reference documentation
- Contributing guidelines

---

## Version Numbering

- **2.1.0-alpha**: Current development version with JLCPCB integration
- **2.0.0-alpha**: Router pattern and IPC backend
- **1.0.0**: Initial stable release

## Breaking Changes

### 2.1.0-alpha

- None (additive changes only)

### 2.0.0-alpha

- Tool execution now requires router for 47 tools
- Direct tool access limited to 12 high-frequency tools
- Schema validation stricter (catches errors earlier)

## Deprecations

### 2.1.0-alpha

- `docs/JLCPCB_USAGE_GUIDE.md` - Superseded by `docs/JLCPCB_INTEGRATION.md`
- `docs/JLCPCB_INTEGRATION_PLAN.md` - Implementation complete

## Migration Guide

### Upgrading to 2.1.0-alpha from 2.0.0-alpha

**New Dependencies:**

- No new system dependencies
- Python packages: `requests` (already in requirements.txt)

**Database Setup:**

1. Run `download_jlcpcb_database` tool (one-time, ~5-10 minutes)
2. Database created at `data/jlcpcb_parts.db`
3. Subsequent searches use local database (instant)

**API Changes:**

- All existing tools remain compatible
- 5 new JLCPCB tools available
- No breaking changes to existing functionality

### Upgrading to 2.0.0-alpha from 1.0.0

**Router Pattern:**

- Some tools now accessed via `execute_tool` instead of direct calls
- Use `list_tool_categories` to discover available tools
- Search with `search_tools` to find specific functionality

**IPC Backend (Optional):**

- Enable in KiCad: Preferences > Plugins > Enable IPC API Server
- Set `KICAD_BACKEND=ipc` environment variable
- Falls back to SWIG if unavailable

---

## Credits

- **JLCSearch API**: [@tscircuit](https://github.com/tscircuit/jlcsearch)
- **JLCParts Database**: [@yaqwsx](https://github.com/yaqwsx/jlcparts)
- **Local JLCPCB Search**: [@l3wi](https://github.com/l3wi)
- **KiCad**: KiCad Development Team
- **MCP Protocol**: Anthropic

## License

See LICENSE file for details.
