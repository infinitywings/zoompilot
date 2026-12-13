"""Optional short pause of managed home uploads. Never change the local policy."""

import math
import time
from pathlib import Path

from openpilot.sunnypilot.system import sonata

BOOT = Path("/proc/sys/kernel/random/boot_id")
LIMIT = 60


def allowed() -> bool:
  return sonata.enabled("bridge") and (sonata.ROOT / "bridge" / "allow-backup").is_file()


def remaining() -> int:
  try:
    path = sonata.ROOT / "bridge" / "pause"
    if not allowed() or not path.is_file():
      return 0
    boot, until = path.read_text().split()
    seconds = float(until) - time.monotonic()
    if 0 < seconds <= LIMIT and boot == BOOT.read_text().strip():
      return math.ceil(seconds)
  except (OSError, ValueError):
    pass
  return 0


def set_pause(paused: bool) -> int:
  if not allowed() or not sonata.enabled("backup") or sonata.offroad() is not True or sonata.legacy_hook():
    raise PermissionError
  path = sonata.ROOT / "bridge" / "pause"
  if paused:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(f"{BOOT.read_text().strip()} {time.monotonic() + LIMIT}")
    tmp.replace(path)
  else:
    path.unlink(missing_ok=True)
  return remaining()
