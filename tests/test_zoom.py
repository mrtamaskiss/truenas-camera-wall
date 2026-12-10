from http.client import HTTPConnection
import json
import threading
import unittest
from unittest.mock import Mock

from camera_wall.web import AdminRequestHandler, AdminHTTPServer, WebSettings
from camera_wall.zoom import (
    View,
    ZoomError,
    ZoomManager,
    ZoomSettings,
    build_zoom_command,
    crop_commands,
    parse_sources,
    view_from_payload,
)


ENV = {
    "CAMERA_ZOOM_ENABLED": "true",
    "CAMERA_ZOOM_TOKEN": "0123456789abcdef",
    "CAMERA_ZOOM_OUTPUT_URL": "rtsp://127.0.0.1:8554/camera_zoom",
    "CAMERA_ZOOM_SOURCES": "1=rtsp://127.0.0.1:8554/cam_1_M 2=rtsp://127.0.0.1:8554/cam_2_M",
}


def settings(**changes):
    base = ZoomSettings.from_env(ENV)
    return ZoomSettings(**{**base.__dict__, **changes})


class FakeProcess:
    def __init__(self):
        self.returncode = None
        self.stdout = None
        self.stderr = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


class ZoomSettingsTests(unittest.TestCase):
    def test_env_parsing_and_validation(self):
        self.assertIsNone(ZoomSettings.from_env({}))
        parsed = ZoomSettings.from_env(ENV)
        self.assertEqual(parsed.sources["2"], "rtsp://127.0.0.1:8554/cam_2_M")
        self.assertEqual((parsed.width, parsed.height, parsed.idle_seconds), (1280, 720, 30.0))
        for key, value in (("CAMERA_ZOOM_TOKEN", "short"), ("CAMERA_ZOOM_OUTPUT_URL", "http://x/y"),
                           ("CAMERA_ZOOM_SOURCES", "1=http://x"), ("CAMERA_ZOOM_WIDTH", "1281"),
                           ("CAMERA_ZOOM_MAX", "20")):
            with self.subTest(key=key), self.assertRaises(ZoomError):
                ZoomSettings.from_env({**ENV, key: value})
        with self.assertRaises(ZoomError):
            parse_sources("")

    def test_view_is_clamped_and_converted_to_free_range_fractions(self):
        self.assertEqual(View(0.5, 0.1, 0.9).clamped(4), View(1.0, 0.5, 0.5))
        view = View(2, 0.1, 0.9).clamped(4)
        self.assertEqual((view.cx, view.cy), (0.25, 0.75))
        self.assertEqual(view.fractions(), (0.0, 1.0))
        self.assertEqual(View(9, 0.5, 0.5).clamped(4).zoom, 4)
        self.assertEqual(crop_commands(View(3, 0.8, 0.7).clamped(4)),
                         ["crop@zoom w iw/3.0000", "crop@zoom x (iw-ow)*0.9500",
                          "crop@zoom y (ih-oh)*0.8000"])
        with self.assertRaises(ZoomError):
            view_from_payload({"zoom": "nan"})

    def test_command_uses_vaapi_and_starts_at_full_frame(self):
        command = build_zoom_command(settings(), "rtsp://src/cam_1_M")
        graph = command[command.index("-vf") + 1]
        self.assertIn("crop@zoom=w=iw:h=ow*ih/iw", graph)
        self.assertIn("zmq=b=\\'tcp://127.0.0.1:5556\\'", graph)
        self.assertTrue(graph.startswith("zmq="))
        self.assertNotIn("hwdownload", graph)
        self.assertTrue(graph.endswith("crop@zoom=w=iw:h=ow*ih/iw:x=(iw-ow)*0.5:y=(ih-oh)*0.5,"
                                       "scale_vaapi=w=1280:h=720"))
        self.assertEqual(command[command.index("-c:v") + 1], "h264_vaapi")
        self.assertEqual(command[-1], "rtsp://127.0.0.1:8554/camera_zoom")


class ZoomManagerTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.processes = []
        self.requests = []

        def popen(command, **_kwargs):
            process = FakeProcess()
            self.processes.append((command, process))
            return process

        requester = Mock()
        requester.request.side_effect = lambda text: self.requests.append(text) or "0 Success"
        self.manager = ZoomManager(settings(), popen=popen, requester=lambda _port: requester,
                                   clock=lambda: self.now)

    def test_view_is_applied_once_publishing_and_idle_session_stops(self):
        status = self.manager.request("1", View(2, 0.5, 0.5))
        self.assertTrue(status["running"])
        self.assertFalse(status["publishing"])
        self.assertEqual(self.requests, [])
        self.manager._session.frames = 5
        self.manager.tick()
        self.assertEqual(len(self.requests), 3)
        self.assertTrue(self.manager.status()["applied"])
        self.manager.tick()
        self.assertEqual(len(self.requests), 3)
        self.now = 31
        self.manager.tick()
        self.assertTrue(self.processes[0][1].terminated)
        self.assertIsNone(self.manager.status()["camera"])

    def test_heartbeat_keeps_session_and_camera_change_restarts(self):
        self.manager.request("1", View())
        self.now = 25
        self.manager.request("1", View())
        self.now = 50
        self.manager.tick()
        self.assertEqual(len(self.processes), 1)
        self.manager.request("2", View())
        self.assertTrue(self.processes[0][1].terminated)
        self.assertIn("rtsp://127.0.0.1:8554/cam_2_M", self.processes[1][0])
        with self.assertRaises(ZoomError):
            self.manager.request("9", View())

    def test_exited_ffmpeg_restarts_with_backoff_and_release_stops(self):
        self.manager.request("1", View())
        self.processes[0][1].returncode = 1
        self.manager.tick()
        self.assertEqual(len(self.processes), 1)
        self.assertEqual(self.manager.status()["failures"], 1)
        self.now = 2
        self.manager.tick()
        self.assertEqual(len(self.processes), 2)
        status = self.manager.release()
        self.assertTrue(self.processes[1][1].terminated)
        self.assertFalse(status["running"])


class ZoomHttpTests(unittest.TestCase):
    def setUp(self):
        self.server = AdminHTTPServer(("127.0.0.1", 0), AdminRequestHandler, None, Mock(),
                                      WebSettings("127.0.0.1", 0, "admin", "admin-password"))
        self.server.zoom = Mock(settings=settings())
        self.server.zoom.request.return_value = {"camera": "1"}
        self.server.zoom.status.return_value = {"camera": None}
        self.server.zoom.release.return_value = {"camera": None}
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, method, path, body=None, token="0123456789abcdef"):
        connection = HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        connection.request(method, path, None if body is None else json.dumps(body), headers)
        response = connection.getresponse()
        raw = response.read()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = raw.decode()
        connection.close()
        return response.status, data

    def test_token_protects_zoom_routes_and_forwards_requests(self):
        self.assertEqual(self.call("GET", "/api/zoom", token="wrong")[0], 401)
        self.assertEqual(self.call("GET", "/api/zoom", token=None)[0], 401)
        status, data = self.call("POST", "/api/zoom", {"camera": 1, "zoom": 2, "cx": 0.3, "cy": 0.6})
        self.assertEqual(status, 200)
        camera, view = self.server.zoom.request.call_args.args
        self.assertEqual((camera, view), ("1", View(2.0, 0.3, 0.6)))
        self.assertEqual(self.call("POST", "/api/zoom/release")[0], 200)
        self.server.zoom.release.assert_called_once_with()
        self.assertEqual(self.call("POST", "/api/zoom", {"camera": "1", "zoom": "x"})[0], 400)

    def test_admin_routes_still_require_basic_auth_and_disabled_zoom_is_404(self):
        self.assertEqual(self.call("GET", "/api/status", token="0123456789abcdef")[0], 401)
        self.server.zoom = None
        self.assertEqual(self.call("GET", "/api/zoom")[0], 404)


if __name__ == "__main__":
    unittest.main()
