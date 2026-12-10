import subprocess
import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from camwall_player import Decoder, Player
from recovery_guard import (Guard, DisplaySessionGuard, blocked_tasks,
                            disabled_connector, recover_display)


class RecoveryTests(unittest.TestCase):
    def test_frozen_visible_stream_reconnects_same_camera_without_third_decoder(self):
        with patch.dict('os.environ', {'PRELOAD_NEXT': '1'}):
            player = Player(['rtsp://nas/cam_1_S', 'rtsp://nas/cam_2_S'])
        player.write_state = Mock()
        old = Mock(index=0, last_progress=100)
        old.alive.return_value = True
        warm = Mock(index=1)
        player.current, player.candidate = old, warm
        replacement = Mock(index=0, started=119)
        replacement.alive.return_value = True
        replacement.ready.return_value = False
        player.new_decoder = Mock(return_value=replacement)
        player.step(114)
        old.stop.assert_not_called()
        player.step(116)
        old.stop.assert_called_once()
        warm.stop.assert_called_once()
        player.new_decoder.assert_not_called()
        player.step(119)
        player.new_decoder.assert_called_once_with(0)
        self.assertEqual(player.recoveries, 1)

    def test_dead_kernel_task_stop_has_bounded_wait_even_after_sigkill(self):
        decoder = Decoder.__new__(Decoder)
        decoder.process = Mock()
        decoder.process.poll.return_value = None
        decoder.process.wait.side_effect = subprocess.TimeoutExpired('vlc', 2)
        decoder.socket_path = Mock()
        with self.assertRaises(subprocess.TimeoutExpired):
            decoder.stop()
        self.assertEqual(decoder.process.wait.call_args_list[0].kwargs, {'timeout': 2})
        self.assertEqual(decoder.process.wait.call_args_list[1].kwargs, {'timeout': 2})
        decoder.process.kill.assert_called_once()

    def test_network_outage_or_absent_state_never_reboots_without_kernel_wait(self):
        guard = Guard()
        for now in (200, 300, 1000):
            self.assertFalse(guard.observe(now, {}, {}))

    def test_requires_same_blocked_task_for_90_seconds_and_unhealthy_player(self):
        guard = Guard()
        self.assertFalse(guard.observe(200, {}, {'1:10': 'stack'}))
        self.assertFalse(guard.observe(289, {}, {'1:10': 'stack'}))
        self.assertTrue(guard.observe(290, {}, {'1:10': 'stack'}))
        self.assertFalse(guard.observe(291, {'heartbeat_monotonic': 291, 'frame_age_seconds': 0, 'player_running': True}, {'1:10': 'stack'}))
        self.assertFalse(guard.observe(300, {}, {'1:11': 'new task'}))
        self.assertFalse(guard.observe(389, {}, {'1:11': 'new task'}))

    def test_blocked_task_parser_ignores_normal_sleep_and_unrelated_io(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for tid, state, stack in [(1, 'D', 'rpi_firmware_property_list+0x10'),
                                      (2, 'S', 'rpi_firmware_property_list+0x10'),
                                      (3, 'D', 'unrelated_disk_wait')]:
                task = root / str(tid) / 'task' / str(tid)
                task.mkdir(parents=True)
                (task / 'status').write_text(f'State:\t{state} (state)\n')
                (task / 'stack').write_text(stack)
                (task / 'stat').write_text(f'{tid} (worker thread) ' + ' '.join([state] + ['0'] * 18 + ['123']))
            self.assertEqual(blocked_tasks(root), {'1:123': 'rpi_firmware_property_list+0x10'})


class DisplaySessionRecoveryTests(unittest.TestCase):
    def state(self, now, failures=1, **changes):
        return {'output': 'HDMI-A-1', 'edid_sha256': 'a' * 64,
                'mode_policy': 'auto', 'connector_status': 'connected',
                'present': True, 'enabled': False, 'configured': False,
                'target_mode': '1024x600@60Hz', 'heartbeat_monotonic': now,
                'apply_failures': failures, 'apply_failure_since_monotonic': 200,
                'error_operation': 'apply', 'last_error': 'Mode application failed', **changes}

    def test_requires_60_seconds_and_three_failed_activations(self):
        guard = DisplaySessionGuard()
        self.assertFalse(guard.observe(200, self.state(200), True))
        self.assertFalse(guard.observe(259, self.state(259, 3), True))
        self.assertFalse(guard.observe(260, self.state(260, 2), True))
        self.assertTrue(guard.observe(260, self.state(260, 3), True))

    def test_recovery_is_independent_of_video_frame_progress(self):
        # Healthy decoder statistics previously hid this disabled-output failure.
        guard = DisplaySessionGuard()
        self.assertFalse(guard.observe(200, self.state(200, 3), True))
        self.assertTrue(guard.observe(260, self.state(260, 3), True))
        reboot = Guard()
        player = {'player_running': True, 'heartbeat_monotonic': 260, 'frame_age_seconds': 0}
        self.assertFalse(reboot.observe(260, player, {}))

    def test_no_restart_for_absence_drift_queries_stale_state_or_fixed_mode(self):
        for update in [{'present': False}, {'enabled': True}, {'configured': True},
                       {'connector_status': 'disconnected'}, {'error_operation': 'query'},
                       {'mode_policy': 'fixed'}, {'heartbeat_monotonic': 0},
                       {'heartbeat_monotonic': 1000}, {'last_error': None}, {'target_mode': None}]:
            with self.subTest(update=update):
                guard = DisplaySessionGuard()
                self.assertFalse(guard.observe(200, self.state(200), True))
                self.assertFalse(guard.observe(300, self.state(300, 4, **update), True))
        guard = DisplaySessionGuard()
        self.assertFalse(guard.observe(200, self.state(200), False))
        self.assertFalse(guard.observe(300, self.state(300, 4), False))

    def test_new_display_or_interrupted_failure_resets_observation(self):
        guard = DisplaySessionGuard()
        guard.observe(200, self.state(200), True)
        self.assertFalse(guard.observe(260, self.state(260, 3, edid_sha256='b' * 64), True))
        self.assertTrue(guard.observe(320, self.state(320, 4, edid_sha256='b' * 64), True))
        self.assertFalse(guard.observe(321, self.state(321, 4, enabled=True), True))
        self.assertFalse(guard.observe(322, self.state(322, 4), True))

    def test_boot_grace_period_does_not_accumulate_failures(self):
        guard = DisplaySessionGuard()
        self.assertFalse(guard.observe(100, self.state(100, 4, apply_failure_since_monotonic=1), True))
        self.assertFalse(guard.observe(120, self.state(120, 4, apply_failure_since_monotonic=1), True))
        self.assertTrue(guard.observe(180, self.state(180, 4, apply_failure_since_monotonic=1), True))

    def test_physical_connector_requires_same_valid_edid_and_disabled_output(self):
        from test_display_guard import HDMI7_EDID
        with TemporaryDirectory() as directory:
            root = Path(directory)
            connector = root / 'card0-HDMI-A-1'; connector.mkdir()
            (connector / 'status').write_text('connected\n')
            (connector / 'enabled').write_text('disabled\n')
            (connector / 'edid').write_bytes(HDMI7_EDID)
            state = self.state(200, edid_sha256=hashlib.sha256(HDMI7_EDID).hexdigest())
            self.assertTrue(disabled_connector(state, root))
            self.assertFalse(disabled_connector(self.state(200), root))
            (connector / 'enabled').write_text('enabled\n')
            self.assertFalse(disabled_connector(state, root))
            (connector / 'enabled').write_text('disabled\n')
            (connector / 'status').write_text('disconnected\n')
            self.assertFalse(disabled_connector(state, root))
            (connector / 'status').write_text('connected\n')
            broken = bytearray(HDMI7_EDID); broken[10] ^= 1
            (connector / 'edid').write_bytes(broken)
            state['edid_sha256'] = hashlib.sha256(broken).hexdigest()
            self.assertFalse(disabled_connector(state, root))
            state['output'] = '../*'
            self.assertFalse(disabled_connector(state, root))

    def test_desktop_restart_is_rate_limited_persistently_and_never_reboots(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            def evidence(path, *_):
                path.mkdir(parents=True)
            with patch('recovery_guard.save_evidence', side_effect=evidence), patch('recovery_guard.subprocess.run') as run:
                self.assertTrue(recover_display(root, {}, self.state(200), 1000))
                self.assertFalse(recover_display(root, {}, self.state(200), 1599))
                self.assertEqual(run.call_count, 1)
                run.assert_called_with(['systemctl', 'restart', 'display-manager.service', '--no-block'], check=True, timeout=10)
                self.assertEqual(json.loads((root/'last-display-restart.json').read_text())['timestamp'], 1000)
                self.assertTrue(recover_display(root, {}, self.state(200), 1600))

    def test_failed_restart_preserves_cooldown(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with patch('recovery_guard.save_evidence', side_effect=lambda path, *_: path.mkdir(parents=True)), \
                 patch('recovery_guard.subprocess.run', side_effect=subprocess.CalledProcessError(1, 'systemctl')):
                self.assertTrue(recover_display(root, {}, self.state(200), 1000))
                self.assertFalse(recover_display(root, {}, self.state(200), 1001))


if __name__ == '__main__':
    unittest.main()
