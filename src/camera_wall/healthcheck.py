from __future__ import annotations

import os
from pathlib import Path
import socket


PID_FILE = Path(os.environ.get("CAMERA_WALL_PID_FILE", "/tmp/camera-wall/ffmpeg.pid"))


def main() -> int:
    if os.environ.get("CAMERA_WALL_COMPOSE_ENABLED", "true").lower() in {"0", "false", "no", "off"}:
        # Without the wall there is no FFmpeg PID; the web/zoom server must answer.
        try:
            port = int(os.environ.get("CAMERA_WALL_WEB_PORT", "8088"))
            with socket.create_connection(("127.0.0.1", port), timeout=3):
                return 0
        except (OSError, ValueError):
            return 1
    try:
        pid_text = PID_FILE.read_text(encoding="utf-8").strip()
        pid = int(pid_text)
    except (FileNotFoundError, ValueError):
        return 1

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return 1
    except PermissionError:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
