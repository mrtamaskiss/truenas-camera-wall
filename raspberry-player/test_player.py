import unittest
from unittest.mock import patch
from types import SimpleNamespace

from camwall_player import TapTracker, TouchInput, camera_urls, next_index, network_caching_ms


class CameraSelectionTests(unittest.TestCase):
    def test_wrap_both_directions(self):
        self.assertEqual(next_index(2, 1, 3), 0)
        self.assertEqual(next_index(0, -1, 3), 2)
        self.assertEqual(next_index(0, 1, 1), 0)

    def test_camera_list_and_legacy_config(self):
        self.assertEqual(camera_urls({"STREAM_URLS": "rtsp://nas/cam_1_S rtsp://nas/cam_2_S"}),
                         ["rtsp://nas/cam_1_S", "rtsp://nas/cam_2_S"])
        self.assertEqual(camera_urls({"STREAM_URL": "rtsp://nas/camera_wall"}),
                         ["rtsp://nas/camera_wall"])
        with self.assertRaises(ValueError):
            camera_urls({"STREAM_URLS": "not-a-url"})

    def test_network_buffer_override_is_scoped_to_camera(self):
        env = {"NETWORK_CACHING_OVERRIDES": '{"cam_4_S":1500}'}
        self.assertEqual(network_caching_ms('rtsp://nas:8554/cam_4_S', env), 1500)
        self.assertEqual(network_caching_ms('rtsp://nas:8554/cam_1_S', env), 300)
        self.assertEqual(network_caching_ms('rtsp://nas:8554/cam_4_S', {}), 300)
        for value in ['[]', '{"cam_4_S":-1}', '{"cam_4_S":true}', '{"cam_4_S":60001}']:
            with self.assertRaises(ValueError):
                network_caching_ms('rtsp://nas/cam_4_S', {"NETWORK_CACHING_OVERRIDES": value})

    def test_touch_fires_once_at_release(self):
        tap = TapTracker()
        self.assertEqual(tap.update(True, 0.8, 0), 0)
        self.assertEqual(tap.update(True, 0.81, 0.1), 0)
        self.assertEqual(tap.update(False, 0.81, 0.2), 1)
        self.assertEqual(tap.update(False, 0.81, 0.3), 0)
        tap.update(True, 0.2, 1)
        self.assertEqual(tap.update(False, 0.2, 1.1), -1)

    def test_drag_hold_and_missing_coordinate_do_not_switch(self):
        for start_x, end_x, release_at in [(0.1, 0.8, 0.3), (0.1, 0.1, 2), (None, None, 0.2)]:
            tap = TapTracker()
            tap.update(True, start_x, 0)
            tap.update(True, end_x, 0.1)
            self.assertEqual(tap.update(False, end_x, release_at), 0)

    def test_debounce(self):
        tap = TapTracker()
        tap.update(True, 0.9, 0)
        self.assertEqual(tap.update(False, 0.9, 0.1), 1)
        tap.update(True, 0.9, 0.2)
        self.assertEqual(tap.update(False, 0.9, 0.3), 0)

    def test_repeated_taps_without_repeated_absolute_coordinates(self):
        # evdev suppresses unchanged ABS_X values. A second tap at the same
        # coordinate must still advance, even if no ABS_X event is delivered.
        codes = SimpleNamespace(EV_SYN=0, EV_KEY=1, EV_ABS=3, SYN_REPORT=0,
                                SYN_DROPPED=3, ABS_X=0, BTN_TOUCH=330)
        event = lambda kind, code, value: SimpleNamespace(type=kind, code=code, value=value)
        events = [event(1, 330, 1), event(0, 0, 0), event(1, 330, 0), event(0, 0, 0)]
        device = SimpleNamespace(absinfo=lambda _: SimpleNamespace(value=3200, min=0, max=4096),
                                 read=lambda: iter(events))
        with patch.dict('sys.modules', {'evdev': SimpleNamespace(ecodes=codes)}):
            touch = TouchInput(device)
        with patch('camwall_player.time.monotonic', side_effect=[0, 0.1, 1, 1.1]):
            self.assertEqual(touch.read(), 1)
            self.assertEqual(touch.read(), 1)


class RotatedTouchTests(unittest.TestCase):
    codes = SimpleNamespace(EV_SYN=0, EV_KEY=1, EV_ABS=3, SYN_REPORT=0,
                            SYN_DROPPED=3, ABS_X=0, ABS_Y=1, BTN_TOUCH=330)

    def make_touch(self, rotation, value, events):
        info = lambda _: SimpleNamespace(value=value, min=0, max=1000)
        device = SimpleNamespace(absinfo=info, read=lambda: iter(events))
        with patch.dict('sys.modules', {'evdev': SimpleNamespace(ecodes=self.codes)}):
            return TouchInput(device, rotation), device

    def event(self, kind, code, value):
        return SimpleNamespace(type=kind, code=code, value=value)

    def test_all_rotations_use_the_visual_horizontal_coordinate(self):
        for rotation, axis, value, expected in [(0, 0, 800, 1), (90, 1, 200, 1),
                                                (180, 0, 200, 1), (270, 1, 800, 1),
                                                (90, 1, 800, -1), (270, 1, 200, -1)]:
            with self.subTest(rotation=rotation, value=value):
                events = [self.event(3, axis, value), self.event(1, 330, 1), self.event(0, 0, 0),
                          self.event(1, 330, 0), self.event(0, 0, 0)]
                touch, _ = self.make_touch(rotation, 500, events)
                with patch('camwall_player.time.monotonic', side_effect=[0, .1]):
                    self.assertEqual(touch.read(), expected)

    def test_rotated_repeated_taps_keep_the_selected_axis_state(self):
        events = [self.event(1, 330, 1), self.event(0, 0, 0),
                  self.event(1, 330, 0), self.event(0, 0, 0)]
        touch, _ = self.make_touch(90, 200, events)
        with patch('camwall_player.time.monotonic', side_effect=[0, .1, 1, 1.1]):
            self.assertEqual(touch.read(), 1)
            self.assertEqual(touch.read(), 1)

    def test_dropped_report_resynchronizes_the_rotated_axis(self):
        touch, device = self.make_touch(90, 200, [])
        device.absinfo = lambda axis: SimpleNamespace(value=800 if axis == 1 else 200)
        device.read = lambda: iter([self.event(0, 3, 0), self.event(0, 0, 0)])
        self.assertEqual(touch.read(), 0)
        self.assertAlmostEqual(touch.x, .2)
        device.read = lambda: iter([self.event(1, 330, 1), self.event(0, 0, 0),
                                   self.event(1, 330, 0), self.event(0, 0, 0)])
        with patch('camwall_player.time.monotonic', side_effect=[0, .1]):
            self.assertEqual(touch.read(), -1)

    def test_invalid_touch_rotation_is_rejected(self):
        for value in [-90, 45, 360]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.make_touch(value, 200, [])


class HandoverTests(unittest.TestCase):
    def setUp(self):
        from camwall_player import Player
        self.player = Player(['rtsp://nas/cam_1_S', 'rtsp://nas/cam_2_S', 'rtsp://nas/cam_3_S'])
        self.player.write_state = lambda: None
        self.created = []
        self.player.new_decoder = self.make_decoder

    def make_decoder(self, index):
        from unittest.mock import Mock
        decoder = Mock(index=index, started=0, last_progress=0)
        decoder.alive.return_value = True
        decoder.ready.return_value = False
        decoder.activate.return_value = True
        self.created.append(decoder)
        return decoder

    def start_visible(self):
        self.player.current = self.make_decoder(0)
        # Existing handover tests use synthetic time jumps; model a healthy
        # visible stream unless a watchdog test explicitly freezes it.
        self.player.current.last_progress = float('inf')
        return self.player.current

    def test_old_stays_live_until_new_frames_and_activation(self):
        old = self.start_visible()
        self.player.pending = 1
        self.player.step(1)
        candidate = self.player.candidate
        old.stop.assert_not_called()
        candidate.ready.return_value = True
        candidate.activate.return_value = False
        self.player.step(2)
        self.assertIs(self.player.current, old)
        candidate.activate.return_value = True
        with patch('camwall_player.time.monotonic', return_value=3):
            self.player.step(3)
        self.assertIs(self.player.current, candidate)
        old.stop.assert_not_called()
        self.player.step(3.3)
        old.stop.assert_called_once()

    def test_timeout_keeps_old_picture_and_advances_to_next_camera(self):
        old = self.start_visible()
        self.player.pending = 1
        self.player.step(1)
        candidate = self.player.candidate
        self.player.step(16)
        self.assertIs(self.player.current, old)
        old.stop.assert_not_called()
        candidate.stop.assert_called_once()
        self.assertEqual(self.player.index, 2)
        self.assertIsNone(self.player.candidate)
        following = self.make_decoder(2)
        following.started = following.last_progress = 17
        self.player.new_decoder = lambda _: following
        self.player.step(17)
        self.assertIs(self.player.candidate, following)
        self.assertIs(self.player.current, old)

    def test_rapid_requests_cancel_pending_and_never_launch_third(self):
        old = self.start_visible()
        self.player.pending = 1
        self.player.step(1)
        cancelled = self.player.candidate
        self.player.pending = 1
        self.player.step(2)
        cancelled.stop.assert_called_once()
        candidate = self.player.candidate
        self.assertEqual(candidate.index, 2)
        candidate.ready.return_value = True
        with patch('camwall_player.time.monotonic', return_value=3):
            self.player.step(3)
        count = len(self.created)
        self.player.pending = 1
        self.player.step(3.1)
        self.assertEqual(len(self.created), count)
        self.player.step(3.3)
        old.stop.assert_called_once()
        self.assertEqual(len(self.created), count + 1)

    def test_return_to_visible_camera_cancels_loading(self):
        old = self.start_visible()
        self.player.pending = 1
        self.player.step(1)
        cancelled = self.player.candidate
        self.player.pending = -1
        self.player.step(2)
        cancelled.stop.assert_called_once()
        self.assertIs(self.player.current, old)
        self.assertIsNone(self.player.candidate)

    def test_stats_require_actual_displayed_frames(self):
        from camwall_player import parse_video_stats
        self.assertEqual(parse_video_stats('| video decoded : 17\n| frames displayed : 2\n| frames lost : 1'),
                         {'decoded': 17, 'displayed': 2, 'lost': 1})
        self.assertEqual(parse_video_stats('not ready'), {})

    def test_window_rule_preserves_settings_and_is_idempotent(self):
        import xml.etree.ElementTree as ET
        from setup_labwc import add_window_rule
        root = ET.fromstring('<openbox_config xmlns="urn:labwc"><touch deviceName="BTT"/></openbox_config>')
        self.assertTrue(add_window_rule(root))
        self.assertFalse(add_window_rule(root))
        self.assertEqual(root.find('{urn:labwc}touch').get('deviceName'), 'BTT')
        self.assertEqual(len(root.find('{urn:labwc}windowRules')), 1)


class PreloadTests(unittest.TestCase):
    setUp = HandoverTests.setUp
    make_decoder = HandoverTests.make_decoder
    start_visible = HandoverTests.start_visible

    def test_background_keeps_running_without_automatic_switch(self):
        self.player.preload_next = True
        old = self.start_visible()
        self.player.step(1)
        warm = self.player.candidate
        warm.ready.return_value = True
        self.player.step(2)
        self.player.step(60)
        self.assertIs(self.player.current, old)
        self.assertIs(self.player.candidate, warm)
        warm.activate.assert_not_called()
        warm.stop.assert_not_called()

    def test_forward_reuses_warm_player_then_preloads_next_after_retirement(self):
        self.player.preload_next = True
        old = self.start_visible()
        self.player.step(1)
        warm = self.player.candidate
        warm.ready.return_value = True
        self.player.step(2)
        self.player.pending = 1
        with patch('camwall_player.time.monotonic', return_value=3):
            self.player.step(3)
        self.assertIs(self.player.current, warm)
        self.assertEqual(len(self.created), 2)
        self.player.step(3.1)
        self.assertEqual(len(self.created), 2)
        self.player.step(3.3)
        old.stop.assert_called_once()
        self.assertEqual(self.player.candidate.index, 2)

    def test_backward_discards_wrong_preload_and_loads_requested_camera(self):
        self.player.preload_next = True
        old = self.start_visible()
        self.player.step(1)
        warm = self.player.candidate
        self.player.pending = -1
        self.player.step(2)
        warm.stop.assert_called_once()
        self.assertEqual(self.player.candidate.index, 2)
        self.assertIs(self.player.current, old)

    def test_single_camera_does_not_preload_duplicate(self):
        self.player.preload_next = True
        self.player.urls = self.player.urls[:1]
        self.start_visible()
        self.player.step(1)
        self.assertIsNone(self.player.candidate)

    def test_excluded_visible_stream_does_not_preload_background(self):
        self.player.preload_next = True
        self.player.preload_exclude = {'cam_1_S'}
        old = self.start_visible()
        self.player.step(1)
        self.assertIsNone(self.player.candidate)
        old.stop.assert_not_called()

    def test_excluded_next_stream_is_loaded_only_when_requested(self):
        self.player.preload_next = True
        self.player.preload_exclude = {'cam_2_S'}
        old = self.start_visible()
        self.player.step(1)
        self.assertIsNone(self.player.candidate)
        self.player.pending = 1
        self.player.step(2)
        requested = self.player.candidate
        self.assertEqual(requested.index, 1)
        old.stop.assert_not_called()
        requested.ready.return_value = True
        requested.last_progress = float('inf')
        with patch('camwall_player.time.monotonic', return_value=3):
            self.player.step(3)
        self.assertIs(self.player.current, requested)
        self.player.step(3.3)
        old.stop.assert_called_once()
        self.assertIsNone(self.player.candidate)
        self.assertEqual(len(self.created), 2)

    def test_nonexcluded_pair_still_preloads(self):
        self.player.preload_next = True
        self.player.preload_exclude = {'camera_wall'}
        self.start_visible()
        self.player.step(1)
        self.assertEqual(self.player.candidate.index, 1)

    def test_preload_exclusion_configuration_parses_stream_names(self):
        from camwall_player import Player
        with patch.dict('os.environ', {'PRELOAD_EXCLUDE': 'camera_wall cam_4_S'}):
            player = Player(['rtsp://nas/cam_1_S'])
        self.assertEqual(player.preload_exclude, {'camera_wall', 'cam_4_S'})

    def test_cancelled_request_does_not_leave_old_timeout_for_reconnect(self):
        self.player.preload_next = True
        self.start_visible()
        self.player.requested_at = -100
        self.player.step(1)
        self.assertIsNone(self.player.requested_at)

    def test_automatic_next_attempt_gets_a_fresh_timeout(self):
        self.player.requested_at = 0
        self.player.step(1)
        self.player.step(16)
        self.assertEqual(self.player.index, 1)
        retry = self.make_decoder(1)
        retry.started = retry.last_progress = 17
        self.player.new_decoder = lambda _: retry
        self.player.step(17)
        self.player.step(20)
        self.assertIs(self.player.candidate, retry)

    def test_dead_preload_is_retried_without_stopping_visible_camera(self):
        self.player.preload_next = True
        old = self.start_visible()
        self.player.step(1)
        failed = self.player.candidate
        failed.alive.return_value = False
        self.player.step(2)
        self.assertIsNone(self.player.candidate)
        self.player.step(4)
        self.assertIsNone(self.player.candidate)
        self.player.step(5)
        self.assertIsNotNone(self.player.candidate)
        old.stop.assert_not_called()

    def test_old_frame_counters_do_not_keep_stalled_preload_ready(self):
        from camwall_player import Decoder
        from unittest.mock import MagicMock
        decoder = Decoder.__new__(Decoder)
        decoder.socket_path = '/unused'
        decoder.last_displayed = 0
        decoder.last_progress = 0
        connection = MagicMock()
        connection.recv.side_effect = [b'| frames displayed : 50', b'',
                                       b'| frames displayed : 50', b'']
        with patch('camwall_player.socket.socket') as factory:
            factory.return_value.__enter__.return_value = connection
            with patch('camwall_player.time.monotonic', return_value=1):
                self.assertTrue(decoder.ready())
            with patch('camwall_player.time.monotonic', return_value=5):
                self.assertFalse(decoder.ready())


class LoadingFeedbackTests(unittest.TestCase):
    make_decoder = HandoverTests.make_decoder
    start_visible = HandoverTests.start_visible

    def setUp(self):
        from unittest.mock import Mock
        HandoverTests.setUp(self)
        self.player.feedback = Mock()

    def test_feedback_precedes_stopping_an_obsolete_preload(self):
        old = self.start_visible()
        obsolete = self.make_decoder(2)
        self.player.candidate = obsolete
        obsolete.stop.side_effect = lambda: self.player.feedback.show.assert_called_with('2. kamera betöltése…')
        self.player.pending = 1
        self.player.step(1)
        self.assertIs(self.player.current, old)

    def test_loading_clears_only_after_ready_frames_and_activation(self):
        self.start_visible()
        self.player.pending = 1
        self.player.step(1)
        self.player.feedback.show.assert_called_with('2. kamera betöltése…')
        candidate = self.player.candidate
        candidate.ready.return_value = True
        candidate.activate.return_value = False
        self.player.step(2)
        self.player.feedback.hide.assert_not_called()
        candidate.activate.return_value = True
        with patch('camwall_player.time.monotonic', return_value=3):
            self.player.step(3)
        self.player.feedback.hide.assert_called_once()

    def test_background_preloading_has_no_loading_label(self):
        self.player.preload_next = True
        self.start_visible()
        self.player.step(1)
        self.assertIsNotNone(self.player.candidate)
        self.player.feedback.show.assert_not_called()

    def test_return_to_visible_camera_clears_loading(self):
        old = self.start_visible()
        self.player.pending = 1
        self.player.step(1)
        self.player.pending = -1
        self.player.step(2)
        self.assertIs(self.player.current, old)
        self.player.feedback.hide.assert_called()
        self.assertIsNone(self.player.feedback_index)

    def test_pending_request_gets_feedback_during_retirement_guard(self):
        self.start_visible()
        self.player.retiring = self.make_decoder(2)
        self.player.retire_at = 10
        self.player.pending = 1
        self.player.step(1)
        self.player.feedback.show.assert_called_with('2. kamera betöltése…')
        self.assertEqual(len(self.created), 2)

    def test_failed_requested_camera_shows_brief_error_then_clears(self):
        self.player.urls = self.player.urls[:2]
        self.start_visible()
        self.player.pending = 1
        with patch('camwall_player.time.monotonic', return_value=1):
            self.player.step(1)
        with patch('camwall_player.time.monotonic', return_value=16):
            self.player.step(16)
        self.player.feedback.show.assert_called_with('Nincs más elérhető kamerakép')
        with patch('camwall_player.time.monotonic', return_value=20):
            self.player.step(20)
        self.player.feedback.hide.assert_called()


class OfflineNavigationTests(unittest.TestCase):
    start_visible = HandoverTests.start_visible

    def setUp(self):
        HandoverTests.setUp(self)
        self.now = 0

    def make_decoder(self, index):
        decoder = HandoverTests.make_decoder(self, index)
        decoder.started = decoder.last_progress = self.now
        return decoder

    def step(self, now):
        self.now = now
        with patch('camwall_player.time.monotonic', return_value=now):
            self.player.step(now)

    def test_reverse_failure_continues_in_reverse_direction(self):
        old = self.start_visible()
        self.player.pending = -1
        self.step(1)
        failed = self.player.candidate
        self.assertEqual(failed.index, 2)
        failed.alive.return_value = False
        self.step(2)
        self.step(3)
        self.assertEqual(self.player.candidate.index, 1)
        self.assertIs(self.player.current, old)
        old.stop.assert_not_called()

    def test_known_unavailable_is_skipped_without_starting_its_decoder(self):
        from unittest.mock import Mock
        self.start_visible()
        self.player.feedback = Mock()
        self.player.unavailable_until[1] = 30
        self.player.pending = 1
        self.step(1)
        self.assertEqual(self.player.candidate.index, 2)
        self.assertEqual([d.index for d in self.created], [0, 2])
        self.player.feedback.show.assert_called_with('3. kamera betöltése…')

    def test_accumulated_taps_count_available_cameras(self):
        self.player.urls = [f'rtsp://nas/cam_{i}_S' for i in range(1, 6)]
        self.start_visible()
        self.player.unavailable_until = {1: 30, 3: 30}
        self.player.pending = 2
        self.step(1)
        self.assertEqual(self.player.candidate.index, 4)

    def test_failed_background_does_not_switch_visible_camera(self):
        old = self.start_visible()
        self.player.preload_next = True
        self.step(1)
        self.player.candidate.alive.return_value = False
        self.step(2)
        self.step(5)
        self.assertIs(self.player.current, old)
        self.assertEqual(self.player.candidate.index, 2)
        self.player.pending = 1
        self.step(6)
        self.assertEqual(self.player.index, 2)
        self.assertEqual(len(self.created), 3)

    def test_expired_camera_rejoins_preloading_and_warm_selection(self):
        self.start_visible()
        self.player.preload_next = True
        self.player.unavailable_until[1] = 10
        self.step(9)
        skipped_to = self.player.candidate
        self.assertEqual(skipped_to.index, 2)
        self.step(11)
        skipped_to.stop.assert_called_once()
        recovered = self.player.candidate
        self.assertEqual(recovered.index, 1)
        recovered.ready.return_value = True
        self.step(12)
        self.assertNotIn(1, self.player.unavailable_until)
        self.player.pending = 1
        self.step(13)
        self.assertIs(self.player.current, recovered)

    def test_all_alternatives_offline_preserves_old_picture_and_stops_scan(self):
        old = self.start_visible()
        self.player.pending = 1
        self.step(1)
        self.player.candidate.alive.return_value = False
        self.step(2)
        self.step(3)
        self.player.candidate.alive.return_value = False
        self.step(4)
        self.assertIs(self.player.current, old)
        self.assertEqual(self.player.index, 0)
        self.assertIsNone(self.player.candidate)
        self.player.pending = 1
        self.step(5)
        self.assertEqual(len(self.created), 3)
        self.assertIsNone(self.player.candidate)
        old.stop.assert_not_called()

    def test_all_offline_startup_is_bounded_then_recovers_after_cooldown(self):
        def unavailable(index):
            decoder = self.make_decoder(index)
            decoder.alive.return_value = False
            return decoder
        self.player.new_decoder = unavailable
        self.step(1)
        self.step(2)
        self.step(3)
        self.assertEqual(len(self.created), 3)
        self.assertIsNone(self.player.current)
        self.step(10)
        self.assertEqual(len(self.created), 3)
        def recovered(index):
            decoder = self.make_decoder(index)
            decoder.ready.return_value = True
            return decoder
        self.player.new_decoder = recovered
        self.step(31)
        self.assertIsNotNone(self.player.current)
        self.assertEqual(self.player.current.index, 0)
        self.assertEqual(len(self.created), 4)

    def test_next_candidate_can_succeed_after_original_request_deadline(self):
        old = self.start_visible()
        self.player.pending = 1
        self.step(1)
        self.step(17)
        self.step(18)
        good = self.player.candidate
        self.assertEqual(good.index, 2)
        good.ready.return_value = True
        self.step(20)
        self.assertIs(self.player.current, good)
        old.stop.assert_not_called()

    def test_user_reversal_cancels_automatic_skip(self):
        old = self.start_visible()
        self.player.pending = 1
        self.step(1)
        self.player.candidate.alive.return_value = False
        self.step(2)
        self.player.pending = -1
        self.step(3)
        self.assertIs(self.player.current, old)
        self.assertEqual(self.player.index, 0)
        self.assertIsNone(self.player.candidate)
        self.assertEqual(len(self.created), 2)
        self.assertIsNone(self.player.last_error)

    def test_kernel_blocked_failed_candidate_cannot_launch_extra_decoder(self):
        import subprocess
        self.start_visible()
        self.player.pending = 1
        self.step(1)
        failed = self.player.candidate
        failed.alive.return_value = False
        failed.stop.side_effect = subprocess.TimeoutExpired('vlc', 2)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.step(2)
        self.assertIs(self.player.candidate, failed)
        self.assertEqual(len(self.created), 2)

    def test_old_warm_candidate_is_not_timed_out_by_its_age(self):
        self.start_visible()
        self.player.preload_next = True
        self.step(1)
        warm = self.player.candidate
        warm.ready.return_value = True
        self.step(100)
        self.player.pending = 1
        self.step(101)
        self.assertIs(self.player.current, warm)


class LoadingTransportTests(unittest.TestCase):
    def test_duplicate_messages_do_not_repaint_and_pipe_pressure_is_nonblocking(self):
        from loading_indicator import LoadingIndicator
        with patch('loading_indicator.subprocess.Popen'), patch('loading_indicator.os.set_blocking'), \
                patch('loading_indicator.os.write') as write:
            indicator = LoadingIndicator()
            write.side_effect = [BlockingIOError(), None, None]
            indicator.show('Kamerafal betöltése…')
            self.assertIsNone(indicator.message)
            indicator.show('Kamerafal betöltése…')
            indicator.show('Kamerafal betöltése…')
            self.assertEqual(write.call_count, 2)
            indicator.hide()
            self.assertEqual(write.call_count, 3)

    def test_broken_overlay_cannot_break_playback(self):
        from loading_indicator import LoadingIndicator
        with patch('loading_indicator.subprocess.Popen'), patch('loading_indicator.os.set_blocking'), \
                patch('loading_indicator.os.write', side_effect=BrokenPipeError()):
            indicator = LoadingIndicator()
            indicator.show('Betöltés…')
            indicator.hide()
            self.assertTrue(indicator.failed)

    def test_overlay_shutdown_waits_are_bounded_after_sigkill(self):
        import subprocess
        from loading_indicator import LoadingIndicator
        with patch('loading_indicator.subprocess.Popen') as spawn, patch('loading_indicator.os.set_blocking'):
            indicator = LoadingIndicator()
            spawn.return_value.wait.side_effect = subprocess.TimeoutExpired('overlay', .5)
            indicator.close()
            self.assertEqual(spawn.return_value.wait.call_count, 3)
            self.assertTrue(all(call.kwargs == {'timeout': .5} for call in spawn.return_value.wait.call_args_list))
            spawn.return_value.kill.assert_called_once()


if __name__ == "__main__":
    unittest.main()
