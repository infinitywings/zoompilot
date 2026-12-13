"""Optional, device-local Sonata services. Keep manager and UI imports lightweight."""

from pathlib import Path

ROOT = Path("/data/comma-backup")
OFFROAD = Path("/data/params/d/IsOffroad")
CONTINUE = Path("/data/continue.sh")
SERVICES = ("backup", "hotspot", "bridge", "video")


def installed() -> bool:
  try:
    return ROOT.is_dir()
  except OSError:
    return False


def offroad() -> bool | None:
  try:
    return {b"0": False, b"1": True}.get(OFFROAD.read_bytes().strip())
  except OSError:
    return None


def legacy_hook() -> bool:
  try:
    lines = CONTINUE.read_text().splitlines()
  except FileNotFoundError:
    return False
  except (OSError, UnicodeError):
    return True
  return any("/data/comma-backup/start.sh" in line and not line.lstrip().startswith("#") for line in lines)


def enabled(service: str) -> bool:
  try:
    return (ROOT / f"{service}.enabled").is_file()
  except OSError:
    return False


def set_enabled(service: str, value: bool) -> bool:
  """Return the persisted selection even when the requested change fails."""
  if service not in ("backup", "hotspot"):
    raise ValueError(service)
  marker = ROOT / f"{service}.enabled"
  try:
    if offroad() is True:
      if not value:
        marker.unlink(missing_ok=True)
      elif not legacy_hook() and (service != "backup" or all((ROOT / name).is_file() for name in ("config.env", "smb.env"))):
        marker.touch(mode=0o600)
  except OSError:
    pass
  return enabled(service)
