"""Optional narrow front camera relay. No encoder, recording, cabin data or model RPC."""

import logging
import os
import re
import socket
import struct
import time

from openpilot.sunnypilot.system import sonata
from openpilot.sunnypilot.system.sonata import bridge, cable

PORT = 43872
ALPN = "sonata-road/1"
HEADER = struct.Struct("!4sIIQHHBI")
ACK = struct.Struct("!I")
MAX_UNIT = 512 * 1024
START = re.compile(b"\x00\x00\x00?\x01(.)", re.DOTALL)


def access_unit(event, now):
  if event is None or not event.valid or event.which() != "qNarrowRoadEncodeData":
    return None
  encoded = event.qNarrowRoadEncodeData
  idx = encoded.idx
  if str(idx.type) != "qcameraH264" or not 0 <= now - idx.timestampSof <= 300_000_000:
    return None
  return idx.frameId, idx.encodeId, idx.timestampSof, encoded.width, encoded.height, bytes(encoded.header), bytes(encoded.data)


def camera():
  """Subscribe only while an authenticated Mac is waiting. Drop backlog in msgq."""
  from openpilot.cereal import messaging

  sock = messaging.sub_sock("qNarrowRoadEncodeData", conflate=True, timeout=200)
  while True:
    event = messaging.recv_one(sock)
    yield access_unit(event, time.monotonic_ns())


def encode(sample, expected=None):
  frame, seq, timestamp, width, height, header, data = sample
  if not (0 < width <= 4096 and 0 < height <= 2160 and timestamp > 0 and 0 < len(data) <= MAX_UNIT - len(header)):
    return None
  types = {m[1][0] & 31 for m in START.finditer(data)}
  key = 5 in types
  if key:
    if not {7, 8}.issubset(types):
      data = header + data
      if not {7, 8}.issubset({m[1][0] & 31 for m in START.finditer(data)}):
        return None
  elif seq != expected or 1 not in types:
    return None
  metadata = HEADER.pack(b"SR01", frame, seq, timestamp, width, height, key, len(data))
  return metadata + data


def send(channel, frames, active, timeout=0.30):
  """At most one frame in flight. A slow viewer loses only the video socket."""
  if channel.selected_alpn_protocol() != ALPN:
    raise ValueError("Video protocol not selected")
  channel.settimeout(timeout)
  expected = None
  last_packet = time.monotonic()
  for sample in frames:
    if not active() or time.monotonic() - last_packet >= 2:
      return
    if sample is None:
      expected = None
      continue
    packet = encode(sample, expected)
    if packet is None:
      expected = None
      continue
    channel.sendall(packet)
    last_packet = time.monotonic()
    # A fixed-size sequence echo conveys no command capability.
    ack = bytearray()
    deadline = time.monotonic() + timeout
    while len(ack) < ACK.size:
      remaining = deadline - time.monotonic()
      if remaining <= 0:
        raise TimeoutError
      channel.settimeout(remaining)
      part = channel.recv(ACK.size - len(ack))
      if not part:
        return
      ack.extend(part)
    if ACK.unpack(ack)[0] != sample[1]:
      raise ValueError("Unexpected frame acknowledgement")
    channel.settimeout(timeout)
    expected = (sample[1] + 1) & 0xFFFFFFFF


def context(folder):
  ctx = bridge.context(folder)
  ctx.set_alpn_protocols([ALPN])
  return ctx


def serve(listener, ctx, active, source=camera, allowed=cable.valid_peer):
  listener.settimeout(0.5)
  while active():
    try:
      client, peer = listener.accept()
    except TimeoutError:
      continue
    with client:
      if not allowed(peer[0]):
        continue
      try:
        client.settimeout(2)
        client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with ctx.wrap_socket(client, server_side=True) as channel:
          if channel.selected_alpn_protocol() == ALPN and active():
            send(channel, source(), active)
      except (OSError, ValueError):
        continue


def main():
  os.nice(15)
  while sonata.enabled("video"):
    try:
      device = cable.binding()
      if device:
        ctx = context(sonata.ROOT / "bridge")
        with socket.create_server((cable.HOST, PORT), backlog=1) as server:
          serve(server, ctx, lambda bound=device: sonata.enabled("video") and bound == cable.binding())
    except Exception as exc:
      logging.getLogger(__name__).warning("Sonata video idle (%s)", type(exc).__name__)
    time.sleep(2)


if __name__ == "__main__":
  main()
