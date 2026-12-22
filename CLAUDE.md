# CLAUDE.md: WLED Director

Notes for Claude Code (or any agent) picking up this repo. Russ owns it
(GitHub `kanser-russ`). Planning happened in a claude.ai project; this file
and `docs/` carry that plan into the repo. Keep this file current: update the
status, decisions and open questions in the same commit as the work.

## What this is

A Python service that schedules coordinated, randomized light "scenes"
across several WLED nodes and MQTT RGB floods for holiday lighting
(Christmas, Halloween). Home Assistant drives it over MQTT. It runs as a
systemd service on Russ's Ubuntu VM.

## Branch rules (important)

- Work only on branch **`version_2.0`**. Never push to `main`, never merge,
  and don't open a PR: Russ wants none until the refactor is closer to done.
- Branch `version2` (Jan 2024) is an abandoned restructure: leave it alone.
  `claude/project-thread-6q00ul` is a stale duplicate Russ may delete.
- Keep the branch runnable: Russ pulls it onto his VM and runs the service.
  Don't break the `wled-director` entry point (`wled_director.app:run`).
- Never commit `config/secrets.yaml` or `config/service.env` (git-ignored).
  Russ will rotate the MQTT password (it used to be hard-coded in a public repo).

## The plan

The full agreed design is in **`docs/show-config-design.md`** (read it
first); a one-page quick reference for writing config is **`docs/cheat-sheet.md`**. In short: zones drive everything (scene > zone > target > node),
looks are WLED JSON plus tags, one recursive merge with a fixed layer order,
tags resolved after the merge with a Context and a per-scene PickMemory, one
live `wildness` dial from Home Assistant, effect names resolved per node,
async sends, and a knob with an "off" for every source of randomness.

Phases:
1. Done: installable package, systemd service (`deploy/`), syslog logging,
   secrets in `config/secrets.yaml`, MQTT reconnect fix.
2. **Done, awaiting Russ's test on the VM (Dec 2026): the new show config
   system.** Every old scene is ported under its old key. The old engine is
   NOT in this branch (Russ's call): he runs `main` from a separate folder in a
   `screen` window and compares. Only one may drive the lights at a time; the
   other runs `wled-director --dry-run` (2.0) or is stopped (old one has no
   dry run). MQTT client ids differ (`wled_director` old, `wled_director_v2` new)
   but topics are shared.
3. Next (not started): `ban_current` / `keep_current` MQTT buttons, look import
   from a node's web UI (`wled-director import porch --as name`), generated
   shows, then a web editor with live preview (lowest priority).

## Code map (src/wled_director/)

| Module | Role |
|---|---|
| `app.py` | CLI: run (default), `--dry-run`, `dry-run`, `check` |
| `tags.py` | YAML loader (`!include`, on/off keys fixed) and tags: Rand (with `follow:`), Chance, Pick, Hue, Drift, Copy, Replace, Dim; bands |
| `frozen.py` | FrozenDict / freeze: loaded config is read-only |
| `config.py` | `load_config()` -> `Config` with typed Node/Flood/Zone/Target views |
| `scopes.py` | scene > show > shared scopes: folds show/scene `looks/menus/schemes/lists` and `shared:` into dotted groups before names.py; shadow warnings, `overrides:`, `scene_private` |
| `names.py` | nested groups in looks/menus/lists/colors: flattened to dotted names, short names rewritten at load |
| `merge.py` | the one recursive `merge()` (seg by name/position, col by slot, ~ deletes, Layered tags) |
| `resolve.py` | `Context`, `PickMemory` (slots, dependents, reroll), `resolve()` |
| `colors.py` | names/hex to RGB, hue maths, hue specs for schemes and `!hue` |
| `picker.py` | weighted choice, Cooldown |
| `scene.py` | `Scene`: zone order, look choice (rules, wildness cap, companions, follow, matrix_2d), `scene_wildness`, `pick_scene` (wildness gate), layers, animate ticks |
| `payload.py` | target states -> per-node WLED JSON (ids per node catalog, fallbacks, geometry, parts, spans) and flood JSON (through the flood's LUT) |
| `flood_lut.py` | flood colour LUT: normalise, blend nearby pairs, add/replace/delete pairs, `config/flood_lut.yaml` load/save |
| `studio.py` | Studio mode driven from HA (studio/* topics): hold the scene, per-zone look picks, mirror a reference node via its /ws websocket, captures |
| `studio_file.py` | `config/studio.yaml` side file: marker-comment blocks (replace/delete), loaded as studio.* looks/schemes and show type `studio` |
| `calibrate.py` | flood calibration mode driven from HA (calibrate/* topics): hold reference node Solid, raw flood, capture pairs, step through saved pairs |
| `catalog.py` | per-node effect/palette catalog; built-in lists when a node can't be asked |
| `wled.py` | async httpx client: send all at once, `v: true` check, quick retries then backoff, latest state wins, `hold()` a node for calibration |
| `mqtt.py` | paho thread -> asyncio queue; status publishing; HA discovery (`discover()` helper shared by all entities) |
| `director.py` | asyncio main loop: timers, show type, wildness, scene start/animate/off |
| `director.py` Hold Scene | `hold_scene` topic + HA select (`--Auto--` + scenes of the show type): replays a scene until Auto; see README "Testing a scene" |
| `review.py` | Mark for Review button: appends a full scene snapshot (YAML doc) to config/review_log.yaml; `settings.review_log.file: off` disables |
| `dryrun.py` | `dry-run` and `check` commands |

Tests: `.venv/bin/pip install -e '.[test]' && .venv/bin/python -m pytest`
(`tests/conftest.py` has a small self-contained config; `test_shipped_config.py`
checks the real `config/`). Run `wled-director check` after any config change.

## Decisions already made (don't re-ask)

- Layer order: defaults > copy > look > on_strip/on_matrix > scene global > zones.yaml zone keys/wled > zone entry flat keys/wled > animate.
- `!rand` main form is nominal~band; `[min, max]` still accepted.
- Flat keys (Russ 2026-12-11): looks, zone entries, zones.yaml zones, scene `global:` and `animate:` take
  flat WLED short keys (`fx pal col sx ix c1-c3 o1-o3 bri mi rev bm si spc grp`, plus root keys like `transition`)
  instead of `wled: { seg: [{...}] }` (`flat.py` rewrites them to the one-entry seg form at load; `wled:`/`seg:` still
  load, flat wins in one layer). `bri` = SEGMENT brightness; master is node-level only (nodes.yaml `bri:`, 255 if
  missing, x Brightness Scale %) and no look/zone/scene/animate can set it. `animate` can't touch `bri` (stripped
  with a warning). Floods keep flat `col`/`bri` (their own brightness). Multi-part looks keep `seg:` with required
  `n:` validated by `check` (no positional fallback). Studio captures/saved scenes are written flat.
  `scripts/flatten_config.py` was the one-time config converter. Details: docs/show-config-design.md.
- Wildness and Drift are two live dials (Russ 2026-12-03), HA decides both, the
  director has no clock logic. Wildness = busyness only: gates scene picks
  (scene `wildness:` rating, else busiest zone's average look busyness) and menu
  look picks (well above the dial skipped, just above half weight; 100 = un-gated).
  Drift = how far opted-in (`wild_keys`) `!rand` bands wander: spread band x 0..1
  plus lean; 0 = nominal, 100 = whole band. Drift unset (blank `default_drift`,
  no HA value) follows wildness, so the old single-dial behaviour carries on.
  No value at all = plain bands, nothing gated.
- Lowering Wildness acts at once (Russ 2026-12-04): active scene rated > dial+10 is
  replaced immediately; otherwise only menu-picked zone looks past the cut are
  re-picked (followers too), scene and colours kept. Half-weight band plays out,
  raising changes nothing, a scene forced with pick_show is left alone
  (`Director.enforce_wildness`, `Scene.repick_wild_looks`). The scene's rating is published in
  `status/show` as `wildness` (0-100) and `wildness_source` (`manual` or `looks`). `looks` there is per zone "look_key - W55"
  (busyness; republished when looks are re-picked).
  It waits `settings.wildness_settle` s (3) after the last change so slider drags don't act on
  every value passed, and only acts if the settled value is lower than the one last checked.
- Brightness Scale (Russ 2026-12-04): HA number 0-100 %, multiplicative, applied last
  in `PayloadBuilder` to each node's master `bri` (nodes.yaml `bri:`, 255 if none: the director owns master, HA is feedback only)
  and each flood's brightness; looks and WLED sliders untouched; moving it (after
  `settings.bri_settle`, 0.5 s) sends every node just `{"bri": N}` at once (effects keep running,
  nodes stay in sync; retries still use the full payload) and floods their full payload; 100 = untouched. Studio's reference node is not scaled unless the Studio switch
  "Scale reference brightness" (`studio/ref_scale`, default off, Russ) is on; Studio zones always are.
- Last Error sensor (Russ 2026-12-04): `sensor.wled_director_last_error`, state = newest
  WARNING/ERROR message (retained, 250 chars), attributes level/source/time/last_seen/count/
  show_type/scene; a repeat only bumps count/last_seen so HA's last-changed = first time
  (`logger.ErrorCapture`, `Director.publish_errors`).
- Pick memory: one PickMemory per scene passed via ctx, RAM only.
- Fallback chain for missing effects: look > node > show type defaults > Solid in scene colours.
- No WLED UDP sync; send all at once with a shared `tb` (0) at scene start.
- HA owns power/relays/reboots; `disabled` show type sends `on: false` once.
  Every scene start sends `on: true` (re-takes the nodes).
- Node `disabled: true` is skipped entirely; unreachable nodes back off quietly.
- Shows/scenes get optional `name`/`description`, published over MQTT. `status/show_name`
  stays the scene key; the friendly name is the `scene_name` attribute (HA drops `name`).
- MQTT timers become ISO timestamps (`status/scene_ends_at`, `status/next_animate_at`);
  old HH:MM:SS timer topics still published this season (`mqtt.legacy_timers`).
- Flood topics stay under the base topic and retained, exactly like the old engine.
- HA discovery (Dec 2026): every entity on one "WLED Director" device via
  `DirectorMqtt.discover()`; unique_id `wled_director_<key>` never changes,
  `default_entity_id` (not the deprecated `object_id`), origin + sw_version.
  Controls reuse the old input topics: Show type select (options re-announced
  when the show types change), Wildness 0-100 and Duration scale % numbers
  (retained, state from `status/wildness` / `status/duration_scale`), Drift 0-100 number (`status/drift`), buttons
  Next scene / Animate now / Reload config (never retained), Director online
  binary sensor. The old read-only Wildness sensor is removed. Russ deleted his
  hand-written YAML sensors (same unique_ids as discovery's show_type/show_name).
  `settings.default_wildness` / `default_drift` (blank = none / follows wildness) are used until HA sends a value.
- Scopes (Russ 2026-12-15): looks/menus/schemes/lists at scene, show and shared level; bare names fall through
  scene > show > shared, `shared.x` explicit; scene-local items are private (not in Studio). Files: `shows/_shared.yaml`,
  `shows/_colors.yaml`; `_` = not a show. `config/_template.yaml` (not loaded) explains every key, `tests/test_template.py`
  keeps it complete. `shows/xmas_v2.yaml` is Russ's sandbox: a commented copy of the template's show part; don't write
  scenes into it. Verify config moves with `scripts/config_snapshot.py` before/after (must be identical).
- Nested groups (looks, menus, lists, colors): dotted full names, short names
  resolve own group > up > top, show type `group:` for scenes, max 3 deep,
  errors on unknown names. Groups: `xmas.angel`, `xmas.tree`, `halloween`.
  See "Groups and names" in the design doc.
- Flood colour matching (Dec 2026): per-flood sparse LUT of pixel -> flood
  pairs, director does the blending, `config/flood_lut.yaml` is git-ignored
  and written only by calibration mode. Calibration is all director-owned HA
  entities via discovery (no HA automations). The flood ESP32 subscribes to
  MQTT directly; ESPHome reports `.../state`. See "Flood colour matching" in the design doc.
- LUT groups (Dec 2026): nodes.yaml floods `lut: <group>`; members share one
  table; no `lut:` key = no LUT (plain `correct:`), not offered for calibration; HA select "Calibration LUT group" filters the flood select. Old
  per-flood tables merge into the group at load. Calibration selects are
  remembered in flood_lut.yaml `_selected`.
- LUT groups on pixel nodes (Russ 2026-12-04): node `lut:` / per-segment `luts:`, same
  tables and calibration flow as floods (target select lists floods, nodes, node.Segments);
  applied to colour slots and parts, not on-device palettes; Studio reference node never corrected.
  Calibration flood light also has a colour temperature slider (2000-9000 K, 6500 = neutral): tints the current colour by white point(K) / white point(6500), the wheel resets it (`calibrate.tint`). LUT pairs sensor counts the selected group only.
  Calibration: Calibration LUT group lists every group, the target select its members, the reference select only nodes that are in no LUT group.
- Studio mode (Dec 2026, Russ's design): director-owned discovery entities,
  scheduler paused while on, reference node left alone, mirroring via WLED's
  `/ws` push (no polling, no UDP sync), captures in git-ignored
  `config/studio.yaml` with marker blocks. See "Studio mode" in the design doc.
- Scenes from other show types (Russ 2026-12-03): a show type's `include:`
  maps `halloween.scene` / `halloween.*` / `halloween` to a % of the scene's
  own weight; included scenes play under dotted keys and keep their own show
  type's defaults/scheme/knobs (`Config.origin()`, `Scene.origin_type`);
  not transitive; `studio` may be included (skipped while empty).
- Look `zones:` list (Russ 2026-12-03) limits where a look plays/shows up
  (menus, matrix_2d, Studio lists); naming it elsewhere warns. All
  xmas.angel looks are `zones: [angel]`.
- 2D: a 2D-only effect (fxdata flags "2" without "1"; "12" like Ripple runs on both) on a 1D segment plays the
  fallback chain; dims tags are checked against matrix nodes' fxdata once.
- Overlapping zones STACK (Russ, 2026-12-10): among scene-named zones the one written last under the scene's `zones:` wins the overlap (segment, whole node or flood), whichever of segment/whole-node it targets. Source priority still first (scene > companion > follow > type default > zones.yaml default; defaults keep zone order). Loser dropped, not merged. `payload.stack_order`. Checked all 165 scene builds in xmas/halloween/july4 etc.: no output changed.

## Choices made while building 2.0 (marked for Russ to confirm)

- A missing scheme role falls back accent > secondary > primary (tertiary
  likewise), then the show type's `defaults.scheme`, then `_config` `defaults.scheme`.
- `!pick {next: true}` is shared by a zone (like a roll), so every eaves node gets the same second colour.
- Old "all"/"all_no_angel" groups are ported as `trees: { copy: eaves }`.
- Old `$rand_int<sx>` keys were shared across ALL groups; in 2.0 rolls are
  shared per zone (copy keeps them identical where the old group was one group).
- Scenes with `vary: target` give each tree its own speeds as well as its own hue.
- Uplights default (zones.yaml, from the mock-up) lights them 50% of the time
  in scenes that don't mention them; the old engine left them off.
- Wildness/drift 50 is not "neutral": with no value received, bands play unskewed and nothing is gated. Scene wildness derived from looks uses the busiest zone (guess, Russ to confirm).
- Old flat names (`angel_*`, `hw_*`, `star_default`) were renamed into the groups with
  no aliases. `halloween.candle_flicker` now uses `halloween.orange` (240,150,0)
  instead of the top-level orange (255,170,0).
- Every shipped scene has a best-guess `name`/`description` (Dec 2026), written from
  the config, not from watching the lights.
- The angel's `parts:` ranges are a guess from an old comment, so the new
  parts-based angel looks are weight 0 in the shared menus; the old exact "i" presets are used.
- Flood LUT blending: normalised RGB, inverse squared distance, `reach` 120
  pull to no correction, `replace_within` 24; a flood uses the table of its
  `lut:` group (no key = none). Defaults are guesses to tune.
- Calibration defaults (flood rgb-1 vs node porch, 30 min timeout, pixel bri 128)
  are guesses; test colours default to every distinct named colour.
- With a LUT, a dim scene colour's level moves into flood brightness (ESPHome
  normalises colours, so dim RGB never dimmed the floods before).
- Studio (Dec 2026, guesses): Hold Mirror freezes the zone at its last
  mirrored state (rather than going back to the scene); a flood zone's
  Mirror takes the reference's Primary by default (Flood color slot select);
  mirrors don't copy the reference's master brightness (`mirror_bri`);
  Studio sends use transition 0.5 s; Reference WLED and every zone Look default to Disabled (Russ);
  mirroring is the Look option Mirror Reference, Hold Mirror freezes it;
  `settings.studio.bri` (blank = off) for nodes without nodes.yaml bri;
  template looks picked in Studio get the held scene's colours under them, or on the
  blank canvas the show type's `studio:` layer (Christmas: Chase 3 red/green/white, Russ's idea);
  with the show type disabled Studio starts from a blank baseline (all zones
  off) and takes the nodes (HA still owns relays/power); show type changes
  while Studio is on wait until it ends; Studio ends after 120 min with no
  control touched and no reference change (`timeout`); saved scenes are
  `fixed: true` and store the first target's colours for `vary: target` zones.
- Websocket mirroring needs the `websockets` package: after pulling, run
  `.venv/bin/pip install -e .` once.

- `all_segment: <name>` on a node (2026-12-11): full-range segment 0 for HA; off unless a zone targets `node.<name>`, then the parts go off unless a zone targets them too (layered over it, blend mode = seg key `bm`). See docs/show-config-design.md. Not yet used in the shipped nodes.yaml.
- `node_uses_all: true` on a node with `all_segment` (2026-12-11, default off): a zone on the bare node name drives All, parts off. A span member counts as the bare node too (eaves_run: porch + garage each play one effect over their All, with dummy ranges for the other node's pixels; both Alls must be the same length).
- `settings.reload_on_scene` (2026-12-11, default true): config re-read at each scene start; off = only the Reload config button or a restart.

## Open questions for Russ

- Star segment length on the pixel tree (30 is a placeholder) and whether his
  WLED build treats LEDs past the 16x25 matrix as 1D.
- Do the two eaves halves run in the same direction or mirrored?
- Does the busyness/motion tagging of the looks feel right; which pairs look bad together?
- `!chance` as the name for the old `$rand_bool`; `parts:` on the angel.

## Layout and running

- `config/` (CWD-relative, or `--workdir`) holds the config.
- Setup: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`,
  copy `config/secrets.example.yaml` to `config/secrets.yaml`.
- `wled-director check` / `wled-director dry-run -t xmas -s rgb --ticks 2` need no secrets and touch no lights.
- Run: `./run.sh` or `.venv/bin/wled-director`; service: `sudo deploy/install-service.sh`,
  logs `journalctl -u wled-director -f`. install-service.sh enables and starts by default;
  `--no-start` installs only, `--dry-run` starts in dry-run mode, `--name` gives a second checkout its own unit.
  Extra service args (`WLD_ARGS=--dry-run`) go in `config/service.env`.
  Russ currently runs the old version by hand in `screen`, not as a service.
- Exit code 78 = config error (systemd won't restart).

## Working style Russ likes

- Scene and show type `name:` in Title Case, US spelling. Commas separate list
  items, a dash introduces an elaboration: `Red, Green, Blue`, `Candy Cane - Two Colors`.
- Plain explanations, mark guesses clearly and ask him to confirm.
- Every new automatic behaviour gets a knob with an "off".
- Keep WLED's own JSON structure in YAML so it stays familiar.
