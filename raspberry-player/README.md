# Raspberry Pi touchscreen camera player

See [DisplayWall deployment and operations](../DISPLAYWALL.md) for the installed
system, measurement index and ESP32 Home Assistant panel.

The local grid shows four live VLC streams. Tap a tile to show that camera
fullscreen, then tap anywhere on the same display to return to the grid. All
four sessions stay open in both views.

The sequence mode uses at most two decoders. Optional next-camera preloading
keeps the next stream playing continuously behind the visible camera. Tap the left half of the
configured touchscreen to select the previous camera, or the right half for the next camera.
The list wraps in both directions. A short camera-number overlay appears when
playback starts. A valid tap shows a small bottom-center loading label, such as
**“2. kamera betöltése…”** or **“Kamerafal betöltése…”**. It clears when the new
picture is ready and activated. Unavailable cameras are skipped automatically;
if no other picture is reachable, **“Nincs más elérhető kamerakép”** appears for
three seconds while the current live picture remains. Background preloading does not
show the label. During a switch the previous camera stays live while the new
RTSP session loads behind it. After VLC reports displayed frames, the new window
is raised and the old decoder is stopped after a 200 ms compositor guard.
This implementation requires labwc/Wayland and `wlrctl`.

## Local four-camera grid

Install with `sh install.sh --grid-output DSI-1` to add the four tile rules
while preserving the existing labwc rules and touch calibration. Set these
options in the Pi's private `~/.config/camwall-player/player.conf`:

```sh
PLAYER_MODE=grid
GRID_OUTPUT=DSI-1
GRID_STREAM_URLS="rtsp://camera1/stream2 rtsp://camera2/stream2 rtsp://camera3/stream2 rtsp://192.168.64.10:8554/cam_4_pi"
GRID_NETWORK_CACHING_MS=1000
```

List exactly four URLs in order from top left to bottom right. The labwc rules
size the tiles 640×360 (16:9) and pack them at the top of the 1280×800 output
(`--grid-size`, default `1280x800`); VLC aligns video to the top
(`--align=4`), so neither the tiles nor the enlarged view have letterbox bars,
and the 80 px band below is the bottom strip. The Pi uses the
three direct Vigi H.264 substreams at 848×480 and the go2rtc Tapo H.264
stream at 640×360. The Pi composes the view without encoding a new stream. If
the Tapo or the NAS goes offline, the other three tiles continue playing. The
offline tile shows its state and retries in the background after 5, 10, 20 and
then every 30 seconds; a displayed picture resets the backoff, and the other
tiles are never restarted for it. If the zoomed
camera stalls, the player returns to the grid. The older left/right and
SIGUSR1/SIGUSR2 camera controls apply only in sequence mode.

### Sharper enlarged view

`GRID_ZOOM_URLS` optionally lists four higher-resolution H.264 streams in tile
order; `-` disables a tile. When a tile is enlarged, its substream goes
fullscreen immediately and the sharper stream loads behind it in a
`Camwall-zoom-*` window (the existing `Camwall-*` labwc rule moves it to DSI-1
and lowers it). Once VLC reports displayed frames, it is raised over the
substream. If it does not show frames within 15 seconds, exits, or stalls for
5 seconds, it is closed and that camera skips the sharp stream for 30 seconds;
the live substream stays visible underneath. Returning to the grid closes it.
The grid works unchanged when the NAS is unavailable.

```sh
GRID_ZOOM_URLS="rtsp://192.168.64.10:8554/cam_1_zoom rtsp://192.168.64.10:8554/cam_2_zoom rtsp://192.168.64.10:8554/cam_3_zoom rtsp://192.168.64.10:8554/cam_4_M"
# Optional: GRID_ZOOM_NETWORK_CACHING_MS (default GRID_NETWORK_CACHING_MS)
# Optional: GRID_ZOOM_MIN_CMA_MIB (default 0 = off; CmaFree understates headroom)
```

The Pi 3 cannot decode the Vigi 2880×1620 HEVC mains, so `cam_N_zoom` must
be an H.264 transcode on the NAS. The deployed setup uses the NAS zoom service
below. (An earlier trial used Frigate go2rtc `ffmpeg:` streams; there the
`#hardware` variants failed with RTSP 404 and only software worked.) The Tapo `cam_4_M` is already
H.264 1280×720 and is used directly.

### NAS zoom service (pan and zoom)

With `GRID_ZOOM_API`, the enlarged view uses the camera-wall app's zoom
service instead of fixed `GRID_ZOOM_URLS`:

```sh
GRID_ZOOM_API=http://192.168.64.10:8088/api/zoom
GRID_ZOOM_TOKEN=<same token as CAMERA_ZOOM_TOKEN>
GRID_ZOOM_STREAM=rtsp://192.168.64.10:8554/camera_zoom
# NAS camera id per tile; - keeps that tile on its substream.
GRID_ZOOM_CAMERAS="1 2 3 4"
```

Tapping a tile still enlarges its substream at once. The controller then asks
the NAS for that camera on a background thread and opens `camera_zoom` in VLC
only after the NAS reports `publishing`; the sharp window is raised once it
shows frames. Without publication in 15 seconds the request is released and
the substream stays. A dropped sharp stream is requested again after 5 seconds.
While enlarged: drag pans (at 2× and 3×), a double tap cycles 1× → 2× → 3× → 1×
around the tapped point, and a single tap returns to the grid after a 0.35 s
double-tap window. Requests are coalesced and sent with a heartbeat every 10 s;
the NAS stops an idle session after 30 s. After returning to the grid the Pi
keeps the NAS session for `GRID_ZOOM_LINGER_SECONDS` (default 60, 0 releases at
once), so enlarging the same camera again skips the NAS start-up; the view is
reset to 1× on the next enlargement. This costs about a quarter of one NAS core
for that minute; VLC itself closes immediately. `GRID_DISPLAY_ASPECT` (1.6) and
`GRID_VIDEO_ASPECT` (16/9) map taps through the top-aligned video. Pans reach the screen
after the encoder, network and VLC buffer; `GRID_ZOOM_NETWORK_CACHING_MS` can
lower the sharp stream's buffer.

### Home panel (smart-home view first)

The smart-home panel is the core of the display; cameras are an optional
module on top of it. The panel is the ESPHome host/SDL build of the ESP32 wall
panel UI (`esp32-wall-panel/pi-display.yaml`, user service `wall-panel`,
installed by that repository's `pi/build.sh --install`). It is a full-screen
window showing the shared 800×480 UI centred above an 80 px strip with clock,
date, outdoor temperature and alert count. A Pi without cameras runs only the
panel. With the camera controller:

```sh
HOME_PANEL_TITLE=pi-display    # empty: cameras-only display, no panel switching
# HOME_START=home              # home (default) or cameras at controller start
# HOME_CONTROL_PORT=47811      # local UDP port for panel commands
```

- Panel view: the controller releases its exclusive Goodix grab, so the
  compositor delivers touches (mouse-emulated) to the panel. The four tiles
  keep decoding behind the panel window.
- The panel's camera button (strip, bottom left; `pi/cameras.yaml`) sends
  `cameras` to `127.0.0.1:HOME_CONTROL_PORT`; the controller raises the four
  tile windows above the panel (its strip stays visible below them) and grabs
  the touchscreen again. The grid's house button raises the panel window.
- A starting panel sends `home`; the controller waits up to 20 s for its
  window (120 s at controller start-up) before switching. If the panel window
  disappears while shown, the controller returns to the cameras so the
  touchscreen is never left unowned.
- Missing-tile placeholders are TOP-layer surfaces per tile, shown only in the
  grid view.

### On-screen buttons and screen off

Opaque round buttons, styled like the home panel's strip button, are drawn by
the overlay helper as small layer-shell surfaces in the strip corners (in the
camera view the house exactly covers the panel's camera button); they take no input themselves, and the
controller hit-tests taps against the same layout (`HOME_BUTTON`,
`*_POWER_BUTTON`, `ZOOM_*` in `grid_player.py`, with a 1.3× touch radius):

- Grid: bottom left the house (home panel, when `HOME_PANEL_TITLE` is set),
  next to it the moon switches the screens off. Taps on the strip's middle
  select no tile. The DSI backlight goes to 0 through sysfs (the `video` group can
  write it), and each output in `SCREEN_OFF_OUTPUTS` is put into power-off with
  `wlopm`. VLC keeps decoding, so waking is instant. The deployed Pi leaves
  `SCREEN_OFF_OUTPUTS` empty: the BTT HDMI7 kept its backlight on without a
  signal and answers no DDC/CI, so the owner dropped that panel from the
  project on 2026-12-10.
- While dark, any touch wakes the screens at contact. That touch, and taps
  within 1.2 s, select nothing. Other touchscreens (`SCREEN_WAKE_DEVICES`,
  default `auto`) are grabbed while dark, so they also wake the screens
  without clicking the desktop.
- Enlarged: bottom left returns to the grid at once, the moon next to it
  switches the screens off; with the NAS zoom service, bottom right `−` / `+`
  step through 1×/2×/3× around the current centre. The full-screen VLC window
  covers the panel's strip information in this view.
  Gestures keep working alongside.

`SCREEN_OFF_BACKLIGHTS` (default `auto`: every `/sys/class/backlight` device)
selects backlights. The saved brightness is kept in
`$XDG_RUNTIME_DIR/camwall-screens.json`, so a controller restarted while dark
turns the screens back on. With `wlopm` power-off the HDMI DRM connector reads
`disabled`, but wlr-randr still reports it enabled, so the display and recovery
guards do not treat it as a failed output.

The deployed Pi runs without the HDMI panel and without the desktop taskbar:
its user `~/.config/labwc/autostart` repeats the stock pcmanfm-pi, kanshi and
lxsession-xdg-autostart lines but not `wf-panel-pi`, which otherwise moved
onto the camera grid once HDMI was unplugged. The HDMI display guard is disabled there
(`DISPLAY_OUTPUT` / `DISPLAY_MODE` commented out).

### Decoder buffers

`VLC_AVCODEC_OPTIONS={num_capture_buffers=8}` (any mode) reduces the hardware
H.264 decoder's frame pool from 20 and roughly halves each decoder's CMA use
without measured frame loss. All VLC sessions use `--no-disable-screensaver`:
VLC's inhibition otherwise runs `xdg-screensaver`/`xset` every 30 seconds and
repeatedly starts Xwayland. The deployed Pi uses `cma-320` on the
`vc4-kms-v3d` overlay. See [zoom-cma-20261210](measurements/zoom-cma-20261210.md).

Apply with `systemctl --user restart camwall-player.service`. To switch back,
set `PLAYER_MODE=sequence` and restart the same service. Preserve the existing
`STREAM_URLS` for that rollback. See the [Pi 3B playback measurements](measurements/local-grid-20261201.md).

## Current setup

- Pi: `192.168.65.19`, desktop user `pi`, Raspberry Pi 3 Model B.
- Raspberry Pi OS / Debian 13 Trixie, 64-bit, labwc/Wayland, automatic desktop login.
- BTT HDMI7: 1024×600; input device `BIQU BTT-HDMI7`.
- Waveshare `10.1-DSI-TOUCH-A`: DSI-1, native 800×1280, displayed landscape as
  1280×800 with transform 90; enabled on 2026-11-26 and used for camera video,
  loading feedback and Goodix touch
  switching. The HDMI panel remains enabled as a secondary desktop output.
- VLC 3.0.23 with automatic hardware decoding, audio disabled, RTSP over TCP.
- Local grid is the active mode on DSI-1. The sequence fallback has these
  streams in order: `rtsp://192.168.64.10:8554/cam_1_S`, `cam_2_S`, `cam_3_S`,
  `cam_4_S` (Tapo), `camera_wall` (composed wall).
- The user changed the three Vigi substreams to **H.264 High, 848×480, 25 fps**
  on 2026-11-26. Fresh probes confirmed all three, and VLC uses
  `/dev/video10` (`bcm2835-codec-decode`) for each. The sequence fallback retains
  these `S` aliases with next-camera preloading; see the
  [H.264 retest](measurements/README.md#h264-vigi-substreams-with-two-decoders--2026-11-26).
  Before this change, they were HEVC/H.265 at the same resolution/frame rate.
  The earlier `cam_1_M`–`cam_3_M` main-stream probes reported HEVC 2880×1620 at
  25 fps. The first main stream was previewed on this Pi, but reached only
  16.37 displayed fps, 83.99% mean total CPU and 85.43°C, with delayed/lost
  frames. That trial restored the substreams and next-camera preloading. See
  [the main-stream trial](measurements/README.md#vigi-main-stream-preview--2026-11-26).
  The October substream and earlier November main-stream HEVC trials showed
  hardware-init errors followed by continued software decoding. Their results
  describe those earlier codecs, not the current H.264 substreams.
- Camera 4 (Tapo) is H.264, 1280×720; the latest probe reports 15 fps average
  and 20 fps nominal, while playback counters run near 20 fps. Its `S` alias
  forwards the main stream.
- The fifth entry, `camera_wall`, was added on 2026-10-19 and probed as H.264,
  1920×1080, 15 fps. A forward tap from Tapo selects the wall; another selects
  camera 1. A reverse tap from camera 1 wraps to the wall.
- The RTSP endpoint belongs to the standalone go2rtc app on the NAS, which
  replaced Frigate on 2026-12-10 with the same stream names (see
  `deploy/README.md`).

Naming: `cam_N_M` is the main stream; `cam_N_S` is the substream. The player
initially tries the first configured camera, skipping it if unavailable. It preserves the video's aspect ratio
and fits it to the display locally, without server-side scaling or encoding.

The sequence fallback on the GLES2 Pi uses a 1000 ms wall cache, `PRELOAD_NEXT=1` and an empty
`PRELOAD_EXCLUDE=`: every entry keeps its next camera playing, including
`4 → wall` and `wall → 1`. It still runs at most two decoders. The earlier
software-rendered setup excluded the wall after observed losses; the
[GLES2 retest](measurements/README.md#next-camera-preloading-after-the-gles2-fix--2026-11-26)
supports restoring those forward preloads. Before the Vigi H.264 change, all
five streams together overloaded the Pi; the user retained two-stream operation.
See [the earlier drop investigation](measurements/README.md#wall-drop-investigation--2026-10-19)
for the historical comparisons. The installer example keeps the conservative
wall exclusion for other, unmeasured installations.

## Waveshare DSI panel

The Pi 3B also has a Waveshare **10.1-DSI-TOUCH-A** connected to its 15-pin DSI
port, using the matching adapter cable and a 5 V/GND lead from the Pi's power
header. The user confirmed on 2026-11-26 that this is powered by the Pi, not an
independent display supply. This model needs an explicit boot overlay;
`display_auto_detect=1` alone did not enable it.
The installed kernel already includes its driver. With `vc4-kms-v3d` enabled,
add this under `[all]` in `/boot/firmware/config.txt`, then reboot:

```ini
dtoverlay=vc4-kms-dsi-waveshare-panel-v2,10_1_inch_a
```

The deployed configuration uses the Pi 3B's DSI1 / two-lane variant, without
`dsi0` or `_4lane`. Preserve the rest of the boot configuration and back it up
before edits. Do not use settings for the similarly named 10.1inch DSI LCD (C).
See the [model-specific Waveshare instructions](https://www.waveshare.com/wiki/10.1-DSI-TOUCH-A).

The panel's published typical input is 5 V / 0.8 A (about 4 W), so its load
shares the Pi's micro-USB input path with the board and any Pi-powered USB
accessories. The user reports an official micro-USB Pi supply; its exact label
was not inspected, and the HDMI panel's power source remains unconfirmed.
One kernel undervoltage event occurred on 2026-11-26 at 22:18:13 CET and
normalised at 22:18:19. The subsequent cached `rpi_volt` alarm samples were all
zero. This event predates the 22:19:49 Wi-Fi power-save change and does not
identify which load or connection caused the voltage dip. No runtime, brightness
or wiring change was made for this power check. See the
[power observation](measurements/README.md#power-warning-with-two-displays--2026-11-26).

After reboot, `wlr-randr --json` showed both HDMI-A-1 and DSI-1 enabled. DSI-1
runs at 800×1280 / approximately 60 Hz, backlight `10-0045` reports 255/255 and
`bl_power=0`, and `10-005d Goodix Capacitive TouchScreen` is present. The user
confirmed visible output. The camera windows were subsequently moved to this
output with a preserving labwc `Camwall-*` rule:
`MoveToOutput output="DSI-1"`, then `Lower`. All new camera and
preload windows follow that rule, including after service/login restarts. Keep
`Lower` last so a preload cannot cover the current picture before activation.
The installer preserves this rule because it retains its existing `Lower` action.

Production `player.conf` uses `TOUCH_DEVICE_NAME="Goodix Capacitive TouchScreen"`,
`TOUCH_ROTATION=90` and `LOADING_OUTPUT=DSI-1`. The loading helper resolves that output's current
Wayland position to a GDK monitor at startup, rather than relying on unstable
monitor indices. If unavailable it logs a warning and uses the compositor default.
Goodix desktop touch is also mapped to DSI-1 in labwc; the running player grabs
that device for left/right camera switching. The existing output guard still targets HDMI-A-1.
Do not point the HDMI EDID-based automatic guard at this fixed-mode DSI panel.

The saved landscape layout is in `~/.config/kanshi/config`, loaded by the
existing desktop kanshi process. SIGHUP reloads it without a Pi reboot:

```text
profile camwall_both {
    output HDMI-A-1 enable position 0,0
    output DSI-1 enable mode 800x1280 transform 90
}
profile camwall_dsi {
    output DSI-1 enable mode 800x1280 transform 90 position 0,0
}
```

With both panels attached, DSI is placed to the right of HDMI. The native mode
stays 800×1280; its rotated logical surface is 1280×800. No mirroring is configured.
Labwc also has a device-specific Goodix `calibrationMatrix`, identity
`1 0 0 0 1 0` since 2026-12-11: labwc 0.20 already rotates touch with the output
transform, and the former `0 -1 1 1 0 0` rotated a second time, so desktop and
home-panel taps landed vertically mirrored. The previous file is kept as
`~/.config/labwc/rc.xml.before-touch-identity-20261211`. The player reads raw evdev coordinates before libinput,
so `TOUCH_ROTATION=90` separately maps visual left/right taps to inverted ABS_Y.
Allowed values are 0/90/180/270; the default 0 preserves the BTT/portrait behavior.
Keep the output transform, device calibration and player touch rotation aligned.

The rotated panel also needs the deployed GPU compositor override in
`~/.config/labwc/environment` (preserve its existing keyboard settings):

```ini
# GPU composition for the rotated Waveshare camera display.
WLR_RENDERER=gles2
```

The installed `/usr/bin/labwc-pi` selects the software `pixman` renderer on this
Pi 3B by default. With the landscape panel, the compositor consumed about one
CPU core and the user saw severe stuttering despite advancing VLC frame
counters. The explicit GLES2 override and a desktop-session restart reduced
wall-only total CPU from 53.92% to 8.57% in the initial comparison; the user
confirmed smoother playback. This changes graphics composition, not HEVC
hardware-decoding support. See [the measurements](measurements/README.md#dsi-landscape-stutter--2026-11-26).

Renderer changes require a new compositor process; `labwc --reconfigure` alone
does not replace the renderer. After saving the file, restart the desktop with
`sudo systemctl restart display-manager.service` over SSH. This briefly closes
the desktop and the camera player starts again through its existing launcher.
To roll back, remove this override and restart the desktop again. The installer
does not modify this panel-specific environment file. The deployed window rule
uses only `MoveToOutput` and `Lower`: `UnsetFullscreen` and `SetFullscreen` are
unsupported by the installed labwc and were removed after log verification.

## Install or update

From the repository root on the workstation:

```sh
scp -r raspberry-player pi@192.168.65.19:~/
ssh pi@192.168.65.19
```

On the Pi:

```sh
sudo apt update
sudo apt install vlc python3-evdev wlrctl wlr-randr python3-gi python3-cairo \
  python3-gi-cairo gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1
cd ~/raspberry-player
sh install.sh
```

Run the installer as the graphical desktop user, **without sudo**. It installs:

| Repository file | Installed location |
| --- | --- |
| `camwall_player.py` | `~/.local/lib/camwall-player/camwall_player.py` |
| `grid_player.py` | `~/.local/lib/camwall-player/grid_player.py` |
| `loading_indicator.py` | `~/.local/lib/camwall-player/loading_indicator.py` |
| `zoom_client.py` | `~/.local/lib/camwall-player/zoom_client.py` |
| `screen_power.py` | `~/.local/lib/camwall-player/screen_power.py` |
| `display_guard.py` | `~/.local/lib/camwall-player/display_guard.py` |
| `camwall-player.service` | `~/.config/systemd/user/camwall-player.service` |
| `camwall-display.service` | `~/.config/systemd/user/camwall-display.service` |
| `camwall-player-start` | `~/.local/bin/camwall-player-start` |
| `camwall-player.desktop` | `~/.config/autostart/camwall-player.desktop` |
| `player.conf.example` | `~/.config/camwall-player/player.conf`, on first installation only |

Existing files are backed up under `~/.local/state/camwall-player/backup-*`.
The installer also runs `setup_labwc.py`: it preserves existing labwc settings,
backs up a changed `~/.config/labwc/rc.xml`, adds a `Camwall-*` window rule with
the `Lower` action, and reloads the running compositor. This rule prevents a new
VLC window from covering the old video before its frames are ready.
An existing `player.conf` is preserved. When upgrading the old single-camera
installation, edit that file to use the new `STREAM_URLS` setting below. The old
`STREAM_URL` setting remains supported as a one-camera fallback.

Start or apply the update while the desktop is running:

```sh
~/.local/bin/camwall-player-start
```

The verified Pi imports its desktop environment into its user systemd manager,
so this also works over SSH. Otherwise, run it from a desktop terminal first.
The XDG launcher starts playback at graphical login. Enable desktop automatic
login with `sudo raspi-config` if required. Do not enable the service under
`default.target`: the graphical session must be ready first.

## Configure cameras

Edit `~/.config/camwall-player/player.conf`:

```ini
STREAM_URLS="rtsp://192.168.64.10:8554/cam_1_S rtsp://192.168.64.10:8554/cam_2_S rtsp://192.168.64.10:8554/cam_3_S rtsp://192.168.64.10:8554/cam_4_S rtsp://192.168.64.10:8554/camera_wall"
TOUCH_DEVICE_NAME=BTT-HDMI7
PRELOAD_NEXT=1
PRELOAD_EXCLUDE=
NETWORK_CACHING_OVERRIDES='{"cam_1_S":1000,"cam_2_S":1000,"cam_3_S":1000,"cam_4_S":1500,"camera_wall":1000}'
```

Then apply:

```sh
systemctl --user restart camwall-player.service
```

`PRELOAD_NEXT=1` enables continuous forward preloading: camera 1 keeps camera 2
playing in the background, camera 2 keeps camera 3, and the last keeps camera 1.
When the next camera is ready, a forward tap raises its existing window. The old
player stops after the compositor guard, then the following camera starts in the
background. There are never more than two managed VLC processes. Rapid taps
can outrun preloading; those switches wait for the requested camera while the
old picture stays live. Reverse taps load on demand unless that camera happens
to be the preloaded next entry (for example, a two-camera list).

`PRELOAD_EXCLUDE` lists space-separated stream names, without URLs. An empty or
omitted value excludes nothing. If either the visible stream or its next entry
is excluded, the background decoder is not started. The deployed GLES2 Pi uses
an empty value, so every forward pair can reuse a warm player. The installer
example retains `PRELOAD_EXCLUDE=camera_wall` as a conservative setting for
unmeasured hardware: this keeps the wall alone and prevents Tapo preloading it.
With that exclusion, entering/leaving the wall loads the requested stream
behind the old picture and can take a few seconds; a null `preloaded_index`
is expected for an excluded pair. To restore the earlier live behavior, set
`PRELOAD_EXCLUDE=camera_wall` and restart the service.

A background stream is polled twice per second for frame progress. Historical
frame counts alone are not enough to activate a stalled stream. Failed or
persistently stalled candidates are discarded and temporarily skipped without replacing
the visible picture. The visible stream is also checked once per second; see
[automatic recovery](#automatic-recovery).
The initial camera-number overlay can expire in the background before a warm
switch. Single-camera lists do not open duplicate streams.

An unavailable camera is remembered for 30 seconds and skipped in both directions,
including when preloading detected the failure before a tap. Once that cooldown
expires, ordinary selection or preloading can try it again. A newly encountered
failure may take up to the existing 15-second picture-readiness deadline to
detect; the controller then tries the next camera in the requested direction.
Each candidate gets a fresh deadline, and each search tries a camera at most
once. If every alternative fails, the old live picture remains and a brief
unavailability message is shown. If no camera is playing at startup, attempts
back off until a failed camera becomes eligible for retry. Another tap can change
the pending destination/direction while searching. Camera numbering and the
configured list remain unchanged. See [the offline-skip validation](measurements/README.md#offline-camera-skipping--2026-10-28).

Set `PRELOAD_NEXT=0` and restart the service to restore on-demand loading with
only one stream between switches. An omitted setting also defaults to 0, so
existing installations are unchanged until explicitly enabled. The tradeoff is
continuous extra network/decoder load while preloading is enabled. In the short
2026-09-23 Pi trial, warm forward changes were observed in 107–177 ms; both streams had
zero additional lost frames in each measured pair. See the
[continuous-preload results](measurements/README.md#continuous-next-camera-preloading).

A controlled four-stream trial on 2026-10-19 successfully activated all eight
requested camera changes, but total CPU averaged 76–81%, temperature reached
82.21°C, free CMA fell to 3.32 MiB, and all four streams lost frames. The normal
two-decoder service was restored without changing its code or configuration.
The current HEVC Vigi sources differ from the older H.264 tests; repeat the
trial after changing the source codec or frame rate before considering permanent
all-camera preloading. The 2026-11-26 GLES2 retest also rejected all five:
CPU reached about 97%, temperature 84.90°C and free CMA 10.05 MiB, with increasing
lost frames. The trial stopped automatically and restored the normal service.
See the [four-stream trial](measurements/README.md#four-stream-trial--2026-10-19)
and [GLES2 comparison](measurements/README.md#next-camera-preloading-after-the-gles2-fix--2026-11-26).

Each Pi has its own list. To show only the composed wall on a large monitor:

```ini
STREAM_URLS=rtsp://192.168.64.10:8554/camera_wall
TOUCH_DEVICE_NAME=
```

`NETWORK_CACHING_OVERRIDES` maps stream names to VLC network-cache milliseconds.
Unlisted streams default to 300 ms. The deployed Vigi streams use 1000 ms:
camera 3 lost 15 frames in a 30-second sample at 300 ms, but zero in separate
30- and 45-second samples at 1000 ms. Wi-Fi power-saving changes did not reduce
the counter in the comparison and were reverted. This adds about 700 ms of
video buffering for Vigi; the old image still stays live during a switch.
See the [stutter investigation](measurements/README.md#vigi-stutter-and-gpu-diagnostics).

On this Pi, Tapo at 300 ms repeatedly reported
late frames with both hardware and software decoding, despite low CPU load.
Changing clock synchronization did not resolve it. At 1500 ms, hardware playback
ran for over a minute without late-frame errors. This adds roughly 1.2 seconds
of buffering relative to its original 300 ms setting (500 ms more than the
current Vigi setting). The old camera remains visible
while this buffer fills during a switch. The exact stream/clock interaction has not been isolated.

Touchscreen selection uses a substring of the Linux input device name. Only that
screen is grabbed, preventing taps from also interacting with the desktop or
VLC. The grab is released when the service stops. The default expects the
unrotated HDMI7 with `ABS_X` and `BTN_TOUCH`; a rotated screen needs coordinate
mapping added. The desktop user needs read/write access to the input device.
The verified `pi` user already belongs to `input`; for another user:

```sh
sudo usermod -aG input "$(id -un)"
```

Log out completely and back in after changing group membership. The player
rescans for the touchscreen after unplug/replug. Short taps switch once on
release; long holds and drags are ignored. The physical touchscreen remains
available for navigation even while a selected stream is unavailable.

## Tapo main-stream alias

An `S` name can relay an existing `M` stream without transcoding. It does **not**
reduce the main stream's resolution, bitrate, or decoder requirements. The Tapo is camera 4; its `cam_4_S` alias was configured externally and is
included in the current four-camera list.

The equivalent configuration pattern (formerly under Frigate's `go2rtc.streams`;
in standalone go2rtc the entries sit directly under `streams:`) is shown below
for reference; preserve the actual source already configured:

```yaml
go2rtc:
  streams:
    cam_4_M: rtsp://CAMERA_USER:CAMERA_PASSWORD@TAPO_IP:554/stream1
    cam_4_S: rtsp://127.0.0.1:8554/cam_4_M
```

If `cam_4_M` already exists, add only `cam_4_S`. For standalone go2rtc, place the
same entries under top-level `streams:` (omit the outer `go2rtc:` key).
`127.0.0.1:8554` refers to go2rtc's own RTSP listener inside its container; adjust
it if that internal listener differs. Never point `cam_4_M` back to `cam_4_S`,
or either name to itself, because that would create a relay loop.

Use the Tapo's actual main-stream URL and assigned camera number. The example
contains placeholders, not the private deployed camera URL. The Pi already
selects camera 4 through its `S` endpoint. With a high-resolution or H.265
main stream, check Pi 3B playback performance before adding it.

References: [go2rtc RTSP server/client](https://go2rtc.org/internal/rtsp/),
[python-evdev](https://python-evdev.readthedocs.io/en/latest/).

## Control and diagnostics

```sh
# Next / previous camera; signal only the Python controller, not VLC.
systemctl --user kill --kill-whom=main --signal=SIGUSR1 camwall-player.service
systemctl --user kill --kill-whom=main --signal=SIGUSR2 camwall-player.service

systemctl --user status camwall-player.service --no-pager -l
systemctl --user restart camwall-player.service
systemctl --user stop camwall-player.service
journalctl _SYSTEMD_USER_UNIT=camwall-player.service -n 50 --no-pager
cat "$XDG_RUNTIME_DIR/camwall-player.json"
cat "$XDG_RUNTIME_DIR/camwall-loading.json"
systemctl --user status camwall-display.service --no-pager
cat "$XDG_RUNTIME_DIR/camwall-display.json"
```

The status JSON reports the visible camera, `loading_index`, `vlc_processes`,
`last_switch_ms`, and `last_error`, plus `preloaded_index` and `preload_ready`
when forward preloading is enabled. `unavailable_indices` lists the configured
one-based indices currently in the 30-second retry cooldown. `last_switch_ms` measures the processed
request to window activation, excluding input-polling delay; initial playback
is measured from decoder startup. A candidate becomes visible only after VLC
reports at least two displayed frames and its window can be activated. The
status includes a monotonic heartbeat, visible-frame age, recovery count and
last recovery reason. Frame progress is monitored, rather than image content:
a static scene is healthy while new frames continue arriving. A candidate that fails or
does not become ready within 15 seconds is discarded; the old camera stays
visible while the next eligible camera loads automatically in the requested
direction. Further taps cancel an obsolete candidate, with at most two decoders
at any time. The journal filter above
works on the verified Pi, where `journalctl --user -u ...` returned no files.

`camwall-loading.json` reports the loading label's visibility/text and helper PID.
The label is a small Wayland overlay with no keyboard or pointer input region;
it neither steals focus nor intercepts another tap. Its GTK event loop runs in
a separate child process so decoder termination cannot delay rendering an
already requested label. The controller writes only changed labels over a
nonblocking pipe. Hidden, the helper does not animate or poll. If the helper
fails, playback and touch handling continue, with a journal warning. The helper
exits when its controller pipe closes.

To probe a stream if `ffprobe` is available:

```sh
ffprobe -v error -rtsp_transport tcp -timeout 8000000 \
  -show_entries stream=codec_name,width,height,avg_frame_rate -of json \
  rtsp://192.168.64.10:8554/cam_1_S
```

For a black screen, check HDMI connection, desktop login, stream reachability,
and `systemctl --user show-environment` for `WAYLAND_DISPLAY` / `DISPLAY`.
For missing touches, check `id`, `/proc/bus/input/devices`, and the log entry
`Touchscreen connected`. Read subsequent decoder messages as well as VLC's
`Using DRM Video Accel` line: it can be followed by `drm_prime` initialization
failure and software fallback, as observed for these HEVC sources. That line
alone does not confirm successful hardware decoding.

The display Pi reaches the NAS over `wlan0`. During the H.264 retest, kernel
`brcmfmac` SDIO receive errors and a brief wall-frame pause were observed despite
low CPU load. Wi-Fi power saving was on. The active NetworkManager connection
now has `802-11-wireless.powersave=2` (disabled), and
`sudo iw dev wlan0 set power_save off` applied it live without reconnecting.
SSID, credentials, addresses and routes were preserved. This is a mitigation,
not proof that power saving caused the driver errors. See the
[H.264 retest](measurements/README.md#h264-vigi-substreams-with-two-decoders--2026-11-26)
for the final observation window. To restore the prior default/on behavior:

```sh
camwall_wifi_uuid=$(nmcli -g GENERAL.CON-UUID device show wlan0)
sudo nmcli connection modify uuid "$camwall_wifi_uuid" 802-11-wireless.powersave 0
sudo iw dev wlan0 set power_save on
```

The [NetworkManager reference](https://www.networkmanager.dev/docs/api/latest/settings-802-11-wireless.html)
defines 0 as the global default and 2 as disabled. Do not restart the Wi-Fi
connection just to apply the live power-saving setting during playback.

If visible VLC exits, the controller initially retries the selected camera after
three seconds. If that replacement also fails, it searches for another available camera.
If the controller exits or misses its 30-second watchdog heartbeat, systemd
restarts it. Home Assistant integration is not implemented yet. Stopping playback does not turn off the
backlight. Camera selection resets to the first entry after a service restart.

## Automatic recovery

The separate desktop-user `camwall-display.service` checks the Wayland output
every five seconds. Set both values in `~/.config/camwall-player/player.conf`
to enable automatic display recognition on the Pi's HDMI connector:

```ini
DISPLAY_OUTPUT=HDMI-A-1
DISPLAY_MODE=auto
```

In `auto` mode it reads and checks the display's EDID directly from DRM sysfs,
identifies it by an EDID hash, and selects its preferred progressive mode. The
Pi 3B automatic limit is 1920×1080 at approximately 60 Hz; if a preferred mode
exceeds that limit, a supported mode from the EDID is selected instead. HDMI7
selects 1024×600, while a normal Full HD monitor selects 1920×1080, without editing
the config. A new identity requires two matching observations, normally within
5–10 seconds. The compositor's cached fallback list cannot override native EDID.

Missing/corrupt EDID or no understood supported mode leaves the video alone and
waits for detection; the previous display's mode is never applied to an unidentified
replacement. The parser supports EDID 1.x detailed/standard timings and common
progressive CTA video modes, not every extended display format. For a display
needing a manual override, use a fixed value such as
`DISPLAY_MODE=1024x600@60Hz`; fixed mode preserves the original guard behavior.

It restores the chosen mode, position `0,0`, scale `1` and normal orientation
when they differ, or reapplies them after an observed HDMI disconnect/reconnect.
An advertised matching mode is used when possible; otherwise `wlr-randr` requests
a custom mode. The result is queried again before counting a recovery. A missing
panel is allowed to remain absent, and failed applications back off for 30 seconds.
Each command has a two-second timeout. This helper runs independently of touch
and VLC, does not capture screenshots, and neither restarts decoders nor reboots.
It starts/stops with the player service; installing an update preserves existing
config, so older installations need the settings added/changed explicitly. Restart
`camwall-display.service` after changing just these settings. Remove both to disable
the guard. Fixed manual modes must match the attached display.

`camwall-display.json` reports `mode_policy`, `edid_sha256`, `display_name`,
`detection`, the selected `target_mode`, current configuration health, recovery
count, last recovery reason and query/application errors. Detection can report
`identifying_display`, `waiting_for_edid` or `no_supported_edid_mode` while waiting.
This addresses the observed
late-power-on fallback to 1024×768. It does not prove physical panel refresh or
detect every frozen scanout when the reported mode remains correct. The existing
frame-progress watchdog below covers stopped VLC frame delivery separately.
`enabled`, `error_operation`, `apply_failures` and
`apply_failure_since_monotonic` distinguish repeated failed activation from a
query error or an ordinary mode mismatch.

The visible VLC stream is polled once per second. If its displayed-frame counter
stops advancing for `STALL_TIMEOUT_SECONDS` (default 15; range 5–300), the player
stops it and reconnects the selected camera after 3 seconds. A static camera
scene does not trigger recovery. This detects stopped frame delivery, not a
camera that repeatedly encodes an identical picture or every compositor fault.
Recovery may briefly expose the desktop while the replacement stream loads.
At most two decoders remain managed. Termination and SIGKILL waits are bounded;
a kernel-blocked decoder cannot hold the controller in an unlimited `wait()`.

The user service has a 30-second systemd watchdog, fed by the main loop. This
handles a stuck controller as well as normal process exits. A separate optional
root guard covers the kernel/firmware deadlock observed on September 27:

```sh
cd ~/raspberry-player
sh install-recovery.sh
sudo systemctl status camwall-recovery.service
sudo python3 /usr/local/lib/camwall-recovery/recovery_guard.py --uid "$(id -u)" --check
```

The guard inspects `/proc` every five seconds only when player health is bad.
It also watches for the connected-but-disabled output failure observed after
hotplug on November 22. If fresh automatic-mode diagnostics show three failed
activation attempts and the same failure has persisted for at least 60 seconds,
it independently checks DRM connection state, disabled scanout and matching valid
EDID before restarting `display-manager.service`. This resets the graphical
session and restarts playback through desktop autostart; selection returns to
the first camera. It is separate from machine reboot and works even while VLC
continues reporting frames. Disconnected/unidentified displays, stale diagnostics,
query failures and enabled outputs with mode drift do not request a desktop reset.
A root-owned persistent record limits desktop resets to one per ten minutes,
including across guard restarts. Upgrade both `display_guard.py` and the installed
root `recovery_guard.py` for this escalation; the ordinary mode guard remains
independent. Root-only `display-*` evidence and `last-display-restart.json` live
under `/var/lib/camwall-recovery/`.

It reboots only after the **same kernel task** remains in uninterruptible sleep
with a recognized VideoCore/V4L2/display wait for at least 90 seconds while the
player is unhealthy. Boot has a 120-second grace period. An unavailable camera,
missing heartbeat, or network outage alone never causes a reboot. Incidents
within 30 minutes of an automatic reboot suppress another reboot for that guard
run, preventing a rapid reboot loop. The most recent incident and journal/kernel
extracts are stored root-only in `/var/lib/camwall-recovery/`.

The installer also configures systemd's hardware watchdog (`RuntimeWatchdogSec=15s`,
`RebootWatchdogSec=30s`) and a 90-second `reboot.target` job deadline with
`reboot-force`. This covers shutdown that gets stuck waiting for kernel-blocked
processes; actual hardware support must be checked on the Pi. Forced recovery
can lose unflushed writes, so it is reserved for persistent failures. It does
not repair the underlying firmware/driver defect or guarantee recovery from
all hardware failures.

Disable automatic machine recovery and remove its watchdog settings:

```sh
sudo systemctl disable --now camwall-recovery.service
sudo rm -f /etc/systemd/system.conf.d/camwall-watchdog.conf \
  /etc/systemd/system/reboot.target.d/camwall-timeout.conf
sudo systemctl daemon-reload
sudo systemctl daemon-reexec
```

The per-stream/controller watchdogs remain active. See
[the freeze investigation](measurements/freeze-20260928.md) for evidence and
validation status.

## Verification

From the repository root:

```sh
python3 -m unittest discover -s raspberry-player -p 'test_*.py' -v
sh -n raspberry-player/install.sh
sh -n raspberry-player/camwall-player-start
```

On the Pi:

```sh
desktop-file-validate ~/.config/autostart/camwall-player.desktop
systemd-analyze --user verify ~/.config/systemd/user/camwall-player.service \
  ~/.config/systemd/user/camwall-display.service
```

The tests cover camera-list parsing, old-config compatibility, wrapping,
release-triggered taps, drag/hold rejection, debounce, repeated taps with
unchanged coordinates, per-camera buffer overrides, first-frame handover,
failed-candidate fallback, rapid-request cancellation, the two-decoder limit,
idempotent labwc configuration, continuous preloading, warm-player reuse,
reverse selection, failed-preload retry, stale-frame rejection, loading feedback
before decoder shutdown, clearing on activation/cancellation, brief failure
feedback and nonblocking overlay communication. Offline-navigation tests also
cover both directions, cooldown/recovery, all-offline backoff and per-attempt
timeouts. Display tests cover fallback/custom modes, disabled/shifted/scaled
outputs, reconnects, bounded compositor queries, verified application and retry
backoff without false recovery counts. Automatic-mode tests use the actual HDMI7
EDID and synthetic Full HD/CTA/4K/high-refresh/interlaced fixtures, monitor swaps,
identity debounce, missing/corrupt EDID and preservation of fixed overrides. Live Linux
input-event injection verified `1 → 2 → 3 → 1` and `1 → 3`; desktop screenshots
confirmed all three camera images, and VLC reported DRM hardware decoding for
each. This is a functional check, not a long-duration stability test.

## Resource measurements

For ongoing monitoring, see the [optional analytics dashboard](analytics/README.md),
deployed at `http://192.168.65.19:8090/`. It adds a VC4 3D activity estimate from
kernel graphics-job tracepoints, plus CPU, memory, temperature and VLC frame
counters. H.264 decoder utilization remains unavailable.

`measure_resources.py` samples Linux total CPU, player CPU, proportional RAM,
available RAM, free CMA memory, temperature, and firmware throttling flags:

```sh
python3 ~/raspberry-player/measure_resources.py --seconds 30 \
  --label playback --output /tmp/camwall-playback.json
```

Total CPU uses 0–100% for all cores together; player CPU uses 100% per core
(up to 400% on this Pi). PSS shares library pages proportionally and excludes
some video/GPU allocations. The sampler's player totals include VLC and the
controller; audit the separate loading helper via the PID in
`camwall-loading.json` when accounting for its CPU/PSS. The sampler does not
measure GPU utilization.
See [the measured results and methodology](measurements/README.md).

On this Pi's VC4 driver, the inspected DRM `fdinfo` files did not expose GPU
engine busy-time counters. `vcgencmd measure_clock v3d` and `measure_clock h264`
report clock frequencies, **not GPU utilization percentages**. CPU/PSS measurements
alone cannot establish smooth playback or spare decoder capacity. Check VLC's
`frames lost` and `frames displayed` deltas, not only whether playback is active.
The read-only `/sys/kernel/debug/dri/0/hvs_underrun` counter can help detect display
underruns, but zero does not rule out every presentation or decoder problem.

Reference: [Raspberry Pi diagnostic commands](https://www.raspberrypi.com/documentation/computers/os.html#vcgencmd).


## Disable or remove

Disable autostart and stop playback:

```sh
mv ~/.config/autostart/camwall-player.desktop \
   ~/.config/autostart/camwall-player.desktop.disabled
systemctl --user stop camwall-player.service
```

To re-enable, rename the launcher back to `.desktop`. To uninstall after stopping:

```sh
rm -f ~/.config/systemd/user/camwall-player.service \
      ~/.config/systemd/user/camwall-display.service \
      ~/.config/autostart/camwall-player.desktop \
      ~/.config/autostart/camwall-player.desktop.disabled \
      ~/.local/bin/camwall-player-start \
      ~/.local/lib/camwall-player/camwall_player.py \
      ~/.local/lib/camwall-player/loading_indicator.py \
      ~/.local/lib/camwall-player/grid_player.py \
      ~/.local/lib/camwall-player/zoom_client.py \
      ~/.local/lib/camwall-player/screen_power.py \
      ~/.local/lib/camwall-player/display_guard.py \
      ~/.config/camwall-player/player.conf
systemctl --user daemon-reload
```

Backups remain under `~/.local/state/camwall-player/`.

The `Camwall-*` / `Lower` rule can be removed from labwc `rc.xml` after
uninstalling. Preserve other window rules and touch settings, then reload
labwc or log in again. The unused rule is harmless if left in place.
