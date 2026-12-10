"""On-demand sharp/zoomed camera stream for the Raspberry Pi display.

One FFmpeg session transcodes a selected main stream with Intel VAAPI:
decode -> download -> crop (live, via the zmq filter) -> upload -> scale ->
H.264 encode, and publishes it to a go2rtc RTSP ingest. The crop starts at the
full frame so its upload pool fits every later (smaller) zoom window.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import math
import os
import socket
import struct
import subprocess
import threading
import time
from typing import Callable, Mapping
from urllib.parse import urlsplit

from .ffmpeg import mask_text


LOG = logging.getLogger("camera_wall.zoom")
_FILTER = "crop@zoom"


class ZoomError(ValueError):
    """Invalid zoom configuration or request."""


@dataclass(frozen=True)
class ZoomSettings:
    token: str
    output_url: str
    sources: Mapping[str, str]
    width: int = 1280
    height: int = 720
    qp: int = 24
    gop: int = 25
    device: str = "/dev/dri/renderD128"
    max_zoom: float = 4.0
    idle_seconds: float = 30.0
    zmq_port: int = 5556
    binary: str = "ffmpeg"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "ZoomSettings | None":
        if env.get("CAMERA_ZOOM_ENABLED", "false").lower() not in {"1", "true", "yes", "on"}:
            return None
        token = env.get("CAMERA_ZOOM_TOKEN", "")
        if len(token) < 16:
            raise ZoomError("CAMERA_ZOOM_TOKEN must be at least 16 characters")
        output_url = env.get("CAMERA_ZOOM_OUTPUT_URL", "")
        if urlsplit(output_url).scheme not in {"rtsp", "rtsps"}:
            raise ZoomError("CAMERA_ZOOM_OUTPUT_URL must be an RTSP URL")
        sources = parse_sources(env.get("CAMERA_ZOOM_SOURCES", ""))
        try:
            return cls(
                token=token,
                output_url=output_url,
                sources=sources,
                width=_even(int(env.get("CAMERA_ZOOM_WIDTH", "1280")), "CAMERA_ZOOM_WIDTH"),
                height=_even(int(env.get("CAMERA_ZOOM_HEIGHT", "720")), "CAMERA_ZOOM_HEIGHT"),
                qp=_bounded(int(env.get("CAMERA_ZOOM_QP", "24")), 1, 51, "CAMERA_ZOOM_QP"),
                gop=_bounded(int(env.get("CAMERA_ZOOM_GOP", "25")), 1, 600, "CAMERA_ZOOM_GOP"),
                device=env.get("CAMERA_ZOOM_DEVICE", "/dev/dri/renderD128"),
                max_zoom=_bounded(float(env.get("CAMERA_ZOOM_MAX", "4")), 1, 8, "CAMERA_ZOOM_MAX"),
                idle_seconds=_bounded(float(env.get("CAMERA_ZOOM_IDLE_SECONDS", "30")), 5, 600,
                                      "CAMERA_ZOOM_IDLE_SECONDS"),
                zmq_port=_bounded(int(env.get("CAMERA_ZOOM_ZMQ_PORT", "5556")), 1024, 65535,
                                  "CAMERA_ZOOM_ZMQ_PORT"),
                binary=env.get("CAMERA_ZOOM_FFMPEG", "ffmpeg"),
            )
        except ValueError as exc:
            raise ZoomError(str(exc)) from exc


def parse_sources(text: str) -> dict[str, str]:
    """Parse ``"1=rtsp://... 2=rtsp://..."`` into camera id -> URL."""
    sources: dict[str, str] = {}
    for item in text.split():
        camera, sep, url = item.partition("=")
        if not sep or not camera.isalnum() or urlsplit(url).scheme not in {"rtsp", "rtsps"}:
            raise ZoomError("CAMERA_ZOOM_SOURCES entries must look like 1=rtsp://host/path")
        sources[camera] = url
    if not sources:
        raise ZoomError("CAMERA_ZOOM_SOURCES must list at least one camera")
    return sources


@dataclass(frozen=True)
class View:
    zoom: float = 1.0
    cx: float = 0.5
    cy: float = 0.5

    def clamped(self, max_zoom: float) -> "View":
        zoom = min(max(float(self.zoom), 1.0), max_zoom)
        half = 0.5 / zoom
        return View(zoom, min(max(float(self.cx), half), 1 - half),
                    min(max(float(self.cy), half), 1 - half))

    def fractions(self) -> tuple[float, float]:
        """Crop offsets as fractions of the free range (iw - ow)."""
        if self.zoom <= 1.0:
            return 0.5, 0.5
        span = 1 - 1 / self.zoom
        half = 0.5 / self.zoom
        return (self.cx - half) / span, (self.cy - half) / span


def view_from_payload(payload: object) -> View:
    if not isinstance(payload, dict):
        raise ZoomError("Request body must be an object")
    try:
        values = [float(payload.get(key, default)) for key, default in
                  (("zoom", 1.0), ("cx", 0.5), ("cy", 0.5))]
    except (TypeError, ValueError) as exc:
        raise ZoomError("zoom, cx and cy must be numbers") from exc
    if not all(math.isfinite(value) for value in values):
        raise ZoomError("zoom, cx and cy must be finite")
    return View(*values)


def crop_commands(view: View) -> list[str]:
    """zmq filter commands; height and offsets follow the width expression."""
    fx, fy = view.fractions()
    return [f"{_FILTER} w iw/{view.zoom:.4f}",
            f"{_FILTER} x (iw-ow)*{fx:.4f}",
            f"{_FILTER} y (ih-oh)*{fy:.4f}"]


def build_zoom_command(settings: ZoomSettings, source: str) -> list[str]:
    device = "zoomva"
    graph = ",".join([
        "hwdownload",
        "format=nv12",
        # Graph-level escaping keeps the quoted bind address for option parsing.
        f"zmq=b=\\'tcp://127.0.0.1:{settings.zmq_port}\\'",
        f"{_FILTER}=w=iw:h=ow*ih/iw:x=(iw-ow)*0.5:y=(ih-oh)*0.5",
        "hwupload",
        f"scale_vaapi=w={settings.width}:h={settings.height}",
    ])
    return [
        settings.binary, "-hide_banner", "-loglevel", "warning", "-nostdin",
        "-progress", "pipe:1", "-stats_period", "1",
        "-init_hw_device", f"vaapi={device}:{settings.device}",
        "-hwaccel", "vaapi", "-hwaccel_device", device, "-hwaccel_output_format", "vaapi",
        "-filter_hw_device", device,
        "-rtsp_transport", "tcp", "-i", source, "-an",
        "-vf", graph,
        "-c:v", "h264_vaapi", "-rc_mode", "CQP", "-qp", str(settings.qp),
        "-g", str(settings.gop), "-bf", "0",
        "-f", "rtsp", "-rtsp_transport", "tcp", settings.output_url,
    ]


class ZmqRequester:
    """Minimal ZMTP 3.0 REQ client (NULL security) for FFmpeg's zmq filter."""

    def __init__(self, port: int, timeout: float = 1.0) -> None:
        self.port = port
        self.timeout = timeout
        self.sock: socket.socket | None = None

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def request(self, text: str) -> str:
        try:
            if self.sock is None:
                self._connect()
            assert self.sock is not None
            body = text.encode()
            self.sock.sendall(b"\x01\x00" + _frame(0, body))
            parts: list[bytes] = []
            while True:
                flags, payload = self._read_frame()
                if flags & 0x04:
                    continue
                parts.append(payload)
                if not flags & 0x01:
                    break
            return b"".join(parts[1:] if parts and parts[0] == b"" else parts).decode(errors="replace")
        except (OSError, ValueError):
            self.close()
            raise

    def _connect(self) -> None:
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        greeting = b"\xff" + b"\x00" * 8 + b"\x7f" + b"\x03\x00" + b"NULL".ljust(20, b"\x00") + b"\x00" * 32
        sock.sendall(greeting)
        peer = _read_exact(sock, 64)
        if peer[0] != 0xFF or peer[9] != 0x7F or peer[10] < 3:
            sock.close()
            raise ValueError("Peer is not a ZMTP 3 endpoint")
        ready = b"\x05READY" + b"\x0bSocket-Type" + struct.pack(">I", 3) + b"REQ"
        sock.sendall(_frame(0x04, ready))
        self.sock = sock

    def _read_frame(self) -> tuple[int, bytes]:
        assert self.sock is not None
        flags = _read_exact(self.sock, 1)[0]
        if flags & 0x02:
            size = struct.unpack(">Q", _read_exact(self.sock, 8))[0]
        else:
            size = _read_exact(self.sock, 1)[0]
        if size > 65536:
            raise ValueError("Oversized ZMTP frame")
        return flags, _read_exact(self.sock, size)


@dataclass
class _Session:
    camera: str
    process: subprocess.Popen
    started: float
    frames: int = 0
    applied: View = field(default_factory=View)


class ZoomManager:
    """Owns at most one zoom session; idle sessions stop automatically."""

    def __init__(self, settings: ZoomSettings, *,
                 popen: Callable[..., subprocess.Popen] = subprocess.Popen,
                 requester: Callable[[int], ZmqRequester] = ZmqRequester,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.settings = settings
        self._popen = popen
        self._requester_factory = requester
        self._clock = clock
        self._lock = threading.Lock()
        self._session: _Session | None = None
        self._requester: ZmqRequester | None = None
        self._camera: str | None = None
        self._view = View()
        self._last_request = 0.0
        self._restart_at = 0.0
        self._failures = 0
        self._last_error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start_thread(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="camera-zoom", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        with self._lock:
            self._camera = None
            self._stop_session()

    def request(self, camera: str, view: View) -> dict:
        if camera not in self.settings.sources:
            raise ZoomError(f"Unknown camera {camera!r}")
        with self._lock:
            if camera != self._camera:
                self._stop_session()
                self._failures = 0
                self._restart_at = 0.0
                self._last_error = None
            self._camera = camera
            self._view = view.clamped(self.settings.max_zoom)
            self._last_request = self._clock()
            self._tick_locked()
            return self._status_locked()

    def release(self) -> dict:
        with self._lock:
            self._camera = None
            self._stop_session()
            return self._status_locked()

    def status(self) -> dict:
        with self._lock:
            return self._status_locked()

    def tick(self) -> None:
        with self._lock:
            self._tick_locked()

    def _loop(self) -> None:
        while not self._stop.wait(0.1):
            try:
                self.tick()
            except Exception:  # pragma: no cover - keep the service alive
                LOG.exception("Zoom manager tick failed")

    def _tick_locked(self) -> None:
        now = self._clock()
        if self._camera is not None and now - self._last_request > self.settings.idle_seconds:
            LOG.info("Zoom camera %s idle for %.0fs; stopping", self._camera, now - self._last_request)
            self._camera = None
        if self._camera is None:
            self._stop_session()
            return
        session = self._session
        if session is not None and session.process.poll() is not None:
            self._failures += 1
            self._last_error = f"ffmpeg exited with code {session.process.returncode}"
            LOG.warning("Zoom camera %s %s", session.camera, self._last_error)
            self._stop_session()
            self._restart_at = now + min(30.0, 2.0 * 2 ** min(self._failures - 1, 4))
            session = None
        if session is None and now >= self._restart_at:
            session = self._start_session(now)
        if session is not None and session.frames > 0 and session.applied != self._view:
            self._apply_view(session)

    def _start_session(self, now: float) -> _Session | None:
        assert self._camera is not None
        command = build_zoom_command(self.settings, self.settings.sources[self._camera])
        LOG.info("Starting zoom camera %s: %s", self._camera, mask_text(" ".join(command)))
        try:
            process = self._popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, bufsize=1)
        except OSError as exc:
            self._failures += 1
            self._last_error = str(exc)
            self._restart_at = now + 10
            return None
        session = _Session(self._camera, process, now)
        self._session = session
        self._requester = self._requester_factory(self.settings.zmq_port)
        if process.stdout is not None:
            threading.Thread(target=self._read_progress, args=(session,), daemon=True).start()
        if process.stderr is not None:
            threading.Thread(target=self._read_errors, args=(session,), daemon=True).start()
        return session

    def _apply_view(self, session: _Session) -> None:
        assert self._requester is not None
        target = self._view
        try:
            for command in crop_commands(target):
                reply = self._requester.request(command)
                if not reply.startswith("0 "):
                    raise ValueError(f"{command!r}: {reply}")
            session.applied = target
            self._failures = 0
        except (OSError, ValueError) as exc:
            # The filter binds after the graph starts; retry on the next tick.
            self._last_error = f"zoom command failed: {exc}"
            LOG.debug("%s", self._last_error)

    def _stop_session(self) -> None:
        session, self._session = self._session, None
        if self._requester is not None:
            self._requester.close()
            self._requester = None
        if session is None:
            return
        if session.process.poll() is None:
            session.process.terminate()
            try:
                session.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                session.process.kill()
                session.process.wait(timeout=3)
        LOG.info("Zoom camera %s stopped", session.camera)

    def _read_progress(self, session: _Session) -> None:
        assert session.process.stdout is not None
        for line in session.process.stdout:
            if line.startswith("frame="):
                try:
                    session.frames = int(line.split("=", 1)[1])
                except ValueError:
                    pass

    def _read_errors(self, session: _Session) -> None:
        assert session.process.stderr is not None
        for line in session.process.stderr:
            LOG.warning("zoom ffmpeg: %s", mask_text(line.rstrip()))

    def _status_locked(self) -> dict:
        session = self._session
        return {
            "camera": self._camera,
            "zoom": round(self._view.zoom, 3),
            "cx": round(self._view.cx, 4),
            "cy": round(self._view.cy, 4),
            "running": bool(session and session.process.poll() is None),
            "publishing": bool(session and session.frames > 0),
            "applied": bool(session and session.applied == self._view),
            "frames": session.frames if session else 0,
            "failures": self._failures,
            "last_error": self._last_error,
            "cameras": sorted(self.settings.sources),
        }


def zoom_settings_from_env() -> ZoomSettings | None:
    return ZoomSettings.from_env(os.environ)


def _frame(flags: int, body: bytes) -> bytes:
    if len(body) > 255:
        return bytes([flags | 0x02]) + struct.pack(">Q", len(body)) + body
    return bytes([flags, len(body)]) + body


def _read_exact(sock: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise OSError("ZMTP connection closed")
        data += chunk
    return data


def _even(value: int, name: str) -> int:
    if value < 64 or value % 2:
        raise ZoomError(f"{name} must be an even number of at least 64")
    return value


def _bounded(value, low, high, name):
    if not low <= value <= high:
        raise ZoomError(f"{name} must be between {low} and {high}")
    return value
