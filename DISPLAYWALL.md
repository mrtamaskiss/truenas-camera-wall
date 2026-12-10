# DisplayWall deployment and operations

DisplayWall brings together the Raspberry Pi camera display and the ESP32 Home Assistant wall panel. The Pi currently shows a local camera grid on the Waveshare DSI display. The ESP32 runs the home controls on its own screen. The [DisplayWall v1 specification](DISPLAYWALL-V1.md) covers the common home screen on both devices, household configuration and managed updates.

The deployment details below describe the Pi grid installed on 2026-12-01 and the ESP32 source reviewed on 2026-12-10, through commit `7910e40`. Dates on the linked measurements identify the configurations used for those trials.

## Project map

| Component | Purpose | Source and runbook |
| --- | --- | --- |
| Raspberry Pi player | RTSP decoding, four VLC windows, touchscreen navigation, display and stream recovery | [Player install and operations](raspberry-player/README.md), [player code](raspberry-player/) |
| Pi measurements | CPU, frames, memory, thermals, Wi-Fi, touch and display recovery | [Measurement history](raspberry-player/measurements/README.md), [local grid trial](raspberry-player/measurements/local-grid-20261201.md), [optional GPU dashboard](raspberry-player/analytics/README.md) |
| TrueNAS compositor | Produces a separate RTSP stream containing a complete wall for the sequence fallback and other clients | [TrueNAS compositor runbook](README.md), [application source](src/camera_wall/) |
| Frigate and go2rtc | Frigate camera processing, RTSP aliases, and the lightweight Tapo stream in the original installation | [Tapo alias](raspberry-player/README.md#tapo-main-stream-alias), [Frigate RTSP restream](https://docs.frigate.video/configuration/restream/), [standalone go2rtc alternative](deploy/README.md) |
| ESP32 home panel | ESPHome firmware, LVGL views and native Home Assistant state and actions | [ESP32 wall panel runbook](../esp32-wall-panel/README.md), [firmware entrypoint](../esp32-wall-panel/esp-display.yaml) |
| Home Assistant package | Entity selection, state bundles and validated panel actions | [Home Assistant package](../esp32-wall-panel/home-assistant-wall-panel.yaml), [ESP32 project guidance](../esp32-wall-panel/AGENTS.md) |

The ESP32 links point to the sibling repository in the shared workspace. The two repositories retain their own setup, Git and release workflows.

## Current camera playback

```mermaid
flowchart LR
    V["Three Vigi H.264 substreams"] --> P["Pi player"]
    T["Tapo 720p source"] --> F["Frigate go2rtc cam_4_pi"]
    F --> P
    P --> D["Waveshare DSI display"]
    C["TrueNAS FFmpeg compositor"] --> G["go2rtc camera_wall"]
    G -. "Sequence fallback" .-> P
    HA["Local Home Assistant"] <--> E["ESP32 home panel"]
```

### Views and stream selection

| Setting | Operation |
| --- | --- |
| `PLAYER_MODE=grid` | Exactly four VLC sessions in row-major order. Tap a tile to raise and enlarge it. Tap the enlarged video to return to the grid. The four sessions stay open. Each failed stream reconnects independently. If the enlarged stream fails, the grid returns. Optional `GRID_ZOOM_URLS` replaces the enlarged substream with a sharper H.264 stream once it shows frames; `GRID_ZOOM_API` instead uses the NAS zoom service with drag-to-pan and double-tap zoom levels. Without the NAS the substream simply stays. |
| `PLAYER_MODE=sequence` | Previous/next on left/right taps, optional next-stream preloading, and at most two VLC sessions. The original list is Vigi 1–3, Tapo, then `camera_wall`. A foreground load shows a message and skips unavailable cameras. `SIGUSR1` and `SIGUSR2` navigate only in this mode. |

The grid reads the three Vigi `stream2` feeds directly at **848×480 H.264 High, 25 fps**. The fourth input uses `cam_4_pi` at **640×360 H.264 High, 20 fps**. The older Tapo source is H.264 at **1280×720** in the recorded probe. The Frigate/go2rtc `cam_4_pi` alias decodes, scales and encodes that source. The Vigi feeds keep playing if the Tapo alias or its NAS is unavailable.

VLC uses RTSP over TCP with audio disabled. The deployed grid cache is **1000 ms**. A warm window switch reuses an already decoded picture. Network buffering and capture-to-screen delay are separate from the time needed to switch windows.

### Raspberry Pi display setup

| Item | Recorded configuration |
| --- | --- |
| Player host | Raspberry Pi 3 Model B, 64-bit Raspberry Pi OS / Debian 13 Trixie, labwc/Wayland, VLC 3.0.23 |
| Camera display | Waveshare 10.1-DSI-TOUCH-A, DSI-1, native 800×1280, logical 1280×800 |
| DSI setup | `vc4-kms-dsi-waveshare-panel-v2,10_1_inch_a`, Pi 3 DSI1 two-lane variant |
| Orientation and input | kanshi transform 90, device-specific Goodix calibration and raw `TOUCH_ROTATION=90`. Keep the three aligned when changing placement. |
| Compositor | `WLR_RENDERER=gles2` in the desktop user's labwc environment |
| Secondary display | BTT HDMI7 at 1024×600, mapped USB touch, HDMI-A-1 auto mode guard |

The grid rules in [setup_labwc.py](raspberry-player/setup_labwc.py) send four named windows to DSI-1 and snap them to quadrants. `Lower` is the last action so a new or reconnecting tile opens behind an enlarged camera. The controller explicitly raises the chosen window before asking VLC to go fullscreen. A compositor state check can confirm fullscreen while other windows still cover it, so verify the visible result on the panel.

The [Pi installation guide](raspberry-player/README.md#install-or-update) lists the exact packages and desktop-user install commands. `sh install.sh --grid-output DSI-1` adds the grid rules and preserves existing labwc settings. Keep the private `~/.config/camwall-player/player.conf` at mode 0600. Set `GRID_STREAM_URLS` to four space-separated RTSP URLs in display order. Preserve the existing `STREAM_URLS` for fallback. Apply the settings with `systemctl --user restart camwall-player.service`. Set `PLAYER_MODE=sequence` and restart the same service to fall back. The sequence entry for the composed wall still requires the corresponding go2rtc stream.

## Frigate and TrueNAS video paths

The original installation has three distinct paths. Direct camera RTSP provides the Vigi pictures. Frigate's embedded go2rtc provides aliases and the downscaled Tapo picture. The separate TrueNAS Camera Wall app decodes and combines camera pictures into one H.264 stream published to an existing `camera_wall` go2rtc stream. Frigate Birdseye is a separate compositor. The last supplied Frigate configuration disabled Birdseye/restream while keeping the lightweight Tapo alias and the previously provisioned wall aliases.

```yaml
go2rtc:
  streams:
    cam_4_pi:
      - "ffmpeg:cam_4_M#video=h264#width=640#height=360"
```

The snippet assumes an existing private `cam_4_M` source. The recorded Frigate process list showed VAAPI arguments and `scale_vaapi` in detection processes on the Intel i7-7700 host. Output to a rawvideo pipe is part of the detection path. An encoder such as `mpeg1video`, `libx264`, `h264_vaapi` or `h264_qsv` identifies an encoding stage. The detection process arguments alone establish neither the success of hardware initialization for every feed nor the encoder used by the go2rtc alias. Verify each path using its own process and frame metrics. [Frigate video decoding](https://docs.frigate.video/configuration/hardware_acceleration_video/)

The NAS app supports direct FFmpeg composition, remux workers, stable RTSP/UDP slots and compose workers with a separate final encoder. The worker modes have different failure boundaries. In compose mode a per-camera decoder provides frames to a Python compositor, and the final encoder keeps writing a wall while one source is offline. The admin UI edits the mounted private YAML and probes inputs. Linux `/dev/dri` access and a compatible driver are necessary for the configured VAAPI/QSV paths. The detailed configuration, healthcheck, publishing and rollback commands are in the [TrueNAS runbook](README.md).

## Performance and power evidence

| Pi 3B trial | Observation |
| --- | --- |
| Rotated DSI, wall-only, pixman to GLES2 | Mean machine CPU dropped from 53.92% to 8.57% in the initial comparison. The user observed smoother playback. |
| One 2880×1620 H.265 Vigi main stream | 16.37 displayed fps, 83.99% mean machine CPU, 85.43 °C, with late/lost frames. The source was 25 fps. |
| Five legacy feeds together | About 97% machine CPU, 84.90 °C and 10.05 MiB minimum free CMA, with increasing frame loss. This trial used the legacy inputs. |
| Three direct Vigi streams plus 720p Tapo | 5.07 MiB free CMA after starting all tiles. The memory guard stopped the 7.13 s sample. |
| Four Vigi sessions, one duplicate source | In 115.32 s, 34.26% mean and 64.38% peak machine CPU, 43.02 MiB minimum free CMA, 74.14 °C peak, one additional lost frame. |
| Three Vigi streams plus 640×360 Tapo | In 100.05 s, 34.64% mean and 59.43% peak machine CPU, 75.68 MiB minimum free CMA, 73.06 °C peak, one additional lost frame. |
| Grid plus sharp 720p zoom decoder, 8 capture buffers, CMA 320 MiB (2026-12-10) | Five decoders for 60 s: 23.4% machine CPU, 46.9 MiB minimum CmaFree, 76.3 °C, grid tiles without loss. Sharp stream shown 2–4 s after enlarging. [Record](raspberry-player/measurements/zoom-cma-20261210.md) |
| NAS zoom service with pan/zoom (2026-12-10) | Sharp 1280×720 stream 5 s after the tap; zoom/pan applied on the NAS in 0.1–0.3 s plus the 1 s VLC buffer; 28.7% Pi CPU with five decoders, grid without loss; ~25% of one NAS core per session. [Record](raspberry-player/measurements/zoom-cma-20261210.md#nas-zoom-service-end-to-end) |

The last two samples used hardware H.264 decode on `/dev/video10`. A further live check confirmed advancing frame counters on all four sessions while one was fullscreen. A simulated Tapo failure left the three Vigi processes running, and the Tapo returned when its valid source was restored. The short trials characterize the tested inputs. Sustained uptime, full-resolution Pi 4/5 playback and electrical power consumption need separate measurements. [Grid trial](raspberry-player/measurements/local-grid-20261201.md) · [Earlier measurements](raspberry-player/measurements/README.md)

**CPU percentages and power are different quantities.** `measure_resources.py` distinguishes total machine CPU, where 100% covers all cores, from process CPU, where 100% covers one core. CMA is the physically contiguous memory used for buffers such as hardware-decoded frames. The VC4 collector measures graphics job activity. For UPS or solar planning, measure watts at the supply with the actual board, displays and brightness. An estimate of available runtime uses usable UPS energy in Wh divided by total measured W, including switch, access point, camera power, HA and conversion losses.

The DSI panel receives 5 V from the Pi GPIO power header in the recorded installation. One kernel undervoltage event on 2026-11-26 lasted about six seconds. Later cached voltage-alarm reads were zero. The HDMI display's separate power source and the supply label were unconfirmed. Compare the cached `rpi_volt` alarm, the kernel times, thermal values and supply readings before attributing a stall to power. Use the cached hwmon reading and kernel log on this Pi because a synchronous firmware query can block in the kernel. [Power measurements](raspberry-player/measurements/README.md#power-warning-with-two-displays--2026-11-26)

## Network and display troubleshooting

Use the desktop user to read the player and compositor state. Keep output local or redact site identifiers and RTSP credentials when sharing diagnostics.

```sh
systemctl --user status camwall-player.service camwall-display.service --no-pager
cat "$XDG_RUNTIME_DIR/camwall-player.json"
cat "$XDG_RUNTIME_DIR/camwall-display.json"
wlrctl toplevel list
wlr-randr --json
journalctl _SYSTEMD_USER_UNIT=camwall-player.service -n 50 --no-pager
```

| Symptom | Checks and recovery |
| --- | --- |
| One tile stops | Check that tile's status, frame age and connection path. A stale tile is retired and retried with a 5/10/20/30-second backoff. On the original installation, specifically check `cam_4_pi` if Tapo is the only one down. |
| All tiles stall or a whole remote wall stops | Check output/decoder state, LAN link and power. With an encoded remote wall, compare the same RTSP endpoint on another client and compare one source feed. A Pi-local grid has no common wall encoder. |
| Low CPU and increasing frame counters, visible stutter | Check the Wayland renderer and display timing. Preserve GLES2 on the rotated DSI panel. Use a short visual check outside the timing sample. |
| Wi-Fi drop or delayed reconnect | Check kernel `brcmfmac`/SDIO messages, Wi-Fi signal and retries, route and packet loss. Current Wi-Fi power saving is disabled as a measured mitigation. Verify camera RTSP reachability across VLANs, baseline on Ethernet, then compare Wi-Fi. |
| Need network priority | Size links using the sum of peak stream bitrates. Use stable DHCP assignments and allow the necessary local RTSP/HA traffic between networks. Apply Omada QoS or prioritization at a measured congestion point and repeat the same playback test. |
| HDMI image shifted after late panel power | The HDMI guard identifies an EDID in two matching observations, normally 5–10 seconds, and reapplies a compatible mode. Use the guard state to distinguish waiting for EDID from failed mode application. |
| Connected output stays black | The optional root guard can reset the desktop after independent DRM and verified EDID checks, repeated failed activation and a sustained fault. The separate machine reboot path requires a recognized persistent kernel wait. |
| Touch selects the wrong area or affects the wrong output | Compare labwc output mapping, Goodix calibration, `TOUCH_ROTATION` and the selected output. Confirm the HDMI desktop and the DSI player individually. |

The user service watchdog is 30 seconds. Grid VLC progress is checked per tile with a default 15-second stall deadline. A failed tile retries after 5, 10, 20 and then every 30 seconds; a displayed picture resets that backoff. The optional recovery guard is separate from VLC changes and normal hotplug. Review the [current recovery criteria and removal commands](raspberry-player/README.md#automatic-recovery) before installing that guard on another machine.

## ESP32 home panel and Home Assistant

The reference hardware is a Waveshare ESP32-S3-Touch-LCD-7 rev 1.2 with an 800×480 RGB display and GT911 touch. Retain the checked display timings, 16 MHz pixel clock, 80 MHz PSRAM and 12% LVGL buffer together. The board target uses 8 MB flash. The UI uses Roboto and a subset of Material Symbols with Hungarian labels. The timestamped build and OTA readings in the ESP32 project guidance are a reference for that revision's flash and static RAM use. Runtime heap, PSRAM and OTA-slot headroom for a common build need hardware testing.

### Pages and controls

- **Home and taskbar** summarize lights, openings, room conditions and printers. The clock opens settings. The alert sheet groups boiler, climate, humidity, car, fridge and Wi-Fi warnings and links to the relevant view.
- **Helyiségek** comes from HA areas, with room readings, openings, lights, covers, vehicles and dedicated cards. Use the area order/icon options in the HA package and the documented 12-room limit.
- **Biztonság** discovers suitable device classes, locks and alarm panels. **Eszközök** discovers lights and covers with an area, plus explicitly selected entities. **Jelenetek** lists labeled scenes and scripts.
- **Energy** shows boiler values and local history/trends. Room sensor labels and thresholds feed the available readings and alerts. Boiler-related direct sensor bindings and other exact installation details remain in the firmware source.
- **Printer details** include job progress, media, temperatures and diagnostics for the configured Bambu models. The existing compact state bundles reduced 104 native imports to two at the recorded migration. Model-preview images use the existing HA media path.
- **Climate, fridge and weather** now come from the HA package's dedicated catalogs. The December 9 source routes climate actions through the configured HA entity, supports a fridge door alert and shows hourly and daily forecasts. Vehicle roles likewise come from HA.

### Configure the household

Install the provided HA package as `/config/fali_panel.yaml` and include it once under `homeassistant.packages.fali_panel`. Check the HA configuration and restart Core when first adding the package include. For subsequent template and script edits, use the matching `template.reload` and `script.reload` actions as documented. Assign labels directly to the intended entities and assign their areas. The device needs Home Assistant's **Allow the device to perform Home Assistant actions** setting for control buttons. [HA installation and labels](../esp32-wall-panel/README.md#home-status-and-labeled-lists)

| Label | Effect |
| --- | --- |
| `Panel szobamérő` | Selects temperature and humidity sources and can include an unclassified room contact. |
| `Panel nyílászárók` | Adds relevant contacts outside the automatic security rules. |
| `Panel eszközök` | Adds selected devices to the panel lists, including switch entities used as lights. |
| `Panel jelenetek` | Selects scenes and scripts to show and run. |
| `Panel automatizmusok` | Selects automations for settings and schedule controls. |
| `Panel rejtett` | Excludes a known entity from the panel lists and guarded commands that use that list. |

Keep the stable `sensor.fali_panel_*` contracts and the payload prefixes when changing source entities. Current formats include `wp1:` for catalog rows, `wpa1:` for rooms, `wpc1:` for covers, `wpv1:` for vehicles, `wpp1:` for printers and separate `wpk1:`, `wpf1:` and `wpw1:` bundles for climate, fridge and forecast. HA scripts validate the currently eligible targets and supported operations. The C++ panel model converts the HA data to view state, and the UI waits for state confirmation on relevant controls. [Room and appliance setup](../esp32-wall-panel/README.md#helyiségek-rooms) · [Package source](../esp32-wall-panel/home-assistant-wall-panel.yaml)

### Build and recover the ESP32

TrueNAS is the current project's ESPHome builder and OTA target. The panel connects to HA for its runtime state. A trial compiling on the 2 GB HA Pi encountered out-of-memory and later kernel allocation failures. Preserve the working build system until an alternative has its own verified release path. The current local Git hook syncs ESPHome files, and OTA is a separate operation unless explicitly enabled. Credentials are bound through private `secrets.yaml`, and the OTA artifacts made from that source contain site-specific settings. The Home Assistant package has its own installation path. [Build, sync and OTA instructions](../esp32-wall-panel/README.md#sync-to-esphome) · [HA-host build trial](../esp32-wall-panel/README.md#home-assistant-migration-trial-deferred)

For an unavailable control, check that the correct HA entity and area are selected, the latest package scripts and templates are loaded, and the ESPHome device has permission to call HA actions. For a white screen or color cycling after OTA, the hardware runbook records a full power cycle as the first check. Use the saved working build and the ESPHome recovery workflow if the panel continues to fail.

## Verification commands and support records

In the camera-wall repository run the server and player suites independently.

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
python3 -m unittest discover -s raspberry-player -p 'test_*.py'
sh -n raspberry-player/install.sh
sh -n raspberry-player/camwall-player-start
```

In the sibling ESP32 repository run the host suite. It uses Python, Ruby and a host C++ compiler. The [ESP32 runbook](../esp32-wall-panel/README.md#useful-workflow) covers YAML checks and the ESPHome build. Use a matching HA version and isolated fixtures to validate changes to scripts and template sensors.

```sh
python3 tests/energy_trend_test.py
```

Record device and package versions, test duration, stream codec/resolution/fps, source paths by alias, topology, output mode and renderer, thermal and memory peaks, per-stream frame progress and any rollback. Back up the private player and labwc configs, the HA package and local household mappings, and the artifacts needed for the previous working build. Keep credentials, private snapshots and camera imagery out of version control and shared exports.
