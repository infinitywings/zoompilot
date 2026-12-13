"""Back up finished segments through a private SMB configuration."""

import errno
import json
import logging
import os
import re
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from openpilot.sunnypilot.system import sonata
from openpilot.sunnypilot.system.sonata import config, lease, network, worker

REALDATA = Path("/data/media/0/realdata")
SEGMENT = re.compile(r"[0-9a-f]{8}--[0-9a-f]{10}--[0-9]+")
SETTLE = 60
CHUNK = 4 * 1024 * 1024
LOG = logging.getLogger("backup")


@dataclass(frozen=True)
class Segment:
  path: Path
  mtime: float
  files: tuple[str, ...] = ()

  def available(self, files: tuple[str, ...], cutoff: float) -> tuple[str, ...]:
    found = []
    try:
      if self.path.is_symlink() or any(self.path.glob("*.lock")):
        return ()
      for name in files:
        try:
          info = (self.path / name).lstat()
        except FileNotFoundError:
          continue
        if not stat.S_ISREG(info.st_mode) or info.st_mtime > cutoff:
          return ()
        if info.st_size:
          found.append(name)
      return tuple(found)
    except OSError:
      return ()


def segments() -> list[Segment]:
  result = []
  for path in REALDATA.iterdir():
    if SEGMENT.fullmatch(path.name):
      try:
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
          result.append(Segment(path, info.st_mtime))
      except FileNotFoundError:
        continue
  return sorted(result, key=lambda s: (s.mtime, int(s.path.name.rsplit("--", 1)[1])), reverse=True)


def load_state() -> dict:
  try:
    data = json.loads((sonata.ROOT / "state.json").read_text())
    if isinstance(data, dict) and isinstance(data.get("full"), dict) and isinstance(data.get("small"), list):
      return data
  except (FileNotFoundError, ValueError):
    pass
  return {"full": {}, "small": []}


def save_state(state: dict) -> None:
  tmp = sonata.ROOT / "state.json.tmp"
  tmp.write_text(json.dumps(state))
  tmp.replace(sonata.ROOT / "state.json")


def pending(cfg: config.Config, state: dict, parked: bool, now: float, boot: float) -> list[Segment]:
  items = segments()
  present = {s.path.name for s in items}
  state["full"] = {k: v for k, v in state["full"].items() if k in present}
  state["small"] = [k for k in state["small"] if isinstance(k, str) and k in present]
  if "partial" in state:
    partial = state.pop("partial")
    if isinstance(partial, dict):
      state["partial"] = {k: v for k, v in partial.items() if k in present}
  if parked:
    # Newest route first, then ascending segment number within the route.
    routes = {}
    for s in items:
      routes.setdefault(s.path.name.rsplit("--", 1)[0], -s.mtime)
    items.sort(key=lambda s: (routes[s.path.name.rsplit("--", 1)[0]], int(s.path.name.rsplit("--", 1)[1])))
    todo = []
    for s in items:
      if s.mtime > now - SETTLE or state["full"].get(s.path.name) == " ".join(cfg.full):
        continue
      # Keep available logs even when a camera did not record. Revisit when more files appear.
      files = s.available(cfg.full, now - SETTLE)
      if files and (files == cfg.full or state.get("partial", {}).get(s.path.name) != " ".join(files)):
        todo.append(Segment(s.path, s.mtime, files))
    return todo
  if not cfg.small:
    return []
  done = set(state["small"]) | set(state["full"])
  # Even an old-looking newest segment may be open for recording.
  return [s for s in items[1:] if boot <= s.mtime <= now - 20 and s.path.name not in done and s.available(cfg.small, now - 20) == cfg.small]


def smb_library():
  # Only the backup worker loads the private Python dependencies.
  lib = str(sonata.ROOT / "lib")
  if lib not in sys.path:
    sys.path.insert(0, lib)
  import smbclient

  return smbclient


def upload(smb, src: Path, dest: str, port: int, check: Callable[[], None]) -> int:
  check()
  with os.fdopen(os.open(src, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
    before = os.fstat(stream.fileno())
    if not stat.S_ISREG(before.st_mode) or not before.st_size:
      raise OSError("Invalid source")
    try:
      if smb.stat(dest, port=port).st_size == before.st_size:
        return 0
    except OSError as exc:
      if exc.errno != errno.ENOENT:
        raise

    part = dest + ".part"
    with smb.open_file(part, mode="wb", port=port) as out:
      while chunk := stream.read(CHUNK):
        check()
        if out.write(chunk) != len(chunk):
          raise OSError("Short SMB write")
    after = src.lstat()
    if not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size:
      raise OSError("Source changed")
    if smb.stat(part, port=port).st_size != before.st_size:
      raise OSError("Size mismatch")
    check()
    smb.replace(part, dest, port=port)
    return before.st_size


def transfer(cfg: config.Config, parked: bool, host: str, todo: list[Segment], state: dict) -> None:
  def check():
    if not sonata.enabled("backup") or sonata.offroad() is not parked or (parked and lease.remaining()) or not network.allowed(cfg, host, parked):
      raise InterruptedError("Mode or network changed")

  username, password = config.credentials()
  smb = smb_library()
  sent = 0
  completed = 0
  try:
    check()
    smb.register_session(host, port=cfg.port, username=username, password=password, connection_timeout=15)
    for segment in todo:
      if sonata.legacy_hook():
        raise InterruptedError("Legacy hook restored")
      check()
      name = segment.path.name
      day = datetime.fromtimestamp(segment.mtime, cfg.zone).date().isoformat()
      directory = rf"\\{host}\{cfg.share}\{cfg.dest}\{day}\{name}"
      smb.makedirs(directory, exist_ok=True, port=cfg.port)
      files = segment.files if parked else cfg.small
      for filename in files:
        sent += upload(smb, segment.path / filename, directory + "\\" + filename, cfg.port, check)
      check()
      if parked and files == cfg.full:
        state["full"][name] = " ".join(files)
        state.get("partial", {}).pop(name, None)
      elif parked:
        state.setdefault("partial", {})[name] = " ".join(files)
      else:
        state["small"].append(name)
      save_state(state)
      completed += 1
  finally:
    LOG.info("%s completed=%d bytes=%d", "home" if parked else "drive", completed, sent)
    smb.reset_connection_cache(fail_on_error=False)


class Backup:
  def __init__(self):
    self.since: float | None = None

  def tick(self, parked: bool | None, now: float) -> None:
    if parked is True:
      if self.since is None:
        self.since = now
      if now - self.since < SETTLE or lease.remaining():
        return
    else:
      self.since = None
      if parked is None:
        return
    cfg = config.load()
    state = load_state()
    todo = plan(cfg, state, parked)
    if todo and (host := network.target(cfg, parked)):
      transfer(cfg, parked, host, todo, state)


def plan(cfg: config.Config, state: dict, parked: bool) -> list[Segment]:
  # Match filesystem timestamps using the wall clock. Delays use monotonic time.
  wall = time.clock_gettime(time.CLOCK_REALTIME)
  uptime = time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
  return pending(cfg, state, parked, wall, wall - uptime)


def main() -> None:
  os.nice(19)
  try:
    subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], capture_output=True, timeout=3)
  except (OSError, subprocess.SubprocessError):
    pass
  worker.run("backup", 30, Backup().tick)
