"""Read settings as data, including the old script's literal CONFIG defaults."""

import ast
from dataclasses import dataclass
from ipaddress import IPv4Address
from pathlib import Path
from zoneinfo import ZoneInfo

from openpilot.sunnypilot.system import sonata

SMALL = ("qlog.zst", "qcamera.ts")
FULL = ("fcamera.hevc", "rlog.zst", *SMALL)


def read_env(path: Path) -> dict[str, str]:
  values = {}
  for line in path.read_text().splitlines():
    if line.strip() and not line.lstrip().startswith("#"):
      key, value = line.split("=", 1)
      values[key.strip()] = value.strip()
  return values


def legacy_defaults(path: Path) -> dict[str, str]:
  if not path.is_file():
    return {}
  for node in ast.parse(path.read_text()).body:
    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "CONFIG" for t in node.targets):
      values = ast.literal_eval(node.value)
      if isinstance(values, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in values.items()):
        return values
  raise ValueError("Unsupported legacy CONFIG")


def component(value: str) -> str:
  if not value or value in (".", "..") or any(c in value for c in '\\/:*?"<>|\0'):
    raise ValueError("Invalid SMB path component")
  return value


@dataclass(frozen=True)
class Config:
  lan: str
  remote: str
  port: int
  share: str
  dest: str
  wifi: str
  zone: ZoneInfo
  full: tuple[str, ...]
  small: tuple[str, ...]


def load() -> Config:
  cfg = read_env(sonata.ROOT / "config.env")
  if cfg.get("USE_LEGACY_DEFAULTS") == "1":
    cfg = legacy_defaults(sonata.ROOT / "comma_backup.py") | cfg
  full = tuple(cfg.get("FILES", " ".join(FULL)).split())
  small = tuple(cfg.get("ONROAD_FILES", " ".join(SMALL)).split())
  port = int(cfg.get("SMB_PORT", 445))
  if not full or not set(full) <= set(FULL) or not set(small) <= set(SMALL).intersection(full):
    raise ValueError("Invalid file selection")
  if not 1 <= port <= 65535 or not cfg.get("HOME_WIFI"):
    raise ValueError("Invalid port or missing home connection")
  remote = cfg.get("SMB_HOST_REMOTE")
  return Config(
    str(IPv4Address(cfg["SMB_HOST"])),
    str(IPv4Address(remote)) if remote else "",
    port,
    component(cfg["SMB_SHARE"]),
    component(cfg.get("SMB_DEST", "comma")),
    cfg["HOME_WIFI"],
    ZoneInfo(cfg.get("TZ", "UTC")),
    full,
    small,
  )


def credentials() -> tuple[str, str]:
  path = sonata.ROOT / "smb.env"
  if path.is_symlink() or path.stat().st_mode & 0o077:
    raise PermissionError("SMB credentials must be private")
  data = read_env(path)
  if not data.get("SMB_USER") or not data.get("SMB_PASS"):
    raise ValueError("Missing credentials")
  return data["SMB_USER"], data["SMB_PASS"]
