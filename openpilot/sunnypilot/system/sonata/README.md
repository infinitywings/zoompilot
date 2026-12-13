# Sonata device services

This branch adds three optional workers to the ZoomPilot manager. All start disabled. Vehicle control, JetLink, the default route and Tailscale startup are unchanged. The services have local tests. Device startup, transfers to a real share and NetworkManager behavior still need verification on the target hardware.

## Behavior

| Setting in Network → Advanced | When enabled |
| --- | --- |
| Sonata Drive Backup | During a drive, send finished `qlog.zst` and `qcamera.ts` files from this boot, newest first. Prefer home Wi-Fi, then the configured Tailscale address. This can use cellular data. After 60 seconds continuously offroad, also send `fcamera.hevc` and `rlog.zst` from all available routes over home Wi-Fi. |
| Turn Off Tethering After a Drive | After observing a drive and then 120 seconds continuously offroad, disconnect the active `Hotspot` profile once. NetworkManager can then reconnect to a saved Wi-Fi profile. Manual activation still works. A parked boot alone never triggers a disconnect. |

The hotspot worker checks every 5 seconds, independently of the low-priority backup worker's 30-second interval. An unknown `IsOffroad` pauses uploads and cancels the hotspot timer. Neither worker enables the hotspot. Manual tethering uses the existing ZoomPilot control.

The backup worker skips locked segments, symlinks and the newest segment while driving. At home it saves available logs even if a camera file is missing or empty. It tracks these partial backups separately and checks for missing files on later passes. The minimum file age is 20 seconds onroad and 60 seconds offroad. Files go to `<share>/<dest>/YYYY-MM-DD/<segment>/<file>`. Same-sized destinations are skipped. A transfer writes a `.part`, checks its length and replaces the destination only after a successful copy. The worker checks ignition and the server route between 4 MiB chunks. It retries interrupted files from the start and records completed segments using the previous `state.json` format. Local recordings are never deleted.

## Private configuration

Use the persistent directory `/data/comma-backup` outside the checkout. Keep it owner-only. The advanced controls appear on the device when this directory exists at UI startup. Change them while offroad. Each switch persists independently as `backup.enabled` or `hotspot.enabled`. A switch records the requested policy. Check the local logs for actual transfers or shutdowns.

- For an existing installation, retain `smb.env`, `state.json`, `lib/` and the original `comma_backup.py`. Merge `USE_LEGACY_DEFAULTS=1` and `HOME_WIFI` into the private `config.env`. The reader extracts only the old literal `CONFIG` dictionary without executing the script. Local overrides win.
- For a new installation, copy [config.env.example](config.env.example) to the private directory as `config.env` and set the values for this installation. Use the exact NetworkManager home connection name for `HOME_WIFI`. The LAN server must be directly reachable on that Wi-Fi interface. The optional remote IPv4 address is accepted only via `tailscale0` for small files. Set `ONROAD_FILES=` to disable driving uploads.
- The private `smb.env` contains `SMB_USER` and `SMB_PASS`, one literal key=value per line, mode 0600. Never commit credentials, recordings or network details. The backup worker can reuse the bundled SMB library in `lib/`. [requirements.txt](requirements.txt) records the optional package versions. The hotspot worker uses the existing noninteractive NetworkManager permissions and has no SMB dependency.

## Optional Mac connection

`sonata_bridge` serves a paired Mac on an existing IPv4 network. It runs separately from both backup workers and does not require SMB. It has no UI toggle and never configures a USB gadget. See the [protocol, permissions and test notes](link.md). Normal backup and hotspot operation requires no bridge.

## Migration and rollback

1. Before changing an installed device, preserve its exact build, local settings, startup file and existing backup directory. The branch does not edit startup files or install dependencies.
2. From the checkout root, `python3 -B -m openpilot.sunnypilot.system.sonata` checks local configuration, dependencies and eligible segment counts without connecting to a share or changing the hotspot. The command reports an active legacy hook or daemon and exits nonzero while either is present.
3. At the planned switch, retire only the old `/data/comma-backup/start.sh` launch in `/data/continue.sh` and ensure its daemon is stopped. Preserve unrelated hooks. Check the preflight again before enabling backup. The workers pause if the old hook or process is detected, including after running an old hook restoration script.
4. Enable the desired policies in Network → Advanced. Inspect `backup.log` and `hotspot.log` in the private directory. For rollback, disable both options, confirm the workers have exited, then restore the previous launch entry and build. Retain the credentials and progress file.

## Offline tests

From the checkout root run `python3 -B -m unittest discover -s openpilot/sunnypilot/system/sonata/tests -v`. These tests use temporary directories, a simulated SMB share and mocked network commands. The manager registration test in [test_processes.py](../manager/tests/test_processes.py) uses the full openpilot test environment.
