"""Read-only device snapshot. No message publishers, raw log export or USB access."""

import json
import math
import subprocess
import time

from openpilot.sunnypilot.system import sonata
from openpilot.sunnypilot.system.sonata import lease

TOPICS = ["deviceState", "managerState", "modelV2", "modelDataV2SP", "gpsLocationSP"]


def live(sm, topic, now, limit):
  age = now - sm.logMonoTime[topic] / 1e9
  if sm.valid[topic] and sm.logMonoTime[topic] > 0 and 0 <= age <= limit:
    return sm[topic], round(age * 1000)
  return None, None


def number(value, minimum, maximum, scale=1):
  if math.isfinite(value) and minimum <= value <= maximum:
    return round(value * scale, 3)
  return None


def inference(sm, status, now):
  model, age = live(sm, "modelV2", now, 0.25)
  ext, _ = live(sm, "modelDataV2SP", now, 0.25)
  accel = str(ext.zoompilot.acceleratorState) if ext is not None else None
  runtime = status.runtime()
  _, owner = status.owner_record()
  # A prepared engine, a configured USB device and active inference are different.
  selected = "unknown"
  if model is not None and accel is not None:
    if model.big and accel == "running" and runtime.active and runtime.state == "running":
      selected = "jetlink"
    elif not model.big and accel in ("none", "ready", "joining", "retrying", "unavailable") and not runtime.active:
      selected = "small"
  return {
    "source": selected,
    "age_ms": age,
    "accelerator": accel,
    "runtime": runtime.state,
    "runtime_active": runtime.active,
    "usb_configured": owner.get("udc") == "configured" if owner and not owner.get("stopping") else None,
    "execution_ms": number(model.modelExecutionTime, 0, 60, 1000) if model is not None else None,
    "frame_drop_pct": number(model.frameDropPerc, 0, 100) if model is not None else None,
  }


def position(sm, now, coordinates):
  gps, age = live(sm, "gpsLocationSP", now, 0.5)
  if gps is None:
    return {"source": "comma", "state": "unknown", "age_ms": None}
  state = "no_fix"
  if gps.hasFix:
    state = "fix" if gps.gpsOK else ("estimated" if gps.fused else "no_fix")
  data = {"source": "comma", "state": state, "age_ms": age, "fused": bool(gps.fused)}
  if state in ("fix", "estimated"):
    data["accuracy_m"] = number(gps.horizontalAccuracy, 0.001, 100000)
    if coordinates and -90 <= gps.latitude <= 90 and -180 <= gps.longitude <= 180:
      data.update(latitude=gps.latitude, longitude=gps.longitude)
  return data


def inventory():
  # Totals for the retained segments, not the number of files on the NAS.
  path = sonata.ROOT / "state.json"
  try:
    if path.stat().st_size > 2_000_000:
      return None
    state = json.loads(path.read_bytes())
    if isinstance(state, dict) and isinstance(state.get("small"), list) and isinstance(state.get("full"), dict) and isinstance(state.get("partial", {}), dict):
      return {k: len(state.get(k, {})) for k in ("small", "full", "partial")}
  except (OSError, ValueError):
    pass
  return None


def hotspot_active():
  try:
    result = subprocess.check_output(["nmcli", "-t", "-f", "NAME", "con", "show", "--active"], timeout=0.8, stderr=subprocess.DEVNULL)
    return b"Hotspot" in result.splitlines()
  except (subprocess.SubprocessError, OSError):
    return None


class Source:
  def __init__(self, sm, status):
    self.sm, self.status = sm, status
    self.refresh_at = 0
    self.tethering = self.counts = None

  @classmethod
  def device(cls):
    from jetlink.openpilot import status
    from openpilot.cereal import messaging

    return cls(messaging.SubMaster(TOPICS, frequency=5), status)

  def read(self, coordinates=False):
    if time.monotonic() >= self.refresh_at:
      self.tethering, self.counts = hotspot_active(), inventory()
      self.refresh_at = time.monotonic() + 5
    self.sm.update(0)
    now = time.monotonic()
    device, age = live(self.sm, "deviceState", now, 2)
    manager, _ = live(self.sm, "managerState", now, 2)
    workers = {p.name: p.running for p in manager.processes if p.name.startswith("sonata_")} if manager is not None else {}
    return {
      "device": {
        "started": device.started,
        "age_ms": age,
        "thermal": str(device.thermalStatus),
        "network": str(device.networkType),
        "disk_free_pct": number(device.freeSpacePercent, 0, 100),
      }
      if device is not None
      else None,
      "model": inference(self.sm, self.status, now),
      "gps": position(self.sm, now, coordinates),
      "backup": {"enabled": sonata.enabled("backup"), "running": workers.get("sonata_backup"), "pause_s": lease.remaining(), "segments": self.counts},
      "hotspot": {"active": self.tethering, "auto_off": sonata.enabled("hotspot"), "running": workers.get("sonata_hotspot")},
    }

  def backup_pause(self, pause):
    self.sm.update(0)
    now = time.monotonic()
    device, _ = live(self.sm, "deviceState", now, 1)
    manager, _ = live(self.sm, "managerState", now, 2)
    if device is None or device.started or manager is None or not any(p.name == "sonata_backup" and p.running for p in manager.processes):
      raise PermissionError
    return {"pause_s": lease.set_pause(pause)}
