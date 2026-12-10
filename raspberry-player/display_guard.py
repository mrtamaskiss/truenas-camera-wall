#!/usr/bin/env python3
"""Restore the configured Wayland output mode after a missing/late HDMI display."""

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time

LOG = logging.getLogger("camwall-display")
POLL_SECONDS = 5
RETRY_SECONDS = 30
# This deployment uses a Pi 3B. Do not automatically select 4K/high-refresh modes.
AUTO_MAX_WIDTH, AUTO_MAX_HEIGHT, AUTO_MAX_REFRESH = 1920, 1080, 60.2


def parse_mode(value):
    match = re.fullmatch(r"(\d+)x(\d+)@(\d+(?:\.\d+)?)(?:Hz)?", value)
    if not match:
        raise ValueError("DISPLAY_MODE must be WIDTHxHEIGHT@REFRESHHz.")
    width, height, refresh = int(match[1]), int(match[2]), float(match[3])
    if not (320 <= width <= 8192 and 200 <= height <= 8192 and 20 <= refresh <= 240):
        raise ValueError("DISPLAY_MODE dimensions or refresh rate are out of range.")
    return width, height, refresh


def auto_supported(mode):
    width, height, refresh = mode
    return (320 <= width <= AUTO_MAX_WIDTH and 200 <= height <= AUTO_MAX_HEIGHT
            and 20 <= refresh <= AUTO_MAX_REFRESH)


def detailed_mode(data):
    """Read a progressive EDID detailed timing, without its sync/blanking policy."""
    clock = int.from_bytes(data[:2], "little") * 10000
    if not clock or data[17] & 0x80:
        return None
    width = data[2] | (data[4] & 0xf0) << 4
    height = data[5] | (data[7] & 0xf0) << 4
    hblank = data[3] | (data[4] & 0x0f) << 8
    vblank = data[6] | (data[7] & 0x0f) << 8
    if not width or not height or not hblank or not vblank:
        return None
    return width, height, round(clock / ((width + hblank) * (height + vblank)), 3)


def edid_display(data):
    """Identify EDID 1.x displays and select their preferred safe progressive mode.

    EDID detailed timings and CTA video descriptors follow drm_edid.h/drm_edid.c.
    The kernel still validates an applied mode; this is not a complete EDID decoder.
    """
    if len(data) < 128 or data[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00" or data[18] != 1:
        raise ValueError("Missing or invalid EDID base block.")
    length = 128 * (1 + data[126])
    if len(data) < length or any(sum(data[i:i + 128]) % 256 for i in range(0, length, 128)):
        raise ValueError("Incomplete EDID or invalid block checksum.")
    data = data[:length]
    modes, preferred = [], []
    name = None
    for offset in range(54, 126, 18):
        descriptor = data[offset:offset + 18]
        mode = detailed_mode(descriptor)
        if mode:
            modes.append(mode)
            if offset == 54 and (data[19] >= 4 or data[24] & 2):
                preferred.append(mode)
        elif descriptor[:5] == b"\x00\x00\x00\xfc\x00":
            name = descriptor[5:18].decode("ascii", errors="replace").strip("\x00\n ")
    # Common progressive CTA VICs supported within this Pi's automatic limit.
    cta_modes = {1: (640, 480, 59.94), 2: (720, 480, 59.94), 3: (720, 480, 59.94),
                 4: (1280, 720, 60), 16: (1920, 1080, 60), 17: (720, 576, 50),
                 18: (720, 576, 50), 19: (1280, 720, 50), 31: (1920, 1080, 50),
                 32: (1920, 1080, 24), 33: (1920, 1080, 25), 34: (1920, 1080, 30)}
    for offset in range(128, length, 128):
        block = data[offset:offset + 128]
        if block[0] != 2:
            continue
        end = block[2]
        if not end:
            continue
        if not 4 <= end <= 127:
            raise ValueError("Invalid CTA data block boundary.")
        cursor = 4
        while cursor < end:
            tag, size = block[cursor] >> 5, block[cursor] & 31
            if cursor + size + 1 > end:
                raise ValueError("Truncated CTA data block.")
            if tag == 2:
                for code in block[cursor + 1:cursor + 1 + size]:
                    mode = cta_modes.get(code & 0x7f)
                    if mode:
                        modes.append(mode)
                        if code & 0x80:
                            preferred.append(mode)
            cursor += size + 1
        for index, start in enumerate(range(end, 110, 18)):
            mode = detailed_mode(block[start:start + 18])
            if mode:
                modes.append(mode)
                if index < (block[3] & 15):
                    preferred.append(mode)
    # Standard and established timings cover older monitors without native DTDs.
    for offset in range(38, 54, 2):
        x, y = data[offset:offset + 2]
        if x <= 1:
            continue
        width, aspect = (x + 31) * 8, y >> 6
        ratio = ((1, 1) if data[19] < 3 else (16, 10)) if aspect == 0 else [(4, 3), (5, 4), (16, 9)][aspect - 1]
        modes.append((width, width * ratio[1] // ratio[0], (y & 63) + 60))
    for byte, bit, mode in [(35, 5, (640, 480, 60)), (35, 0, (800, 600, 60)),
                            (36, 3, (1024, 768, 60))]:
        if data[byte] & (1 << bit):
            modes.append(mode)
    choices = [mode for mode in preferred if auto_supported(mode)]
    if choices:
        selected, source = choices[0], "edid_preferred"
    else:
        choices = [mode for mode in modes if auto_supported(mode)]
        selected = max(choices, key=lambda m: (m[0] * m[1], m[2]), default=None)
        source = "edid_supported"
    return {"identity": hashlib.sha256(data).hexdigest(), "name": name,
            "mode": selected, "source": source}


class DisplayGuard:
    def __init__(self, output, mode, runtime, drm_root=Path("/sys/class/drm")):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", output):
            raise ValueError("DISPLAY_OUTPUT must name a single Wayland output.")
        self.output = output
        self.automatic = mode == "auto"
        self.mode = None if self.automatic else parse_mode(mode)
        self.mode_text = None
        self.set_mode(self.mode)
        self.display_id = self.display_name = None
        self.active_id = self.pending_id = None
        self.detection = "waiting_for_edid" if self.automatic else "fixed"
        self.display_changed = False
        self.drm_root = Path(drm_root)
        self.state_file = Path(runtime) / "camwall-display.json"
        self.recoveries = 0
        self.retry_at = 0.0
        self.missing = False
        self.last_recovery = None
        self.last_error = None
        self.error_operation = None
        self.apply_failures = 0
        self.apply_failure_since = None

    def clear_apply_failures(self):
        self.apply_failures = 0
        self.apply_failure_since = None
        self.error_operation = None

    def command(self, arguments):
        return subprocess.run(["wlr-randr", *arguments], check=True,
                              text=True, capture_output=True, timeout=2)

    def read_output(self):
        outputs = json.loads(self.command(["--json"]).stdout)
        if not isinstance(outputs, list):
            raise ValueError("Invalid output list from wlr-randr.")
        return next((item for item in outputs if item.get("name") == self.output), None)

    def set_mode(self, mode):
        self.mode = mode
        self.mode_text = f"{mode[0]}x{mode[1]}@{mode[2]:g}Hz" if mode else None

    def read_edid(self):
        for connector in sorted(self.drm_root.glob(f"card*-{self.output}")):
            try:
                return (connector / "edid").read_bytes()
            except OSError:
                continue
        return b""

    def detect_mode(self):
        self.set_mode(None)
        self.display_id = self.display_name = None
        try:
            display = edid_display(self.read_edid())
        except ValueError:
            self.pending_id = None
            self.detection = "waiting_for_edid"
            return False
        self.display_id, self.display_name = display["identity"], display["name"]
        if self.display_id != self.active_id and self.display_id != self.pending_id:
            self.pending_id = self.display_id
            self.detection = "identifying_display"
            return False
        if display["mode"] is None:
            self.detection = "no_supported_edid_mode"
            return False
        if self.display_id != self.active_id:
            self.active_id = self.display_id
            self.display_changed = True
            self.retry_at = 0
            self.clear_apply_failures()
            LOG.info("Detected display %s", self.display_id[:12])
        self.pending_id = None
        self.set_mode(display["mode"])
        self.detection = display["source"]
        return True

    def connector_status(self):
        for connector in sorted(self.drm_root.glob(f"card*-{self.output}")):
            try:
                return (connector / "status").read_text().strip()
            except OSError:
                continue
        return "unknown"

    def matching_mode(self, mode):
        if self.mode is None:
            return False
        width, height, refresh = self.mode
        return (mode.get("width") == width and mode.get("height") == height
                and abs(mode.get("refresh", 0) - refresh) <= 0.2)

    def configured(self, output):
        return (output.get("enabled") is True
                and any(mode.get("current") and self.matching_mode(mode)
                        for mode in output.get("modes", []))
                and output.get("position") == {"x": 0, "y": 0}
                and output.get("transform") == "normal"
                and output.get("scale") == 1)

    def apply_mode(self, output):
        advertised = next((mode for mode in output.get("modes", [])
                           if self.matching_mode(mode)), None)
        option = "--mode" if advertised else "--custom-mode"
        value = (f"{advertised['width']}x{advertised['height']}@{advertised['refresh']:.6f}Hz"
                 if advertised else self.mode_text)
        self.command(["--output", self.output, "--on", option, value,
                      "--pos", "0,0", "--scale", "1", "--transform", "normal"])

    def write_state(self, connected, output):
        state = {"output": self.output, "target_mode": self.mode_text,
                 "mode_policy": "auto" if self.automatic else "fixed",
                 "edid_sha256": self.display_id, "display_name": self.display_name,
                 "detection": self.detection,
                 "connector_status": connected, "present": output is not None,
                 "enabled": output.get("enabled") if output else None,
                 "configured": self.configured(output) if output else False,
                 "apply_failures": self.apply_failures,
                 "apply_failure_since_monotonic": self.apply_failure_since,
                 "error_operation": self.error_operation,
                 "recoveries": self.recoveries, "last_recovery": self.last_recovery,
                 "last_error": self.last_error, "timestamp": time.time(),
                 "heartbeat_monotonic": time.monotonic()}
        temporary = self.state_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(state) + "\n")
        temporary.replace(self.state_file)

    def check(self, now):
        connected = self.connector_status()
        output = None
        operation = "query"
        try:
            if connected == "disconnected":
                self.missing = True
                self.last_error = None
                self.clear_apply_failures()
                if self.automatic:
                    self.set_mode(None)
                    self.display_id = self.display_name = self.pending_id = None
                    self.detection = "waiting_for_edid"
                return
            output = self.read_output()
            if output is None:
                self.missing = True
                self.last_error = None
                self.clear_apply_failures()
                if self.automatic:
                    self.set_mode(None)
                    self.display_id = self.display_name = self.pending_id = None
                    self.detection = "waiting_for_edid"
                return
            if self.automatic and not self.detect_mode():
                self.last_error = None
                self.clear_apply_failures()
                return
            reason = ("display_changed" if self.display_changed else
                      "display_reconnected" if self.missing else "unexpected_output_configuration")
            if (self.missing or not self.configured(output)) and now >= self.retry_at:
                # Back off failed mode applications; never cycle or reboot the Pi.
                self.retry_at = now + RETRY_SECONDS
                operation = "apply"
                self.apply_mode(output)
                output = self.read_output()
                if output is None or not self.configured(output):
                    raise ValueError("Display mode did not match after applying it.")
                self.recoveries += 1
                self.last_recovery = {"timestamp": time.time(), "reason": reason}
                self.missing = False
                self.display_changed = False
                self.retry_at = 0
                self.clear_apply_failures()
                LOG.info("Restored %s to %s (%s)", self.output, self.mode_text, reason)
            if self.configured(output) and not self.missing:
                self.display_changed = False
                self.last_error = None
                self.clear_apply_failures()
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
            # Do not include command output or the environment in diagnostics.
            error = f"{type(exc).__name__}: display query/apply failed"
            if error != self.last_error:
                LOG.warning("%s", error)
            self.last_error = error
            self.error_operation = operation
            if operation == "apply":
                if self.apply_failure_since is None:
                    self.apply_failure_since = now
                self.apply_failures += 1
        finally:
            self.write_state(connected, output)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    output, mode = os.environ.get("DISPLAY_OUTPUT", ""), os.environ.get("DISPLAY_MODE", "")
    if not output and not mode:
        LOG.info("Display mode guard disabled; set DISPLAY_OUTPUT and DISPLAY_MODE to enable it")
        return
    guard = DisplayGuard(output, mode, os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    stopping = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopping.set())
    while not stopping.is_set():
        guard.check(time.monotonic())
        stopping.wait(POLL_SECONDS)


if __name__ == "__main__":
    main()
