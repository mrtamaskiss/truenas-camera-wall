#!/usr/bin/env python3
"""Touch camera selection with at most two native VLC players during handover."""

import json
import logging
import os
from pathlib import Path
import select
import re
import socket
import signal
import subprocess
import time
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from loading_indicator import LoadingIndicator

LOG = logging.getLogger("camwall-player")
CANDIDATE_TIMEOUT_SECONDS = 15
UNAVAILABLE_RETRY_SECONDS = 30


def notify_watchdog():
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
            connection.settimeout(0.1)
            connection.sendto(b"WATCHDOG=1", address)


def camera_urls(env):
    # Keep old single-stream installations working when their config is preserved.
    urls = (env.get("STREAM_URLS") or env.get("STREAM_URL", "")).split()
    if not urls:
        raise ValueError("Set STREAM_URLS (or the legacy STREAM_URL).")
    for url in urls:
        parsed = urlsplit(url)
        if parsed.scheme not in ("rtsp", "rtsps") or not parsed.hostname:
            raise ValueError("Each camera must have a valid RTSP URL.")
    return urls


def avcodec_options(env):
    """Return VLC's optional decoder AVOptions, e.g. {num_capture_buffers=8}."""
    value = env.get("VLC_AVCODEC_OPTIONS", "").strip()
    if value and not re.fullmatch(r"\{[a-z_]+=[0-9]+(?:,[a-z_]+=[0-9]+)*\}", value):
        raise ValueError("VLC_AVCODEC_OPTIONS must look like {num_capture_buffers=8}.")
    return [f"--avcodec-options={value}"] if value else []


def next_index(index, delta, count):
    return (index + delta) % count


def network_caching_ms(url, env):
    """Allow a larger jitter buffer for individual restreams."""
    overrides = json.loads(env.get("NETWORK_CACHING_OVERRIDES", "{}"))
    if not isinstance(overrides, dict):
        raise ValueError("NETWORK_CACHING_OVERRIDES must be a JSON object.")
    name = urlsplit(url).path.rsplit("/", 1)[-1]
    value = overrides.get(name, 300)
    if type(value) is not int or not 0 <= value <= 60000:
        raise ValueError("Network caching must be an integer between 0 and 60000 ms.")
    return value


class TapTracker:
    """Recognize a short tap once, at release, from complete input reports."""

    def __init__(self):
        self.down = False
        self.start = None
        self.started = 0.0
        self.moved = False
        self.last_tap = float("-inf")

    def update(self, down, x, now):
        point = self.tap(down, None if x is None else (x,), now)
        return 0 if point is None else (-1 if point[0] < 0.5 else 1)

    def tap(self, down, point, now):
        if down and not self.down:
            self.started, self.start, self.moved = now, point, False
        if down and point is not None and self.start is not None:
            self.moved |= any(abs(a - b) > 0.12 for a, b in zip(point, self.start))
        released = self.down and not down
        self.down = down
        if (released and self.start is not None and not self.moved
                and now - self.started <= 1.0 and now - self.last_tap >= 0.4):
            self.last_tap = now
            return self.start
        return None


class GestureTracker:
    """Grid gestures: a tap at release, or incremental drags once moved.

    Taps are not debounced here, so the caller can recognize double taps.
    """

    DRAG_START = 0.03

    def __init__(self):
        self.down = False
        self.start = self.last = None
        self.started = 0.0
        self.dragging = False

    def update(self, down, point, now):
        events = []
        if down and not self.down:
            self.started, self.start, self.last, self.dragging = now, point, point, False
            # Lets a dark screen wake on contact rather than only at release.
            events.append(("down",))
        if down and point is not None:
            if self.start is None:
                self.start = self.last = point
            if not self.dragging and any(abs(a - b) > self.DRAG_START for a, b in zip(point, self.start)):
                self.dragging = True
            if self.dragging and point != self.last:
                events.append(("move", point[0] - self.last[0], point[1] - self.last[1]))
            self.last = point
        released = self.down and not down
        self.down = down
        if released:
            if self.start is not None and not self.dragging and now - self.started <= 1.0:
                events.append(("tap", self.start[0], self.start[1]))
            self.start = self.last = None
        return events


class TouchInput:
    def __init__(self, device, rotation=0, *, grid=False):
        from evdev import ecodes
        if rotation not in (0, 90, 180, 270):
            raise ValueError("TOUCH_ROTATION must be 0, 90, 180 or 270.")
        self.device = device
        self.codes = ecodes
        self.grid = grid
        self.axis_code = ecodes.ABS_Y if rotation in (90, 270) else ecodes.ABS_X
        self.inverted = rotation in (90, 180)
        self.axis = device.absinfo(self.axis_code)
        if self.axis is None or self.axis.max <= self.axis.min:
            raise ValueError("Touchscreen must expose the selected coordinate range.")
        if grid:
            self.y_code = ecodes.ABS_X if rotation in (90, 270) else ecodes.ABS_Y
            self.y_inverted = rotation in (180, 270)
            self.y_axis = device.absinfo(self.y_code)
            if self.y_axis is None or self.y_axis.max <= self.y_axis.min:
                raise ValueError("Grid mode requires both touchscreen coordinates.")
            self.y = self.coordinate(self.y_axis.value, self.y_axis, self.y_inverted)
        self.down = False
        self.x = self.coordinate(self.axis.value)
        self.tracker = TapTracker()
        self.gestures = GestureTracker()
        self.dropped = False

    def coordinate(self, value, axis=None, inverted=None):
        axis = self.axis if axis is None else axis
        inverted = self.inverted if inverted is None else inverted
        value = (value - axis.min) / (axis.max - axis.min)
        return 1 - value if inverted else value

    def read(self):
        result = 0
        events = []
        e = self.codes
        for event in self.device.read():
            if event.type == e.EV_SYN and event.code == e.SYN_DROPPED:
                self.dropped = True
                self.tracker = TapTracker()
                self.gestures = GestureTracker()
                self.down, self.x = False, None
                if self.grid:
                    self.y = None
                continue
            if self.dropped:
                if event.type == e.EV_SYN and event.code == e.SYN_REPORT:
                    self.dropped = False
                    axis = self.device.absinfo(self.axis_code)
                    self.x = self.coordinate(axis.value)
                    if self.grid:
                        axis = self.device.absinfo(self.y_code)
                        self.y = self.coordinate(axis.value, self.y_axis, self.y_inverted)
                continue
            if event.type == e.EV_ABS and event.code == self.axis_code:
                self.x = self.coordinate(event.value)
            elif self.grid and event.type == e.EV_ABS and event.code == self.y_code:
                self.y = self.coordinate(event.value, self.y_axis, self.y_inverted)
            elif event.type == e.EV_KEY and event.code == e.BTN_TOUCH:
                self.down = bool(event.value)
            elif event.type == e.EV_SYN and event.code == e.SYN_REPORT:
                now = time.monotonic()
                if self.grid:
                    point = (self.x, self.y) if self.x is not None and self.y is not None else None
                    events.extend(self.gestures.update(self.down, point, now))
                else:
                    result += self.tracker.update(self.down, self.x, now)
                # Absolute axes are stateful: Linux can omit an unchanged coordinate on
                # the next tap. Retain it across release for repeated same-spot taps.
        return events if self.grid else result

    def close(self):
        # Closing the descriptor releases the exclusive input grab, even on crash.
        self.device.close()


def find_touch(name, *, grid=False):
    from evdev import InputDevice, ecodes, list_devices
    for path in list_devices():
        device = None
        try:
            device = InputDevice(path)
            if name not in device.name:
                device.close()
                continue
            if ecodes.BTN_TOUCH not in device.capabilities().get(ecodes.EV_KEY, []):
                device.close()
                continue
            touch = TouchInput(device, int(os.environ.get("TOUCH_ROTATION", "0")), grid=grid)
            device.grab()
            LOG.info("Touchscreen connected: %s (%s)", device.name, path)
            return touch
        except (OSError, ValueError) as exc:
            if device is not None:
                device.close()
            LOG.warning("Cannot open touchscreen %s: %s", path, exc)
    return None


def parse_video_stats(text):
    fields = {}
    for label, key in (("video decoded", "decoded"), ("frames displayed", "displayed"),
                       ("frames lost", "lost")):
        match = re.search(r"\|\s*" + label + r"\s*:\s*(\d+)", text)
        if match:
            fields[key] = int(match.group(1))
    return fields


class Decoder:
    def __init__(self, index, url, cache, count, serial, *, grid=False, zoom=False):
        self.index = index
        self.started = time.monotonic()
        self.last_displayed = 0
        self.last_progress = self.started
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
        stem = f"camwall-{os.getpid()}-{serial}"
        # Zoom titles still match the preserving labwc Camwall-* output/Lower rule.
        self.title = (f"CamwallGrid-{index + 1}" if grid else
                      f"Camwall-zoom-{os.getpid()}-{serial}" if zoom else f"Camwall-{os.getpid()}-{serial}")
        self.socket_path = runtime / f"{stem}.sock"
        self.playlist_path = None
        label = f"Camera {index + 1} / {count}"
        # Grid and zoom videos align to the top (--align=4): tiles are packed
        # 16:9 at the top of the output and the bottom band holds the strip.
        options = (["--no-fullscreen", "--no-video-deco", "--no-video-title-show",
                    "--width=640", "--height=360", "--align=4"] if grid else
                   ["--fullscreen", "--no-video-deco", "--no-video-title-show", "--align=4"] if zoom else
                   ["--fullscreen", "--video-title-show", f"--input-title-format={label}",
                    f"--meta-title={label}", "--video-title-timeout=2000"])
        env = dict(os.environ)
        quiet = grid or zoom
        if quiet:
            env.pop("GRID_STREAM_URLS", None)
            # Keep camera credentials out of process arguments and VLC logs.
            if urlsplit(url).username is not None:
                self.playlist_path = runtime / f"{stem}.xspf"
                tree = ET.Element("playlist", {"version": "1", "xmlns": "http://xspf.org/ns/0/"})
                track = ET.SubElement(ET.SubElement(tree, "trackList"), "track")
                ET.SubElement(track, "location").text = url
                with os.fdopen(os.open(self.playlist_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
                    ET.ElementTree(tree).write(file, encoding="utf-8", xml_declaration=True)
                url = str(self.playlist_path)
        try:
            self.process = subprocess.Popen([
            "/usr/bin/cvlc", "--intf=dummy", "--extraintf=oldrc", "--rc-fake-tty",
            f"--rc-unix={self.socket_path}", "--no-one-instance", *options,
            f"--video-title={self.title}", "--no-audio", "--rtsp-tcp",
            f"--network-caching={cache}", "--avcodec-hw=any", *avcodec_options(os.environ),
            # VLC's screensaver inhibition runs xdg-screensaver/xset every 30 s,
            # which repeatedly starts Xwayland on this Wayland-only desktop.
            "--no-disable-screensaver", "--play-and-exit", url,
            ], stdin=subprocess.DEVNULL, env=env,
                stdout=subprocess.DEVNULL if quiet else None, stderr=subprocess.DEVNULL if quiet else None)
        except OSError:
            if self.playlist_path is not None:
                self.playlist_path.unlink(missing_ok=True)
            raise

    def alive(self):
        return self.process.poll() is None

    def command(self, command):
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(0.12)
            connection.connect(str(self.socket_path))
            connection.sendall(command + b"\n")
            connection.shutdown(socket.SHUT_WR)
            data = b""
            while len(data) < 65536:
                chunk = connection.recv(8192)
                if not chunk:
                    break
                data += chunk
        return data.decode(errors="replace")

    def fullscreen(self, enabled):
        try:
            self.command(b"f on" if enabled else b"f off")
            return True
        except OSError:
            return False

    def ready(self):
        try:
            displayed = parse_video_stats(self.command(b"stats")).get("displayed", 0)
            now = time.monotonic()
            if displayed > self.last_displayed:
                self.last_progress = now
            self.last_displayed = displayed
            return displayed >= 2 and now - self.last_progress < 3
        except (OSError, TimeoutError):
            return False

    def activate(self):
        # The labwc rule lowers new Camwall windows before they become visible.
        # Only raise a candidate after VLC has actually displayed video frames.
        try:
            found = subprocess.run(["wlrctl", "toplevel", "find", f"title:{self.title}"],
                                   timeout=1, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
            if found.returncode:
                return False
            result = subprocess.run(["wlrctl", "toplevel", "focus", f"title:{self.title}"],
                                    timeout=1, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            return result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def stop(self):
        if self.alive():
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                # A task blocked in the kernel can survive SIGKILL. Do not
                # hang the controller forever or launch another decoder.
                self.process.wait(timeout=2)
        self.socket_path.unlink(missing_ok=True)
        if self.playlist_path is not None:
            self.playlist_path.unlink(missing_ok=True)


def remove_stale_endpoints(runtime):
    # SIGKILL cannot run the normal VLC socket/playlist cleanup.
    for path in runtime.glob("camwall-*-*"):
        match = re.fullmatch(r"camwall-(\d+)-\d+\.(?:sock|xspf)", path.name)
        if match and not Path(f"/proc/{match[1]}").exists():
            path.unlink(missing_ok=True)


class Player:
    def __init__(self, urls):
        self.urls = urls
        self.network_caches = [network_caching_ms(url, os.environ) for url in urls]
        self.preload_next = os.environ.get("PRELOAD_NEXT", "0") == "1"
        self.preload_exclude = set(os.environ.get("PRELOAD_EXCLUDE", "").split())
        self.index = 0  # Requested camera; current remains live during loading.
        self.pending = 0
        self.stopping = False
        self.current = self.candidate = self.retiring = None
        self.candidate_ready = False
        self.candidate_poll_at = self.candidate_progress_at = 0.0
        self.requested_at = None
        self.attempt_started_at = None
        self.direction = 1
        self.attempted = set()
        self.unavailable_until = {}
        self.retire_at = self.retry_at = 0.0
        self.serial = 0
        self.touch = None
        self.feedback = None
        self.feedback_index = None
        self.feedback_error_until = 0.0
        self.last_switch_ms = None
        self.last_error = None
        self.current_poll_at = self.state_at = 0.0
        self.stall_seconds = float(os.environ.get("STALL_TIMEOUT_SECONDS", "15"))
        if not 5 <= self.stall_seconds <= 300:
            raise ValueError("STALL_TIMEOUT_SECONDS must be between 5 and 300.")
        self.recoveries = 0
        self.last_recovery = None
        self.state_file = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "camwall-player.json"

    def handle_signal(self, signum, _frame):
        if signum == signal.SIGUSR1:
            self.pending += 1
        elif signum == signal.SIGUSR2:
            self.pending -= 1
        else:
            self.stopping = True

    def write_state(self):
        index = self.current.index if self.current else self.index
        preloading = self.current is not None and self.current.index == self.index
        state = {"camera": urlsplit(self.urls[index]).path.rsplit("/", 1)[-1],
                 "index": index + 1, "count": len(self.urls),
                 "player_running": self.current is not None and self.current.alive(),
                 "loading_index": self.candidate.index + 1 if self.candidate and not preloading else None,
                 "preload_next": self.preload_next,
                 "preloaded_index": self.candidate.index + 1 if self.candidate and preloading else None,
                 "preload_ready": bool(self.candidate and preloading and self.candidate_ready),
                 "vlc_processes": sum(d is not None for d in (self.current, self.candidate, self.retiring)),
                 "last_switch_ms": self.last_switch_ms, "last_error": self.last_error,
                 "unavailable_indices": [i + 1 for i, until in sorted(self.unavailable_until.items())
                                         if until > time.monotonic()],
                 "heartbeat_monotonic": time.monotonic(),
                 "frame_age_seconds": round(time.monotonic() - self.current.last_progress, 2) if self.current else None,
                 "recoveries": self.recoveries, "last_recovery": self.last_recovery}
        temporary = self.state_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(state) + "\n")
        temporary.replace(self.state_file)

    def new_decoder(self, index):
        self.serial += 1
        return Decoder(index, self.urls[index], self.network_caches[index], len(self.urls), self.serial)

    def next_available(self, index, direction, now, attempted=()):
        for offset in range(1, len(self.urls) + 1):
            target = next_index(index, direction * offset, len(self.urls))
            if target not in attempted and self.unavailable_until.get(target, 0) <= now:
                return target
        return None

    def selection_index(self, delta, now):
        target = self.index
        direction = 1 if delta > 0 else -1
        for _ in range(abs(delta)):
            following = self.next_available(target, direction, now)
            if following is None:
                return self.current.index if self.current else next_index(self.index, delta, len(self.urls))
            target = following
        return target

    def preload_index(self, now=None):
        if not self.preload_next or len(self.urls) <= 1:
            return None
        following = self.next_available(self.index, 1, time.monotonic() if now is None else now)
        if following is None or following == self.index:
            return None
        # Heavy streams can run alone between handovers, while the other
        # cameras retain warm forward switching. Requested switches still load.
        if any(urlsplit(self.urls[index]).path.rsplit("/", 1)[-1] in self.preload_exclude
               for index in (self.index, following)):
            return None
        return following

    def step(self, now):
        self.update_feedback(now)
        self.step_players(now)
        self.update_feedback(now)

    def update_feedback(self, now=None):
        if self.feedback is None:
            return
        now = time.monotonic() if now is None else now
        target = self.selection_index(self.pending, now)
        if self.current is None or self.current.index != target:
            self.feedback_index = target
            self.feedback_error_until = 0
            name = ("Kamerafal" if urlsplit(self.urls[target]).path.rsplit("/", 1)[-1] == "camera_wall"
                    else f"{target + 1}. kamera")
            if not self.pending and self.last_error and self.candidate is None and now < self.retry_at:
                self.feedback.show("A kamerakép nem érhető el")
            else:
                self.feedback.show(f"{name} betöltése…")
        elif self.feedback_index is not None:
            self.feedback_index = None
            if self.last_error:
                self.feedback_error_until = now + 3
                self.feedback.show("A kamerakép nem érhető el")
            else:
                self.feedback.hide()
        elif now >= self.feedback_error_until:
            self.feedback.hide()

    def unavailable_notice(self, now):
        self.feedback_index = None
        self.feedback_error_until = now + 3
        if self.feedback is not None:
            self.feedback.show("Nincs más elérhető kamerakép" if self.current else "Nincs elérhető kamerakép")

    def retry_deadline(self, now):
        return max(now + 3, min(self.unavailable_until.values(), default=now + 3))

    def step_players(self, now):
        # Finish retiring before allowing another launch: never run three VLCs.
        if self.retiring is not None:
            if now < self.retire_at:
                return
            self.retiring.stop()
            self.retiring = None
            self.write_state()
        if self.current is not None and not self.current.alive():
            LOG.warning("Visible player exited; reconnecting")
            self.current.stop()
            self.current = None
            self.retry_at = now + 3
            self.write_state()
        if self.current is not None and now >= self.current_poll_at:
            self.current.ready()
            self.current_poll_at = now + 1
            if now - self.current.last_progress >= self.stall_seconds:
                self.recoveries += 1
                self.last_recovery = {"timestamp": time.time(), "camera": self.current.index + 1,
                                      "reason": "no_displayed_frame_progress"}
                LOG.error("Visible camera %d stalled for %.1fs; reconnecting (recovery %d)",
                          self.current.index + 1, now - self.current.last_progress, self.recoveries)
                self.write_state()
                self.current.stop()
                self.current = None
                self.retry_at = now + 3
                self.write_state()
        if self.pending:
            self.requested_at = now
            self.attempt_started_at = now
            self.direction = 1 if self.pending > 0 else -1
            self.attempted.clear()
            self.index = self.selection_index(self.pending, now)
            self.pending = 0
            self.last_error = None
            if self.candidate is not None and self.candidate.index != self.index:
                self.candidate.stop()
                self.candidate = None
            self.retry_at = 0
            if (self.current is not None and self.index == self.current.index and len(self.urls) > 1
                    and self.next_available(self.current.index, self.direction, now) == self.current.index):
                self.last_error = "No other cameras available"
                self.unavailable_notice(now)
            self.write_state()
        needs_player = self.current is None or self.current.index != self.index
        if not needs_player:
            self.requested_at = None
            self.attempt_started_at = None
            self.attempted.clear()
        if needs_player and self.candidate is None and now >= self.retry_at:
            if self.unavailable_until.get(self.index, 0) > now:
                following = self.next_available(next_index(self.index, -self.direction, len(self.urls)),
                                                self.direction, now, self.attempted)
                if following is None:
                    self.last_error = "No cameras available"
                    self.retry_at = self.retry_deadline(now)
                    self.unavailable_notice(now)
                    self.write_state()
                    return
                self.index = following
            if self.attempt_started_at is None:
                self.attempt_started_at = now
        target = self.index if needs_player else self.preload_index(now)
        if self.candidate is not None and self.candidate.index != target:
            self.candidate.stop()
            self.candidate = None
        if target is not None and self.candidate is None and now >= self.retry_at:
            self.candidate = self.new_decoder(target)
            self.candidate_ready = False
            self.candidate_poll_at = 0
            self.candidate_progress_at = self.candidate.started
            LOG.info("%s camera %d/%d; previous picture stays live",
                     "Loading" if needs_player else "Preloading", target + 1, len(self.urls))
            self.write_state()
        if self.candidate is None:
            return
        if needs_player or now >= self.candidate_poll_at:
            was_ready = self.candidate_ready
            self.candidate_ready = self.candidate.ready()
            self.candidate_poll_at = now + 0.5
            if self.candidate_ready:
                self.candidate_progress_at = now
                self.unavailable_until.pop(self.candidate.index, None)
                self.last_error = None
            if self.candidate_ready != was_ready:
                self.write_state()
        attempt_started = self.attempt_started_at if self.attempt_started_at is not None else self.candidate.started
        if (not self.candidate.alive() or now - self.candidate_progress_at > CANDIDATE_TIMEOUT_SECONDS
                or (needs_player and now - attempt_started > CANDIDATE_TIMEOUT_SECONDS)):
            failed = self.candidate.index
            LOG.warning("Camera %d unavailable; skipping failed selection", failed + 1)
            self.last_error = f"Camera {failed + 1} unavailable"
            # Do not release a slot, or launch another player, until stop has
            # completed. Kernel-blocked decoders still trigger service recovery.
            self.candidate.stop()
            self.candidate = None
            self.unavailable_until[failed] = now + UNAVAILABLE_RETRY_SECONDS
            self.attempt_started_at = None
            if needs_player:
                self.attempted.add(failed)
                following = self.next_available(failed, self.direction, now, self.attempted)
                if following is not None and (self.current is None or following != self.current.index):
                    self.index = following
                    self.attempt_started_at = now
                    self.retry_at = 0
                else:
                    if self.current is not None:
                        self.index = self.current.index
                    self.requested_at = None
                    self.attempted.clear()
                    self.retry_at = now + 3 if self.current else self.retry_deadline(now)
                    self.unavailable_notice(now)
            else:
                self.retry_at = now + 3
            self.write_state()
            return
        if needs_player and self.candidate_ready and self.candidate.activate():
            began = self.requested_at if self.requested_at is not None else self.candidate.started
            self.last_switch_ms = round((time.monotonic() - began) * 1000)
            self.requested_at = None
            self.attempt_started_at = None
            self.attempted.clear()
            self.retiring = self.current
            self.current = self.candidate
            self.candidate = None
            # A short compositor handover guard, after first-frame readiness,
            # keeps the old surface alive while the activation is presented.
            self.retire_at = time.monotonic() + 0.2
            LOG.info("Showing camera %d/%d; handover_ms=%d", self.current.index + 1,
                     len(self.urls), self.last_switch_ms)
            self.write_state()

    def run(self):
        remove_stale_endpoints(self.state_file.parent)
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1, signal.SIGUSR2):
            signal.signal(signum, self.handle_signal)
        touch_name = os.environ.get("TOUCH_DEVICE_NAME", "BTT-HDMI7")
        scan_at = 0.0
        try:
            try:
                self.feedback = LoadingIndicator()
            except OSError as exc:
                LOG.warning("Cannot start loading indicator: %s", exc)
            while not self.stopping:
                now = time.monotonic()
                self.step(now)
                notify_watchdog()
                if now >= self.state_at:
                    self.write_state()
                    self.state_at = now + 1
                if self.touch is None and touch_name and now >= scan_at:
                    self.touch = find_touch(touch_name)
                    scan_at = now + 5
                if self.touch is None:
                    time.sleep(0.1)
                    continue
                try:
                    ready, _, _ = select.select([self.touch.device.fd], [], [], 0.1)
                    if ready:
                        self.pending += self.touch.read()
                except BlockingIOError:
                    pass
                except OSError:
                    LOG.warning("Touchscreen disconnected; waiting for reconnection")
                    self.touch.close()
                    self.touch = None
        finally:
            if self.feedback is not None:
                self.feedback.close()
            for decoder in (self.current, self.candidate, self.retiring):
                if decoder is not None:
                    decoder.stop()
            self.current = self.candidate = self.retiring = None
            if self.touch is not None:
                self.touch.close()
            self.write_state()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if os.environ.get("PLAYER_MODE") == "grid":
        from grid_player import GridPlayer
        GridPlayer(os.environ).run()
    else:
        Player(camera_urls(os.environ)).run()
