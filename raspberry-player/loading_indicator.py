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


def output_monitor(display, output):
    """Match a named Wayland output to GDK's monitor geometry, not its index."""
    if not output:
        return None
    try:
        result = subprocess.run(["wlr-randr", "--json"], check=True, capture_output=True,
                                text=True, timeout=1)
        head = next(item for item in json.loads(result.stdout)
                    if item.get("name") == output and item.get("enabled"))
        position = head["position"]
        for index in range(display.get_n_monitors()):
            monitor = display.get_monitor(index)
            geometry = monitor.get_geometry()
            if (geometry.x, geometry.y) == (position["x"], position["y"]):
                return monitor
    except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError):
        pass
    LOG.warning("Loading output %s unavailable; using the compositor default", output)
    return None


class LoadingIndicator:
    """Send the latest label without blocking playback or the touch controller."""

    def __init__(self, *, grid_output=None):
        args = [sys.executable, str(Path(__file__).resolve())]
        env = dict(os.environ)
        env.pop("GRID_STREAM_URLS", None)
        if grid_output is not None:
            args.append("--grid")
            env["LOADING_OUTPUT"] = grid_output
        self.process = subprocess.Popen(args, stdin=subprocess.PIPE, bufsize=0, env=env)
        os.set_blocking(self.process.stdin.fileno(), False)
        self.message = None
        self.buttons = None
        self.failed = False

    def show(self, text):
        if text == self.message or self.failed:
            return
        if self._send({"text": text}):
            self.message = text

    def set_buttons(self, buttons):
        """Faint, non-interactive on-screen buttons; touches stay with the controller."""
        buttons = [dict(button) for button in buttons]
        if buttons == self.buttons or self.failed:
            return
        if self._send({"buttons": buttons}):
            self.buttons = buttons

    def _send(self, message):
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode()
        try:
            # Messages fit PIPE_BUF: a full pipe raises instead of partially
            # writing a command. Retry the latest desired state next tick.
            os.write(self.process.stdin.fileno(), data)
            return True
        except BlockingIOError:
            return False
        except OSError as exc:
            self.failed = True
            LOG.warning("Loading indicator unavailable: %s", exc)
            return False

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


def rgb(value):
    return ((value >> 16) & 255) / 255, ((value >> 8) & 255) / 255, (value & 255) / 255


def draw_button(cr, icon, size):
    """Draw a round strip button; icons are vector strokes, independent of fonts.

    The look matches the home panel's own strip button (fill 0x16212A,
    1 px border 0x3A4A55, icon 0xC9D6DE) and is opaque, so a controller button
    fully covers the panel button at the same strip corner position.
    """
    import math
    import cairo
    cr.set_operator(cairo.OPERATOR_SOURCE)
    cr.set_source_rgba(0, 0, 0, 0)
    cr.paint()
    cr.set_operator(cairo.OPERATOR_OVER)
    c, r = size / 2, size / 2 - 0.5
    cr.arc(c, c, r, 0, 2 * math.pi)
    cr.set_source_rgb(*rgb(0x16212A))
    cr.fill_preserve()
    cr.set_line_width(1)
    cr.set_source_rgb(*rgb(0x3A4A55))
    cr.stroke()
    cr.set_source_rgb(*rgb(0xC9D6DE))
    cr.set_line_width(max(2.5, size * 0.045))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    k = size * 0.22
    if icon == "power":
        cr.arc(c, c + k * 0.1, k, -math.pi / 2 + 0.7, -math.pi / 2 - 0.7 + 2 * math.pi)
        cr.stroke()
        cr.move_to(c, c - k * 1.15)
        cr.line_to(c, c - k * 0.15)
        cr.stroke()
    elif icon in ("plus", "minus"):
        cr.move_to(c - k, c)
        cr.line_to(c + k, c)
        if icon == "plus":
            cr.move_to(c, c - k)
            cr.line_to(c, c + k)
        cr.stroke()
    elif icon == "moon":
        # Crescent: a disc with a second, offset disc cut away.
        cr.arc(c, c, k * 1.05, 0, 2 * math.pi)
        cr.new_sub_path()
        cr.arc_negative(c + k * 0.55, c - k * 0.35, k * 0.85, 2 * math.pi, 0)
        cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
        cr.save()
        cr.clip()
        cr.arc(c, c, k * 1.05, 0, 2 * math.pi)
        cr.fill()
        cr.restore()
    elif icon == "home":
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.move_to(c - k * 1.15, c - k * 0.05)
        cr.line_to(c, c - k * 1.15)
        cr.line_to(c + k * 1.15, c - k * 0.05)
        cr.move_to(c - k * 0.8, c - k * 0.35)
        cr.line_to(c - k * 0.8, c + k * 0.95)
        cr.line_to(c + k * 0.8, c + k * 0.95)
        cr.line_to(c + k * 0.8, c - k * 0.35)
        cr.stroke()
    elif icon == "grid":
        cr.set_line_width(max(2, size * 0.035))
        cell, gap = k * 0.85, k * 0.3
        for dx in (-1, 1):
            for dy in (-1, 1):
                x = c + (gap / 2 if dx > 0 else -gap / 2 - cell)
                y = c + (gap / 2 if dy > 0 else -gap / 2 - cell)
                cr.rectangle(x, y, cell, cell)
        cr.stroke()


def tile_rects(geometry, video_aspect=16 / 9):
    """Four 16:9 tiles packed at the top of the output; the rest is the strip."""
    width = geometry.width // 2
    height = min(geometry.height // 2, round(width / video_aspect))
    return [(column * width, row * height, width, height)
            for row in (0, 1) for column in (0, 1)]


def main():
    os.environ["GDK_BACKEND"] = "wayland"
    grid = sys.argv[1:] == ["--grid"]
    import cairo
    import gi
    gi.require_foreign("cairo")
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

    if not Gtk.init_check()[0] or not GtkLayerShell.is_supported():
        raise RuntimeError("Loading indicator requires a Wayland layer-shell desktop")

    selected_output = os.environ.get("LOADING_OUTPUT", "")
    monitor = output_monitor(Gdk.Display.get_default(), selected_output)
    visual = Gdk.Screen.get_default().get_rgba_visual()

    def layer_window(name, layer):
        surface = Gtk.Window(title="Camera loading")
        surface.set_name(name)
        surface.set_decorated(False)
        surface.set_resizable(False)
        surface.set_accept_focus(False)
        if visual is not None:
            surface.set_visual(visual)
        GtkLayerShell.init_for_window(surface)
        if monitor is not None:
            GtkLayerShell.set_monitor(surface, monitor)
        GtkLayerShell.set_namespace(surface, name)
        GtkLayerShell.set_layer(surface, layer)
        GtkLayerShell.set_exclusive_zone(surface, 0)
        GtkLayerShell.set_keyboard_mode(surface, GtkLayerShell.KeyboardMode.NONE)
        surface.connect("realize", lambda w: w.get_window().input_shape_combine_region(cairo.Region(), 0, 0))
        return surface

    if grid:
        # Placeholders cover only missing tiles, above the home panel window
        # but below the overlay buttons; the controller hides them whenever
        # the grid is not the visible view.
        windows = []
        labels = []
        rects = tile_rects(monitor.get_geometry()) if monitor is not None else []
        for x, y, width, height in rects:
            surface = layer_window("camwall-grid", GtkLayerShell.Layer.TOP)
            GtkLayerShell.set_anchor(surface, GtkLayerShell.Edge.TOP, True)
            GtkLayerShell.set_anchor(surface, GtkLayerShell.Edge.LEFT, True)
            GtkLayerShell.set_margin(surface, GtkLayerShell.Edge.LEFT, x)
            GtkLayerShell.set_margin(surface, GtkLayerShell.Edge.TOP, y)
            surface.set_size_request(width, height)
            label = Gtk.Label()
            label.set_justify(Gtk.Justification.CENTER)
            surface.add(label)
            windows.append(surface)
            labels.append(label)
    else:
        window = layer_window("camwall-loading", GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.BOTTOM, True)
        GtkLayerShell.set_margin(window, GtkLayerShell.Edge.BOTTOM, 24)
        windows = [window]
        labels = [Gtk.Label()]
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_border_width(16)
        marker = Gtk.Label(label="●")
        marker.set_name("loading-marker")
        box.pack_start(marker, False, False, 0)
        box.pack_start(labels[0], False, False, 0)
        window.add(box)
    css = Gtk.CssProvider()
    css.load_from_data(b"""
        #camwall-loading { background-color: rgba(15, 23, 36, 0.95);
            color: #f8fafc; border: 1px solid #64748b; border-radius: 12px; }
        #camwall-loading label { font-family: sans-serif; font-size: 20px; font-weight: 600; }
        #loading-marker { color: #fbbf24; }
        #camwall-grid { background-color: #111827; color: #d7dce5; border: 1px solid #293447; }
        #camwall-grid label { font-family: sans-serif; font-size: 20px; }
    """)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    status_path = runtime / "camwall-loading.json"

    def status(text):
        value = {"visible": any(text) if grid else bool(text), "text": text, "pid": os.getpid(),
                 "requested_output": selected_output or None,
                 "monitor_selected": monitor is not None,
                 "parent_pid": os.getppid(), "timestamp": time.time()}
        temporary = status_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False) + "\n")
        temporary.replace(status_path)

    button_windows = {}

    def update_buttons(specs):
        """Each button is a small overlay surface, so no full-screen blending is needed."""
        if monitor is None:
            specs = []
        wanted = {spec["id"]: spec for spec in specs}
        for key in list(button_windows):
            if key not in wanted or button_windows[key][1] != wanted[key]:
                button_windows.pop(key)[0].destroy()
        if not wanted:
            return
        geometry = monitor.get_geometry()
        for key, spec in wanted.items():
            if key in button_windows:
                continue
            size = max(32, int(spec["size"] * geometry.height))
            button = Gtk.Window(title="Camera control")
            button.set_decorated(False)
            button.set_app_paintable(True)
            button.set_accept_focus(False)
            if visual is not None:
                button.set_visual(visual)
            button.set_size_request(size, size)
            GtkLayerShell.init_for_window(button)
            GtkLayerShell.set_monitor(button, monitor)
            GtkLayerShell.set_namespace(button, "camwall-button")
            GtkLayerShell.set_layer(button, GtkLayerShell.Layer.OVERLAY)
            GtkLayerShell.set_anchor(button, GtkLayerShell.Edge.TOP, True)
            GtkLayerShell.set_anchor(button, GtkLayerShell.Edge.LEFT, True)
            GtkLayerShell.set_margin(button, GtkLayerShell.Edge.LEFT,
                                     max(0, int(spec["x"] * geometry.width - size / 2)))
            GtkLayerShell.set_margin(button, GtkLayerShell.Edge.TOP,
                                     max(0, int(spec["y"] * geometry.height - size / 2)))
            GtkLayerShell.set_exclusive_zone(button, 0)
            GtkLayerShell.set_keyboard_mode(button, GtkLayerShell.KeyboardMode.NONE)
            button.connect("draw", lambda _w, cr, icon=spec["icon"], px=size: draw_button(cr, icon, px) or True)
            button.connect("realize", lambda w: w.get_window().input_shape_combine_region(cairo.Region(), 0, 0))
            button.show_all()
            button_windows[key] = (button, spec)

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
            latest = buttons = None
            while b"\n" in pending:
                line, _, rest = pending.partition(b"\n")
                pending[:] = rest
                message = json.loads(line)
                if "text" in message:
                    latest = message["text"]
                if "buttons" in message:
                    buttons = message["buttons"]
            if buttons is not None:
                update_buttons(buttons)
            if latest is not None:
                texts = latest if grid else [latest]
                for surface, label, text in zip(windows, labels, texts):
                    label.set_text(text)
                    if text:
                        surface.show_all()
                    else:
                        surface.hide()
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
        update_buttons([])
        for surface in windows:
            surface.destroy()
        status("")


if __name__ == "__main__":
    main()
