# CLAUDE.md: WLED Director

Notes for Claude Code (or any agent) picking up this repo. Russ owns it
(GitHub `kanser-russ`). Planning happened in a claude.ai project; this file
and `docs/` carry that plan into the repo.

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
- Never commit `config/secrets.yaml` (git-ignored; MQTT login and syslog host).
  Russ will rotate the MQTT password (it used to be hard-coded in a public repo).

## The plan

The full agreed design is in **`docs/show-config-design.md`** (read it
first). The mock-up config it was checked against is in
`docs/mockup-config/`. In short: zones drive everything (scene > zone >
target > node), looks are WLED JSON plus tags, one recursive merge with a
fixed layer order, tags resolved after the merge with a Context and a
per-scene PickMemory, one live `wildness` dial from Home Assistant, effect
names resolved per node, async sends, and a knob with an "off" for every
source of randomness.

Phases:
1. Done: installable package (`src/wled_director`, `pyproject.toml`),
   systemd service (`deploy/`), syslog logging, secrets in
   `config/secrets.yaml`, MQTT reconnect fix.
2. **In progress (Dec 2026): the new show config system** replacing the old
   engine: loader/tags, merge, resolver, scene builder, async WLED client with
   per-node effect lookup and fallbacks, floods, MQTT (wildness, ISO
   timestamps), a dry-run mode, the old shows ported to the new format, and
   tests. The old engine stays available for comparison (see below).
3. Later: generated shows, ban/keep buttons, look import from a node's web
   UI, web editor with live preview (lowest priority).

## Decisions already made (don't re-ask)

- Layer order: defaults > copy > look > on_strip/on_matrix > scene global > zone wled > animate.
- `!rand` main form is nominal~band; `[min, max]` still accepted.
- Wildness: opt-in per key, spread + lean, lean follows wildness, HA decides,
  director has no clock logic, neutral (plain bands) until a value arrives.
- Pick memory: one PickMemory per scene passed via ctx, RAM only.
- Fallback chain for missing effects: look > node > show type defaults > solid scene colours.
- No WLED UDP sync; send all at once with shared `tb`.
- HA owns power/relays/reboots; `disabled` show type sends `on: false` once.
- Node `disabled: true` is skipped entirely; unreachable nodes back off quietly.
- Shows/scenes get optional `name`/`description`, published over MQTT.
- MQTT timers become ISO timestamps (`status/scene_ends_at`, `status/next_animate_at`).

## Open questions for Russ

- Star segment length on the pixel tree (30 is a placeholder) and whether his
  WLED build treats LEDs past the 16x25 matrix as 1D.
- Do the two eaves halves run in the same direction or mirrored?
- Does the energy/motion tagging of the looks feel right; which pairs look bad together?
- `!chance` as the name for the old `$rand_bool`; `parts:` on the angel.

## Layout and running

- `config/` (current CWD-relative, or `--workdir`) holds the config;
  `config/legacy/` will hold the old-format config for the old engine.
- Setup: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`,
  copy `config/secrets.example.yaml` to `config/secrets.yaml`.
- Run: `./run.sh` or `.venv/bin/wled-director`; service: `sudo deploy/install-service.sh`,
  logs `journalctl -u wled-director -f`.
- Exit code 78 = config error (systemd won't restart).

## Working style Russ likes

- Plain explanations, mark guesses clearly and ask him to confirm.
- Every new automatic behaviour gets a knob with an "off".
- Keep WLED's own JSON structure in YAML so it stays familiar.
