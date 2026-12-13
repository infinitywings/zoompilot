import errno
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from openpilot.sunnypilot.system import sonata
from openpilot.sunnypilot.system.sonata import __main__ as preflight
from openpilot.sunnypilot.system.sonata import backup, config, hotspot, network, worker


class DiskSMB:
  """Map SMB calls to a temporary directory, with no network or device access."""

  def __init__(self, root):
    self.root = root
    self.writes = []
    self.register_session = Mock()
    self.reset_connection_cache = Mock()

  def local(self, name):
    return self.root.joinpath(*PureWindowsPath(name).parts[1:])

  def makedirs(self, name, *, exist_ok, port):
    self.local(name).mkdir(parents=True, exist_ok=exist_ok)

  def open_file(self, name, *, mode, port):
    self.writes.append(name)
    return self.local(name).open(mode)

  def stat(self, name, *, port):
    return self.local(name).stat()

  def replace(self, src, dst, *, port):
    self.local(src).replace(self.local(dst))


class TestServices(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)
    self.data = self.root / "realdata"
    self.data.mkdir()
    self.enterContext(patch.multiple(sonata, ROOT=self.root, OFFROAD=self.root / "IsOffroad", CONTINUE=self.root / "continue.sh"))
    self.enterContext(patch.object(backup, "REALDATA", self.data))
    self.settings = self.root / "config.env"
    self.settings.write_text("SMB_HOST=192.0.2.1\nSMB_HOST_REMOTE=192.0.2.2\nHOME_WIFI=Test Network\nSMB_SHARE=test\n")
    self.cfg = config.load()
    self.login = self.root / "smb.env"
    self.login.write_text("SMB_USER=test\nSMB_PASS=placeholder\n")
    self.login.chmod(0o600)
    self.smb = DiskSMB(self.root / "share")
    self.enterContext(patch.object(backup, "smb_library", return_value=self.smb))
    self.allowed = self.enterContext(patch.object(network, "allowed", return_value=True))
    self.park(True)

  def park(self, parked):
    sonata.OFFROAD.write_bytes(b"1" if parked else b"0")

  def segment(self, n, mt, route="0000000000"):
    path = self.data / f"00000000--{route}--{n}"
    path.mkdir()
    for name in self.cfg.full:
      (path / name).write_bytes(name.encode())
      os.utime(path / name, (mt, mt))
    os.utime(path, (mt, mt))
    return path

  def todo(self, parked=False):
    return backup.pending(self.cfg, backup.load_state(), parked, now=10000, boot=8000)

  def send(self, parked):
    sonata.set_enabled("backup", True)
    self.park(parked)
    state = backup.load_state()
    todo = backup.pending(self.cfg, state, parked, now=10000, boot=8000)
    backup.transfer(self.cfg, parked, self.cfg.lan, todo, state)

  def test_migration_reads_only_the_literal_and_honors_overrides(self):
    (self.root / "comma_backup.py").write_text('raise RuntimeError()\nCONFIG = {"SMB_HOST":"192.0.2.1", "SMB_SHARE":"old"}\n')
    self.settings.write_text("USE_LEGACY_DEFAULTS=1\nHOME_WIFI=test\nSMB_SHARE=new\n")
    self.assertEqual(config.load().share, "new")
    self.assertEqual(config.load().lan, self.cfg.lan)

  def test_reject_unsafe_settings(self):
    for option in ("ONROAD_FILES=fcamera.hevc", "FILES=../smb.env", "SMB_DEST=..", "SMB_HOST=not-an-ip", "HOME_WIFI="):
      with self.subTest(option=option):
        self.settings.write_text(self.settings.read_text().split("#")[0] + "# overrides\n" + option + "\n")
        with self.assertRaises(ValueError):
          config.load()

  def test_selection_order_and_current_boot(self):
    old = self.segment(0, 7500, "0000000001")
    a, b, c = self.segment(0, 8400), self.segment(1, 9000), self.segment(2, 9300)
    self.assertEqual([s.path for s in self.todo()], [b, a])
    self.assertEqual([s.path for s in self.todo(True)], [a, b, c, old])

  def test_incomplete_locked_recent_and_symlink_are_not_ready(self):
    a, b, c, d = [self.segment(i, 9000 + 10 * i) for i in range(4)]
    self.segment(4, 9999)
    (a / "qlog.zst").unlink()
    (b / "rlog.lock").touch()
    os.utime(c / "qcamera.ts", (9990, 9990))
    (d / "qlog.zst").unlink()
    (d / "qlog.zst").symlink_to(self.login)
    for path in (a, b, c, d):
      os.utime(path, (9000, 9000))
    self.assertEqual(self.todo(), [])
    self.assertEqual([s.path for s in self.todo(True)], [a])

  def test_missing_camera_keeps_logs_and_later_fills_the_gap(self):
    segment = self.segment(0, 9000)
    camera = segment / "fcamera.hevc"
    camera.unlink()
    os.utime(segment, (9000, 9000))
    self.send(True)
    state = backup.load_state()
    self.assertNotIn(segment.name, state["full"])
    self.assertIn("rlog.zst", state["partial"][segment.name])
    self.assertEqual(len(self.smb.writes), 3)
    self.assertEqual(self.todo(True), [])
    camera.write_bytes(b"new footage")
    os.utime(camera, (9000, 9000))
    os.utime(segment, (9000, 9000))
    self.send(True)
    state = backup.load_state()
    self.assertIn(segment.name, state["full"])
    self.assertNotIn(segment.name, state["partial"])
    self.assertEqual(len(self.smb.writes), 4)

  def test_small_then_full_resume_existing_state_and_prune(self):
    a = self.segment(0, 9000)
    self.segment(1, 9999)
    backup.save_state({"full": {"deleted": "old"}, "small": ["gone"]})
    self.send(False)
    self.assertEqual(backup.load_state(), {"full": {}, "small": [a.name]})
    self.assertEqual(len(self.smb.writes), 2)
    self.assertEqual(self.todo(), [])
    self.send(True)
    self.assertEqual(backup.load_state()["full"], {a.name: " ".join(self.cfg.full)})
    self.assertEqual(len(self.smb.writes), 4)
    self.assertEqual(self.todo(True), [])
    for name in self.cfg.full:
      self.assertEqual((self.smb.root / "comma" / "1970-01-01" / a.name / name).read_bytes(), (a / name).read_bytes())

  def test_no_credentials_or_insecure_permissions(self):
    self.segment(0, 9000)
    self.login.chmod(0o644)
    with self.assertRaises(PermissionError):
      self.send(True)
    self.login.unlink()
    with self.assertRaises(FileNotFoundError):
      self.send(True)
    self.smb.register_session.assert_not_called()

  def test_drop_network_mid_file_then_resume(self):
    a = self.segment(0, 9000)
    self.allowed.side_effect = lambda *args: not any(self.smb.root.rglob("*.part"))
    with self.assertRaises(InterruptedError):
      self.send(True)
    self.assertFalse(backup.load_state()["full"])
    self.assertEqual(list(self.smb.root.rglob("fcamera.hevc")), [])
    self.allowed.side_effect = None
    self.send(True)
    self.assertIn(a.name, backup.load_state()["full"])
    self.assertEqual(list(self.smb.root.rglob("*.part")), [])

  def test_ignition_during_transfer_aborts_before_publish(self):
    self.segment(0, 9000)
    self.allowed.side_effect = lambda *args: self.park(False) or True
    with self.assertRaises(InterruptedError):
      self.send(True)
    self.assertFalse(backup.load_state()["full"])
    self.assertFalse(self.smb.writes)

  def test_existing_destination_survives_failure(self):
    a = self.segment(0, 9000)
    dest = r"\\host\share\old"
    self.smb.root.mkdir()
    self.smb.local(dest).write_bytes(b"previous")
    with patch.object(self.smb, "replace", side_effect=OSError(errno.EIO, "offline")), self.assertRaises(OSError):
      backup.upload(self.smb, a / "qcamera.ts", dest, 445, lambda: None)
    self.assertEqual(self.smb.local(dest).read_bytes(), b"previous")

  def test_truncated_part_is_never_promoted(self):
    self.segment(0, 9000)
    original_stat = self.smb.stat

    def truncated(name, *, port):
      return Mock(st_size=1) if name.endswith(".part") else original_stat(name, port=port)

    with patch.object(self.smb, "stat", side_effect=truncated), self.assertRaises(OSError):
      self.send(True)
    self.assertFalse(backup.load_state()["full"])
    self.assertEqual(list(self.smb.root.rglob("fcamera.hevc")), [])

  def test_preflight_has_no_side_effects(self):
    self.segment(0, 9000)
    before = sorted(self.root.rglob("*"))
    with patch.object(worker, "legacy_running", return_value=False), patch.object(network, "target") as target, patch("builtins.print"):
      self.assertEqual(preflight.main(), 0)
      target.assert_not_called()
    self.smb.register_session.assert_not_called()
    self.assertEqual(before, sorted(self.root.rglob("*")))

  def test_worker_survives_failure_and_logs_only_error_type(self):
    sonata.set_enabled("backup", True)
    tick = Mock(side_effect=[ValueError("sensitive detail"), None])
    with (
      patch.object(worker, "legacy_running", return_value=False),
      patch.object(os, "umask"),
      patch.object(worker.time, "sleep", side_effect=[None, KeyboardInterrupt()]),
      self.assertRaises(KeyboardInterrupt),
    ):
      worker.run("backup", 30, tick)
    self.assertEqual(tick.call_count, 2)
    log = (self.root / "backup.log").read_text()
    self.assertIn("ValueError", log)
    self.assertNotIn("sensitive detail", log)

  def test_wait_for_continuous_offroad(self):
    job = backup.Backup()
    with patch.object(backup, "pending", return_value=[]) as plan:
      for mode, seconds in [(True, 0), (True, 59), (None, 60), (True, 61), (True, 120)]:
        job.tick(mode, seconds)
      plan.assert_not_called()
      job.tick(True, 121)
      plan.assert_called_once()

  def test_independent_offroad_opt_in_and_legacy_hook(self):
    self.assertFalse(sonata.enabled("backup"))
    sonata.CONTINUE.write_text("bash /data/comma-backup/start.sh || true\n")
    self.assertFalse(sonata.set_enabled("backup", True))
    self.assertFalse(sonata.set_enabled("hotspot", True))
    sonata.CONTINUE.write_text("# bash /data/comma-backup/start.sh\nbash /data/tailscale/start.sh\n")
    self.assertTrue(sonata.set_enabled("hotspot", True))
    self.assertFalse(sonata.enabled("backup"))
    self.park(False)
    self.assertTrue(sonata.set_enabled("hotspot", False))
    self.assertFalse(sonata.set_enabled("backup", True))
    sonata.OFFROAD.unlink()
    self.assertIsNone(sonata.offroad())
    self.assertFalse(sonata.set_enabled("backup", True))

  def test_old_daemon_blocks_both_workers(self):
    for code, blocked in ((0, True), (1, False), (2, True)):
      with patch.object(subprocess, "run", return_value=Mock(returncode=code)):
        self.assertEqual(worker.legacy_running(), blocked)

  def test_duplicate_worker_exits_before_tick(self):
    sonata.set_enabled("hotspot", True)
    tick = Mock()
    with (self.root / "hotspot.lock").open("a") as lock, patch.object(os, "umask"):
      worker.fcntl.flock(lock, worker.fcntl.LOCK_EX)
      worker.run("hotspot", 5, tick)
    tick.assert_not_called()

  def test_hotspot_once_per_drive_no_action_on_cold_boot(self):
    sonata.set_enabled("hotspot", True)
    job = hotspot.Hotspot()
    with patch.object(subprocess, "check_output", return_value="Hotspot\n"), patch.object(subprocess, "run") as down:
      for mode, seconds in [(True, 0), (True, 300), (False, 301), (True, 305), (True, 424), (False, 425), (True, 430), (True, 549)]:
        job.tick(mode, seconds)
      down.assert_not_called()
      job.tick(True, 550)
      job.tick(True, 900)
      down.assert_called_once()
      self.assertEqual(down.call_args.args[0], ["sudo", "-n", "nmcli", "con", "down", "Hotspot"])

  def test_hotspot_rechecks_state_and_respects_inactive_profile(self):
    sonata.set_enabled("hotspot", True)
    with patch.object(subprocess, "check_output") as active, patch.object(subprocess, "run") as down:
      for name, parked in [("Hotspot", False), ("NotHotspot", True)]:
        job = hotspot.Hotspot()
        self.park(parked)
        active.return_value = name
        job.tick(False, 0)
        job.tick(True, 1)
        job.tick(True, 121)
        job.tick(True, 130)
      down.assert_not_called()


class TestRoutes(unittest.TestCase):
  def test_home_requires_direct_wifi_and_exact_profile(self):
    cfg = Mock(lan="192.0.2.1", remote="192.0.2.2", wifi="Home")
    for route, profile, ok in [
      ({"dev": "wlan0"}, "Home", True),
      ({"dev": "wlan0"}, "Away", False),
      ({"dev": "wlan0", "gateway": "192.0.2.5"}, "Home", False),
      ({"dev": "wwan0"}, "Home", False),
      ({"dev": "rmnet0"}, "Home", False),
      ({"dev": "tailscale0"}, "Home", False),
    ]:
      with patch.object(network, "output", side_effect=[json.dumps([route]), profile]):
        self.assertEqual(network.allowed(cfg, cfg.lan, True), ok)

  def test_only_small_files_can_fall_back_to_tailscale(self):
    cfg = Mock(lan="192.0.2.1", remote="192.0.2.2", wifi="Home", port=445)
    with patch.object(network, "output", return_value='[{"dev":"tailscale0"}]'), patch.object(network.socket, "create_connection") as connect:
      self.assertIsNone(network.target(cfg, True))
      connect.assert_not_called()
      self.assertEqual(network.target(cfg, False), cfg.remote)
      connect.assert_called_once_with((cfg.remote, 445), timeout=2)

  def test_unknown_network_fails_closed(self):
    cfg = Mock(lan="192.0.2.1", remote="192.0.2.2", wifi="Home", port=445)
    with patch.object(network, "output", side_effect=FileNotFoundError()), patch.object(network.socket, "create_connection") as connect:
      self.assertIsNone(network.target(cfg, False))
      self.assertIsNone(network.target(cfg, True))
      connect.assert_not_called()
