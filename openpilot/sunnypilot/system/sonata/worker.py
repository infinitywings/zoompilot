"""Helpers imported only inside the managed child processes."""

import fcntl
import logging
import os
import subprocess
import time
from collections.abc import Callable
from logging.handlers import RotatingFileHandler

from openpilot.sunnypilot.system import sonata


def legacy_running() -> bool:
  if sonata.legacy_hook():
    return True
  # A running legacy daemon survives edits to continue.sh. Fail closed on pgrep errors.
  result = subprocess.run(["pgrep", "-f", r"(^| )/data/comma-backup/comma_backup\.py( |$)"], capture_output=True, timeout=3)
  return result.returncode != 1


def run(service: str, poll: float, tick: Callable[[bool | None, float], None]) -> None:
  os.umask(0o077)
  logger = logging.getLogger(service)
  logger.propagate = False
  logger.setLevel(logging.INFO)
  with (sonata.ROOT / f"{service}.lock").open("a") as lock:
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
      return
    handler = RotatingFileHandler(sonata.ROOT / f"{service}.log", maxBytes=2 * 1024 * 1024, backupCount=1, delay=True)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logger.addHandler(handler)
    try:
      while sonata.enabled(service):
        try:
          if legacy_running():
            tick(None, time.monotonic())
            logger.warning("Paused while the legacy backup hook or process is present")
          else:
            tick(sonata.offroad(), time.monotonic())
        except Exception as exc:
          # SMB exceptions can contain host names, paths and account details.
          logger.warning("Paused until next poll (%s)", type(exc).__name__)
        time.sleep(poll)
    finally:
      logger.removeHandler(handler)
      handler.close()
