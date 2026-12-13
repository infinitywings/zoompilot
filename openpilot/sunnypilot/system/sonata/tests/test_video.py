import importlib.util
import struct
import tempfile
import time
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from jetlink.comma import gadget, usbnet
from openpilot.sunnypilot import jetlink_adapter, system
from openpilot.sunnypilot.system.sonata import cable, video

SPS_PPS = b"\x00\x00\x00\x01\x67a\x00\x00\x01\x68b"
IDR = b"\x00\x00\x01\x65c"
DELTA = b"\x00\x00\x00\x01\x41d"


def sample(seq, key=False):
  return 12, seq, 15000, 526, 330, SPS_PPS if key else b"", IDR if key else DELTA


class TestVideo(TestCase):
  def test_adapter_default_off_and_independent_opt_in(self):
    with tempfile.TemporaryDirectory() as directory, patch.object(system.sonata, "ROOT", Path(directory)):
      self.assertNotIn("JETLINK_USB_NETWORK", jetlink_adapter.owner_config().env)
      (Path(directory) / "usb-network.enabled").touch()
      self.assertEqual(jetlink_adapter.owner_config().env["JETLINK_USB_NETWORK"], "1")
      self.assertFalse(system.sonata.enabled("video"))
      self.assertFalse(system.sonata.enabled("bridge"))

  @skipUnless(importlib.util.find_spec("capnp"), "optional pycapnp schema check")
  def test_real_zoompilot_frame_schema_and_camera_filter(self):
    from openpilot.cereal import log
    event = log.Event.new_message(valid=True)
    data = event.init("qNarrowRoadEncodeData")
    data.idx.frameId, data.idx.encodeId, data.idx.timestampSof, data.idx.type = 12, 42, 15000, "qcameraH264"
    data.width, data.height, data.header, data.data = 526, 330, SPS_PPS, IDR
    with log.Event.from_bytes(event.to_bytes()) as decoded:
      self.assertEqual(video.access_unit(decoded, 16000), sample(42, True))
      self.assertIsNone(video.access_unit(decoded, 310_000_000))
    event.init("cabinEncodeData")
    self.assertIsNone(video.access_unit(event, 16000))

  def test_no_delta_without_references(self):
    self.assertIsNone(video.encode(sample(1)))
    self.assertIsNone(video.encode(sample(3), 2))
    self.assertIsNone(video.encode((*sample(1)[:5], b"", IDR)))
    self.assertIsNone(video.encode((*sample(1)[:5], b"", b"x" * (video.MAX_UNIT + 1))))
    packet = video.encode(sample(2, True), 1)
    self.assertEqual(packet[video.HEADER.size:], SPS_PPS + IDR)
    self.assertEqual(video.HEADER.unpack_from(packet)[:7], (b"SR01", 12, 2, 15000, 526, 330, 1))
    self.assertEqual(video.encode((*sample(2)[:5], SPS_PPS, SPS_PPS + IDR)), packet)

  def test_gap_waits_for_next_keyframe_and_rechecks_local_switch(self):
    channel = Mock()
    channel.selected_alpn_protocol.return_value = video.ALPN
    channel.recv.side_effect = [struct.pack("!I", n) for n in (1, 2, 6)]
    active = Mock(side_effect=[True] * 5 + [False])
    video.send(channel, [sample(1, True), sample(2), sample(4), sample(5), sample(6, True), sample(7)], active)
    self.assertEqual([video.HEADER.unpack_from(c.args[0])[2] for c in channel.sendall.call_args_list], [1, 2, 6])

  def test_reject_wrong_protocol_and_bad_ack(self):
    channel = Mock()
    with self.assertRaises(ValueError):
      video.send(channel, [sample(1, True)], lambda: True)
    channel.sendall.assert_not_called()
    channel.selected_alpn_protocol.return_value = video.ALPN
    channel.recv.return_value = b"bad!"
    with self.assertRaises(ValueError):
      video.send(channel, [sample(1, True)], lambda: True)

  def test_only_current_native_network(self):
    record = {"udc": "configured", "link": "usb", "at": time.monotonic(), "usb_network": {"ready": True}}
    with patch.object(gadget, "owner_status", return_value=record), patch.object(usbnet, "identity", return_value=("usb4", 9)), \
        patch.object(gadget, "usb_network_profile", return_value=True), patch("socket.if_nametoindex", return_value=9), \
        patch.object(cable, "local_address", return_value=cable.HOST):
      self.assertEqual(cable.binding(), ("usb4", 9))
      for key, value in [("link", "cable"), ("udc", "disconnected"), ("at", 0), ("stopping", True), ("usb_network", {})]:
        with patch.dict(record, {key: value}):
          self.assertIsNone(cable.binding())
    self.assertTrue(cable.valid_peer("192.168.60.24"))
    for address in ("192.168.60.1", "192.168.60.255", "192.168.60.0", "100.70.1.3", "10.1.1.2"):
      self.assertFalse(cable.valid_peer(address))
