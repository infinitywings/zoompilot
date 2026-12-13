"""Read-only local preflight. Do not open an SMB session or change device state."""

from openpilot.sunnypilot.system import sonata
from openpilot.sunnypilot.system.sonata import backup, config, worker


def main() -> int:
  for service in sonata.SERVICES:
    print(f"{service} requested={sonata.enabled(service)}")
  step = "legacy service detection"
  try:
    blocked = worker.legacy_running()
    print(f"legacy hook or daemon present={blocked}")
    step = "config.env"
    cfg = config.load()
    step = "smb.env"
    config.credentials()
    step = "SMB library"
    backup.smb_library()
    step = "local segment inventory"
    for parked, mode in [(False, "drive"), (True, "home")]:
      todo = backup.plan(cfg, backup.load_state(), parked)
      print(f"{mode} eligible segments before network and ignition checks={len(todo)}")
    return int(blocked)
  except Exception as exc:
    print(f"Preflight stopped at {step} ({type(exc).__name__})")
    return 1


if __name__ == "__main__":
  raise SystemExit(main())
