"""Management IP on a native JetLink bind. Never handles a model loan or a UDC."""
from __future__ import annotations

import threading
import time
from pathlib import Path

from jetlink.comma import gadget, root

SYS_NET = Path('/sys/class/net')
RETRIES = 3


def identity() -> tuple[str, int] | None:
  name = gadget.read(gadget.GADGET_PATH / 'functions' / gadget.NET_FUNCTION / 'ifname')
  if not name or '/' in name or name in ('.', '..') or len(name) > 15:
    return None
  index = gadget.read(SYS_NET / name / 'ifindex')
  return (name, int(index)) if index.isdecimal() and int(index) > 0 else None


class Network:
  """One bounded job at a time. Only the owner thread consumes a completed job."""
  def __init__(self):
    self.thread: threading.Thread | None = None
    self.generation = 0
    self.reset()

  def reset(self) -> None:
    self.generation += 1
    self.device: tuple[str, int] | None = None
    self.attempts = 0
    self.retry = 0.0
    self.ready = False

  @property
  def busy(self) -> bool:
    return self.thread is not None and self.thread.is_alive()

  def _setup(self, generation: int, device: tuple[str, int]) -> None:
    ok = False
    try:
      if generation == self.generation and identity() == device:
        ok = root.run('net', '--usb-network', str(device[1]), timeout=8.0)
        ok = ok and gadget.net_status() == f'ok 192.168.60.1 {device[0]}'
    except Exception:
      gadget.log.exception('jetlink: management network unavailable')
    self.result = (generation, device, ok)

  def poll(self, configured: bool) -> bool:
    """Never wait for DHCP or NetworkManager on the owner's thread."""
    current = identity() if configured else None
    if current != self.device:
      self.reset()
      self.device = current
    if self.busy:
      return False
    if self.thread is not None:
      self.thread = None
      generation, device, ok = self.result
      if generation == self.generation and current == device:
        self.ready = ok
        self.retry = time.monotonic() + 5.0
    if current and not self.ready and self.attempts < RETRIES and time.monotonic() >= self.retry:
      self.attempts += 1
      self.result = (self.generation, current, False)
      self.thread = threading.Thread(target=self._setup, args=(self.generation, current), daemon=True, name='jetlink-net')
      try:
        self.thread.start()
      except RuntimeError:
        self.thread = None
        self.retry = time.monotonic() + 5.0
    return self.ready
