"""Keep four local camera tiles alive and enlarge the tapped VLC window."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import select
import signal
import time
from urllib.parse import urlsplit

from camwall_player import (CANDIDATE_TIMEOUT_SECONDS, Decoder, LOG, camera_urls,
                            find_touch, notify_watchdog,
                            remove_stale_endpoints)
from loading_indicator import LoadingIndicator
from screen_power import ScreenPower
from zoom_client import View, ZoomClient, screen_to_video

# Grid tiles are independent, so a brief network drop should recover quickly.
# Repeated failures of the same tile back off to the former 30-second retry.
RETRY_DELAYS_SECONDS = (5, 10, 20, 30)
# An optional sharper stream sits above the enlarged substream. The substream
# stays live underneath, so a stalled sharp stream is dropped quickly.
HD_STALL_SECONDS = 5
HD_RETRY_SECONDS = 30
# With the NAS zoom service a dropped sharp stream is requested again sooner.
API_RETRY_SECONDS = 5
# An enlarged view waits this long for a second tap before returning to the grid.
DOUBLE_TAP_SECONDS = 0.35
# Ignore a quick second tap right after a tile was enlarged.
ZOOM_IN_TAP_GUARD_SECONDS = 0.4
# The touch that wakes dark screens must not also select something.
WAKE_TAP_GUARD_SECONDS = 1.2
# Faint on-screen buttons: centre as fractions of the display, size as a
# fraction of its height. Touches within HIT_SCALE x radius count as presses.
BUTTON_SIZE = 0.09
BUTTON_HIT_SCALE = 1.5
GRID_BUTTONS = ({"id": "power", "icon": "power", "x": 0.5, "y": 0.5, "size": BUTTON_SIZE},)
ZOOM_BACK_BUTTON = {"id": "back", "icon": "grid", "x": 0.055, "y": 0.9, "size": BUTTON_SIZE}
ZOOM_LEVEL_BUTTONS = ({"id": "minus", "icon": "minus", "x": 0.87, "y": 0.9, "size": BUTTON_SIZE},
                      {"id": "plus", "icon": "plus", "x": 0.945, "y": 0.9, "size": BUTTON_SIZE})


def cma_free_mib(path="/proc/meminfo"):
    try:
        for line in Path(path).read_text().splitlines():
            if line.startswith("CmaFree:"):
                return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


@dataclass
class Tile:
    decoder: Decoder | None = None
    ready: bool = False
    offline: bool = False
    poll_at: float = 0.0
    retry_at: float = 0.0
    failures: int = 0


class GridPlayer:
    def __init__(self, env):
        source = env.get("GRID_STREAM_URLS", "")
        if len(source.split()) != 4:
            raise ValueError("GRID_STREAM_URLS must contain four RTSP URLs in tile order.")
        self.urls = camera_urls({"STREAM_URLS": source})
        self.output = env.get("GRID_OUTPUT", "DSI-1")
        self.touch_name = env.get("TOUCH_DEVICE_NAME", "BTT-HDMI7")
        self.cache = int(env.get("GRID_NETWORK_CACHING_MS", "1000"))
        if not 0 <= self.cache <= 60000:
            raise ValueError("GRID_NETWORK_CACHING_MS must be between 0 and 60000.")
        self.stall_seconds = float(env.get("STALL_TIMEOUT_SECONDS", "15"))
        if not 5 <= self.stall_seconds <= 300:
            raise ValueError("STALL_TIMEOUT_SECONDS must be between 5 and 300.")
        runtime = Path(env.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
        self.state_file = runtime / "camwall-player.json"
        self.tiles = [Tile() for _ in self.urls]
        zoom_source = env.get("GRID_ZOOM_URLS", "").split()
        if zoom_source and len(zoom_source) != 4:
            raise ValueError("GRID_ZOOM_URLS must contain four entries; use - for none.")
        self.zoom_urls = [None if item == "-" else camera_urls({"STREAM_URLS": item})[0]
                          for item in zoom_source] or [None] * 4
        self.zoom_cache = int(env.get("GRID_ZOOM_NETWORK_CACHING_MS", str(self.cache)))
        if not 0 <= self.zoom_cache <= 60000:
            raise ValueError("GRID_ZOOM_NETWORK_CACHING_MS must be between 0 and 60000.")
        # CmaFree excludes movable pages the kernel can migrate out of CMA, so it
        # understates usable decoder memory. The guard is therefore opt-in.
        self.zoom_min_cma = float(env.get("GRID_ZOOM_MIN_CMA_MIB", "0"))
        # Optional NAS zoom service: one live-cropped sharp stream with pan/zoom.
        self.zoom_client = None
        self.zoom_cameras = [None] * 4
        api = env.get("GRID_ZOOM_API", "").strip()
        if api:
            if urlsplit(api).scheme not in ("http", "https"):
                raise ValueError("GRID_ZOOM_API must be an http(s) URL.")
            token = env.get("GRID_ZOOM_TOKEN", "")
            if len(token) < 16:
                raise ValueError("GRID_ZOOM_TOKEN must be at least 16 characters.")
            stream = camera_urls({"STREAM_URLS": env.get("GRID_ZOOM_STREAM", "")})[0]
            cameras = env.get("GRID_ZOOM_CAMERAS", "1 2 3 4").split()
            if len(cameras) != 4:
                raise ValueError("GRID_ZOOM_CAMERAS must contain four entries; use - for none.")
            self.zoom_cameras = [None if item == "-" else item for item in cameras]
            self.zoom_urls = [stream if item else None for item in self.zoom_cameras]
            self.zoom_client = ZoomClient(api, token)
        self.display_aspect = float(env.get("GRID_DISPLAY_ASPECT", "1.6"))
        self.video_aspect = float(env.get("GRID_VIDEO_ASPECT", str(16 / 9)))
        self.view = View()
        self.hd_wait_since = None
        self.pending_tap = None
        self.ignore_taps_until = 0.0
        # Keep the NAS transcode warm after returning to the grid, so enlarging
        # the same camera again skips the NAS start-up. 0 releases at once.
        self.zoom_linger = float(env.get("GRID_ZOOM_LINGER_SECONDS", "60"))
        if not 0 <= self.zoom_linger <= 600:
            raise ValueError("GRID_ZOOM_LINGER_SECONDS must be between 0 and 600.")
        self.release_at = None
        self.screens = ScreenPower(env)
        self.hd = None
        self.hd_ready = False
        self.hd_poll_at = 0.0
        self.hd_retry_at = [0.0] * 4
        self.zoom = None
        self.serial = 0
        self.start_at = 0.0
        self.stopping = False
        self.last_switch_ms = None
        self.recoveries = 0
        self.last_recovery = None
        self.touch = None
        self.feedback = None

    def new_decoder(self, index):
        self.serial += 1
        return Decoder(index, self.urls[index], self.cache, len(self.urls), self.serial, grid=True)

    def new_hd_decoder(self, index):
        self.serial += 1
        return Decoder(index, self.zoom_urls[index], self.zoom_cache, len(self.urls),
                       self.serial, zoom=True)

    def start_hd(self, index, now):
        if self.zoom_urls[index] is None or now < self.hd_retry_at[index]:
            return
        free = cma_free_mib() if self.zoom_min_cma > 0 else None
        if free is not None and free < self.zoom_min_cma:
            # A failed hardware allocation could fall back to slow software decoding.
            LOG.info("Sharp camera %d skipped: %.1f MiB free CMA", index + 1, free)
            return
        if self.zoom_client is not None and not self.zoom_client.publishing(self.zoom_cameras[index]):
            # VLC gets a 404 until the NAS publishes, so open it only afterwards.
            if self.hd_wait_since is None:
                self.hd_wait_since = now
                self.zoom_client.set(self.zoom_cameras[index], self.view)
                LOG.info("Requesting sharp camera %d from the NAS", index + 1)
            return
        self.hd_wait_since = None
        try:
            self.hd = self.new_hd_decoder(index)
        except OSError as exc:
            LOG.warning("Cannot start sharp camera %d: %s", index + 1, exc)
            self.hd_retry_at[index] = now + HD_RETRY_SECONDS
            return
        self.hd_ready = False
        self.hd_poll_at = now
        LOG.info("Loading sharp camera %d behind the enlarged substream", index + 1)

    def stop_hd(self, now=None, reason=None):
        if self.hd is None:
            return
        if reason is not None:
            LOG.warning("Sharp camera %d dropped (%s); substream stays visible",
                        self.hd.index + 1, reason)
            delay = API_RETRY_SECONDS if self.zoom_client is not None else HD_RETRY_SECONDS
            self.hd_retry_at[self.hd.index] = (time.monotonic() if now is None else now) + delay
        self.hd.stop()
        self.hd = None
        self.hd_ready = False

    def end_zoom(self, linger=False):
        self.stop_hd()
        self.hd_wait_since = None
        self.pending_tap = None
        self.view = View()
        if self.zoom_client is not None:
            if linger and self.zoom_linger > 0:
                # The client keeps heartbeating the last request until then.
                self.release_at = time.monotonic() + self.zoom_linger
            else:
                self.release_at = None
                self.zoom_client.set(None)

    def set_view(self, view):
        self.view = view
        if self.zoom_client is not None and self.zoom is not None:
            camera = self.zoom_cameras[self.zoom]
            if camera is not None:
                self.zoom_client.set(camera, view)

    def video_point(self, x, y):
        return screen_to_video(x, y, self.display_aspect, self.video_aspect)

    def buttons(self):
        if self.screens.is_off:
            return []
        if self.zoom is None:
            return list(GRID_BUTTONS)
        if self.zoom_client is not None and self.zoom_cameras[self.zoom] is not None:
            return [ZOOM_BACK_BUTTON, *ZOOM_LEVEL_BUTTONS]
        return [ZOOM_BACK_BUTTON]

    def button_at(self, x, y):
        for button in self.buttons():
            dx = (x - button["x"]) * self.display_aspect
            dy = y - button["y"]
            if (dx * dx + dy * dy) ** 0.5 <= button["size"] / 2 * BUTTON_HIT_SCALE:
                return button["id"]
        return None

    def press(self, button):
        self.pending_tap = None
        if button == "power":
            self.screens.off(self.touch.device.path if self.touch is not None else None)
        elif button == "back" and self.zoom is not None:
            self.tap(self.zoom)
        elif button in ("plus", "minus") and self.zoom is not None:
            levels = (1.0, 2.0, 3.0)
            step = 1 if button == "plus" else -1
            index = min(range(len(levels)), key=lambda i: abs(levels[i] - self.view.zoom))
            zoom = levels[min(max(index + step, 0), len(levels) - 1)]
            self.set_view(View(zoom, self.view.cx, self.view.cy).clamped())
            LOG.info("Zoom %.0fx on camera %d", zoom, self.zoom + 1)

    def wake(self, now):
        self.screens.on()
        self.ignore_taps_until = now + WAKE_TAP_GUARD_SECONDS
        self.pending_tap = None

    def handle_touch(self, event, now):
        kind = event[0]
        if self.screens.is_off:
            self.wake(now)
            return
        if kind == "tap":
            _, x, y = event
            if now < self.ignore_taps_until:
                return
            button = self.button_at(x, y)
            if button is not None:
                self.press(button)
                return
            if self.zoom is None:
                self.tap(2 * (y >= 0.5) + (x >= 0.5))
            elif self.zoom_client is None or self.zoom_cameras[self.zoom] is None:
                self.tap(self.zoom)
            elif self.pending_tap is not None and now - self.pending_tap <= DOUBLE_TAP_SECONDS:
                self.pending_tap = None
                self.set_view(self.view.next_level(*self.video_point(x, y)))
                LOG.info("Zoom %.0fx on camera %d", self.view.zoom, self.zoom + 1)
            else:
                self.pending_tap = now
        elif (kind == "move" and self.zoom is not None and self.zoom_client is not None
              and self.view.zoom > 1):
            _, dx, dy = event
            origin = self.video_point(0, 0)
            unit = self.video_point(1, 1)
            self.pending_tap = None
            self.set_view(self.view.panned(dx * (unit[0] - origin[0]), dy * (unit[1] - origin[1])))

    def step_hd(self, now):
        if self.release_at is not None and self.zoom is None and now >= self.release_at:
            self.release_at = None
            self.zoom_client.set(None)
        if self.pending_tap is not None and now - self.pending_tap > DOUBLE_TAP_SECONDS:
            self.pending_tap = None
            if self.zoom is not None:
                self.tap(self.zoom)
        hd = self.hd
        if hd is None:
            if self.zoom is not None and self.zoom_client is not None:
                if (self.hd_wait_since is not None
                        and now - self.hd_wait_since >= CANDIDATE_TIMEOUT_SECONDS):
                    LOG.warning("Sharp camera %d was not published; substream stays visible",
                                self.zoom + 1)
                    self.hd_wait_since = None
                    self.hd_retry_at[self.zoom] = now + HD_RETRY_SECONDS
                    self.zoom_client.set(None)
                else:
                    self.start_hd(self.zoom, now)
            return
        if self.zoom != hd.index:
            self.stop_hd()
        elif not hd.alive():
            self.stop_hd(now, "player_exited")
        elif now >= self.hd_poll_at:
            self.hd_poll_at = now + 0.5
            ready = hd.ready()
            if not self.hd_ready:
                if ready and hd.activate():
                    self.hd_ready = True
                    LOG.info("Sharp camera %d shown after %.1fs", hd.index + 1, now - hd.started)
                    self.write_state(now)
                elif now - hd.started >= CANDIDATE_TIMEOUT_SECONDS:
                    self.stop_hd(now, "no_displayed_frame_progress")
            elif now - hd.last_progress >= HD_STALL_SECONDS:
                self.stop_hd(now, "stalled")
                self.write_state(now)

    def write_state(self, now):
        shown = self.tiles if self.zoom is None else [self.tiles[self.zoom]]
        ready = [tile.decoder.last_progress for tile in shown if tile.ready and tile.decoder]
        state = {
            "mode": "grid",
            "camera": "local_grid" if self.zoom is None else f"camera_{self.zoom + 1}",
            "index": None if self.zoom is None else self.zoom + 1,
            "count": len(self.tiles),
            "player_running": bool(ready),
            "vlc_processes": sum(tile.decoder is not None for tile in self.tiles) + (self.hd is not None),
            "zoom_hd": ("requested" if self.hd is None and self.hd_wait_since is not None else
                        None if self.hd is None else "ready" if self.hd_ready else "loading"),
            "screens_off": self.screens.is_off,
            "zoom_view": None if self.zoom is None else {
                "zoom": self.view.zoom, "cx": round(self.view.cx, 4), "cy": round(self.view.cy, 4)},
            "tiles": [{"camera": i + 1, "ready": tile.ready, "offline": tile.offline,
                       "failures": tile.failures,
                       "pid": tile.decoder.process.pid if tile.decoder else None}
                      for i, tile in enumerate(self.tiles)],
            "heartbeat_monotonic": round(now, 2),
            "frame_age_seconds": round(max(0, now - max(ready)), 2) if ready else None,
            "last_switch_ms": self.last_switch_ms,
            "recoveries": self.recoveries,
            "last_recovery": self.last_recovery,
        }
        temporary = self.state_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(state) + "\n")
        temporary.replace(self.state_file)

    def tap(self, index):
        began = time.monotonic()
        if self.zoom is not None:
            tile = self.tiles[self.zoom]
            if tile.decoder and not tile.decoder.fullscreen(False):
                return
            self.zoom = None
            # The restored quadrant appears once the sharp window above it closes.
            self.end_zoom(linger=True)
        else:
            tile = self.tiles[index]
            decoder = tile.decoder
            if not tile.ready or decoder is None or not decoder.ready():
                return
            # Labwc preserves stacking when a client goes fullscreen.
            if not decoder.activate() or not decoder.fullscreen(True):
                return
            self.zoom = index
            self.release_at = None
            # A lingering NAS session may still hold the previous crop.
            self.set_view(View())
            self.ignore_taps_until = began + ZOOM_IN_TAP_GUARD_SECONDS
            self.start_hd(index, began)
        self.last_switch_ms = round((time.monotonic() - began) * 1000)
        LOG.info("Local view: %s", "four cameras" if self.zoom is None else f"camera {self.zoom + 1}")
        self.write_state(time.monotonic())

    def fail_tile(self, index, now, reason):
        tile = self.tiles[index]
        LOG.warning("Camera %d unavailable (%s); other tiles stay live", index + 1, reason)
        if tile.decoder is not None:
            # Retire this slot completely before scheduling another decoder.
            tile.decoder.stop()
        if self.zoom == index:
            self.zoom = None
            self.end_zoom()
        tile.decoder = None
        tile.ready = False
        tile.offline = True
        delay = RETRY_DELAYS_SECONDS[min(tile.failures, len(RETRY_DELAYS_SECONDS) - 1)]
        tile.failures += 1
        tile.retry_at = now + delay
        self.recoveries += 1
        self.last_recovery = {"timestamp": time.time(), "camera": index + 1, "reason": reason}

    def step(self, now):
        for index, tile in enumerate(self.tiles):
            decoder = tile.decoder
            if decoder is not None:
                if not decoder.alive():
                    self.fail_tile(index, now, "player_exited")
                elif now >= tile.poll_at:
                    tile.poll_at = now + 0.75
                    if decoder.ready():
                        tile.ready = True
                        tile.offline = False
                        tile.failures = 0
                    timeout = self.stall_seconds if tile.ready else CANDIDATE_TIMEOUT_SECONDS
                    if now - decoder.last_progress >= timeout:
                        self.fail_tile(index, now, "no_displayed_frame_progress")
            elif now >= max(tile.retry_at, self.start_at):
                self.start_at = now + 1.5
                try:
                    tile.decoder = self.new_decoder(index)
                    tile.poll_at = now
                except OSError:
                    self.fail_tile(index, now, "player_start_failed")
        self.step_hd(now)
        if self.feedback is not None:
            self.feedback.set_buttons(self.buttons())
            self.feedback.show(tuple(
                "" if tile.ready else f"{index + 1}. kamera\n"
                + ("Nem elérhető" if tile.offline else "Betöltés…")
                for index, tile in enumerate(self.tiles)
            ))

    def stop(self, _signum=None, _frame=None):
        self.stopping = True

    def run(self):
        remove_stale_endpoints(self.state_file.parent)
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, self.stop)
        # The old left/right shortcut signals have no meaning in the grid.
        for signum in (signal.SIGUSR1, signal.SIGUSR2):
            signal.signal(signum, signal.SIG_IGN)
        scan_at = state_at = 0.0
        self.screens.restore_after_restart()
        if self.zoom_client is not None:
            self.zoom_client.start()
        try:
            try:
                self.feedback = LoadingIndicator(grid_output=self.output)
            except OSError as exc:
                LOG.warning("Cannot start grid placeholders: %s", exc)
            while not self.stopping:
                now = time.monotonic()
                self.step(now)
                notify_watchdog()
                if now >= state_at:
                    self.write_state(now)
                    state_at = now + 1
                if self.touch is None and self.touch_name and now >= scan_at:
                    self.touch = find_touch(self.touch_name, grid=True)
                    scan_at = now + 5
                wake_fds = self.screens.wake_fds()
                if self.touch is None and not wake_fds:
                    time.sleep(0.1)
                    continue
                try:
                    fds = wake_fds + ([self.touch.device.fd] if self.touch is not None else [])
                    readable, _, _ = select.select(fds, [], [], 0.1)
                    for fd in readable:
                        if fd in wake_fds:
                            if self.screens.drain(fd):
                                self.wake(time.monotonic())
                            continue
                        for event in self.touch.read():
                            self.handle_touch(event, time.monotonic())
                except BlockingIOError:
                    pass
                except OSError:
                    LOG.warning("Touchscreen disconnected; waiting for reconnection")
                    self.touch.close()
                    self.touch = None
        finally:
            if self.touch is not None:
                self.touch.close()
            if self.feedback is not None:
                self.feedback.close()
            self.end_zoom()
            self.screens.on()
            if self.zoom_client is not None:
                self.zoom_client.close()
            for tile in self.tiles:
                if tile.decoder is not None:
                    tile.decoder.stop()
                    tile.decoder = None
                    tile.ready = False
            self.zoom = None
            self.write_state(time.monotonic())
