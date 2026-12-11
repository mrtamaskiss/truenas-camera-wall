"""Client and view math for the NAS zoom service (camera_wall zoom API).

Network calls run on a background thread so touch handling, VLC polling and
the systemd watchdog never wait for the NAS. The latest requested view wins.
"""

from dataclasses import dataclass
import json
import logging
import threading
import time
import urllib.error
import urllib.request

LOG = logging.getLogger("camwall-player")
ZOOM_LEVELS = (1.0, 2.0, 3.0)


@dataclass(frozen=True)
class View:
    zoom: float = 1.0
    cx: float = 0.5
    cy: float = 0.5

    def clamped(self):
        half = 0.5 / self.zoom
        return View(self.zoom, min(max(self.cx, half), 1 - half), min(max(self.cy, half), 1 - half))

    def frame_point(self, u, v):
        """Map a fraction of the visible video to a fraction of the full frame."""
        return self.cx + (u - 0.5) / self.zoom, self.cy + (v - 0.5) / self.zoom

    def panned(self, du, dv):
        # The picture follows the finger, so the view centre moves the other way.
        return View(self.zoom, self.cx - du / self.zoom, self.cy - dv / self.zoom).clamped()

    def next_level(self, u, v):
        """Cycle 1x -> 2x -> 3x -> 1x, zooming in around the tapped point."""
        higher = [level for level in ZOOM_LEVELS if level > self.zoom + 1e-6]
        if not higher:
            return View()
        cx, cy = self.frame_point(u, v)
        return View(higher[0], cx, cy).clamped()


def screen_to_video(x, y, display_aspect, video_aspect, *, top=False):
    """Convert display fractions to fractions of a letterboxed/pillarboxed video.

    With ``top`` a letterboxed video is aligned to the top edge (VLC
    ``--align=4``), leaving the bottom band for the on-screen strip.
    """
    if display_aspect >= video_aspect:
        width = video_aspect / display_aspect
        return (x - (1 - width) / 2) / width, y
    height = display_aspect / video_aspect
    return x, (y - (0 if top else (1 - height) / 2)) / height


class ZoomClient:
    HEARTBEAT_SECONDS = 10.0
    POLL_SECONDS = 1.0
    MIN_INTERVAL_SECONDS = 0.15

    def __init__(self, url, token, *, opener=urllib.request.urlopen, clock=time.monotonic):
        self.url = url.rstrip("/")
        self.token = token
        self._open = opener
        self._clock = clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._desired = None
        self._sent = None
        self._sent_at = float("-inf")
        self._status = {}
        self._warned_at = float("-inf")
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="camwall-zoom", daemon=True)
        self._thread.start()

    def close(self):
        self.set(None)
        self._flush()
        self._stop.set()
        self._wake.set()

    def set(self, camera, view=None):
        with self._lock:
            self._desired = None if camera is None else (str(camera), view or View())
        self._wake.set()

    def publishing(self, camera):
        with self._lock:
            return (self._status.get("camera") == str(camera) and bool(self._status.get("publishing"))
                    and self._desired is not None and self._desired[0] == str(camera))

    def _loop(self):
        while not self._stop.is_set():
            self._wake.wait(0.25)
            self._wake.clear()
            self._flush()

    def _flush(self):
        with self._lock:
            desired, sent = self._desired, self._sent
            publishing = bool(self._status.get("publishing"))
        now = self._clock()
        if desired is None:
            if sent is None:
                return
            body, path = None, "/release"
        else:
            due = self.HEARTBEAT_SECONDS if publishing else self.POLL_SECONDS
            if desired == sent and now - self._sent_at < due:
                return
            if now - self._sent_at < self.MIN_INTERVAL_SECONDS:
                self._wake.set()
                return
            camera, view = desired
            body, path = {"camera": camera, "zoom": view.zoom, "cx": round(view.cx, 4),
                          "cy": round(view.cy, 4)}, ""
        status = self._post(path, body)
        with self._lock:
            self._sent, self._sent_at = desired, now
            if status is not None:
                self._status = status
            elif desired is None:
                self._status = {}

    def _post(self, path, body):
        data = json.dumps(body or {}).encode()
        request = urllib.request.Request(self.url + path, data=data, method="POST", headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with self._open(request, timeout=2) as response:
                return json.loads(response.read()).get("zoom") or {}
        except (OSError, ValueError, urllib.error.URLError) as exc:
            if self._clock() - self._warned_at > 60:
                self._warned_at = self._clock()
                LOG.warning("Zoom service request failed: %s", exc)
            return None
