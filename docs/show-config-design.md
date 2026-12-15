# Show config design (agreed 2026-12-02)

Condensed from the design proposal Russ and Claude worked out in the
claude.ai project (doc: "Show config design proposal",
https://claude.ai/artifact/WchQ1xMBWNX4N817vM4XDJ, and the refactor map
https://claude.ai/artifact/PSfuLwqRGey24sinSGoxFE). Those links need Russ's
claude.ai login; this file is the copy an agent in the repo can read.
The live config in `config/` started from the mock-up written during the
design and is now the reference example of every feature.

## Goal

The director plays randomized but coordinated "scenes" across several WLED
nodes and MQTT RGB floods (holiday lighting). Randomness is the reason the
app exists (vs xLights): set up a look you like and let it "breathe" so it
never looks stale, while staying calm and themed ("not a seizure").

Guiding rule, **controlled chaos**: every random or automatic feature has a
knob, and every knob has an "off" value that plays exactly as written.

## Config layers (each file refers only to files above it)

| File | Holds |
|---|---|
| `nodes.yaml` | hardware only: WLED nodes, segments/geometry, layouts, parts, spans, floods |
| `zones.yaml` | which targets move together, `follows`, zone defaults |
| `shows/_colors.yaml` | named colours |
| `shows/_shared.yaml` | `looks`, `menus`, `schemes`, `lists` every show can use (shared scope) |
| `shows/*.yaml` | show types (xmas, halloween, ...): their own looks/menus/schemes/lists, and scenes |
| `_template.yaml` | not loaded: every key explained (a test keeps it complete) |
| `_config.yaml` | settings, mqtt, knobs, rules, defaults, and the !includes |
| `secrets.yaml` | git-ignored: MQTT login, syslog host |

Vocabulary: show type (xmas) > scene (one entry in shows/xmas.yaml) > zone > target > node.

## Scopes: scene > show > shared (added 2026-12-15, Russ)

Looks, menus, schemes and lists live at three levels, so one idea isn't spread
over several files:

| Scope | Where | Full name | Who can use it |
|---|---|---|---|
| scene | `looks:` etc. inside a scene | `<group>.<scene>.<name>` | that scene only (Studio can't see it) |
| show | `looks:` etc. at the top of a show file | `<group>.<name>` | every scene of the show; others by full name |
| shared | `shows/_shared.yaml` (`shared:` in `_config.yaml`) | `<name>` | everyone |

- A bare name falls through scene > show (its sub-groups first) > shared, the
  existing groups rule with two more levels. Dotted names are explicit;
  `shared.name` always reaches the shared one. Scheme names follow the same
  rule (scene `scheme:` and show `defaults.scheme`).
- Shadowing (a narrower name equal to a wider one) warns in `check`, unless
  the block lists the name in `overrides: [name]`; a listed name that shadows
  nothing warns too.
- `scopes.py` folds the three levels into the dotted groups `names.py`
  already flattens, before anything else loads, so the engine still sees only
  full names. An included scene (`include:`) keeps its home names and plays the
  same anywhere.
- A leading `_` marks a file that is not a show (`_config.yaml`,
  `shows/_shared.yaml`, `shows/_colors.yaml`, `_template.yaml`).
- Old top-level `looks:/menus:/schemes:/lists:` in `_config.yaml` still load
  (merged into shared, with a note). `scripts/scope_config.py` did the
  conversion; `scripts/config_snapshot.py` before/after was byte-identical
  (56 scenes x 6 seeds, loaded looks/menus/lists/schemes/colors included).
- The scene key `global:` (flat keys for every zone) is unrelated and unchanged.

## Groups and names (added 2026-12-02, Russ's call)

`looks`, `menus`, `lists` and `colors` can nest items in groups (nested keys in
the same file, or `name: !include file.yaml`). An item's full name is its dotted
path: `xmas.angel.wings_effect`, `halloween.orange`.

- Group or item is decided by content: a look has look/WLED keys (seg, fx, col,
  busyness, parts...); a menu or list is a list or a map of numeric weights; a
  colour is `[r, g, b]` or hex. Any other map is a group. At most 3 groups deep;
  no dots in key names; the same full name can't be both a look and a menu.
- A short name is looked up in the referrer's own group, then each group above,
  then the top level. No sideways search. Scenes use their show type's `group:`
  (defaults to the show type key; xmas has `group: xmas`), so a Christmas
  scene can say `angel.still` and a Halloween one `trio` or `orange`.
- Look names (`look:`, menus, companions, fallbacks) only match looks/menus;
  `!pick` names only match lists; other strings only match colours. So the
  angel look `warm_white` never shadows the colour `warm_white`.
- Resolved once at load (`names.py`): sections are flattened and every reference
  is rewritten to its full name, so the engine, pick memory, logs and MQTT only
  see full names. Unknown look names (and unknown dotted colour/list names) stop
  the load with a "did you mean" hint, so `wled-director check` catches them.
- Shipped groups: `xmas.angel` (angel looks and menus), `xmas.tree`
  (2D pixel tree looks, star looks, the `star` menu), `halloween` (colours,
  `trio` list, `phase` and `candle_flicker` looks). Room for `halloween.pumpkins`.

## Zones and targets

- A **target** is a whole node (`porch`), a node's named segment
  (`trees-small.Tree1`, `pixel-tree.Star`), a span (`eaves_run` = porch +
  garage acting as one strip), or an MQTT flood (`rgb-1`).
- A **zone** is the main driver: a named set of targets that behave as one.
  Rolls are shared across a zone by default; `vary: target` gives each target
  its own rolls (colour picks stay scene-wide).
- How a zone's look is chosen (first match wins): scene entry > lead zone's
  look `companions` > show type `defaults.zones` > zones.yaml `default` > off.
- **Overlapping zones stack.** Where two zones cover the same segment, node
  or flood, the one written *last* under the scene's `zones:` is on top and
  paints over the earlier ones, whether it names the segment or the whole
  node. Source still comes first: scene-named > companion > follow > show type
  default > zones.yaml default. (Defaults keep zone order, first wins; they
  shouldn't overlap.) The loser's settings for that segment are dropped, not
  merged. Not a stack: `All` plus named parts (parts draw over All, blend `bm`),
  and Studio mirror zones (most recently changed wins).
- `follows: lead` = share the lead's colour picks (theme). A follower with no
  look of its own plays the lead's look.
- Zone `copy: other` = mirror another zone's fully resolved state (re-copied
  every animate tick). `!copy {zone:, keys:, into:}` = partial copy into one
  segment. copy and look can be combined.
- Accessory zones (angel, star, pumpkins, floods) all use the same default
  mechanism; any zone entry can have `chance: 50` to sit out some scenes.

## Layer order per target (later wins, key by key)

defaults > copy > look > on_strip/on_matrix > scene `global` > zone (zones.yaml keys, then the scene entry's flat keys and `wled`) > animate

One recursive `merge(base, over)`: maps merge per key; plain values replace;
`seg` merges by name (`n`) when both sides name segments, else by position,
and a one-entry `seg` applies to every segment; `col` merges slot by slot;
`~` (null) deletes a key; `!replace` swaps a value whole. Tags are merged as
objects and resolved **after** the merge. Loaded config is frozen/read-only;
merge and resolve return new structures (no deepcopy anywhere).

### Flat keys (2026-12-11, Russ)

A look, a zone entry, a zone in zones.yaml, a scene `global:` and an `animate:`
step all take the same flat WLED short keys, no `wled:` or `seg:` wrapper:

- effect: `fx`, `pal`, `col` (one color or a list of up to 3)
- sliders and boxes: `ix`, `sx`, `c1`-`c3`, `o1`-`o3`
- segment options: `bri`, `mi`, `rev`, `bm`, `si`, `spc`, `grp`
- node-root keys that stay at the root: `transition`, `on`, ...
- director keys sit beside them: `look`, `copy`, `chance`, `fallback`, `on_strip`,
  `on_matrix`, `zones`, `description`, ...

Flat keys apply to every segment the zone targets. They are rewritten at load
into the one-entry `seg: [{...}]` the resolver already merges (`flat.py`), so
layer order, wildness, picks, fallbacks, LUTs and the 2D checks are unchanged.
`wled:` and `seg:` still load (the escape hatch for per-segment cases); in one
layer flat keys win. A lone color is slot 0 (`col: red`); `col: !pick x` must
resolve to one color. Unknown keys on a zone entry warn once per scene.

- `bri` is SEGMENT brightness (WLED `seg.bri`). Master brightness is node-level
  only: nodes.yaml `bri:` (255 if missing) times the Brightness Scale %. No look,
  zone, scene or animate can set it. HA only reports it. Flood zones have no
  segments, so a flood's `bri` is its own brightness, as before.
- `animate` can't change `bri` (master or segment): WLED advises against it. It
  is removed with a warning. Brightness Scale % is the one live control.
- A multi-part look (the angel's `layout:` looks) keeps `seg:` with one entry per
  part and every entry must have `n:` (or `!copy {..., into: Name}`). `check`
  validates names against the look's `layout:` (or any node's segments). A
  segment with no entry is left at defaults: there is no positional fallback.
  A flat override on a multi-part look reaches every entry; aim at one part with
  `seg: [{ n: Wings, col: ... }]`.
- Studio captures and saved scenes are written flat. Old captures still load.
- `scripts/flatten_config.py [--write]` converted the 2.0 config once (`bri` on a
  strip zone was master; it rescales by the node's master so it looks the same).

Geometry lives in nodes.yaml only.

## Tags (resolved top-down with a Context: path, key, zone, target, look)

| Tag | Meaning |
|---|---|
| `!pick list` | pick from a list; later uses in the scene return the same pick |
| `!pick {from: list, next: true}` | a new pick, unique by default (`unique: false`) |
| `!pick {from: list, nth: 2}` / `as: slot` | recall the 2nd pick / separate memory slot |
| `!pick primary` | a scheme role |
| `!rand 80~40` | nominal 80, up to 40 either way; `[40, 120]` read as 80~40 |
| `!rand {nominal: 80, by: 40, wild: on, min:, max:, as:}` | long form |
| `!chance 50` | true 50% of the time (old `$rand_bool`) |
| `!hue random` / `!hue {from: primary, shift: 120~60, dir: cw}` | random or derived hue as RGB |
| `!drift {by: 10}` | nudge from the current value on animate ticks |
| `!copy {zone: trees, keys: [...], into: Skirt}` | copy another zone's resolved segment |
| `!replace value` | swap whole instead of merging |

Pick memory = one `PickMemory` object per scene, passed in via ctx (RAM
only, wiped each scene). This also allows previews/dry-runs alongside the
live scene. Animate `reroll: [slot]` clears slots and anything derived from
them (secondary derived from primary moves with it).

## Schemes

A scheme is a bundle of picks made per scene: roles `primary`, `secondary`,
`tertiary`, `accent`, `neutral`. Hue shifts: exact (`shift: 120` triad,
`180` complementary) or a band (`120~60`); either direction unless `dir:
cw|ccw`; `away_from:` picks the direction further from another role.
HSV maths for now (OKLCH later if needed, no YAML change).

## Randomness, wildness, knobs

- `freedom` (static, per show type/scene/zone) scales every band; 0 = exact nominals.
- Two live MQTT dials, both 0..100 and decided by Home Assistant (time,
  sensors). The director has **no clock/schedule/mood logic**; it applies the
  last value it got (retained) and publishes it back.
  - `wildness` = how busy. Gates scene picks and menu look picks: well above
    the dial (> +10) is skipped, just above gets half weight. 100 = un-gated.
    A scene's rating is its `wildness:` key, else the busiest zone's
    weight-averaged look busyness (scene looks, then the show type's default
    looks); colour-only scenes rate 0. Explicitly named looks are never filtered.
    Lowering the dial acts immediately: an active scene past the hard cut
    (rating > dial + 10) is replaced at once; otherwise only the menu-picked
    looks past the cut are re-picked (scene and colours stay). The half-weight
    band plays out, raising the dial changes nothing, and a scene forced with
    `pick_show` is left alone.
  - `drift` = how far random values wander. Only opted-in keys: tag `wild:` >
    look `wild_keys` > knobs `wild_keys` (default `[sx]`). Spread = band x
    drift/100 (0 = nominal, 100 = whole band) plus lean (centre -by/2..+by/2);
    `wild: spread` for hue-like keys, inverse for time keys. Drift unset
    (blank `default_drift`, no value from HA) follows wildness.
  - Migration from the single dial: nothing to change; Drift follows Wildness
    until you set it. Note the old floor is gone (band x 0.25 at wildness 0 is
    now exactly nominal at drift 0), and wildness now also gates scenes, so set
    it to 100 for no gating.
- Looks carry `busyness` 0..100 (or a band) and `motion` family (static,
  twinkle, flicker, flow, wave, chase, burst); menu picks skip looks above the
  wildness cap (so do scene picks); rules: `max_busy_zones`, `own_palette_max`, `avoid` motion pairs.
- Knobs (most specific wins: global > show type > scene > zone): freedom,
  wild_keys, rules, cooldown, hue_memory, matrix_2d, animate. Each has an off.
- `fixed: true` scene = plays exactly as written (no bands, no animate),
  still weighted in rotation.

## Nodes and sending

- Async, one `httpx.AsyncClient`, all nodes sent at once, shared `tb`
  timebase at scene start, transitions, latest-state-wins, `v: true` to
  verify. No WLED UDP sync (garage at WiFi edge). Timestamp-apply usermod
  parked (Russ has a GPS/PPS NTP server) unless a filmed skew test shows a problem.
- Effects and palettes by **name**, looked up per node from its own
  `/json/effects` and `/json/palettes` (nodes run mixed WLED versions).
  Missing effect: look `fallback` > node `fallback` > show type
  `defaults.fallback` > Solid in the scene's colours; rate-limited syslog warning.
- Home Assistant owns power, relays and reboots. Show type `disabled`: the
  director sends `on: false` once and releases the nodes. Node `disabled:
  true` = skipped entirely (no requests, no log spam). Enabled but unreachable
  = one warning, quiet retries with backoff (30 s up to 10 min), one "back online".

## MQTT (base topic wled_director)

Inputs: `show_type`, `pick_show`, `hold_scene` (Hold Scene select: `--Auto--` or a scene key, replayed until Auto), `animate`, `duration_scale` (old
`show_duration` still read), `wildness`, `drift`, `bri_scale`, `pull_config`; later
`ban_current` ("didn't like that") and `keep_current` (save as fixed scene).
Outputs (retained): `status/show_type`, `status/show_name` (the scene
key, as the old engine), `status/show` (JSON, the Scene sensor's attributes: id,
scene_name, description, wildness, wildness_source, show_type, show_type_name, colours, looks, ends_at;
HA drops an attribute called `name`, hence `scene_name`), `status/scene_ends_at` and `status/next_animate_at` (ISO 8601
with time zone, replacing the old HH:MM:SS duration timers), `status/wildness`, `status/drift`,
`status/show_types`, `status/duration_scale` (%), `status/online` (last will).

Home Assistant discovery (`mqtt.discovery`, on by default): one "WLED
Director" device. Sensors: Show type, Scene (attributes from `status/show`),
Scene ends, Next animate, Director online. Controls on the same input topics
an HA automation would use: Show type select, Wildness and Drift sliders 0-100, Brightness Scale % (multiplies every node's master bri, nodes.yaml `bri:` or 255, and every flood after all layering; 100 = untouched; Studio reference node not scaled), Duration
scale % (both retained so the director gets them back at startup), and
buttons Next scene, Animate now, Reload config (not retained). Plus the flood
calibration entities. unique_ids are `wled_director_<key>` and never change.
`settings.default_wildness` (blank = none) and `default_drift` (blank = follow wildness) apply until HA sends a value.

## Full-range segment 0 (`all_segment`)

Home Assistant's WLED integration treats segment 0 as the node's main light.
A node can name a full-range segment, listed FIRST in `segments:` so it is id 0
(the parts become 1 and up):

```yaml
secondary-trees:
  all_segment: All
  segments: { All: [0, 60], Tree1: [0, 30], Tree2: [30, 60] }
```

Every scene start the director rewrites all segments (ids, geometry, deletes
leftovers), so nothing has to be changed on the node by hand. The full-range
segment is sent `on: false` unless a zone targets `node.All`; then it is the
one on and the parts are sent `on: false`, unless a zone also targets a part
by name (`node.Tree1`): that part stays on, drawn over All (higher id = on top).
Blending is the segment key `bm`, written flat on that zone (WLED 0.16
blend modes, e.g. 2 = Add); `bm: 0` (normal, no blend) is in the `_config.yaml`
defaults so a mode never sticks to the next scene.
`node_uses_all: true` (needs `all_segment`; default off): a zone on the bare
node name then drives `All` (parts off) instead of copying the look onto every
part, for nodes split into sub-strings that are mostly used whole. Zones and looks otherwise don't change. Matrix nodes: a
`[start, stop]` All is a 1D segment (2D effects fall back), so only worth it
where that is fine. Not in a named layout that omits it = ignored there.

## Hardware (Russ's house)

- Eaves: one string split across `porch` + `garage` nodes, each with dummy
  pixels for the other half (span `eaves_run`).
- Aux stair railing (`stair_railing`) follows/copies the eaves, a bit dimmer.
- Secondary trees: one node, two segments (Tree1, Tree2). Normal trees:
  tree-in, tree-out, fiber-tree. Puck (strip) usually disabled.
- Pixel tree: 400 LEDs, 16 wide x 25 tall matrix, serpentine, bottom-left
  start (wiring set in the node's own 2D settings). Star = second output, its
  own linear segment after the matrix, 20-30 LEDs, not designed yet (30 is a
  placeholder). Usually up after Thanksgiving; maybe not at Halloween.
- Angel: 16 LEDs with named layouts (wings, skirt) and parts (skirt 0-8,15;
  head 9; hands 10; wings 11-14).
- Pumpkins (Halloween): 4 segments on the same controller as the stair railing.
- Floods: BLE (fastcon) RGB floods rgb-1..rgb-4 driven by one ESP32 running
  ESPHome (`esp-melpo-gateway`), plus a Hue bulb. The ESP32 subscribes to
  MQTT itself (`topic_prefix: wled_director/floods`, so it listens on
  `wled_director/floods/light/rgb-N/command` and reports `.../state`); no HA
  automation in the path. The same lights are HA entities via the ESPHome
  API and ESPHome merges both sides into one state. The bulbs themselves give
  no feedback (BLE one-way), so floods sometimes miss a command: `flood_retry`.

## Flood colour matching (added 2026-12-02, Russ approved the plan)

Per-channel gain/hue correction (`correct:`) never made the floods match the
pixels. Instead each flood has a sparse colour table (LUT) of matched pairs,
"this pixel colour looks like that flood colour", and the director owns the
maths (`flood_lut.py`):

- Colours are normalised (brightest channel 255) and the level moves into
  brightness, so a pair for red also covers red_dim. ESPHome normalises
  light colours anyway.
- Each pair's correction (flood - pixel) is blended by inverse squared
  distance; a colour exactly on a pair gets exactly that pair (named
  colours land exactly). `settings.flood_lut.reach` (default 120, off) adds
  a pull back to "no correction" so colours far from every pair fade out.
- Zero pairs = no correction (old `correct:` behaviour). With pairs the LUT
  replaces `correct: r/g/b/hue`; `correct: bri` still applies.
- Pairs live in `config/flood_lut.yaml`, git-ignored (Russ: other people's
  floods differ), written by the director (fsync + rename, previous version
  kept as `.bak`; `_selected` remembers the calibration selects). A capture
  within `replace_within` (24) of a pair, or with the same colour name,
  replaces it.
- LUT groups (Russ, 2026-12-03): a flood's `lut:` in nodes.yaml names its
  group = its table. Same-make floods share one group (the four BLE floods, `melpro_floods`);
  the Hue bulb (via HA, very different colour) has its own (`hue_bulbs`). No `lut:` key (or
  `lut: off`) = no LUT and not offered for calibration (Russ). Pairs saved under a flood's own name before
  it joined a group are merged into the group at load (pairs within
  `replace_within` of a group pair skipped) and the old table is dropped on
  the next save.

LUT groups for pixel nodes (Dec 2026, Russ): `lut: <group>` on a node, or
`luts: {Segment: group|off}` per segment (beats the node's `lut:`), exactly like
floods and sharing the same tables. The 5V nodes stay the reference (no key = no
correction); a 12V group is calibrated against them. Applied in
`PayloadBuilder._finish_seg` to every colour slot and to `parts:` colours, hue bent
by the pairs, level kept in the colour (`FloodLut.apply_rgb`). Studio mirrors and
zones go through it; the Studio reference node never does. Limit: WLED palettes
are computed on the node, so only palettes built from the colour slots are
corrected. In calibration the target select lists a group's floods, nodes and
`node.Segment`s; a pixel target is held Solid in the raw colour at the reference's
brightness; target and reference must be different nodes.

Calibration mode (`calibrate.py`) runs entirely through the director's own
MQTT topics announced by discovery, so HA needs no helpers or automations:
switch "Calibrate floods", selects "Calibration LUT group" (re-announces the
flood select with only that group's floods) / "Calibration reference flood" /
"Calibration reference WLED" / test colour,
button "Next test colour", lights "Calibration pixel" (reference node,
Solid) and "Calibration flood light" (raw flood, no LUT), buttons "Capture
LUT pair" and "Delete nearest LUT pair", sensor "Flood LUT pairs" (total
over every group; attributes: per-group counts, members, the selected
group's pairs, file path, last save error).

- On: scene and animate timers pause (other nodes keep their current
  effect), the reference node is held Solid in the test colour (scene sends
  and retries skip it), the flood starts at the LUT's current guess.
- Adjust the Calibration flood light (or the flood's own HA entity: its
  ESPHome `.../state` is followed), Capture, Next.
- Capture reads the pixel colour from the node's `/json/state` (so a tweak
  in the WLED app counts) and the flood colour from ESPHome's state (else
  what the director last sent), saves the file and reloads.
- Messages are handled once per loop pass (1 s), so a dragged colour picker
  becomes one send of the latest colour, followed by the `flood_retry` resend.
- "Next LUT pair" loads the flood's saved pairs one by one (reference at the
  pair's pixel colour, flood at its saved raw colour) to re-check or tweak;
  Capture then replaces that pair.
- Off (or `settings.calibration.timeout`, 30 min, off): holds released, a
  fresh scene starts.

## Look zones (added 2026-12-03, Russ)

A look may carry `zones: [angel]`: only those zones play it. Menus skip it
for other zones (if a menu has nothing else, it plays anyway with a
warning), a scene naming it for another zone plays it with a warning,
matrix_2d never swaps it in elsewhere, and Studio's Look select and Next
look only offer it for those zones (the select is re-announced when the
Zone select changes). Unknown zone names are config errors. Every
`xmas.angel.*` look has `zones: [angel]`.

## Scenes from other show types (added 2026-12-03)

A show type can play scenes of another show type in its own rotation:

    include:
      halloween.phased_hw_trio_sngl_red: 100   # one scene, % of its own weight
      halloween.*: 20                          # every Halloween scene at 20%
      studio: 100                              # scenes saved in Studio mode

Included scenes play under their dotted key (status/show_name
`halloween.phased_hw_trio_sngl_red`, `from_show_type` attribute) and keep
their own show type's defaults, scheme, knobs and fallback, so they look the
same as at Halloween. Not transitive; unknown names are config errors except
`studio`, which is skipped while it has no scenes. Pick show by key works
with the dotted key.

## Studio mode (added 2026-12-03, Russ approved the plan)

Purpose: find looks that go together ("trees on White Glitter, which eaves
looks work?"), and build new looks and their complements. Used from a phone
or iPad in Home Assistant, with WLED's own UI (split screen) for the detail.
`studio.py`, settings under `settings.studio` (every knob has an off).

- All controls are director-owned MQTT discovery entities (`studio/*` in,
  `status/studio*` out), one control per row. The director owns the state and
  republishes the zone-dependent rows (Mirror, Look, Flood color, Zone kind)
  when the Zone select changes.
- Studio switch: the current scene becomes the baseline and the scene and
  animate timers pause. With the show type disabled it starts from a blank
  baseline (every zone off; Clear all returns there) and takes the nodes;
  HA still owns relays and power. Show type changes from HA while Studio is
  on are kept and apply when it ends (no race with HA's schedule). Off, or
  `timeout` (120 min with no Studio control touched and no change on the
  reference), starts whatever the show type is by then (disabled = off).
  Studio and flood calibration are exclusive (starting one ends the other).
- Reference WLED select + Reference URL sensor. Its first option, Disabled,
  is the default (`settings.studio.reference` unset): no node is held, so
  every node's zones can be driven; Mirror Reference, captures and the
  reference look need a node picked (Russ 2026-12-03). Open reference (Russ: no
  per-node rows, must stay dynamic): the director serves a tiny redirect on
  `settings.studio.link_port` (8089, off): any request gets a 302 to the
  current reference's web UI, so HA needs one static weblink row.
  The reference node is left alone entirely while Studio is on (no scene
  sends, no retries), so it can be edited in its own UI.
- Reference look select + Next reference look button (Russ 2026-12-03, so
  nothing needs typing on the phone): cycle the captured looks in
  studio.yaml only, loading each onto the reference node
  (fitted to it, in the held scene's colours; 2D-only looks skipped unless
  the reference is a matrix) to tweak in WLED, and fill Name with the look's
  name, which the Name text box can still change before a capture.
- Zone select lists every zone; Zone kind sensor says `pixel` or `flood`
  (all targets floods). Look select (Disabled / Scene / Off / Mirror
  Reference / Hold Mirror / every look, studio captures included; flood
  zones get Color instead of looks) and Next look (skips 2D-only looks on zones
  without a matrix) for pixel zones; Flood color light (through the LUT) for
  flood zones.
- Template looks have no colours of their own (Russ 2026-12-03; a Colors
  select was tried and dropped as clunky). A look picked in Studio gets a
  layer under it: with a held scene, the scene's primary, secondary, accent;
  on the blank canvas, the show type's `studio:` key (WLED JSON like a look;
  Christmas: Chase 3 in red, green, white). On the blank canvas, Scene plays
  that `studio:` layer itself. A look's own keys still win. No `studio:` key =
  taken-over zones start dark.
- Look info sensor: the selected zone's current look (pick or scene) as
  its `description:` if it has one, else a summary built from the config
  (effect, palette, colours, speeds, motion, busyness); attributes carry the
  look key, name, description, summary, dims and zones.
- Every zone starts Disabled: Studio doesn't touch it, so zones can't walk
  on each other. Picking anything else takes the zone over deliberately
  (Scene = the held scene's look, now driven by Studio); Disabled hands it
  back; Clear all sets every zone back to Disabled. Every Studio send turns
  the node on; brightness comes from nodes.yaml `bri:` where set, else
  `settings.studio.bri` (blank = leave WLED's own). With the show type
  disabled the blank baseline is pushed at once: every node except the
  reference on, solid black; floods at 0.
- Look "Mirror Reference" (Russ: no separate switch): the director listens to the
  reference's `/ws` websocket (WLED pushes every change; nothing is polled,
  no UDP sync) and sends the reference's main segment (`mirror_keys`: fx,
  pal, col, speeds, custom sliders and options, by name) to every mirrored
  zone through the normal per-node fitting. At most one send per
  `mirror_interval` (0.25 s). Several zones may mirror; where zones overlap
  the most recently changed one wins. Flood zones take one colour of the
  reference (Flood color slot select, default Primary). Look "Hold Mirror" freezes
  the zone at the last mirrored state, so zones can be built one after the
  other. Any other pick on a mirrored zone ends its mirror.
- Zones that copy an overridden zone follow it: `copy:` on the zone (aux
  copies eaves) and `!copy` inside the look (the angel's match_trees /
  match_wings take the trees' effect into a segment), live while mirroring.
- Clear all: mirrors off, picks dropped, every zone back to Disabled (the baseline);
  Studio stays on.
- Captures (Name text + buttons) go to `config/studio.yaml` (git-ignored,
  machine-owned, `studio_file.py`): Capture look (reference main segment ->
  plain look, colours named when they match colors.yaml, `dims: [2d]` when
  the effect is 2D), Capture colors (-> scheme), Save as scene (what's
  showing, `fixed: true`: looks by name plus their resolved colours/rolls,
  mirrored zones as WLED state, floods as colour + bri, dark zones `false`),
  Delete (every capture with that name). Each entry sits between `# >>>` /
  `# <<<` marker comments: same name replaces, Delete removes, hand edits
  outside the blocks are kept. Loaded at once: looks as `studio.<name>`,
  schemes as `studio.<name>`, scenes as show type `studio`. A broken or
  clashing side file is reported (Studio status) and left out, never a
  reason not to start. Russ vets captures and moves them by hand.
- 2D (Russ 2026-12-03): a node's `/json/fxdata` marks its 2D effects. A 2D
  effect on a 1D segment (strings, strips, the matrix's star) plays the
  normal fallback chain instead (everywhere, not only in Studio); Studio
  shows a warning when a look or mirror puts a 2D effect on a zone with
  strings. After each matrix node's catalog arrives, looks tagged `dims:
  [2d]` whose effect isn't 2D on it (or `[1d]` looks whose effect is) are
  logged once (the "2D tag assert").

## Later phases

Show "generate" mode; "keep this"/ban buttons; import a look from a node's
web UI (`wled-director import porch --as name`); web editor with live preview
(lowest priority).
