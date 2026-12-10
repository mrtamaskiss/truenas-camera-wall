import os
import socket
import unittest
from unittest.mock import patch

from camera_wall import healthcheck


class HealthcheckTests(unittest.TestCase):
    def test_zoom_only_mode_checks_the_web_port(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            port = server.getsockname()[1]
            env = {"CAMERA_WALL_COMPOSE_ENABLED": "false", "CAMERA_WALL_WEB_PORT": str(port)}
            with patch.dict(os.environ, env):
                self.assertEqual(healthcheck.main(), 0)
        with patch.dict(os.environ, env):
            self.assertEqual(healthcheck.main(), 1)

    def test_wall_mode_still_requires_the_ffmpeg_pid(self):
        with patch.dict(os.environ, {"CAMERA_WALL_COMPOSE_ENABLED": "true",
                                     "CAMERA_WALL_PID_FILE": "/nonexistent/ffmpeg.pid"}):
            with patch.object(healthcheck, "PID_FILE", healthcheck.Path("/nonexistent/ffmpeg.pid")):
                self.assertEqual(healthcheck.main(), 1)


if __name__ == "__main__":
    unittest.main()
