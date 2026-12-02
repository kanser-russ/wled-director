# WLED Director config mock-up

A draft of the new config layout from the Show config design proposal. It isn't wired to any code, and nothing in the repo has changed. Every file parses as YAML.

## Where to start reading

1. `config/shows/christmas.yaml`: six of your existing shows translated, each with the OLD version in a comment above it, plus three scenes that show the new features.
2. `config/looks.yaml`: your presets as looks, with `# OLD:` notes on each value that changed.
3. `config/zones.yaml` and `config/nodes.yaml`: where the hosts, groups and floods went.

## File layout (each file only refers to files above it)

| File | Replaces |
|---|---|
| `_config.yaml` | `_config.yaml` (settings, debug, defaults) plus the new `knobs` and `rules` |
| `secrets.example.yaml` | the MQTT password in `mqtt.py` |
| `nodes.yaml` | `hosts.yaml` and `floods.yaml` (hardware only) |
| `zones.yaml` | `lists.hosts`, `lists.floods`, the angel code in `pickShow()` |
| `colors.yaml`, `lists.yaml` | same as today, minus host and preset lists |
| `schemes.yaml` | new: colour roles (primary, secondary, accent, neutral) |
| `looks.yaml` | `presets.yaml` |
| `menus.yaml` | `lists.presets` |
| `shows/*.yaml` | same, with `groups` renamed to `zones` and `data` renamed to `wled` |

## Tag cheat sheet

| New | Old | Meaning |
|---|---|---|
| `!pick xmas_rgw` | `$rand_list<key>(xmas_rgw)` | pick from a list; later uses in the same scene return the same pick |
| `!pick { from: rgb, next: true }` | `$rand_list(!rgb)` | a new pick, unique by default |
| `!pick primary` | `$rand_hue<col>` | a scheme role |
| `!rand 80~40` | `$rand_int<sx>(40,120)` | around 80, up to 40 either way |
| `!rand [40, 120]` | same | still accepted, read as 80~40 |
| `!chance 50` | `$rand_bool` | true half the time |
| `!drift { by: 10 }` | (none) | nudge from the current value on animate ticks |
| `!copy { zone: trees }` | `copy: tree-in` | copy another zone's resolved values |
| `!replace` | (none) | swap a value whole instead of merging |
| `~` | (none) | delete a key in an override |
| `animate:` only touches what it lists | `^colour` | protects everything else |

Pick memory lasts one scene and is wiped when the next scene starts.

## Things I made up that need your call

- The pixel tree is 16 wide by 25 tall (confirmed). The star is a linear segment after the matrix; it isn't designed yet (20 to 30 LEDs expected), so its length of 30 is a TBD placeholder.
- `parts:` (named LED groups on the angel) is new; raw `seg: { i: [...] }` would still work.
- `!chance` as the name for the old `$rand_bool`.
- Pumpkins and the stair railing share a controller in your current config; I kept that.
- `disabled: true` on a node skips it entirely (no requests, no log spam). Unreachable-but-enabled nodes log once, then retry quietly with backoff.
