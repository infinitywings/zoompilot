import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from openpilot.sunnypilot.system import sonata
from openpilot.sunnypilot.system.sonata import backup, bridge, lease, telemetry


class FakeMessages(dict):
  def __init__(self):
    super().__init__(
      deviceState=NS(started=False, thermalStatus="ok", networkType="wifi", freeSpacePercent=46.0),
      managerState=NS(processes=[NS(name="sonata_backup", running=True), NS(name="sonata_hotspot", running=False)]),
      modelV2=NS(big=True, modelExecutionTime=0.031, frameDropPerc=0.5),
      modelDataV2SP=NS(zoompilot=NS(acceleratorState="running")),
      gpsLocationSP=NS(latitude=12.0, longitude=34.0, hasFix=True, gpsOK=True, fused=True, horizontalAccuracy=3.0),
    )
    self.valid = dict.fromkeys(self, True)
    self.logMonoTime = dict.fromkeys(self, time.monotonic_ns())

  def update(self, timeout=0):
    pass


class TestBridge(unittest.TestCase):
  def setUp(self):
    self.root = Path(self.enterContext(TemporaryDirectory()))
    self.folder = self.root / "bridge"
    self.folder.mkdir()
    self.enterContext(patch.multiple(sonata, ROOT=self.root, OFFROAD=self.root / "mode", CONTINUE=self.root / "continue.sh"))
    self.enterContext(patch.object(lease, "BOOT", self.root / "boot"))
    self.enterContext(patch.object(telemetry, "hotspot_active", return_value=True))
    lease.BOOT.write_text("test-boot")
    sonata.OFFROAD.write_text("1")
    (self.root / "bridge.enabled").touch()
    (self.root / "backup.enabled").touch()
    self.sm = FakeMessages()
    self.runtime = NS(active=True, state="running")
    status = NS(runtime=lambda: self.runtime, owner_record=lambda: (None, {"udc": "configured"}))
    self.source = telemetry.Source(self.sm, status)

  def test_explicit_local_bind(self):
    bind = self.folder / "bind"
    for addr in ("0.0.0.0", "255.255.255.255", "203.0.113.1", "localhost"):
      bind.write_text(addr)
      with self.assertRaises(ValueError):
        bridge.address(bind)
    bind.write_text("127.0.0.1\n")
    self.assertEqual(bridge.address(bind), "127.0.0.1")

  def test_status_minimizes_data(self):
    (self.root / "state.json").write_text(json.dumps({"small": ["private_route"], "full": {"private_route": "a"}}))
    data = self.source.read()
    self.assertEqual(data["model"]["source"], "jetlink")
    self.assertEqual(data["model"]["execution_ms"], 31.0)
    self.assertTrue(data["hotspot"]["active"])
    self.assertTrue(data["backup"]["running"])
    self.assertEqual(data["backup"]["segments"]["small"], 1)
    self.assertNotIn("private_route", json.dumps(data))
    self.assertNotIn("latitude", json.dumps(data))
    self.assertNotIn("longitude", json.dumps(data))

  @unittest.skipUnless(importlib.util.find_spec("capnp"), "optional pycapnp schema check")
  def test_serialized_zoompilot_messages(self):
    from openpilot.cereal import log

    for topic in telemetry.TOPICS:
      event = log.Event.new_message(valid=True)
      payload = event.init(topic)
      attrs = vars(self.sm[topic]).copy()
      if topic == "managerState":
        attrs["processes"] = [vars(proc) for proc in attrs["processes"]]
      if topic == "modelDataV2SP":
        attrs["zoompilot"] = vars(attrs["zoompilot"])
      payload.from_dict(attrs)
      reader = self.enterContext(log.Event.from_bytes(event.to_bytes()))
      self.sm[topic] = getattr(reader, topic)
    self.sm.logMonoTime = dict.fromkeys(self.sm, time.monotonic_ns())
    sample = json.loads(json.dumps(self.source.read(), allow_nan=False))
    self.assertEqual(sample["model"]["source"], "jetlink")
    self.assertEqual(sample["device"]["network"], "wifi")
    self.assertEqual(sample["gps"]["state"], "fix")
    self.assertIs(sample["backup"]["running"], True)

  def test_ready_does_not_mean_active(self):
    self.runtime.active = False
    self.runtime.state = "ready"
    self.sm["modelDataV2SP"].zoompilot.acceleratorState = "ready"
    self.assertEqual(self.source.read()["model"]["source"], "unknown")
    self.sm["modelV2"].big = False
    self.assertEqual(self.source.read()["model"]["source"], "small")
    self.sm.logMonoTime["modelV2"] -= 1_000_000_000
    self.assertEqual(self.source.read()["model"]["source"], "unknown")

  def test_stale_or_invalid_data_not_folded_into_current_state(self):
    self.sm.valid["modelDataV2SP"] = False
    self.sm.logMonoTime["gpsLocationSP"] -= 1_000_000_000
    self.sm.logMonoTime["deviceState"] = time.monotonic_ns() + 1_000_000_000
    data = self.source.read(coordinates=True)
    self.assertIsNone(data["device"])
    self.assertEqual(data["model"]["source"], "unknown")
    self.assertEqual(data["gps"]["state"], "unknown")
    self.assertNotIn("latitude", data["gps"])

  def test_location_separate_consent_and_fix_quality(self):
    with self.assertRaises(PermissionError):
      bridge.dispatch(self.source, "location")
    (self.folder / "allow-location").touch()
    self.assertNotIn("latitude", bridge.dispatch(self.source, "status")["gps"])
    self.assertEqual(bridge.dispatch(self.source, "location")["latitude"], 12)
    gps = self.sm["gpsLocationSP"]
    gps.gpsOK = False
    self.assertEqual(bridge.dispatch(self.source, "location")["state"], "estimated")
    gps.fused = False
    self.assertNotIn("latitude", bridge.dispatch(self.source, "location"))
    gps.latitude, gps.gpsOK = float("nan"), True
    self.assertNotIn("latitude", bridge.dispatch(self.source, "location"))

  def test_pause_rejected_by_default_and_onroad(self):
    with self.assertRaises(PermissionError):
      self.source.backup_pause(True)
    (self.folder / "allow-backup").touch()
    for started, mode in [(True, "1"), (False, "0"), (False, "bad")]:
      self.sm["deviceState"].started = started
      sonata.OFFROAD.write_text(mode)
      with self.assertRaises(PermissionError):
        self.source.backup_pause(True)
    sonata.OFFROAD.write_text("1")
    self.sm.valid["managerState"] = False
    with self.assertRaises(PermissionError):
      self.source.backup_pause(True)
    self.assertFalse((self.folder / "pause").exists())

  def test_pause_expires_without_changing_existing_switches(self):
    (self.folder / "allow-backup").touch()
    self.assertEqual(self.source.backup_pause(True)["pause_s"], lease.LIMIT)
    job = backup.Backup()
    with patch.object(backup, "plan", return_value=[]) as plan, patch.object(backup.config, "load"):
      job.tick(True, 0)
      job.tick(True, 70)
      plan.assert_not_called()
      self.source.backup_pause(False)
      job.tick(True, 71)
      plan.assert_called_once()
    self.source.backup_pause(True)
    with patch.object(lease.time, "monotonic", return_value=time.monotonic() + lease.LIMIT + 1):
      self.assertEqual(lease.remaining(), 0)
    lease.BOOT.write_text("next-boot")
    self.assertEqual(lease.remaining(), 0)
    self.assertTrue(sonata.enabled("backup"))

  def test_pause_interrupts_before_smb_session(self):
    (self.folder / "allow-backup").touch()
    self.source.backup_pause(True)
    smb = Mock()
    with patch.object(backup.config, "credentials", return_value=("test", "dummy")), patch.object(backup, "smb_library", return_value=smb):
      with self.assertRaises(InterruptedError):
        backup.transfer(Mock(), True, "dummy", [], {})
    smb.register_session.assert_not_called()

  def test_no_general_commands(self):
    for op in ("hotspot.off", "vehicle", "shell", "backup.enable", "gps"):
      with self.assertRaises(PermissionError):
        bridge.dispatch(self.source, op)
