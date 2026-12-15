# wled-director
Simple light show coordinator written in python using yaml config files.  WLED instances are defined in the hosts.yaml file.  The main config file is _config.yaml, all others are included from there.  Presets are basically WLED segment data, used as a building block for shows ( you can reuse most of the settings and override other settings in the show entry to add variation. )  Shows are defined in config/shows/*.yaml - most of my work is in xmas.yaml.  Give everything a look and ask questions if needed.  

This is a personal project for me to learn and have fun - the code is a beautiful mess, there are most likely 100 better ways to do this, and there are better solutions out there (xlights).  I have exploited yaml tags to add some procedural configuration options, which was fun to figure out and parse.

I have added code to handle RGB MQTT lights served via ESPHOME ( I picked up some Melpo BLE lights from Amazon and was able to find a ESPHOME project that bridges these to HA and MQTT ).  You could probably expose other rgb lights in Home Assistant via MQTT in a similar way ( I may try one of my RGB Hue bulbs ).

The configuration logic is quite wild, the entire project could use a rewrite.  I would like to nail down a more flexible configuration to cut down on redundancy - not needing multiple 'shows' just to change simple details ( do I want the floods to match the other lights, or be a complimentary hue, or be a separate color, etc. )  Would be nice to reference key colors or build lists of named colors and keyed colors on the fly in configuration.  It's tough because it becomes messy quick, or the config gets super long when using mapped yaml tag constructors.  Once again, its a learning process.

## Version 2.0 (branch version_2.0)

2.0 replaces the show engine with the zone/look/scheme config described in
`docs/show-config-design.md`. The config lives in `config/`:

| File | Holds |
|---|---|
| `_config.yaml` | settings, MQTT, knobs, rules, defaults, and the includes |
| `nodes.yaml` | hardware: WLED nodes, segments, layouts, spans, floods |
| `zones.yaml` | what moves together, `follows`, zone defaults |
| `shows/_colors.yaml` | named colours |
| `shows/_shared.yaml` | looks, menus, schemes and pick lists every show can use (groups nest: `xmas.angel.still`) |
| `shows/*.yaml` | show types: their own looks/menus/schemes/lists, and scenes (which can have their own too) |
| `_template.yaml` | not loaded: every key explained, with crude examples. `shows/xmas_v2.yaml` is a blank copy to start from |

The old engine stays on `main`. To compare, keep it in its own checkout and
run the two side by side (see "Running beside the old version" below).

## Setup

Requires Python 3.10+. From the repo folder:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt     # installs the app (editable) and its dependencies
cp config/secrets.example.yaml config/secrets.yaml
chmod 600 config/secrets.yaml                 # then fill in MQTT login and syslog server
```

`config/secrets.yaml` is git-ignored. It holds the MQTT broker login and the
optional remote syslog server (`logging.syslog_host: host:port`, WARNING and above
are sent there).

## Commands

```bash
.venv/bin/wled-director check                       # build every scene, list config problems
.venv/bin/wled-director dry-run -t xmas             # one random Christmas scene: what each node would get
.venv/bin/wled-director dry-run -t xmas -s rgb --ticks 2 --seed 42
.venv/bin/wled-director dry-run -t halloween -w 20  # pretend Home Assistant set wildness 20
.venv/bin/wled-director dry-run --fetch             # use each node's own effect list (read-only GETs)
.venv/bin/wled-director dry-run --json --only porch,rgb-1
.venv/bin/wled-director --dry-run                   # run the full loop, log instead of sending
.venv/bin/wled-director                             # run for real (what the service runs)
```

None of `check`, `dry-run` or `--dry-run` change any lights. `--dry-run` reads
MQTT inputs (show type, wildness) but publishes nothing, so it can run beside
the live service.

## Running as a service

```bash
sudo deploy/install-service.sh            # install/update, enable at boot and (re)start: drives the lights
sudo deploy/install-service.sh --no-start # only install the unit file (not enabled, not started)
sudo deploy/install-service.sh --dry-run  # install and start in dry-run mode (no lights, publishes nothing)
sudo deploy/install-service.sh --remove   # uninstall
journalctl -u wled-director -f            # follow logs
```

The service runs from this checkout as the user who ran `sudo`. systemd restarts it
10 s after a crash, a kill or a hang (watchdog: no main-loop tick for 5 minutes), and
keeps retrying. It does not restart after `systemctl stop` or when the config or
`secrets.yaml` is missing or invalid (exit code 78).

To run the service with extra arguments (for example a dry run), put them in
`config/service.env` (git-ignored) and restart:

```bash
echo 'WLD_ARGS=--dry-run' > config/service.env    # delete the file to drive the lights again
sudo systemctl restart wled-director
```

## Running beside the old version

The old engine (`main`) and 2.0 can live in separate folders, each with its
own `.venv` and `config/secrets.yaml`. They can be connected to MQTT at the same
time (2.0 uses client id `wled_director_v2`, the old one `wled_director`), but
both listen and publish on the same `wled_director/` topics, so **only one may
drive the lights at a time**:

- Old one live (e.g. in its `screen` window), 2.0 watching:
  `.venv/bin/wled-director --dry-run` in the 2.0 folder. It follows the same
  show_type and wildness from Home Assistant, logs what it would send, and
  publishes nothing.
- 2.0 live: stop the old one first (Ctrl-C in its screen window), then run
  `.venv/bin/wled-director` or the service.

`check` and `dry-run` never touch lights or MQTT, so they are safe any time.
To give the 2.0 folder its own service name: `sudo deploy/install-service.sh --name wled-director-v2`.

After a `git pull`, run `.venv/bin/pip install -r requirements.txt` then
`sudo systemctl restart wled-director`.

## MQTT

Inputs under `wled_director/`: `show_type`, `pick_show` (a scene key as payload
forces that scene), `animate`, `duration_scale` (100 = normal; the old
`show_duration` still works), `wildness` (0..100, busyness), `drift` (0..100, random wander), `pull_config`, `hold_scene` (a scene key of the
current show type, or `--Auto--`: see Testing a scene below).

Outputs (retained) under `wled_director/status/`: `show_type`, `show_name`,
`show` (JSON: `scene_name`, `description`, colours, looks and `ends_at`; the Scene sensor's attributes), `scene_ends_at`,
`next_animate_at` (ISO timestamps), `wildness`, `show_types`, `online`, plus the
old `pick_show_timer` / `animate_timer` durations this season. With
`mqtt.discovery: true` these appear in Home Assistant as sensors on a
"WLED Director" device.

## Tests

```bash
.venv/bin/pip install -e '.[test]'
.venv/bin/python -m pytest
```

TODO (Priority - Task):
--------------------------
10 - clean up code, most likely a ground up rewrite once the goal is more clear<br>
10 - finish creating modules to handle common tasks.<br>



## Testing a scene (Hold Scene)

The **Hold Scene** select in Home Assistant (`select.wled_director_hold_scene`)
lists `--Auto--` first, then every scene of the current show type (included
scenes too, with their dotted keys), then your saved Studio scenes as
`studio.<key>` at the bottom (a manual pick only; Auto's pool is unchanged). Pick a scene and it starts now and replays,
rerolled each time it ends, until you set the select back to `--Auto--`
(which lets the playing scene finish, then picks normally). A held scene plays
as asked: wildness gating doesn't swap it. Changing the show type, a scene
disappearing after a reload, or a restart all put it back to `--Auto--` (the
select isn't retained, so test mode can't be left on). New scenes show up after
Reload Config (or the next scene start, with `reload_on_scene`). A scene
can't be named `--Auto--` (config error). Old `weight: test` isn't supported;
it logs a warning pointing here. Studio pauses the scene timer, so a held scene
resumes after Studio ends.
