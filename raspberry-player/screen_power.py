"""Turn the display panels dark and back on without stopping playback.

Backlights are switched off through sysfs, so the compositor keeps presenting
frames and VLC's frame counters keep advancing. Outputs without a controllable
backlight can be put into wlr-output-power-management "off" with wlopm. While
the screens are off, other touchscreens are grabbed so that the waking touch
does not click the desktop.
"""

import json
import logging
import os
from pathlib import Path
import subprocess

LOG = logging.getLogger("camwall-player")


class ScreenPower:
    def __init__(self, env, *, runner=subprocess.run, backlight_root=Path("/sys/class/backlight"),
                 device_finder=None):
        names = env.get("SCREEN_OFF_BACKLIGHTS", "auto").split()
        if names == ["auto"]:
            self.backlights = sorted(path for path in backlight_root.glob("*") if (path / "brightness").exists())
        else:
            self.backlights = [backlight_root / name for name in names]
        self.outputs = env.get("SCREEN_OFF_OUTPUTS", "").split()
        self.wake_names = env.get("SCREEN_WAKE_DEVICES", "auto").split()
        runtime = Path(env.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
        self.state_file = runtime / "camwall-screens.json"
        self._run = runner
        self._find_devices = device_finder or _touch_devices
        self.wake_devices = []
        self.is_off = False

    def off(self, exclude_path=None):
        if self.is_off:
            return
        saved = {}
        for backlight in self.backlights:
            try:
                saved[str(backlight)] = int((backlight / "brightness").read_text())
                (backlight / "brightness").write_text("0\n")
            except (OSError, ValueError) as exc:
                LOG.warning("Cannot switch off backlight %s: %s", backlight.name, exc)
        # Persist the brightness so a restarted controller can restore it.
        self._save({"off": True, "brightness": saved})
        for output in self.outputs:
            self._wlopm("--off", output)
        self.wake_devices = self._find_devices(self.wake_names, exclude_path)
        self.is_off = True
        LOG.info("Screens off")

    def on(self):
        state = self._load()
        for backlight in self.backlights:
            value = state.get("brightness", {}).get(str(backlight))
            try:
                if value is None:
                    if int((backlight / "brightness").read_text()) > 0:
                        continue
                    value = int((backlight / "max_brightness").read_text())
                (backlight / "brightness").write_text(f"{max(1, int(value))}\n")
            except (OSError, ValueError) as exc:
                LOG.warning("Cannot restore backlight %s: %s", backlight.name, exc)
        for output in self.outputs:
            self._wlopm("--on", output)
        for device in self.wake_devices:
            try:
                device.close()
            except OSError:
                pass
        self.wake_devices = []
        self._save({"off": False})
        if self.is_off:
            LOG.info("Screens on")
        self.is_off = False

    def restore_after_restart(self):
        """A controller that stopped while dark must not leave the panels off."""
        if self._load().get("off"):
            LOG.info("Restoring screens left off by a previous controller")
            self.is_off = True
            self.on()

    def wake_fds(self):
        return [device.fd for device in self.wake_devices]

    def drain(self, fd):
        """Read pending events from a grabbed wake device; True means touched."""
        for device in self.wake_devices:
            if device.fd == fd:
                try:
                    return any(True for _ in device.read())
                except BlockingIOError:
                    return False
                except OSError:
                    return True
        return False

    def _wlopm(self, mode, output):
        try:
            self._run(["wlopm", mode, output], timeout=2, stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            LOG.warning("wlopm %s %s failed: %s", mode, output, exc)

    def _load(self):
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, value):
        try:
            temporary = self.state_file.with_suffix(".tmp")
            temporary.write_text(json.dumps(value) + "\n")
            temporary.replace(self.state_file)
        except OSError as exc:
            LOG.warning("Cannot record screen state: %s", exc)


def _touch_devices(names, exclude_path):
    """Grab touchscreens other than the controller's own while dark."""
    try:
        from evdev import InputDevice, ecodes, list_devices
    except ImportError:
        return []
    devices = []
    for path in list_devices():
        if path == exclude_path:
            continue
        device = None
        try:
            device = InputDevice(path)
            touch = ecodes.BTN_TOUCH in device.capabilities().get(ecodes.EV_KEY, [])
            wanted = names == ["auto"] or any(name in device.name for name in names)
            if not (touch and wanted):
                device.close()
                continue
            device.grab()
            devices.append(device)
        except OSError:
            if device is not None:
                device.close()
    return devices
