# WLED Director 2.0 Cheat Sheet

Written from the code and config on `version_2.0` (Dec 2026). Full detail is in `docs/show-config-design.md`. Examples are real ones from `config/`.

## 1. Old (v1) to 2.0

| v1 | 2.0 |
|---|---|
| `$rand_list<c1>(!green_red)` | `!pick green_red`, a second unique pick is `!pick {from: green_red, next: true}`, or scheme roles (`!pick primary`, `secondary`) |
| `$rand_list<c2>` keyed picks | `as: slot` (separate memory) or `nth: 2` (the 2nd pick from that list) |
| `$rand_hue` | a scheme role (`primary: {hue: random}`) or `!hue random` |
| `$rand_int<sx>(40,250)` | `!rand 145~105` (nominal ~ band; `[40, 250]` still read) |
| `$rand_bool` | `!chance 50` |
| `presets` | `looks.yaml` (one look) and `menus.yaml` (weighted lists of looks) |
| groups `all`, `all_no_angel`, host lists | zones (`zones.yaml`); "all" is `trees: {copy: eaves}` |
| `strip:` key | look `on_strip:` (and `on_matrix:`) |
| `animate: N` (rerolled everything) | `animate: {every: N, reroll: [slots]}`, only the listed picks change |
| `^colour` markers | gone, animate touches only what it lists |
| `fix_segments()` dummy spacing | spans (generated), plus segments pushed from `nodes.yaml` every scene |
| `floods.yaml`, `correct:` | `floods:` in `nodes.yaml`, `lut:` groups (calibration in HA) |
| `weight: test` | **Hold Scene** select in HA (old key only warns) |
| one wildness dial | Wildness (busyness) plus Drift (how far `!rand` wanders) |
| flat names `angel_*`, `hw_*` | dotted groups: `xmas.angel.still`, `halloween.orange` |

## 2. File Map (`config/`)

| File | Holds |
|---|---|
| `_config.yaml` | mqtt, `settings`, `knobs`, `rules`, `defaults`, the `!include`s |
| `nodes.yaml` | hardware only: `wled:` nodes, segments, layouts, parts; `spans:`; `floods:` |
| `zones.yaml` | what moves together: targets, `follows`, `copy`, default look |
| `shows/_colors.yaml` | named colors |
| `shows/_shared.yaml` | `looks:`, `menus:`, `schemes:`, `lists:` everything can use (shared scope) |
| `shows/*.yaml` | one show type each (xmas, xmas_v2, halloween, ...): its own looks/menus/schemes/lists (show scope) and `scenes:` (each may have its own: scene scope) |
| `_template.yaml` | not loaded: every key explained. `shows/xmas_v2.yaml` = blank copy of its show part |
| `studio.yaml` | git-ignored, written by Studio captures; loads as `studio.<name>` and show type `studio` |
| `flood_lut.yaml`, `review_log.yaml`, `secrets.yaml` | git-ignored: LUT color tables (floods and pixel nodes alike), review marks, logins |

Names nest (3 deep max): `xmas.angel.still`. A short name looks in its own group, then up, then top. Unknown names stop the load ("did you mean").

**Scopes:** a bare name falls through scene > show > shared. A show's own items are `<group>.<name>` (`xmas_v2.glow`), a scene's are `<group>.<scene>.<name>` and private (other scenes and Studio can't use them). `shared.solid` always means the shared one. A narrower name hiding a wider one warns in `check` unless that block lists it in `overrides: [solid]`. The scene key `global:` (flat keys for every zone) is unrelated and unchanged.

## 3. Nodes, Segments, Spans

```yaml
trees-small:
  all_segment: All                       # segment 0 = whole node, for HA
  segments: { All: [0, 124], Tree1: [0, 61], Tree2: [62, 124] }
spans:
  eaves_run: [porch, garage]             # whole nodes only, act as one strip
```

- Target = node (`porch`), segment (`trees-small.Tree1`), span (`eaves_run`) or flood (`rgb-1`).
- Matrix segments use `{x: [0,16], y: [0,25]}`. The star is its own 1D segment: `pixel-tree.Star`.
- `all_segment: All` (listed first, so id 0). It is off unless a zone targets `node.All`. Then the parts go off unless a zone also targets them by name; those draw over All (blend with seg key `bm`).
- `node_uses_all: true`: a zone on the bare node name drives `All` (parts off) instead of copying onto every part. A span member counts as the bare node, so porch and garage each play one effect over their All, and both Alls must be the same length.
- `disabled: true` = skipped entirely. `lut:` (node) or `luts:` (per segment) = color group.

## 4. Zones

```yaml
aux:                                      # stair railing
  targets: [stair_railing]
  follows: eaves                          # share eaves color picks
  default: { copy: eaves }                # and mirror the eaves' look
  bri: 166                                # SEGMENT brightness (60 of the railing node's master 92)
uplights:
  targets: [rgb-1, rgb-2, rgb-3]
  default: { col: !pick primary, bri: 60, chance: 50 }
```

- A zone resolves to one WLED state, fitted to each node (effect names become that node's ids).
- `follows: lead` = same color picks (theme). `copy: zone` = the other zone's fully resolved state, re-copied every animate tick. `!copy {zone, keys, into}` = partial copy into one segment.
- `vary: target` = each target rolls its own `!rand`s (colors stay scene-wide).
- `chance: 50` = the zone sits out half the scenes.
- A look is chosen: scene entry > lead's look `companions` > show type `defaults.zones` > `zones.yaml` default > off.

## 5. Layer Order (later wins, key by key)

`defaults` > `copy` > `look` > `on_strip`/`on_matrix` > scene `global` > `zones.yaml` `wled` > zone entry `wled` > `animate`

One recursive merge: maps merge per key, `seg` merges by name (or position), `col` by slot, `~` deletes a key, `!replace` swaps whole. Tags resolve after the merge.

## 6. Overlap Rule (Stacking)

If zones cover the same segment, node or flood, the one written **last** under the scene's `zones:` is on top (the loser is dropped, not merged). Source priority comes first: scene > companion > follow > show default > `zones.yaml` default. Defaults keep zone order (first wins), so they should not overlap. Not stacking: `All` plus named parts, and Studio mirrors (most recent change wins).

## 7. Schemes and Roles

```yaml
hue_split:
  primary:   { hue: random }
  secondary: { hue: { from: primary, shift: 120~60 } }   # 60 to 180 degrees away
  neutral:   !pick { from: [warm_white, white] }
```

- Roles: `primary`, `secondary`, `tertiary`, `accent`, `neutral`. Rolled once per scene, on first use.
- `shift: 180` exact, `120~60` band; `dir: cw|ccw`, `away_from: role`.
- Missing role falls back accent > secondary > primary, then the show type's, then `_config`'s `defaults.scheme`.
- `animate: {reroll: [primary]}` rerolls primary **and** anything derived from it (a secondary shifted from it moves too).
- `hue_memory` keeps a new primary 40 degrees from recent ones.

## 8. `!pick` Variants

| Written | Means |
|---|---|
| `!pick primary` | scheme role (scene-wide) |
| `!pick green_red` | pick from list, same answer for the rest of the scene |
| `!pick {from: green_red, next: true}` | a new, unique pick (`unique: false` allows repeats) |
| `!pick {from: trio, nth: 2}` | the 2nd pick from that list |
| `!pick {from: rgb, as: floods}` | separate memory slot |
| `!rand 80~40` | nominal 80, plus or minus 40 |
| `!rand {nominal: 128, by: 40, as: speed}` then `!rand {nominal: 250, by: 40, follow: speed}` | the second lands at the same place in its own band (148 is +0.5, so 270, clamped to 255): two effects equally fast for each. Moves when `speed` is rerolled; the `as:` one must come earlier in the scene |
| `!chance 50` | true half the time |
| `!chance {percent: 50, as: dir}` | shared yes/no in slot `dir` |
| `!chance {percent: 50, as: dir, invert: true}` | the opposite of slot `dir` |
| `!hue {from: primary, shift: 120~60}` | derived hue as RGB |
| `!dim [red, 128]` | that color at 128/255 brightness (every channel, W too) |
| `!dim {color: !pick primary, by: !rand 128~40}` | color: name, RGB, role, list or a tag; by: 0 to 255 or `!rand`. Dims one color slot, unlike segment `bri` |

## 9. Looks

```yaml
twinklefox_whites:
  description: Cool and warm white twinkling like fairy lights.
  busyness: 30~15            # 0 to 100, band follows sx
  motion: twinkle            # static twinkle flicker flow wave chase burst
  wild_keys: [sx, ix]        # keys Drift may move
  fx: Twinklefox             # flat WLED keys: fx pal col sx ix c1-c3 o1-o3 bri mi rev bm si spc grp
  pal: "* Colors Only"
  col: [cool_white, warm_white, black]
  sx: !rand 165~65
```

- **Flat keys** work the same in a look, a zone entry, a zones.yaml zone, a scene `global:` and `animate:` (`eaves: { look: phase, col: !pick trio, sx: 166, transition: 75 }`). They apply to every segment the zone targets. `wled:` / `seg:` still load for per-segment cases; flat wins in one layer.
- `bri` is **segment** brightness. **Master** brightness is node-level only (nodes.yaml `bri:`, 255 if missing, times Brightness Scale %). `animate` can't change `bri`. A flood's `bri` is its own brightness.
- Multi-part looks (angel `layout:`) keep `seg:`, every entry needs `n:` (checked against the layout); no positional fallback.

- WLED JSON structure; director keys sit beside `seg`: `busyness`, `motion`, `dims`, `own_palette`, `wild_keys`, `companions`, `on_strip`, `on_matrix`, `fallback`, `layout`, `parts`, `zones`.
- `companions: {star: {warm_sparkle: 40, ...}}` = what suits other zones while this one plays.
- `fallback`: effect missing on a node, so look `fallback` > node `fallback` > show type `defaults.fallback` > Solid in scene colors.
- 2D-only effect (fxdata) on a 1D segment plays the fallback chain. `dims: [2d]` is checked against the matrix once at startup.
- `zones: [angel]`: only that zone plays it; menus skip it elsewhere, naming it elsewhere warns.
- A flood given a look uses only its first color (`col[0]`).
- Menus: `{ solid_white: 30, twinklefox_whites: 70 }`, weight 0 = off, menus can nest, or write one inline in a scene.

## 10. Scenes

```yaml
white_eves_redgrn_trees_floods:
  name: White Eaves - Red and Green Trees      # Title Case, US spelling
  weight: 50            # 0 = never; relative odds
  duration: 150         # seconds (settings.default_duration)
  scheme: traditional
  zones:                # order matters: later zones stack on top
    eaves:    { look: xmas_white }
    trees:    { look: solid }
    uplights: { col: !pick secondary, bri: 200, chance: 100 }
  animate: { every: 50, reroll: [primary] }
```

Other scene keys: `global:` (applies to every zone, e.g. `{transition: 75}`), `wildness:` (manual rating, else the busiest zone's looks), `fixed: true` (plays exactly as written, no bands or animate, still weighted), `knobs:`, `rules:`, `description`. Zone entry keys: `look`, `copy`, flat keys (`col`, `sx`, `bri`, `transition`...), `wled` (full form), `vary`, `chance`, `knobs`, `on_strip`, `on_matrix`, `parts`. Show type keys: `name`, `group`, `defaults`, `knobs`, `studio`, `include:` (other show types' scenes as a % of their weight).

**Wildness** (HA, 0 to 100) = how busy. Scenes and menu looks well above it are skipped, just above get half weight; 100 = no gating; lowering acts at once. **Drift** = how far `wild_keys` bands wander (0 = nominal, 100 = whole band); blank follows Wildness. Knobs (`freedom`, `cooldown`, `matrix_2d`, `animate`, `rules`) most specific wins: global > show type > scene > zone, and each has an off (`freedom: 0` = exact nominals).

## 11. Testing Tools

| Tool | Use |
|---|---|
| `wled-director check` | build every scene a few times, list problems. Run after every config edit |
| `wled-director dry-run -t xmas -s <scene> --ticks 2 --seed 42 -w 20 --only porch,rgb-1 --json` | what would be sent, no lights touched |
| `wled-director --dry-run` | the full loop, logging instead of sending |
| **Hold Scene** (`select.wled_director_hold_scene`) | replays one scene (rerolled each time) until `--Auto--`. Lists the current show type's scenes, then `studio.<key>`. Resets on show type change or restart |
| **Reload Config** button | re-read `config/` now (no git pull, no code reload) |
| `settings.reload_on_scene` (default true) | re-read at every scene start. off = only the button or a restart |
| **Mark for Review** button | appends a trace to `config/review_log.yaml`: picks, rolls, dials, per-zone layer trail, menu weights |
| **Last Error** (`sensor.wled_director_last_error`) | newest warning or error, with count and first-seen time |
| **Studio** | try looks per zone, mirror a reference node, capture looks, colors and scenes to `studio.yaml` |
