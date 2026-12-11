import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from camwall_player import Decoder, GestureTracker, TouchInput, avcodec_options
from grid_player import GridPlayer, cma_free_mib
import json
from zoom_client import View, ZoomClient, screen_to_video
from setup_labwc import add_grid_rules


class GridTouchTests(unittest.TestCase):
    def test_rotated_touch_selects_each_visual_quadrant(self):
        codes = SimpleNamespace(EV_SYN=0, EV_KEY=1, EV_ABS=3, SYN_REPORT=0,
                                SYN_DROPPED=3, ABS_X=0, ABS_Y=1, BTN_TOUCH=330)
        input_event = lambda kind, code, value: SimpleNamespace(type=kind, code=code, value=value)
        for expected, (raw_x, raw_y) in enumerate(((250, 750), (250, 250), (750, 750), (750, 250))):
            with self.subTest(tile=expected):
                events = [input_event(3, 0, raw_x), input_event(3, 1, raw_y),
                          input_event(1, 330, 1), input_event(0, 0, 0),
                          input_event(1, 330, 0), input_event(0, 0, 0)]
                info = lambda _: SimpleNamespace(value=500, min=0, max=1000)
                device = SimpleNamespace(absinfo=info, read=lambda: iter(events))
                with patch.dict("sys.modules", {"evdev": SimpleNamespace(ecodes=codes)}):
                    touch = TouchInput(device, 90, grid=True)
                quadrant = lambda events: [2 * (e[2] >= 0.5) + (e[1] >= 0.5) for e in events if e[0] == "tap"]
                with patch("camwall_player.time.monotonic", side_effect=[0, .1, 1, 1.1]):
                    self.assertEqual(quadrant(touch.read()), [expected])
                    self.assertEqual(quadrant(touch.read()), [expected])


class GridPlaybackTests(unittest.TestCase):
    def setUp(self):
        sources = " ".join(f"rtsp://camera{i}/stream2" for i in range(4))
        self.player = GridPlayer({"GRID_STREAM_URLS": sources})
        self.player.write_state = Mock()
        self.player.new_decoder = Mock()
        self.decoders = []
        for tile in self.player.tiles:
            decoder = Mock(last_progress=1.0, alive=Mock(return_value=True), ready=Mock(return_value=True),
                           activate=Mock(return_value=True), fullscreen=Mock(return_value=True))
            self.decoders.append(decoder)
            tile.decoder = decoder
            tile.ready = True

    def test_tap_zoom_then_any_tap_returns_with_the_same_four_decoders(self):
        self.player.tap(2)
        self.assertEqual(self.player.zoom, 2)
        self.decoders[2].activate.assert_called_once_with()
        self.decoders[2].fullscreen.assert_called_once_with(True)
        self.player.tap(0)
        self.assertIsNone(self.player.zoom)
        self.decoders[2].fullscreen.assert_called_with(False)
        self.assertEqual([tile.decoder for tile in self.player.tiles], self.decoders)
        self.player.new_decoder.assert_not_called()
        for decoder in self.decoders:
            decoder.stop.assert_not_called()

    def test_tile_stays_in_grid_if_it_cannot_be_raised(self):
        self.decoders[1].activate.return_value = False
        self.player.tap(1)
        self.assertIsNone(self.player.zoom)
        self.decoders[1].fullscreen.assert_not_called()

    def test_failed_zoomed_tile_returns_to_grid_and_retries_only_its_slot(self):
        self.player.tap(3)
        self.decoders[3].alive.return_value = False
        self.player.step(2)
        self.assertIsNone(self.player.zoom)
        self.assertTrue(self.player.tiles[3].offline)
        self.decoders[3].stop.assert_called_once()
        self.player.tap(3)
        self.assertIsNone(self.player.zoom)
        for decoder in self.decoders[:3]:
            decoder.stop.assert_not_called()
            decoder.last_progress = 7
        self.player.step(6.9)
        self.player.new_decoder.assert_not_called()
        self.player.step(7)
        self.player.new_decoder.assert_called_once_with(3)
        self.assertEqual([tile.decoder for tile in self.player.tiles[:3]], self.decoders[:3])

    def test_repeated_tile_failures_back_off_and_reset_after_recovery(self):
        tile = self.player.tiles[1]
        now = 0.0
        delays = []
        for _ in range(5):
            self.player.fail_tile(1, now, "player_exited")
            delays.append(tile.retry_at - now)
            now = tile.retry_at
        self.assertEqual(delays, [5, 10, 20, 30, 30])
        decoder = Mock(last_progress=now, alive=Mock(return_value=True), ready=Mock(return_value=True))
        self.player.new_decoder.return_value = decoder
        for other in self.decoders:
            other.last_progress = now
        self.player.step(now)
        self.player.step(now)
        self.assertTrue(tile.ready)
        self.assertEqual(tile.failures, 0)
        self.player.fail_tile(1, now, "player_exited")
        self.assertEqual(tile.retry_at - now, 5)

    def zoom_player(self):
        sources = " ".join(f"rtsp://camera{i}/stream2" for i in range(4))
        player = GridPlayer({"GRID_STREAM_URLS": sources, "GRID_ZOOM_MIN_CMA_MIB": "40",
                             "GRID_ZOOM_URLS": "rtsp://nas/cam_1_zoom - rtsp://nas/cam_3_zoom rtsp://nas/cam_4_M"})
        player.write_state = Mock()
        player.new_decoder = Mock()
        for tile, decoder in zip(player.tiles, self.decoders):
            tile.decoder, tile.ready = decoder, True
        player.new_hd_decoder = Mock()
        return player

    @staticmethod
    def hd_decoder(index, started=0.0):
        return Mock(index=index, started=started, last_progress=started, alive=Mock(return_value=True),
                    ready=Mock(return_value=False), activate=Mock(return_value=True))

    def test_sharp_stream_loads_behind_and_is_raised_once_ready(self):
        player = self.zoom_player()
        hd = self.hd_decoder(0)
        player.new_hd_decoder.return_value = hd
        with patch("grid_player.cma_free_mib", return_value=80), patch("grid_player.time.monotonic", return_value=0.0):
            player.tap(0)
        player.new_hd_decoder.assert_called_once_with(0)
        player.step_hd(0.5)
        hd.activate.assert_not_called()
        hd.ready.return_value = True
        player.step_hd(1.0)
        hd.activate.assert_called_once_with()
        self.assertTrue(player.hd_ready)
        player.tap(2)
        self.assertIsNone(player.zoom)
        hd.stop.assert_called_once_with()
        self.assertIsNone(player.hd)
        for decoder in self.decoders:
            decoder.stop.assert_not_called()

    def test_sharp_stream_is_skipped_without_url_or_free_cma(self):
        player = self.zoom_player()
        with patch("grid_player.cma_free_mib", return_value=80):
            player.tap(1)
        player.new_hd_decoder.assert_not_called()
        player.tap(1)
        with patch("grid_player.cma_free_mib", return_value=20):
            player.tap(0)
        player.new_hd_decoder.assert_not_called()
        self.assertEqual(player.zoom, 0)

    def test_stalled_or_slow_sharp_stream_falls_back_to_live_substream(self):
        player = self.zoom_player()
        hd = self.hd_decoder(2)
        player.new_hd_decoder.return_value = hd
        with patch("grid_player.cma_free_mib", return_value=80), patch("grid_player.time.monotonic", return_value=0.0):
            player.tap(2)
        player.step_hd(15)
        hd.stop.assert_called_once_with()
        self.assertIsNone(player.hd)
        self.assertEqual(player.zoom, 2)
        self.decoders[2].fullscreen.assert_called_once_with(True)
        with patch("grid_player.cma_free_mib", return_value=80):
            player.start_hd(2, 20)
        player.new_hd_decoder.assert_called_once()
        hd2 = self.hd_decoder(2, started=50)
        player.new_hd_decoder.return_value = hd2
        with patch("grid_player.cma_free_mib", return_value=80):
            player.start_hd(2, 50)
        hd2.ready.return_value = True
        player.step_hd(51)
        self.assertTrue(player.hd_ready)
        hd2.last_progress = 51
        player.step_hd(56)
        hd2.stop.assert_called_once_with()
        self.assertEqual(player.zoom, 2)

    def test_failed_zoomed_tile_also_closes_sharp_stream(self):
        player = self.zoom_player()
        hd = self.hd_decoder(3)
        player.new_hd_decoder.return_value = hd
        with patch("grid_player.cma_free_mib", return_value=80), patch("grid_player.time.monotonic", return_value=0.0):
            player.tap(3)
        self.decoders[3].alive.return_value = False
        player.step(2)
        hd.stop.assert_called_once_with()
        self.assertIsNone(player.zoom)

    def test_cma_guard_is_off_by_default(self):
        sources = " ".join(f"rtsp://camera{i}/stream2" for i in range(4))
        player = GridPlayer({"GRID_STREAM_URLS": sources, "GRID_ZOOM_URLS": "rtsp://nas/a - - -"})
        player.new_hd_decoder = Mock()
        with patch("grid_player.cma_free_mib", return_value=1):
            player.start_hd(0, 0)
        player.new_hd_decoder.assert_called_once_with(0)

    def test_zoom_urls_need_four_entries_and_cma_parser(self):
        with self.assertRaises(ValueError):
            GridPlayer({"GRID_STREAM_URLS": " ".join(f"rtsp://c{i}/s" for i in range(4)),
                        "GRID_ZOOM_URLS": "rtsp://nas/a -"})
        with TemporaryDirectory() as folder:
            meminfo = Path(folder) / "meminfo"
            meminfo.write_text("MemTotal: 1 kB\nCmaFree:   51200 kB\n")
            self.assertEqual(cma_free_mib(meminfo), 50)
            self.assertIsNone(cma_free_mib(Path(folder) / "missing"))

    def test_grid_window_rules_keep_existing_camera_and_touch_rules(self):
        root = ET.fromstring('<openbox_config xmlns="urn:labwc"><touch deviceName="BTT"/>'
                             '<windowRules><windowRule title="Camwall-*"/></windowRules></openbox_config>')
        self.assertTrue(add_grid_rules(root, "DSI-1"))
        self.assertFalse(add_grid_rules(root, "DSI-1"))
        rules = root.find("{urn:labwc}windowRules")
        self.assertEqual(len(rules), 5)
        self.assertEqual(root.find("{urn:labwc}touch").get("deviceName"), "BTT")
        self.assertEqual(rules[0].get("title"), "Camwall-*")
        self.assertEqual([(rule[2].get("x"), rule[2].get("y")) for rule in rules[1:]],
                         [("0", "0"), ("640", "0"), ("0", "360"), ("640", "360")])
        self.assertTrue(all((rule[1].get("width"), rule[1].get("height")) == ("640", "360")
                            for rule in rules[1:]))
        self.assertTrue(all(rule[-1].get("name") == "Lower" for rule in rules[1:]))

    def test_decoder_buffer_options_are_validated_and_passed_to_vlc(self):
        self.assertEqual(avcodec_options({}), [])
        self.assertEqual(avcodec_options({"VLC_AVCODEC_OPTIONS": "{num_capture_buffers=8,num_output_buffers=8}"}),
                         ["--avcodec-options={num_capture_buffers=8,num_output_buffers=8}"])
        for bad in ("num_capture_buffers=8", "{a=b}", "{x=1};rm", "{num_capture_buffers=8,}"):
            with self.assertRaises(ValueError):
                avcodec_options({"VLC_AVCODEC_OPTIONS": bad})
        with TemporaryDirectory() as runtime, patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime,
                                                                        "VLC_AVCODEC_OPTIONS": "{num_capture_buffers=8}"}):
            with patch("camwall_player.subprocess.Popen") as popen:
                Decoder(0, "rtsp://camera/stream2", 1000, 4, 1, grid=True)
                arguments = popen.call_args.args[0]
                self.assertIn("--avcodec-options={num_capture_buffers=8}", arguments)
                self.assertIn("--no-disable-screensaver", arguments)

    def test_grid_playlist_keeps_camera_password_out_of_vlc_arguments(self):
        url = "rtsp://test:placeholder@camera/stream2"
        with TemporaryDirectory() as runtime, patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime,
                                                                        "GRID_STREAM_URLS": url}):
            with patch("camwall_player.subprocess.Popen") as popen:
                popen.return_value.poll.return_value = 0
                decoder = Decoder(0, url, 1000, 4, 1, grid=True)
                self.assertNotIn(url, popen.call_args.args[0])
                self.assertNotIn("GRID_STREAM_URLS", popen.call_args.kwargs["env"])
                playlist = Path(popen.call_args.args[0][-1])
                self.assertIn(url, playlist.read_text())
                self.assertEqual(playlist.stat().st_mode & 0o777, 0o600)
                decoder.stop()
                self.assertFalse(playlist.exists())


class GestureTests(unittest.TestCase):
    def test_drag_emits_moves_without_a_tap_and_still_touch_is_a_tap(self):
        tracker = GestureTracker()
        self.assertEqual(tracker.update(True, (0.5, 0.5), 0), [("down",)])
        self.assertEqual(tracker.update(True, (0.51, 0.5), 0.05), [])
        moved = tracker.update(True, (0.6, 0.45), 0.1)
        self.assertEqual(moved[0][0], "move")
        self.assertAlmostEqual(moved[0][1], 0.09)
        self.assertEqual(tracker.update(False, (0.6, 0.45), 0.2), [])
        self.assertEqual(tracker.update(True, (0.2, 0.3), 1), [("down",)])
        self.assertEqual(tracker.update(False, (0.21, 0.3), 1.1), [("tap", 0.2, 0.3)])
        self.assertEqual(tracker.update(True, (0.2, 0.3), 1.2), [("down",)])
        self.assertEqual(tracker.update(False, (0.2, 0.3), 1.25), [("tap", 0.2, 0.3)])


class ViewMathTests(unittest.TestCase):
    def test_zoom_cycle_pan_clamp_and_letterbox(self):
        view = View().next_level(0.9, 0.9)
        self.assertEqual(view, View(2.0, 0.75, 0.75))
        view = view.next_level(0.5, 0.5)
        self.assertEqual(view.zoom, 3.0)
        self.assertEqual(view.next_level(0.5, 0.5), View())
        self.assertEqual(View(2.0, 0.5, 0.5).panned(-1, 0), View(2.0, 0.75, 0.5))
        x, y = screen_to_video(0.5, 0.05, 1.6, 16 / 9)
        self.assertAlmostEqual(x, 0.5)
        self.assertAlmostEqual(y, 0.0)
        # Top-aligned video (VLC --align=4): 0..0.9 of the height is video.
        self.assertAlmostEqual(screen_to_video(0.5, 0.45, 1.6, 16 / 9, top=True)[1], 0.5)
        self.assertAlmostEqual(screen_to_video(0.5, 0.0, 1.6, 16 / 9, top=True)[1], 0.0)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


class ZoomClientTests(unittest.TestCase):
    def test_posts_latest_view_heartbeats_and_releases(self):
        now = [0.0]
        calls = []
        status = {"camera": "2", "publishing": False}

        def opener(request, timeout):
            calls.append((request.full_url, request.get_header("Authorization"),
                          json.loads(request.data)))
            return FakeResponse({"ok": True, "zoom": dict(status)})

        client = ZoomClient("http://nas:8088/api/zoom", "t" * 16, opener=opener, clock=lambda: now[0])
        client.set(2, View(2.0, 0.3, 0.4))
        client._flush()
        self.assertEqual(calls[0], ("http://nas:8088/api/zoom", "Bearer " + "t" * 16,
                                    {"camera": "2", "zoom": 2.0, "cx": 0.3, "cy": 0.4}))
        self.assertFalse(client.publishing(2))
        now[0] = 0.5
        client._flush()
        self.assertEqual(len(calls), 1)
        now[0] = 1.1
        status["publishing"] = True
        client._flush()
        self.assertTrue(client.publishing("2"))
        now[0] = 5
        client._flush()
        self.assertEqual(len(calls), 2)
        client.set(2, View(3.0, 0.5, 0.5))
        now[0] = 5.05
        client._flush()
        self.assertEqual(calls[-1][2]["zoom"], 3.0)
        client.set(None)
        client._flush()
        self.assertEqual(calls[-1][0], "http://nas:8088/api/zoom/release")
        self.assertFalse(client.publishing("2"))
        client._flush()
        self.assertEqual(calls[-1][0], "http://nas:8088/api/zoom/release")
        self.assertEqual(len(calls), 4)


class ApiZoomTests(unittest.TestCase):
    def setUp(self):
        sources = " ".join(f"rtsp://camera{i}/stream2" for i in range(4))
        self.player = GridPlayer({"GRID_STREAM_URLS": sources,
                                  "GRID_ZOOM_API": "http://nas:8088/api/zoom",
                                  "GRID_ZOOM_TOKEN": "t" * 16,
                                  "GRID_ZOOM_STREAM": "rtsp://nas:8554/camera_zoom",
                                  "GRID_ZOOM_CAMERAS": "1 2 3 -"})
        self.player.write_state = Mock()
        self.player.zoom_client = Mock(publishing=Mock(return_value=False))
        self.player.new_hd_decoder = Mock(return_value=Mock(index=0, started=0.0, last_progress=0.0,
                                                           alive=Mock(return_value=True)))
        self.decoders = []
        for tile in self.player.tiles:
            decoder = Mock(last_progress=1.0, alive=Mock(return_value=True), ready=Mock(return_value=True),
                           activate=Mock(return_value=True), fullscreen=Mock(return_value=True))
            self.decoders.append(decoder)
            tile.decoder, tile.ready = decoder, True

    def enlarge(self, x=0.2, y=0.2, now=0.0):
        with patch("grid_player.time.monotonic", return_value=now):
            self.player.handle_touch(("tap", x, y), now)

    def test_requests_nas_stream_and_opens_vlc_only_once_published(self):
        self.enlarge()
        self.assertEqual(self.player.zoom, 0)
        self.player.zoom_client.set.assert_called_with("1", View())
        self.player.new_hd_decoder.assert_not_called()
        self.player.step_hd(1)
        self.player.new_hd_decoder.assert_not_called()
        self.player.zoom_client.publishing.return_value = True
        self.player.step_hd(2)
        self.player.new_hd_decoder.assert_called_once_with(0)
        self.assertEqual(self.player.zoom_urls[0], "rtsp://nas:8554/camera_zoom")
        self.assertIsNone(self.player.zoom_urls[3])

    def test_unpublished_request_times_out_and_releases(self):
        self.enlarge()
        self.player.step_hd(15)
        self.player.zoom_client.set.assert_called_with(None)
        self.player.step_hd(16)
        self.player.new_hd_decoder.assert_not_called()
        self.assertEqual(self.player.zoom, 0)

    def test_single_tap_returns_after_delay_double_tap_zooms_and_drag_pans(self):
        self.enlarge()
        self.player.handle_touch(("tap", 0.5, 0.5), 0.2)
        self.assertEqual(self.player.zoom, 0)
        self.player.handle_touch(("tap", 0.75, 0.5), 1.0)
        self.player.handle_touch(("tap", 0.75, 0.5), 1.2)
        self.assertEqual(self.player.view.zoom, 2.0)
        self.assertAlmostEqual(self.player.view.cx, 0.75)
        self.player.zoom_client.set.assert_called_with("1", self.player.view)
        self.player.handle_touch(("move", 0.1, 0.0), 2.0)
        self.assertAlmostEqual(self.player.view.cx, 0.7)
        self.player.handle_touch(("tap", 0.5, 0.5), 3.0)
        self.player.step_hd(3.2)
        self.assertEqual(self.player.zoom, 0)
        with patch("grid_player.time.monotonic", return_value=3.4):
            self.player.step_hd(3.4)
        self.assertIsNone(self.player.zoom)
        self.assertEqual(self.player.view, View())
        # The NAS transcode lingers for 60 s before it is released.
        self.assertNotEqual(self.player.zoom_client.set.call_args.args, (None,))
        self.player.step_hd(63.0)
        self.assertNotEqual(self.player.zoom_client.set.call_args.args, (None,))
        self.player.step_hd(63.5)
        self.player.zoom_client.set.assert_called_with(None)

    def test_reenlarging_during_linger_reuses_session_and_resets_view(self):
        self.player.zoom_client.publishing.return_value = True
        self.enlarge()
        self.player.handle_touch(("tap", 0.7, 0.6), 1.0)
        self.player.handle_touch(("tap", 0.7, 0.6), 1.2)
        self.assertEqual(self.player.view.zoom, 2.0)
        with patch("grid_player.time.monotonic", return_value=2.0):
            self.player.handle_touch(("tap", 0.5, 0.5), 2.0)
            self.player.step_hd(2.4)
        self.assertIsNone(self.player.zoom)
        self.enlarge(now=10.0)
        self.assertIsNone(self.player.release_at)
        self.player.zoom_client.set.assert_called_with("1", View())
        self.player.step_hd(70)
        self.assertNotEqual(self.player.zoom_client.set.call_args.args, (None,))

    def test_zero_linger_releases_immediately(self):
        self.player.zoom_linger = 0
        self.enlarge()
        self.player.handle_touch(("tap", 0.5, 0.5), 1.0)
        self.player.step_hd(1.4)
        self.player.zoom_client.set.assert_called_with(None)

    def test_tile_without_nas_camera_returns_on_single_tap(self):
        self.enlarge(0.8, 0.8)
        self.assertEqual(self.player.zoom, 3)
        self.player.zoom_client.set.assert_not_called()
        self.player.handle_touch(("tap", 0.5, 0.5), 1.0)
        self.assertIsNone(self.player.zoom)


class ButtonTests(unittest.TestCase):
    def setUp(self):
        sources = " ".join(f"rtsp://camera{i}/stream2" for i in range(4))
        self.player = GridPlayer({"GRID_STREAM_URLS": sources,
                                  "GRID_ZOOM_API": "http://nas:8088/api/zoom",
                                  "GRID_ZOOM_TOKEN": "t" * 16,
                                  "GRID_ZOOM_STREAM": "rtsp://nas:8554/camera_zoom",
                                  "GRID_ZOOM_CAMERAS": "1 2 3 -"})
        self.player.write_state = Mock()
        self.player.zoom_client = Mock(publishing=Mock(return_value=False))
        self.player.screens = Mock(is_off=False)
        self.player.screens.off.side_effect = lambda *_: setattr(self.player.screens, "is_off", True)
        self.player.screens.on.side_effect = lambda: setattr(self.player.screens, "is_off", False)
        for tile in self.player.tiles:
            tile.decoder = Mock(last_progress=1.0, alive=Mock(return_value=True), ready=Mock(return_value=True),
                                activate=Mock(return_value=True), fullscreen=Mock(return_value=True))
            tile.ready = True

    def test_grid_power_button_darkens_and_any_touch_wakes_without_selecting(self):
        self.assertEqual([b["id"] for b in self.player.buttons()], ["power"])
        # The moon button sits in the strip's left corner, below the tiles.
        self.player.handle_touch(("tap", 120 / 1280, 0.95), 1.0)
        self.player.screens.off.assert_called_once()
        self.assertIsNone(self.player.zoom)
        self.assertEqual(self.player.buttons(), [])
        self.player.handle_touch(("down",), 5.0)
        self.player.screens.on.assert_called_once()
        self.player.handle_touch(("tap", 0.2, 0.2), 5.3)
        self.assertIsNone(self.player.zoom)
        with patch("grid_player.time.monotonic", return_value=7.0):
            self.player.handle_touch(("tap", 0.2, 0.2), 7.0)
        self.assertEqual(self.player.zoom, 0)

    def test_zoom_buttons_return_at_once_and_step_zoom_levels(self):
        with patch("grid_player.time.monotonic", return_value=0.0):
            self.player.handle_touch(("tap", 0.2, 0.2), 0.0)
        self.assertEqual([b["id"] for b in self.player.buttons()], ["back", "power", "minus", "plus"])
        self.player.handle_touch(("tap", 1240 / 1280, 0.95), 1.0)
        self.assertEqual(self.player.view.zoom, 2.0)
        self.player.handle_touch(("tap", 1240 / 1280, 0.95), 1.5)
        self.player.handle_touch(("tap", 1240 / 1280, 0.95), 2.0)
        self.assertEqual(self.player.view.zoom, 3.0)
        self.player.zoom_client.set.assert_called_with("1", self.player.view)
        self.player.handle_touch(("tap", 1160 / 1280, 0.95), 2.5)
        self.assertEqual(self.player.view.zoom, 2.0)
        self.assertIsNone(self.player.pending_tap)
        with patch("grid_player.time.monotonic", return_value=3.0):
            self.player.handle_touch(("tap", 40 / 1280, 0.95), 3.0)
        self.assertIsNone(self.player.zoom)

    def test_tile_without_nas_zoom_only_shows_back(self):
        with patch("grid_player.time.monotonic", return_value=0.0):
            self.player.handle_touch(("tap", 0.8, 0.8), 0.0)
        self.assertEqual([b["id"] for b in self.player.buttons()], ["back", "power"])

    def test_strip_taps_select_no_tile_and_rows_follow_packed_tiles(self):
        with patch("grid_player.time.monotonic", return_value=0.0):
            self.player.handle_touch(("tap", 0.6, 0.93), 0.0)
        self.assertIsNone(self.player.zoom)
        with patch("grid_player.time.monotonic", return_value=1.0):
            # y=0.47 is already the lower row: rows split at 0.45 (360/800).
            self.player.handle_touch(("tap", 0.2, 0.47), 1.0)
        self.assertEqual(self.player.zoom, 2)

    def test_step_sends_current_buttons_to_overlay(self):
        self.player.feedback = Mock()
        self.player.step(1.0)
        self.player.feedback.set_buttons.assert_called_with(list(self.player.buttons()))


class HomePanelTests(unittest.TestCase):
    def setUp(self):
        sources = " ".join(f"rtsp://camera{i}/stream2" for i in range(4))
        self.player = GridPlayer({"GRID_STREAM_URLS": sources, "HOME_PANEL_TITLE": "pi-display"})
        self.player.write_state = Mock()
        self.player.screens = Mock(is_off=False)
        self.player.touch = Mock()
        self.player.window = Mock(return_value=True)
        for tile in self.player.tiles:
            tile.decoder = Mock(last_progress=1.0, alive=Mock(return_value=True), ready=Mock(return_value=True),
                                activate=Mock(return_value=True), fullscreen=Mock(return_value=True))
            tile.ready = True

    def test_home_button_raises_panel_and_releases_touch(self):
        self.assertEqual([b["id"] for b in self.player.buttons()], ["home", "power"])
        self.player.handle_touch(("tap", 40 / 1280, 0.95), 1.0)
        self.assertTrue(self.player.home)
        self.player.window.assert_called_with("focus", "pi-display")
        self.player.touch.device.ungrab.assert_called_once()
        self.assertEqual(self.player.buttons(), [])
        # Touches belong to the panel now; nothing is selected.
        self.player.handle_touch(("tap", 0.2, 0.2), 2.0)
        self.assertIsNone(self.player.zoom)

    def test_cameras_command_raises_tiles_and_grabs_touch(self):
        self.player.show_home(1.0)
        self.player.show_cameras(2.0)
        self.assertFalse(self.player.home)
        for tile in self.player.tiles:
            tile.decoder.activate.assert_called()
        self.player.touch.device.grab.assert_called_once()

    def test_home_request_waits_for_the_panel_window_to_map(self):
        self.player.window.return_value = False
        self.player.request_home(1.0, 20)
        self.assertFalse(self.player.home)
        self.player.step(2.0)
        self.assertFalse(self.player.home)
        self.player.window.return_value = True
        self.player.step(3.0)
        self.assertTrue(self.player.home)
        self.assertIsNone(self.player.home_pending_until)

    def test_home_request_gives_up_after_its_deadline(self):
        self.player.window.return_value = False
        self.player.request_home(1.0, 5)
        self.player.step(7.0)
        self.assertIsNone(self.player.home_pending_until)
        self.assertFalse(self.player.home)

    def test_missing_panel_keeps_cameras_and_crashed_panel_returns_to_them(self):
        self.player.window.return_value = False
        self.player.show_home(1.0)
        self.assertFalse(self.player.home)
        self.player.window.return_value = True
        self.player.show_home(1.0)
        self.player.window.return_value = False
        self.player.step(10.0)
        self.assertFalse(self.player.home)

    def test_placeholders_hide_while_panel_shown(self):
        self.player.tiles[1].ready = False
        self.player.tiles[1].decoder = None
        self.player.tiles[1].retry_at = 100.0
        self.player.feedback = Mock()
        self.player.step(1.0)
        self.assertTrue(self.player.feedback.show.call_args[0][0][1])
        self.player.show_home(1.0)
        self.player.step(2.0)
        self.assertEqual(self.player.feedback.show.call_args[0][0], ("", "", "", ""))

    def test_udp_control_switches_views(self):
        import socket
        self.player.home_port = 0
        self.player.open_control()
        try:
            port = self.player.control.getsockname()[1]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                sender.sendto(b"home\n", ("127.0.0.1", port))
                import select
                select.select([self.player.control], [], [], 1)
                self.player.read_control(1.0)
                self.assertTrue(self.player.home)
                sender.sendto(b"cameras", ("127.0.0.1", port))
                select.select([self.player.control], [], [], 1)
                self.player.read_control(2.0)
                self.assertFalse(self.player.home)
        finally:
            self.player.control.close()


class ScreenPowerTests(unittest.TestCase):
    def test_backlight_and_outputs_off_then_restored_also_after_restart(self):
        from screen_power import ScreenPower
        with TemporaryDirectory() as folder:
            root = Path(folder) / "backlight"
            panel = root / "10-0045"
            panel.mkdir(parents=True)
            (panel / "brightness").write_text("200\n")
            (panel / "max_brightness").write_text("255\n")
            runner = Mock()
            env = {"XDG_RUNTIME_DIR": folder, "SCREEN_OFF_OUTPUTS": "HDMI-A-1"}
            device = Mock(fd=42, read=Mock(return_value=iter([object()])))
            screens = ScreenPower(env, runner=runner, backlight_root=root,
                                  device_finder=lambda names, exclude: [device])
            screens.off("/dev/input/event3")
            self.assertTrue(screens.is_off)
            self.assertEqual((panel / "brightness").read_text().strip(), "0")
            self.assertEqual(runner.call_args.args[0], ["wlopm", "--off", "HDMI-A-1"])
            self.assertEqual(screens.wake_fds(), [42])
            self.assertTrue(screens.drain(42))
            screens2 = ScreenPower(env, runner=runner, backlight_root=root)
            screens2.restore_after_restart()
            self.assertEqual((panel / "brightness").read_text().strip(), "200")
            self.assertEqual(runner.call_args.args[0], ["wlopm", "--on", "HDMI-A-1"])
            self.assertFalse(screens2.is_off)
            screens.on()
            device.close.assert_called_once_with()
            self.assertEqual(screens.wake_fds(), [])


class OverlayButtonTests(unittest.TestCase):
    def test_buttons_are_sent_once_until_they_change(self):
        from loading_indicator import LoadingIndicator
        with patch("loading_indicator.subprocess.Popen"), patch("loading_indicator.os.set_blocking"), \
                patch("loading_indicator.os.write") as write:
            indicator = LoadingIndicator(grid_output="DSI-1")
            indicator.set_buttons([{"id": "power"}])
            indicator.set_buttons([{"id": "power"}])
            indicator.set_buttons([])
        self.assertEqual(write.call_count, 2)
        self.assertIn(b'"buttons": [{"id": "power"}]', write.call_args_list[0].args[1])
