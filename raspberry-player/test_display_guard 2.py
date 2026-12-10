import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from display_guard import DisplayGuard, edid_display, parse_mode


def head(width=1024, height=600, refresh=60):
    return {"name": "HDMI-A-1", "enabled": True,
            "modes": [{"width": width, "height": height, "refresh": refresh, "current": True}],
            "position": {"x": 0, "y": 0}, "scale": 1, "transform": "normal"}


class FakeGuard(DisplayGuard):
    def __init__(self, directory, mode="1024x600@60Hz"):
        super().__init__("HDMI-A-1", mode, directory, Path(directory) / "drm")
        self.head = head()
        self.edid = b""
        self.commands = []
        self.status = "connected"
        self.reject = self.ignore = False
        self.query_error = None

    def connector_status(self):
        return self.status

    def read_edid(self):
        return self.edid

    def command(self, arguments):
        self.commands.append(arguments)
        if arguments == ["--json"]:
            if self.query_error:
                raise self.query_error
            return subprocess.CompletedProcess(arguments, 0, json.dumps([self.head] if self.head else []))
        if self.reject:
            raise subprocess.CalledProcessError(1, arguments)
        if not self.ignore:
            self.head = head(*parse_mode(arguments[4]))
        return subprocess.CompletedProcess(arguments, 0, "")

    @property
    def applications(self):
        return [args for args in self.commands if args != ["--json"]]


class DisplayGuardTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.guard = FakeGuard(self.directory.name)

    def state(self):
        return json.loads(self.guard.state_file.read_text())

    def test_bad_boot_mode_is_restored_and_verified_once(self):
        self.guard.head = head(1024, 768)
        self.guard.check(0)
        self.assertEqual(self.guard.applications, [["--output", "HDMI-A-1", "--on",
                         "--custom-mode", "1024x600@60Hz", "--pos", "0,0",
                         "--scale", "1", "--transform", "normal"]])
        self.assertTrue(self.state()["configured"])
        self.assertEqual(self.state()["recoveries"], 1)
        self.guard.check(5)
        self.guard.check(35)
        self.assertEqual(len(self.guard.applications), 1)

    def test_healthy_output_is_not_reconfigured(self):
        self.guard.check(0)
        self.assertEqual(self.guard.applications, [])
        self.assertEqual(self.state()["recoveries"], 0)
        self.assertTrue(self.state()["configured"])

    def test_advertised_mode_uses_its_actual_refresh(self):
        self.guard.head = head(1024, 768)
        self.guard.head["modes"].append({"width": 1024, "height": 600,
                                         "refresh": 59.95, "current": False})
        self.guard.check(0)
        self.assertEqual(self.guard.applications[0][3:5], ["--mode", "1024x600@59.950000Hz"])

    def test_disabled_shifted_scaled_or_rotated_outputs_are_repaired(self):
        for update in [{"enabled": False}, {"position": {"x": 168, "y": 0}},
                       {"scale": 1.25}, {"transform": "90"}]:
            with self.subTest(update=update):
                self.guard.head = {**head(), **copy.deepcopy(update)}
                self.guard.retry_at = 0
                self.guard.check(0)
                self.assertTrue(self.state()["configured"])
        self.assertEqual(len(self.guard.applications), 4)

    def test_disconnected_panel_waits_then_reapplies_on_reconnect(self):
        self.guard.status = "disconnected"
        self.guard.check(0)
        self.assertEqual(self.guard.commands, [])
        self.assertFalse(self.state()["present"])
        self.guard.status = "connected"
        self.guard.check(5)
        self.assertEqual(len(self.guard.applications), 1)
        self.assertEqual(self.state()["last_recovery"]["reason"], "display_reconnected")
        self.guard.check(10)
        self.assertEqual(len(self.guard.applications), 1)

    def test_missing_wayland_output_does_not_configure_another_display(self):
        self.guard.head = {**head(), "name": "DP-1"}
        self.guard.check(0)
        self.assertEqual(self.guard.applications, [])
        self.assertFalse(self.state()["present"])
        self.guard.head = head(1024, 768)
        self.guard.check(5)
        self.assertTrue(self.state()["configured"])

    def test_failed_application_backs_off_without_false_success(self):
        self.guard.head = head(1024, 768)
        self.guard.reject = True
        self.guard.check(0)
        self.guard.check(5)
        self.assertEqual(self.state()["apply_failures"], 1)
        self.assertEqual(self.state()["apply_failure_since_monotonic"], 0)
        self.assertEqual(self.state()["error_operation"], "apply")
        self.assertEqual(len(self.guard.applications), 1)
        self.assertEqual(self.state()["recoveries"], 0)
        self.assertIsNotNone(self.state()["last_error"])
        self.guard.reject = False
        self.guard.check(30)
        self.assertEqual(len(self.guard.applications), 2)
        self.assertTrue(self.state()["configured"])
        self.assertIsNone(self.state()["last_error"])
        self.assertEqual(self.state()["apply_failures"], 0)
        self.assertIsNone(self.state()["error_operation"])

    def test_disabled_output_reports_repeated_activation_failures_for_session_guard(self):
        self.guard.head["enabled"] = False
        self.guard.reject = True
        for now in [200, 230, 260]:
            self.guard.check(now)
        state = self.state()
        self.assertFalse(state["enabled"])
        self.assertEqual(state["apply_failures"], 3)
        self.assertEqual(state["apply_failure_since_monotonic"], 200)
        self.assertEqual(state["error_operation"], "apply")
        self.guard.status = "disconnected"
        self.guard.check(265)
        self.assertEqual(self.state()["apply_failures"], 0)

    def test_success_exit_without_actual_mode_change_is_not_recovery(self):
        self.guard.head = head(1024, 768)
        self.guard.ignore = True
        self.guard.check(0)
        self.assertEqual(self.state()["recoveries"], 0)
        self.assertFalse(self.state()["configured"])
        self.assertIsNotNone(self.state()["last_error"])

    def test_compositor_timeout_is_recorded_and_later_recovers(self):
        self.guard.query_error = subprocess.TimeoutExpired("wlr-randr", 2)
        self.guard.check(0)
        self.assertIn("TimeoutExpired", self.state()["last_error"])
        self.assertEqual(self.state()["error_operation"], "query")
        self.assertEqual(self.state()["apply_failures"], 0)
        self.assertEqual(self.guard.applications, [])
        self.guard.query_error = None
        self.guard.check(5)
        self.assertIsNone(self.state()["last_error"])
        self.assertTrue(self.state()["configured"])

    def test_command_has_a_bounded_timeout_and_no_shell(self):
        with patch("display_guard.subprocess.run") as run:
            DisplayGuard.command(self.guard, ["--json"])
        run.assert_called_once_with(["wlr-randr", "--json"], check=True, text=True,
                                    capture_output=True, timeout=2)

    def test_drm_connector_status_is_read_without_firmware_calls(self):
        connector = self.guard.drm_root / "card0-HDMI-A-1"
        connector.mkdir(parents=True)
        (connector / "status").write_text("disconnected\n")
        self.assertEqual(DisplayGuard.connector_status(self.guard), "disconnected")

    def test_mode_validation_and_refresh_tolerance(self):
        self.assertEqual(parse_mode("1024x600@60Hz"), (1024, 600, 60))
        for value in ["", "1024x600", "1024x600@0Hz", "1x1@60Hz", "1024x600@60Hz --off"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_mode(value)
        self.assertTrue(self.guard.configured(head(refresh=59.95)))
        self.assertFalse(self.guard.configured(head(refresh=50)))
        with self.assertRaises(ValueError):
            DisplayGuard("--off", "1024x600@60Hz", self.directory.name)


def checksum(block):
    block = bytearray(block)
    block[127] = (-sum(block[:127])) & 255
    return bytes(block)


def timing(width, height, refresh=60, interlaced=False):
    hblank, vblank = 280, 45
    block = bytearray(18)
    clock = round((width + hblank) * (height + vblank) * refresh / 10000)
    block[:2] = clock.to_bytes(2, "little")
    block[2:8] = bytes([width & 255, hblank & 255, (width >> 8) << 4 | hblank >> 8,
                        height & 255, vblank, (height >> 8) << 4])
    block[17] = 0x80 if interlaced else 0x1e
    return bytes(block)


def cta_video(codes):
    block = bytearray(128)
    block[:4] = bytes([2, 3, 5 + len(codes), 0])
    block[4] = 0x40 | len(codes)
    block[5:5 + len(codes)] = bytes(codes)
    return checksum(block)


def monitor_edid(width=1920, height=1080, refresh=60, serial=1, extension=b"", interlaced=False):
    block = bytearray(128)
    block[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    block[8:12] = b"\x10\xac\x01\x00"
    block[12:16] = serial.to_bytes(4, "little")
    block[18:21] = bytes([1, 4, 0x80])
    block[24] = 2
    block[38:54] = b"\x01\x01" * 8
    if width:
        block[54:72] = timing(width, height, refresh, interlaced)
    block[126] = len(extension) // 128
    return checksum(block) + extension


# Actual HDMI7 EDID from the late-power-on incident. Its compositor had no
# preferred mode and only stale fallback modes, despite valid native timing here.
HDMI7_EDID = bytes.fromhex(
    "00ffffffffffff00328d022c0101010101150103805932780a0dc9a057479827"
    "12484c200000010101010101010101010101010101010014004041582320a820"
    "f60020c23100001e0014004041582320a820f60020c231000018000000fc004c"
    "6f6e7469756d2053656d690a000000fd003a3e0e4606000a2020202020200157"
    "020316c04101230907078301000067030c001000000c00000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000093")


class EdidTests(unittest.TestCase):
    def test_real_hdmi7_native_mode_is_recovered_from_valid_edid(self):
        display = edid_display(HDMI7_EDID)
        self.assertEqual(display["mode"][:2], (1024, 600))
        self.assertAlmostEqual(display["mode"][2], 60, delta=.02)
        self.assertEqual(display["name"], "Lontium Semi")
        self.assertEqual(display["source"], "edid_preferred")

    def test_fullhd_native_mode_and_monitor_identity(self):
        first = edid_display(monitor_edid())
        second = edid_display(monitor_edid(serial=2))
        self.assertEqual(first["mode"], (1920, 1080, 60))
        self.assertNotEqual(first["identity"], second["identity"])

    def test_4k_and_high_refresh_native_modes_use_supported_fullhd(self):
        for dimensions in [(3840, 2160, 60), (1920, 1080, 120)]:
            with self.subTest(dimensions=dimensions):
                display = edid_display(monitor_edid(*dimensions, extension=cta_video([16, 4])))
                self.assertEqual(display["mode"], (1920, 1080, 60))
                self.assertEqual(display["source"], "edid_supported")

    def test_interlaced_mode_is_not_used_as_progressive(self):
        display = edid_display(monitor_edid(interlaced=True, extension=cta_video([0x80 | 16])))
        self.assertEqual(display["mode"], (1920, 1080, 60))
        self.assertIsNone(edid_display(monitor_edid(interlaced=True))["mode"])

    def test_cta_native_and_standard_timing_only_monitors(self):
        display = edid_display(monitor_edid(width=0, extension=cta_video([0x80 | 16, 4])))
        self.assertEqual(display["mode"], (1920, 1080, 60))
        standard = bytearray(monitor_edid(width=0))
        standard[38:40] = bytes([1920 // 8 - 31, 3 << 6])
        self.assertEqual(edid_display(checksum(standard))["mode"], (1920, 1080, 60))

    def test_native_50hz_is_respected(self):
        self.assertEqual(edid_display(monitor_edid(refresh=50))["mode"], (1920, 1080, 50))

    def test_missing_corrupt_truncated_and_malformed_edid_is_rejected(self):
        corrupt = bytearray(monitor_edid()); corrupt[10] ^= 1
        truncated = monitor_edid(extension=cta_video([16]))[:128]
        malformed = bytearray(cta_video([16])); malformed[4] = 0x5f
        for data in [b"", b"\x00" * 128, bytes(corrupt), truncated,
                     monitor_edid(extension=checksum(malformed))]:
            with self.subTest(length=len(data)), self.assertRaises(ValueError):
                edid_display(data)


class AutomaticDisplayTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.guard = FakeGuard(self.directory.name, "auto")
        self.guard.edid = monitor_edid(1024, 600)

    def state(self):
        return json.loads(self.guard.state_file.read_text())

    def identify(self, now=0):
        self.guard.check(now)
        self.guard.check(now + 5)

    def test_cached_fallback_list_is_overridden_by_real_panel_edid(self):
        self.guard.edid = HDMI7_EDID
        self.guard.head = head(1024, 768)
        self.guard.check(0)
        self.assertEqual(self.guard.applications, [])
        self.assertEqual(self.state()["detection"], "identifying_display")
        self.guard.check(5)
        self.assertEqual(self.guard.mode[:2], (1024, 600))
        self.assertEqual(self.guard.applications[0][3], "--custom-mode")
        self.assertTrue(self.state()["configured"])

    def test_hdmi7_to_fullhd_and_back_without_changing_config(self):
        self.identify()
        self.assertEqual(self.guard.applications, [])
        self.guard.edid = monitor_edid()
        self.guard.check(10)
        self.assertIsNone(self.state()["target_mode"])
        self.guard.check(15)
        self.assertEqual(self.guard.mode, (1920, 1080, 60))
        self.assertEqual(self.guard.applications[-1][4], "1920x1080@60Hz")
        self.guard.edid = monitor_edid(1024, 600)
        self.identify(20)
        self.assertEqual(self.guard.mode[:2], (1024, 600))
        self.assertTrue(self.state()["configured"])
        self.assertEqual(len(self.guard.applications), 2)

    def test_new_display_is_not_given_old_mode_when_edid_is_missing(self):
        self.identify()
        self.guard.edid = b""
        self.guard.head = head(1920, 1080)
        self.guard.check(10)
        self.assertEqual(self.guard.applications, [])
        self.assertIsNone(self.state()["target_mode"])
        self.assertEqual(self.state()["detection"], "waiting_for_edid")
        self.guard.edid = monitor_edid()
        self.identify(15)
        self.assertEqual(self.guard.applications, [])
        self.assertEqual(self.guard.mode, (1920, 1080, 60))

    def test_transient_different_id_does_not_change_mode(self):
        self.identify()
        self.guard.edid = monitor_edid()
        self.guard.check(10)
        self.guard.edid = monitor_edid(1024, 600)
        self.guard.check(15)
        self.assertEqual(self.guard.applications, [])
        self.assertEqual(self.guard.mode[:2], (1024, 600))

    def test_valid_unknown_display_does_not_use_old_or_arbitrary_fallback(self):
        self.identify()
        self.guard.edid = monitor_edid(3840, 2160)
        self.identify(10)
        self.assertEqual(self.guard.applications, [])
        self.assertEqual(self.state()["detection"], "no_supported_edid_mode")
        self.assertIsNone(self.state()["target_mode"])

    def test_new_identity_resets_failed_previous_display_backoff(self):
        self.guard.head = head(800, 600)
        self.guard.reject = True
        self.identify()
        self.assertEqual(len(self.guard.applications), 1)
        self.guard.edid = monitor_edid()
        self.guard.reject = False
        self.identify(10)
        self.assertEqual(len(self.guard.applications), 2)
        self.assertTrue(self.state()["configured"])

    def test_reconnect_and_corrupt_edid_wait_without_using_old_profile(self):
        self.identify()
        self.guard.status = "disconnected"
        self.guard.check(10)
        self.assertIsNone(self.state()["target_mode"])
        self.guard.status = "connected"
        self.guard.edid = b"broken"
        self.guard.check(15)
        self.assertEqual(self.guard.applications, [])
        self.guard.edid = monitor_edid()
        self.identify(20)
        self.assertEqual(self.guard.mode, (1920, 1080, 60))
        self.assertTrue(self.state()["configured"])

    def test_missing_output_clears_previous_identity_from_status(self):
        self.identify()
        self.guard.head = None
        self.guard.check(10)
        self.assertIsNone(self.state()["edid_sha256"])
        self.assertIsNone(self.state()["target_mode"])

    def test_edid_uses_the_selected_drm_connector(self):
        selected = self.guard.drm_root / "card0-HDMI-A-1"
        selected.mkdir(parents=True)
        (selected / "edid").write_bytes(monitor_edid())
        other = self.guard.drm_root / "card0-HDMI-A-2"
        other.mkdir()
        (other / "edid").write_bytes(HDMI7_EDID)
        self.assertEqual(DisplayGuard.read_edid(self.guard), monitor_edid())


if __name__ == "__main__":
    unittest.main()
