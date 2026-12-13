"""Validate the actual route to the server, not just the default route."""

import json
import socket
import subprocess

from openpilot.sunnypilot.system.sonata.config import Config


def output(*args: str) -> str:
  return subprocess.check_output(args, text=True, timeout=3, stderr=subprocess.DEVNULL).strip()


def allowed(cfg: Config, host: str, parked: bool) -> bool:
  try:
    (route,) = json.loads(output("ip", "-j", "-4", "route", "get", host))
    dev = route["dev"]
    if host == cfg.lan:
      if not dev.startswith("wl") or "gateway" in route:
        return False
      return output("nmcli", "-e", "no", "-g", "GENERAL.CONNECTION", "device", "show", dev) == cfg.wifi
    return not parked and bool(host) and host == cfg.remote and dev == "tailscale0"
  except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
    return False


def target(cfg: Config, parked: bool) -> str | None:
  for host in (cfg.lan, cfg.remote):
    if host and allowed(cfg, host, parked):
      try:
        with socket.create_connection((host, cfg.port), timeout=2):
          return host
      except OSError:
        pass
  return None
