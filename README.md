# wled-director
Simple light show coordinator written in python using yaml config files.  WLED instances are defined in the hosts.yaml file.  The main config file is _config.yaml, all others are included from there.  Presets are basically WLED segment data, used as a building block for shows ( you can reuse most of the settings and override other settings in the show entry to add variation. )  Shows are defined in config/shows/*.yaml - most of my work is in christmas.yaml.  Give everything a look and ask questions if needed.  

This is a personal project for me to learn and have fun - the code is a beautiful mess, there are most likely 100 better ways to do this, and there are better solutions out there (xlights).  I have exploited yaml tags to add some procedural configuration options, which was fun to figure out and parse.

I have added code to handle RGB MQTT lights served via ESPHOME ( I picked up some Melpo BLE lights from Amazon and was able to find a ESPHOME project that bridges these to HA and MQTT ).  You could probably expose other rgb lights in Home Assistant via MQTT in a similar way ( I may try one of my RGB Hue bulbs ).

The configuration logic is quite wild, the entire project could use a rewrite.  I would like to nail down a more flexible configuration to cut down on redundancy - not needing multiple 'shows' just to change simple details ( do I want the floods to match the other lights, or be a complimentary hue, or be a separate color, etc. )  Would be nice to reference key colors or build lists of named colors and keyed colors on the fly in configuration.  It's tough because it becomes messy quick, or the config gets super long when using mapped yaml tag constructors.  Once again, its a learning process.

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

Run it in the foreground with `./run.sh` (or `.venv/bin/wled-director`, or
`python -m wled_director`). It reads `config/` from the current directory; use
`--workdir DIR` to point it elsewhere.

## Running as a service

```bash
sudo deploy/install-service.sh            # install/update, enable at boot and (re)start
sudo deploy/install-service.sh --remove   # uninstall
journalctl -u wled-director -f            # follow logs
```

The service runs from this checkout as the user who ran `sudo`. systemd restarts it
10 s after a crash, a kill or a hang (watchdog: no main-loop tick for 5 minutes), and
keeps retrying. It does not restart after `systemctl stop` or when `secrets.yaml` is
missing or invalid (exit code 78). Uncaught exceptions, including ones in background
threads, are logged with their traceback to the journal and the syslog server.

After a `git pull`, run `sudo systemctl restart wled-director` (re-run
`.venv/bin/pip install -r requirements.txt` first if dependencies changed).

TODO (Priority - Task):
--------------------------
10 - clean up code, most likely a ground up rewrite once the goal is more clear<br>
10 - finish creating modules to handle common tasks.<br>


