"""Optional single-peer IP service. JetLink retains exclusive ownership of USB."""

import asyncio
import ipaddress
import json
import logging
import os
from pathlib import Path
import secrets
import ssl
import time

from openpilot.sunnypilot.system import sonata
from openpilot.sunnypilot.system.sonata import cable
from openpilot.sunnypilot.system.sonata.telemetry import Source

PORT = 43871
TTL = 5.0
MAX_LINE = 1024


def address(path: Path) -> str:
  ip = ipaddress.IPv4Address(path.read_text().strip())
  ranges = ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16")
  if not any(ip in ipaddress.IPv4Network(net) for net in ranges):
    raise ValueError("An explicit local IPv4 address is required")
  return str(ip)


def context(folder: Path):
  key = folder / "identity.key"
  if key.is_symlink() or key.stat().st_mode & 0o077:
    raise PermissionError("Private key permissions")
  ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  ctx.minimum_version = ssl.TLSVersion.TLSv1_3
  ctx.verify_mode = ssl.CERT_REQUIRED
  ctx.load_verify_locations(cafile=str(folder / "ca.pem"))
  ctx.load_cert_chain(folder / "identity.pem", key, password=b"")
  return ctx


def dispatch(source, op: str):
  if op == "ping":
    return {"pong": True}
  if op == "status":
    return source.read()
  if op == "location" and (sonata.ROOT / "bridge" / "allow-location").is_file():
    return source.read(coordinates=True)["gps"]
  if op in ("backup.pause", "backup.resume"):
    return source.backup_pause(op == "backup.pause")
  raise PermissionError


async def session(reader, writer, source, device=None):
  # One fresh challenge per operation. An expired, reordered or repeated request
  # closes this session before the operation is dispatched.
  seq = 0
  reply = {}
  next_read = 0.0
  while sonata.enabled("bridge"):
    token = secrets.token_hex(16)
    issued = time.monotonic()
    writer.write(json.dumps({"v": 1, "id": seq, "next": token, **reply}, allow_nan=False).encode() + b"\n")
    await asyncio.wait_for(writer.drain(), TTL)
    line = await asyncio.wait_for(reader.readline(), TTL)
    if not line or len(line) > MAX_LINE or not line.endswith(b"\n") or time.monotonic() - issued >= TTL:
      return
    req = json.loads(line)
    seq += 1
    if not isinstance(req, dict) or set(req) != {"v", "id", "token", "op"}:
      return
    if type(req["v"]) is not int or req["v"] != 1 or type(req["id"]) is not int or req["id"] != seq:
      return
    if req["token"] != token or not isinstance(req["op"], str):
      return
    # Limit request rate without adding artificial latency to each snapshot.
    if next_read > time.monotonic():
      await asyncio.sleep(max(0, next_read - time.monotonic()))
    next_read = time.monotonic() + 0.2
    if not sonata.enabled("bridge") or time.monotonic() - issued >= TTL:
      return
    if device and device != cable.binding():
      return
    try:
      reply = {"ok": True, "data": dispatch(source, req["op"])}
    except PermissionError:
      reply = {"ok": False, "error": "not_allowed"}
    except Exception:
      reply = {"ok": False, "error": "unavailable"}


async def serve(host, port, ctx, source, ready=None):
  # A read-only dashboard and a foreground command can coexist. All cereal
  # reads stay on the event loop's thread. No worker runs inside modeld.
  slots = asyncio.Semaphore(3)
  device = cable.binding() if host == cable.HOST else None
  if host == cable.HOST and not device:
    raise OSError("USB network offline")

  async def on_connect(reader, writer):
    try:
      if device and (device != cable.binding() or not cable.valid_peer(writer.get_extra_info("peername")[0])):
        return
      if not slots.locked():
        async with slots:
          await session(reader, writer, source, device)
    except (OSError, ValueError, RecursionError):
      pass
    finally:
      writer.close()

  server = await asyncio.start_server(on_connect, host, port, ssl=ctx, ssl_handshake_timeout=TTL, limit=MAX_LINE, backlog=4)
  async with server:
    # The manager owns the service lifetime. An embedded caller can supply a
    # bounded lifetime and discover an ephemeral port without probing for it.
    if device and ready is None:
      while sonata.enabled("bridge") and device == cable.binding():  # noqa: ASYNC110 - external sysfs and file signals
        await asyncio.sleep(1)
    elif ready is None:
      await server.serve_forever()
    else:
      await ready(server.sockets[0].getsockname()[1])


def main():
  os.nice(15)
  folder = sonata.ROOT / "bridge"
  while sonata.enabled("bridge"):
    try:
      ctx = context(folder)
      asyncio.run(serve(address(folder / "bind"), PORT, ctx, Source.device()))
    except Exception as exc:
      logging.getLogger(__name__).warning("Sonata bridge idle (%s)", type(exc).__name__)
      time.sleep(10)
