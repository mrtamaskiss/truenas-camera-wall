#!/usr/bin/env python3
"""Small, non-interactive Wayland loading label, independent of VLC decoding."""

import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import time

LOG = logging.getLogger("camwall-loading")


class LoadingIndicator:
    """Send the latest label without blocking playback or the touch controller."""

    def __init__(self):
        self.process = subprocess.Popen([sys.executable, str(Path(__file__).resolve())],
                                        stdin=subprocess.PIPE, bufsize=0)
        os.set_blocking(self.process.stdin.fileno(), False)
        self.message = None
        self.failed = False

    def show(self, text):
        if text == self.message or self.failed:
            return
        data = (json.dumps({"text": text}, ensure_ascii=False) + "\n").encode()
        try:
            # Messages fit PIPE_BUF: a full pipe raises instead of partially
            # writing a command. Retry the latest desired label next tick.
            os.write(self.process.stdin.fileno(), data)
            self.message = text
        except BlockingIOError:
            pass
        except OSError as exc:
            self.failed = True
            LOG.warning("Loading indicator unavailable: %s", exc)

    def hide(self):
        self.show("")

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                try:
                    self.process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    LOG.warning("Loading indicator did not stop after SIGKILL")


def main():
    os.environ["GDK_BACKEND"] = "wayland"
    import cairo
    import gi
    gi.require_foreign("cairo")
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

    if not Gtk.init_check()[0] or not GtkLayerShell.is_supported():
        raise RuntimeError("Loading indicator requires a Wayland layer-shell desktop")

    window = Gtk.Window(title="Camera loading")
    window.set_name("camwall-loading")
    window.set_decorated(False)
    window.set_resizable(False)
    window.set_accept_focus(False)
    visual = window.get_screen().get_rgba_visual()
    if visual is not None:
        window.set_visual(visual)
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "camwall-loading")
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.OVERLAY)
    GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.BOTTOM, True)
    GtkLayerShell.set_margin(window, GtkLayerShell.Edge.BOTTOM, 24)
    GtkLayerShell.set_exclusive_zone(window, 0)
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
    window.connect("realize", lambda w: w.get_window().input_shape_combine_region(cairo.Region(), 0, 0))

    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    box.set_border_width(16)
    marker = Gtk.Label(label="●")
    marker.set_name("loading-marker")
    label = Gtk.Label()
    box.pack_start(marker, False, False, 0)
    box.pack_start(label, False, False, 0)
    window.add(box)
    css = Gtk.CssProvider()
    css.load_from_data(b"""
        #camwall-loading { background-color: rgba(15, 23, 36, 0.95);
            color: #f8fafc; border: 1px solid #64748b; border-radius: 12px; }
        #camwall-loading label { font-family: sans-serif; font-size: 20px; font-weight: 600; }
        #loading-marker { color: #fbbf24; }
    """)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    status_path = runtime / "camwall-loading.json"

    def status(text):
        value = {"visible": bool(text), "text": text, "pid": os.getpid(),
                 "parent_pid": os.getppid(), "timestamp": time.time()}
        temporary = status_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False) + "\n")
        temporary.replace(status_path)

    pending = bytearray()
    os.set_blocking(0, False)

    def receive(_fd, _condition):
        try:
            while True:
                try:
                    chunk = os.read(0, 4096)
                except BlockingIOError:
                    break
                if not chunk:
                    Gtk.main_quit()
                    return False
                pending.extend(chunk)
            latest = None
            while b"\n" in pending:
                line, _, rest = pending.partition(b"\n")
                pending[:] = rest
                latest = json.loads(line)["text"]
            if latest is not None:
                label.set_text(latest)
                if latest:
                    window.show_all()
                else:
                    window.hide()
                status(latest)
            return True
        except (OSError, ValueError, KeyError):
            Gtk.main_quit()
            return False

    GLib.io_add_watch(0, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, receive)
    status("")
    try:
        Gtk.main()
    finally:
        window.destroy()
        status("")


if __name__ == "__main__":
    main()
