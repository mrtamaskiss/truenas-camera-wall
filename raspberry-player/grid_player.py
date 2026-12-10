"""Keep four local camera tiles alive and enlarge the tapped VLC window."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import select
import signal
import time

from camwall_player import (CANDIDATE_TIMEOUT_SECONDS, Decoder, LOG, camera_urls,
                            find_touch, notify_watchdog,
                            remove_stale_endpoints)
from loading_indicator import LoadingIndicator

# Grid tiles are independent, so a brief network drop should recover quickly.
# Repeated failures of the same tile back off to the former 30-second retry.
RETRY_DELAYS_SECONDS = (5, 10, 20, 30)
# An optional sharper stream sits above the enlarged substream. The substream
# stays live underneath, so a stalled sharp stream is dropped quickly.
HD_STALL_SECONDS = 5
HD_RETRY_SECONDS = 30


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
            self.hd_retry_at[self.hd.index] = (time.monotonic() if now is None else now) + HD_RETRY_SECONDS
        self.hd.stop()
        self.hd = None
        self.hd_ready = False

    def step_hd(self, now):
        hd = self.hd
        if hd is None:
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
            "zoom_hd": None if self.hd is None else ("ready" if self.hd_ready else "loading"),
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
            self.stop_hd()
        else:
            tile = self.tiles[index]
            decoder = tile.decoder
            if not tile.ready or decoder is None or not decoder.ready():
                return
            # Labwc preserves stacking when a client goes fullscreen.
            if not decoder.activate() or not decoder.fullscreen(True):
                return
            self.zoom = index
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
            self.stop_hd()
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
                if self.touch is None:
                    time.sleep(0.1)
                    continue
                try:
                    readable, _, _ = select.select([self.touch.device.fd], [], [], 0.1)
                    if readable:
                        for tapped in self.touch.read():
                            self.tap(tapped)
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
            self.stop_hd()
            for tile in self.tiles:
                if tile.decoder is not None:
                    tile.decoder.stop()
                    tile.decoder = None
                    tile.ready = False
            self.zoom = None
            self.write_state(time.monotonic())
