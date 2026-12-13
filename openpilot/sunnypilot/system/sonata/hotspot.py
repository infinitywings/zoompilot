"""Allow NetworkManager to rejoin a saved Wi-Fi network after a drive."""

import logging
import subprocess

from openpilot.sunnypilot.system import sonata
from openpilot.sunnypilot.system.sonata.worker import run

DELAY = 120


class Hotspot:
  def __init__(self):
    self.armed = False
    self.since: float | None = None

  def tick(self, parked: bool | None, now: float) -> None:
    if parked is not True:
      self.armed = parked is False
      self.since = None
      return
    if not self.armed:
      return
    if self.since is None:
      self.since = now
    if now - self.since < DELAY:
      return

    active = subprocess.check_output(["nmcli", "-t", "-f", "NAME", "con", "show", "--active"], text=True, timeout=5, stderr=subprocess.DEVNULL)
    self.armed = False  # One decision per drive. Respect a subsequent manual re-enable.
    if "Hotspot" in active.splitlines() and sonata.enabled("hotspot") and sonata.offroad() is True:
      subprocess.run(["sudo", "-n", "nmcli", "con", "down", "Hotspot"], check=True, capture_output=True, timeout=15)
      logging.getLogger("hotspot").info("Stopped Hotspot after %d seconds offroad", DELAY)


def main() -> None:
  run("hotspot", 5, Hotspot().tick)
