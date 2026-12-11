# Project guidance

- [DisplayWall deployment and operations](DISPLAYWALL.md) is the project entry
  point for the Pi camera display, TrueNAS video paths and the sibling ESP32
  panel. [DisplayWall v1](DISPLAYWALL-V1.md) records the proposed shared UI,
  configuration, provisioning, releases and acceptance checks.
- The main application composes camera streams on TrueNAS; see `README.md`.
- `deploy/` contains the standalone go2rtc deployment and its own instructions.
- `raspberry-player/` contains the Raspberry Pi fullscreen display client,
  Python/evdev touch controller, user service, XDG launcher, installer, and usage
  instructions. It runs on the display Pi, not in the NAS container. Camera URLs
  use `cam_N_M` (main) / `cam_N_S` (substream). The sequence fallback uses
  cameras 1–4 followed by the composed `camera_wall` stream.
- Sequence handover uses at most two VLC decoders: the previous video remains
  live until oldrc statistics confirm frames from the candidate. The installer
  runs `setup_labwc.py` to add a preserving, idempotent `Camwall-*` / `Lower`
  window rule; labwc and `wlrctl` are required for activation.
- The local grid uses exactly four independent VLC sessions with H.264 inputs.
  Tap a tile to raise and fullscreen its existing window, then tap again to
  restore the snapped quadrant. Keep the four streams live through that switch.
  Keep the grid rules' `Lower` action last so reconnecting windows map behind
  a zoomed camera. Fullscreen state alone does not guarantee foreground
  stacking on labwc. Use the
  direct Vigi substreams and the small go2rtc `cam_4_pi` alias for Tapo. An
  offline tile retried in isolation must not disrupt the other sessions;
  grid retries back off 5/10/20/30 s and reset after displayed frames.
  Optional `GRID_ZOOM_URLS` loads a sharper H.264 stream behind the enlarged
  substream and raises it after displayed frames; it is a fifth decoder, is
  dropped on 15 s startup / 5 s stall, and must never disturb the four tiles
  or make the grid depend on the NAS. Vigi mains need a NAS H.264 transcode
  (the NAS zoom service; an earlier Frigate `cam_N_zoom` trial failed with VAAPI).
  Since 2026-12-10 standalone go2rtc (`deploy/`) replaces Frigate with the same
  stream names; Frigate stays stopped for rollback only. Detection, review and
  recording were intentionally dropped. `VLC_AVCODEC_OPTIONS={num_capture_buffers=8}`
  and `--no-disable-screensaver` are deployed; the Pi uses `cma-320`. CmaFree
  understates usable CMA (movable pages), so do not gate on it by default.
  See `raspberry-player/measurements/zoom-cma-20261210.md`.
  `GRID_ZOOM_API` switches the enlarged view to the camera-wall app's zoom
  service (`src/camera_wall/zoom.py`, `raspberry-player/zoom_client.py`): the Pi
  opens `camera_zoom` only after the NAS reports publishing; drag pans, double
  tap cycles 1/2/3×, single tap returns after 0.35 s. The NAS session lingers
  `GRID_ZOOM_LINGER_SECONDS` (60) after returning; re-enlarging resets the view.
  Opaque round overlay buttons (`loading_indicator.py` small OVERLAY surfaces,
  no input, styled like the panel's own strip button so the house exactly
  covers the panel's camera button) are hit-tested by the controller in the
  bottom-strip corners: grid house
  (home panel) and moon (screen off), zoom back/moon/−/+. Tiles are 640x360,
  packed at the top by labwc `ResizeTo`/`MoveTo` rules (Lower stays last), and
  VLC uses `--align=4`; the 80 px band below is the strip.
- The smart-home panel is the display's core; cameras are optional. The panel
  is the ESPHome host/SDL build in `../esp32-wall-panel` (`pi-display.yaml`,
  user service `wall-panel`, built on the NAS `../pi-builder`). With
  `HOME_PANEL_TITLE=pi-display` the controller starts in the panel view,
  releases its Goodix grab there (VLC keeps decoding behind the panel), and
  switches on local UDP `cameras`/`home` (`HOME_CONTROL_PORT` 47811) from the
  panel's camera button, its own house button, or a (re)started panel; it
  waits for the panel window to map and falls back to cameras if it vanishes.
  Never let the touchscreen stay ungrabbed while cameras are shown.
  `screen_power.py` darkens the DSI backlight via sysfs (and optional
  `SCREEN_OFF_OUTPUTS` via wlopm) while VLC keeps decoding; any touch wakes at contact and that touch
  selects nothing. Never disable outputs for screen-off (that would move VLC
  windows and trip the display guards). The BTT HDMI7 panel was dropped from
  the project on 2026-12-10 (no backlight control, no DDC/CI); do not add
  features for it. Its existing display guard settings were left unchanged.
- At the owner's request (2026-12-10) the Pi desktop's default-password popup
  is hidden per user with `~/.config/autostart/pprompt.desktop` (`Hidden=true`);
  the system `/etc/xdg/autostart/pprompt.desktop` and the SSH login notice
  (`/etc/profile.d/sshpwd.sh`) are unchanged. The `pi` password is still the
  default; delete that file to restore the popup.
- The owner unplugged the HDMI panel on 2026-12-10. The desktop taskbar then
  moved onto the camera grid, so `~/.config/labwc/autostart` (which replaces
  `/etc/xdg/labwc/autostart`) keeps pcmanfm-pi, kanshi and
  lxsession-xdg-autostart but omits `wf-panel-pi`. Keep those three lines when
  editing it; delete the file to restore the stock desktop with the taskbar.
- With the HDMI panel gone, the display guard was disabled on 2026-12-10 by
  commenting out `DISPLAY_OUTPUT` / `DISPLAY_MODE` in the private player config
  (`camwall-display.service` now exits as disabled). The recovery guard's
  desktop-reset path therefore never qualifies; its kernel-stall reboot path is
  unchanged. Uncomment both lines to re-enable it for a reconnected HDMI panel. NAS calls stay off the
  controller thread. The NAS pipeline crops VAAPI frames on the GPU
  (trixie FFmpeg 7.1; no hwdownload/hwupload), keeps `h=ow*ih/iw`, localhost
  zmq and the non-free Intel driver; `CAMERA_WALL_COMPOSE_ENABLED=false` runs it without the wall. The optional GPU
  trace collector costs ~10 points of total CPU while running; it was stopped
  and disabled on the deployed Pi on 2026-12-10 at the user's request
  (`sudo systemctl enable --now camwall-gpu-collector.service` restores it).
  Preserve the 90° Goodix mapping and DSI-1 labwc window rules. Use
  `PLAYER_MODE=sequence` in the same private configuration to roll back.
  See `raspberry-player/measurements/local-grid-20261201.md` before changing the
  grid's four-stream budget or adding a main stream.
- `loading_indicator.py` is a small GTK3/gtk-layer-shell child of the controller.
  Its non-interactive overlay acknowledges requested switches before decoder
  shutdown/startup can block. Send deduplicated JSON lines over a nonblocking
  pipe; hide after activation/cancellation and do not show background preloads.
  Keep GTK's event loop outside the touch controller. The player guide lists
  its Python GI/Cairo and GtkLayerShell typelib dependencies.
- `PRELOAD_NEXT=1` keeps the next camera decoding behind the current one; forward
  taps reuse it. The default when unset is 0 (on-demand loading). Never launch
  a third sequence decoder during retirement, reverse selection, or rapid taps. Poll
  background frame progress so stale historical counters cannot mark it ready.
- `PRELOAD_EXCLUDE` is a whitespace-separated list of stream basenames. If the
  visible or next stream is excluded, do not preload; explicit selections still
  use the normal two-decoder handover. After the GLES2 retest on 2026-11-26,
  the live Pi uses empty `PRELOAD_EXCLUDE=` with `PRELOAD_NEXT=1`, including
  `4 -> wall` and `wall -> 1`; the wall retains its 1000 ms cache. The installer
  example still excludes the wall for unmeasured installations. Its earlier
  300 ms cache and concurrent Vigi preload under software composition produced
  lost frames. See both the 2026-10-19 investigation and the GLES2 retest in
  the player measurements README; restoring `camera_wall` exclusion is the
  configuration-only rollback.
- `raspberry-player/measure_resources.py` samples Linux CPU/PSS/CMA/temperature;
  `raspberry-player/measurements/` stores controlled Pi results and methodology.
  Distinguish total CPU (100% = all cores) from player CPU (100% = one core),
  and exclude screenshots from performance runs because capture adds load.
- The 2026-10-19 live probe found cameras 1–3 using HEVC 848×480 at 25 fps,
  superseding the September H.264 source description. The four-stream trial
  reached 76–81% mean total CPU, 82.21°C and 3.32 MiB minimum free CMA, with
  lost frames. Production was restored to two decoders; do not enable all-camera
  preloading based on the older H.264 results. See `measurements/README.md`
  under `raspberry-player/` for the trial and the unchanged installed-code hashes.
  The 2026-11-26 GLES2 trial independently rejected all five configured streams:
  about 97% total CPU, 84.90 C, 10.05 MiB free CMA and increasing frame losses.
  Its guard stopped all trial decoders and restarted sequence mode. Keep
  that five-entry sequence at two decoders; see `measurements/preload-gles2-20261126/`.
- On 2026-11-26 all three Vigi substreams were re-probed as HEVC 848x480/25;
  their main aliases are HEVC 2880x1620/25. An isolated visible `cam_1_M`
  preview, with no background decoder, produced only 16.37 displayed fps,
  83.99% mean / 99.25% peak total CPU, 85.43 C and late/lost frames. The quality
  guard rejected it before starting a second main stream. Production config
  stayed byte-identical: `cam_1_S`–`cam_3_S`, next-camera preloading everywhere,
  at most two decoders. Main 2/3 were probed but not decoded in that trial.
  See `measurements/vigi-main-20261126/`. Do not treat `Using DRM Video Accel`
  alone as success when later HEVC hardware initialization fails.
- Later on 2026-11-26 the user changed Vigi substreams to H.264. Fresh probes
  confirmed all three as H.264 High, 848x480/25. Each VLC now opens `/dev/video10`
  (`bcm2835-codec-decode`); sequence mode retained its two-decoder handover.
  See `measurements/preload-h264-20261126/` for the current paired-stream
  measurements. Earlier mixed-HEVC capacity tests and the HEVC main-stream
  failure remain historical evidence; they do not measure all-H.264 capacity.
  The player code/config and source URLs were not changed by the retest.
  A low-CMA measurement guard stopped the first continuous cycle at the
  Tapo/wall pair; a separate settled follow-up completed that pair at 31 MiB
  minimum free CMA, without frame losses. The wall/Vigi follow-up also saw a
  brief stale-frame event with low CPU and contemporaneous brcmfmac SDIO RX
  errors. NAS traffic uses wlan0. Its active NetworkManager profile now uses
  802-11-wireless.powersave=2 and runtime power save off, without reconnecting
  or changing credentials/routes. This mitigation is not a proven driver fix;
  see the final validation window and rollback commands in the player README.
- Failed candidates are skipped in the last requested direction. Cache their
  unavailability for 30 seconds, including background failures, and then allow
  normal selection/preloading to retry. Try each candidate at most once per
  search, give each selected attempt its own 15-second deadline, and back off
  if none are reachable. Keep the old live picture if it is the only available
  choice. Never release a decoder slot before its bounded stop completes.
- `raspberry-player/analytics/` contains an optional read-only web dashboard and
  a root VC4 trace collector. Install on the Pi as its desktop user with
  `sh analytics/install.sh 192.168.65.19 8090`. Graphics activity is the union of
  BCL/RCL submission-to-completion intervals, not H.264 utilization. Keep the
  collector's dedicated tracefs instance isolated and the HTTP service unprivileged.
  See its README for validation, service names and removal.
- Keep credentials and private live configurations out of version control.
- The Pi also has a Waveshare `10.1-DSI-TOUCH-A`, enabled on 2026-11-26 with
  `dtoverlay=vc4-kms-dsi-waveshare-panel-v2,10_1_inch_a` under `[all]` in
  `/boot/firmware/config.txt`. It uses DSI1 / two lanes on the Pi 3B and a
  5 V/GND lead from the Pi's power header (confirmed by the user; not an
  independent display PSU). Native DSI-1 is 800x1280 portrait with Goodix I2C touch. The
  stock installed overlay/driver works; do not install old vendor driver scripts
  or use parameters for the different LCD (C) / four-lane models. The user
  confirmed output after reboot. Camera windows now route to DSI-1 with the
  preserving labwc action sequence MoveToOutput / Lower. Keep Lower last for
  preload handover; UnsetFullscreen / SetFullscreen are unsupported by the
  installed labwc and have been removed. Production touch selection uses
  `Goodix Capacitive TouchScreen`, with labwc mapping it to DSI-1, and
  `LOADING_OUTPUT=DSI-1` selects the same output for loading feedback by current
  Wayland/GDK geometry. DSI now uses persistent kanshi transform 90 (logical
  1280x800), with both-panel and DSI-only profiles. Goodix desktop calibration is
  identity `1 0 0 0 1 0` since 2026-12-11: labwc 0.20 already applies the output
  transform to touch, so the former `0 -1 1 1 0 0` rotated twice (taps landed
  vertically mirrored in the home panel; backup `rc.xml.before-touch-identity-20261211`).
  `TOUCH_ROTATION=90` maps raw player taps through inverted ABS_Y.
  Raw evdev bypasses compositor calibration, so keep all three settings aligned.
  HDMI guarding remains unchanged; mirroring is not configured. The rotated
  display uses `WLR_RENDERER=gles2` in the preserving user labwc environment:
  the stock Pi 3 launcher selected pixman, which saturated one compositor CPU
  core and caused severe visible stutter despite advancing VLC counters.
  The GLES2 desktop restart reduced wall-only total CPU from 53.92% to 8.57%
  in the initial comparison and the user confirmed improvement. Do not remove
  this override when updating touch/layout configuration. Renderer changes need
  a desktop restart; the player installer leaves this file intact. See the
  player README and `measurements/dsi-stutter-20261126/` for evidence and rollback.
- On 2026-11-26 the kernel recorded one undervoltage detection at 22:18:13 CET,
  normalised at 22:18:19; subsequent cached `rpi_volt` alarm samples were zero.
  The event preceded the 22:19:49 Wi-Fi power-save change. The user reports an
  official micro-USB supply but did not inspect its label or disconnect it;
  the HDMI panel's power source is unknown. Waveshare specifies typical 5 V /
  0.8 A input, supplied through the Pi here. Do not assume a separate panel PSU
  or infer which device caused a voltage dip from the alarm alone. This read-only
  check made no runtime/brightness/wiring changes. See `measurements/power-20261126/`.
  The `rpi_volt` hwmon alarm is a cached driver value; use that and kernel logs
  instead of synchronous firmware queries on this Pi.
- Visible VLC frame progress is polled every second; 15 seconds without progress
  reconnects the camera. The controller sends systemd watchdog heartbeats (30s).
  `sh raspberry-player/install-recovery.sh`, run as the Pi desktop user, installs
  a separate root guard for persistent VideoCore D-state waits, a 90s reboot-job
  deadline, and systemd hardware watchdog settings. See the recovery section in
  the player README. Never reboot on stream/network failure alone.
- `display_guard.py` runs separately in the desktop-user `camwall-display.service`,
  started/stopped with the player. With `DISPLAY_OUTPUT` and `DISPLAY_MODE` set,
  it checks `wlr-randr --json` every five seconds and restores the selected mode,
  origin, scale and orientation after drift or an observed reconnect. Deployed
  `DISPLAY_MODE=auto` reads checksum-validated EDID from DRM sysfs, requires two
  matching observations for a new identity and chooses a preferred progressive
  mode within the Pi 3B's 1920x1080/~60 Hz automatic limit. Missing/invalid EDID
  waits without applying the previous display's mode; fixed mode remains an
  explicit override. Never let a cached compositor fallback defeat native EDID.
  Verify the
  result, bound each command to two seconds and back off failed applications for
  30 seconds. The deployed HDMI7 uses `HDMI-A-1` and detects 1024x600; late panel power
  was observed leaving the compositor at fallback 1024x768 despite native EDID.
  Do not poll screenshots or firmware, restart VLC, or reboot for mode drift.
- A connected output can remain disabled after hotplug while VLC frame counters
  still advance and every mode commit fails. For that separate failure, the root
  recovery guard confirms fresh auto-mode diagnostics, at least three activation
  failures and 60 seconds of observation, plus connected/disabled DRM state and
  matching checksum-valid EDID, before restarting only the display manager.
  Persist a ten-minute desktop-reset cooldown and private evidence; never reset
  the desktop for missing EDID, disconnected panels, query errors, normal mode
  drift or camera/network errors. Preserve the existing kernel-only reboot gate.
- Analytics must not synchronously query the firmware: an uninterruptible ioctl
  can hang even a subprocess configured with a timeout.
- For player shell changes, run `sh -n raspberry-player/install.sh` and
  `sh -n raspberry-player/camwall-player-start`. Validate desktop/service files
  with Linux tools when available. Live playback requires the actual Pi desktop.
- For player Python changes, run
  `python3 -m unittest discover -s raspberry-player -p 'test_*.py' -v`.
- For application changes, run the relevant tests with
  `PYTHONPATH=src python3 -m unittest discover -s tests`.
- Keep this file and the affected README current when structure or commands change.
