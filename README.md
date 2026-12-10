# TrueNAS Camera Wall

Dockerized FFmpeg camera wall for TrueNAS SCALE custom apps.

It reads multiple RTSP or HTTP camera inputs, renders them into one H.264 wall stream, and publishes that stream to an existing go2rtc RTSP ingest endpoint. It includes a small password-protected admin UI for editing cameras, output settings, and layout without SSH.

For the Raspberry Pi camera display and ESP32 Home Assistant panel, start with the [DisplayWall deployment and operations handbook](DISPLAYWALL.md). The [DisplayWall v1 specification](DISPLAYWALL-V1.md) covers the common home UI, household configuration and future installations.

The [Pi player installation guide](raspberry-player/README.md) covers both the local four-camera grid and the sequence mode that can show individual streams and the composed wall.

## Architecture

- `camera_wall.config` loads YAML, resolves environment variables and Docker secrets, and validates the wall layout.
- `camera_wall.ffmpeg` builds one FFmpeg command with a generated `filter_complex` graph.
- `camera_wall.input_health` tracks enabled, disabled, active, restarting, and failed camera states for the admin UI.
- `camera_wall.gpu` samples Intel GPU utilization with `intel_gpu_top` when the host exposes the required counters.
- `camera_wall.diagnostics` probes camera streams, output targets, and local GPU metric access for the admin UI.
- `camera_wall.workers` optionally starts one per-camera worker in either low-load remux mode or stabilized slot mode.
- `camera_wall.supervisor` preflights inputs, starts FFmpeg, logs a credential-masked command, and restarts the pipeline when FFmpeg exits, a camera recovers, or the admin UI applies a new config.
- `camera_wall.web` serves the admin UI and writes the private YAML config mounted at `/config/config.yaml`.
- Docker healthcheck reports healthy only while the supervised FFmpeg process is alive.

The wall uses a black 1920x1080 canvas by default. Each enabled input is scaled with `force_original_aspect_ratio=decrease`, padded to its configured cell, and overlaid at its configured position. Inputs are never stretched unless `preserve_aspect: false` is explicitly set. Each tile has a black offline placeholder under the live camera layer.

## Default Layout

| Input | Position | Size |
| --- | --- | --- |
| Camera 1 | top left | 960x540 |
| Camera 2 | top right | 960x540 |
| Camera 3 | bottom | 1920x540 |

Output defaults:

- 1920x1080
- 15 FPS
- H.264
- 5 Mbps
- RTSP publish URL: `rtsp://192.168.64.10:8554/camera_wall`

## go2rtc Setup

go2rtc RTSP ingest expects the destination stream to already exist. Add an empty stream to your go2rtc config:

```yaml
streams:
  camera_wall:
```

Then publish to:

```text
rtsp://192.168.64.10:8554/camera_wall
```

This project sends video only. If a player path requires audio later, add AAC audio in go2rtc or extend the FFmpeg command.

go2rtc is not replaced by this app. In the recommended setup, go2rtc remains the streaming broker: cameras can be normalized behind go2rtc URLs, the camera-wall app publishes one composed wall stream back to go2rtc, and viewers connect to go2rtc instead of the compositor container.

If RTSP worker slots are used without a custom template, add one empty go2rtc stream per camera slot too:

```yaml
streams:
  camera_wall:
  camera_wall_camera-1:
  camera_wall_camera-2:
  camera_wall_camera-3:
```

## Local Docker Compose

1. Copy the examples:

```sh
cp .env.example .env
cp config.example.yaml config.yaml
```

2. Edit `.env` and set real camera URLs. Do not commit `.env`.

3. Start the service:

```sh
docker compose up --build
```

4. Open the admin UI:

```text
http://localhost:8088
```

Use `CAMERA_WALL_ADMIN_USER` and `CAMERA_WALL_ADMIN_PASSWORD` from `.env`.

## Admin UI

The admin UI can edit:

- RTSP or HTTP camera URLs
- camera names, labels, enabled state, and cell positions
- output URL, resolution, FPS, bitrate, encoder, input decode, VAAPI/QSV options
- optional camera worker settings
- layout templates: auto, 3 wall, 2x2, 5 wall, grid, focus
- current status, per-camera input health, Intel GPU load, recent logs, masked FFmpeg command, and config download
- diagnostics for individual camera streams, the go2rtc output target, and Intel GPU metric permissions

Saving in the UI validates the full config, writes `/config/config.yaml`, and restarts only the supervised FFmpeg process. If your current config uses `${CAMERA_1_URL}` style environment variables, saving from the UI writes the resolved URL into the private config file.

The Status panel shows the supervised FFmpeg process state, PID, restart count, encoder, input decode mode, output URL, per-camera input health, GPU load when available, the masked generated FFmpeg command, and an in-memory log tail. Set `CAMERA_WALL_LOG_BUFFER_LINES` to change the retained log line count.

## Diagnostics

The admin UI includes checks that run without saving the config:

- Camera `Test` runs `ffprobe` against the current RTSP/HTTP URL and reports codec, resolution, FPS, pixel format, audio presence, timeout, auth, and connect errors.
- `Test Output` checks that the RTSP output host and port are reachable, which is useful for confirming go2rtc is listening on `8554`.
- `Test GPU` checks `/dev/dri`, the configured render device, `intel_gpu_top`, and whether GPU load counters are readable.

Diagnostic results mask credentials before returning data to the browser.

## Input Isolation

Input preflight is enabled by default. Before starting FFmpeg, the supervisor probes every enabled camera. Streams that pass the probe are included as real FFmpeg inputs. Streams that fail are omitted from the input list, but their tile remains on the wall as an offline placeholder.

If an omitted camera later recovers, the supervisor requests a controlled FFmpeg restart so the recovered stream can join the wall.

Environment variables:

```text
CAMERA_WALL_INPUT_PREFLIGHT_ENABLED=true
CAMERA_WALL_INPUT_PREFLIGHT_TIMEOUT=5
CAMERA_WALL_INPUT_REPROBE_SECONDS=30
```

This is practical isolation for startup and recovery failures while keeping one compositor process. go2rtc is still the preferred ingest/fanout layer.

## Camera Workers

Worker mode is optional. It starts a separate process for each enabled camera so one camera can fail without forcing the whole wall to reconnect.

For the strongest failure isolation, use direct compose mode:

```text
camera -> per-camera decoder -> in-process compositor -> one wall encoder -> go2rtc camera_wall
```

In compose mode, the final wall encoder never reads per-camera RTSP or UDP slot streams. A Python compositor keeps the latest frame from each camera, draws the configured wall, and feeds one continuous rawvideo stream into the final encoder. If a camera stalls, only that tile switches to its offline image while the final RTSP output keeps running.

Enable it in YAML or from the admin UI:

```yaml
workers:
  enabled: true
  mode: compose
  slot_transport: rtsp
  output_template: ""
  wall_input_template: ""
  udp_base_port: 15000
  udp_fifo_size: 4096
  stable_slot_bitrate: 2500k
  rtsp_transport: tcp
  fallback_enabled: true
  restart_delay_seconds: 5
  start_grace_seconds: 2
  retry_live_seconds: 15
  retry_probe_timeout_seconds: 3
  stall_timeout_seconds: 3
  freeze_timeout_seconds: 20
  wall_input_preflight: false
```

Compose mode is heavier than direct FFmpeg overlay because Python copies full YUV frames at the output FPS, but it removes the per-camera slot streams from the final FFmpeg input path. On camera reconnect, `freeze_timeout_seconds` keeps that tile offline while the decoder seeks the live edge and drops obvious buffered catch-up bursts. Set it to `0` to disable this hold. The final wall output can still use VAAPI/QSV/software according to `output.encoder`.

Stable slot mode is still available when you want the older per-camera slot topology:

```text
camera -> stable slot worker -> RTSP or UDP slot -> wall FFmpeg -> go2rtc camera_wall
```

In stable mode, each slot worker keeps writing a fixed-size, fixed-FPS local stream. It decodes the real camera in a restartable child process, repeats the latest live frame while the camera stalls, and switches that tile to an offline label when the frame is stale. The wall compositor keeps reading the same local stream, so one missing camera is less likely to stall the final RTSP output, but slot transport interruptions can still make FFmpeg reconnect.

Stable mode example:

```yaml
workers:
  enabled: true
  mode: stable
  slot_transport: rtsp
  output_template: rtsp://192.168.64.10:8554/camera_wall_slot_{index}
  wall_input_template: rtsp://192.168.64.10:8554/camera_wall_slot_{index}
  udp_base_port: 15000
  udp_fifo_size: 4096
  stable_slot_bitrate: 2500k
  rtsp_transport: tcp
  fallback_enabled: true
  restart_delay_seconds: 5
  start_grace_seconds: 2
  retry_live_seconds: 15
  retry_probe_timeout_seconds: 3
  stall_timeout_seconds: 3
  freeze_timeout_seconds: 20
  wall_input_preflight: false
```

The lower-load remux mode is still available:

```yaml
workers:
  enabled: true
  mode: remux
  slot_transport: udp_mpegts
  output_template: ""
  wall_input_template: ""
  udp_base_port: 15000
  udp_fifo_size: 4096
  stable_slot_bitrate: 2500k
  rtsp_transport: tcp
  fallback_enabled: true
  restart_delay_seconds: 5
  start_grace_seconds: 2
  retry_live_seconds: 15
  retry_probe_timeout_seconds: 3
  stall_timeout_seconds: 3
  freeze_timeout_seconds: 20
  wall_input_preflight: false
```

With `slot_transport: udp_mpegts`, the default empty `output_template` derives local slots from `udp_base_port`:

```text
udp://127.0.0.1:15000?pkt_size=1316
udp://127.0.0.1:15001?pkt_size=1316
udp://127.0.0.1:15002?pkt_size=1316
```

The wall reads matching local UDP inputs with larger receive buffers:

```text
udp://127.0.0.1:15000?fifo_size=4096&overrun_nonfatal=1
udp://127.0.0.1:15001?fifo_size=4096&overrun_nonfatal=1
udp://127.0.0.1:15002?fifo_size=4096&overrun_nonfatal=1
```

Lower `udp_fifo_size` reduces latency, but values that are too low can cause `Circular buffer overrun` and corrupt MPEG-TS packets. Raise it if local UDP slot packet drops show up in the logs. Keep `wall_input_template` empty unless you intentionally override the generated low-latency URLs.

You can still use the older RTSP worker-slot mode:

```yaml
workers:
  enabled: true
  slot_transport: rtsp
  output_template: rtsp://192.168.64.10:8554/camera_wall_slot_{index}
```

For RTSP worker slots, every generated worker stream must exist as an empty stream in go2rtc before the worker publishes to it. `{index}` is 1-based, and `{name}` is a URL-safe version of the camera name.

Remux mode is intentionally copy-only for live camera video. If a camera emits a codec that cannot be republished with `-c:v copy` to the selected slot transport, use `mode: stable` instead.

## Encoder Selection

Set `output.encoder` or `CAMERA_WALL_ENCODER` to one of:

- `software`: `libx264`, works everywhere, uses CPU.
- `vaapi`: `h264_vaapi`, uses Intel VAAPI encode via `/dev/dri`.
- `qsv`: `h264_qsv`, uses Intel Quick Sync via `/dev/dri`.

VAAPI defaults to constant-quality CQP mode because some TrueNAS Intel drivers only report CQP support. Adjust `output.vaapi_qp` or `CAMERA_WALL_VAAPI_QP`; lower values improve quality and increase bitrate. If your driver supports bitrate control, set `output.vaapi_rc_mode` to `cbr`, `vbr`, or `auto`.

For Intel hardware acceleration in Docker or TrueNAS, pass `/dev/dri` into the container. If hardware initialization fails, switch back to `software` first to confirm the camera URLs and go2rtc ingest are working.

## Zoom Service for the Raspberry Pi

The same image can serve the Pi's enlarged camera view: a sharp, live-cropped
H.264 stream made from a camera's main stream. It is off unless
`CAMERA_ZOOM_ENABLED=true`. Set `CAMERA_WALL_COMPOSE_ENABLED=false` to run only
the admin web server and the zoom service, without the wall compositor.

| Variable | Default | Purpose |
| --- | --- | --- |
| `CAMERA_ZOOM_TOKEN` | required | Bearer token for the zoom API, at least 16 characters; separate from the admin password |
| `CAMERA_ZOOM_SOURCES` | required | `1=rtsp://127.0.0.1:8554/cam_1_M 2=...`; camera id to source URL |
| `CAMERA_ZOOM_OUTPUT_URL` | required | go2rtc publish target, e.g. `rtsp://127.0.0.1:8554/camera_zoom` |
| `CAMERA_ZOOM_WIDTH` / `HEIGHT` | 1280 / 720 | Encoded output size |
| `CAMERA_ZOOM_QP`, `CAMERA_ZOOM_GOP` | 24, 25 | VAAPI CQP quality and keyframe interval |
| `CAMERA_ZOOM_MAX` | 4 | Largest zoom factor |
| `CAMERA_ZOOM_IDLE_SECONDS` | 30 | Stop a session without requests or heartbeats |
| `CAMERA_ZOOM_DEVICE`, `CAMERA_ZOOM_ZMQ_PORT` | `/dev/dri/renderD128`, 5556 | VAAPI device and local filter-control port |

API (on the admin port, `Authorization: Bearer <token>`):

- `POST /api/zoom` `{"camera": "1", "zoom": 2, "cx": 0.4, "cy": 0.6}` starts or
  updates the session and acts as the heartbeat. `cx`/`cy` are the view centre
  as fractions of the full frame; they are clamped to keep the window inside it.
- `POST /api/zoom/release` stops it; `GET /api/zoom` returns its status.
  `publishing: true` means FFmpeg is writing frames to go2rtc.

One session runs at a time; another camera replaces it. The pipeline is VAAPI
decode → `crop` → `scale_vaapi` → `h264_vaapi`; FFmpeg 7.1 (Debian trixie)
crops VAAPI frames in GPU memory.
FFmpeg's `zmq` filter receives live `crop` commands from a small built-in ZMTP
client bound to `127.0.0.1`, so panning and zoom-level changes do not restart
the stream. The crop height follows its width (`h=ow*ih/iw`) and offsets are
fractions of the free range, so one zoom change is a single command.
Measured on the i7-7700 for 20 s of the Vigi 2880×1620 HEVC main: ~0.8 s CPU
without cropping and ~22 s with libx264. For 10 s of the same main, the earlier
CPU crop (`hwdownload`/`hwupload`) used 2.12 s CPU and the GPU crop 0.46 s,
with 54 dB PSNR between their outputs.

Add an empty `camera_zoom:` stream next to `camera_wall:` in go2rtc and use
host networking (or equivalent) so the container reaches go2rtc and keeps the
zmq port local. The app requires the non-free Intel driver (see below).

## Input Hardware Decode

Set `ffmpeg.input_hwaccel` or `CAMERA_WALL_INPUT_HWACCEL` to:

- `software`: default, CPU decode.
- `vaapi`: VAAPI decode for each input, then `hwdownload` back to CPU filters.

The current stable pipeline still keeps scale, padding, labels, and overlay on CPU. With `vaapi` input decode, the path is:

```text
VAAPI decode -> CPU scale/pad/overlay/drawtext -> VAAPI encode
```

If a camera codec or driver rejects VAAPI decode, set `CAMERA_WALL_INPUT_HWACCEL: software` and apply again.

### Intel driver build

The image is based on Debian trixie (FFmpeg 7.1) and installs
`intel-media-va-driver-non-free`. The free
`intel-media-va-driver` on the deployed i7-7700 / HD 630 exposed only H.264
`EncSliceLP` and no `VAProfileNone: VideoProc`, so `scale_vaapi` failed with
"requested VAProfile is not supported". On 2026-12-10 a bookworm container with
the non-free driver ran VAAPI decode → `scale_vaapi=1280:720` → `h264_vaapi`
for 20 s on a Vigi H.264 848×480 substream and the HEVC 2880×1620 main stream
(rc 0, ~0.8 s CPU for the main). The same main transcoded with `libx264
-preset superfast` used ~22 s CPU in 20 s (about one core). Check `vainfo` for
`VAEntrypointVideoProc` and `VAEntrypointEncSlice` after changing base images.

## GPU Metrics

The image includes `intel_gpu_top` through the `intel-gpu-tools` package. When `/dev/dri` and the required Intel PMU/perf counters are available inside the container, the Status panel shows:

- total GPU load
- video engine load
- render engine load
- blitter/copy load
- current GPU frequency when reported

Environment variables:

```text
CAMERA_WALL_GPU_STATS_ENABLED=true
CAMERA_WALL_GPU_DEVICE=/dev/dri/renderD128
CAMERA_WALL_GPU_SAMPLE_SECONDS=5
```

If GPU load shows `unavailable`, video processing can still be using VAAPI. It usually means the container cannot read Intel performance counters. Depending on the TrueNAS host and kernel settings, `intel_gpu_top` may need root-equivalent container permissions, `CAP_PERFMON`, `CAP_SYS_ADMIN`, or a lower host `perf_event_paranoid` value.

## Credentials

Never put real passwords in `config.example.yaml` or commit them to git.

The admin UI stores camera URLs in the mounted private config file, typically:

```text
/mnt/tank/apps/camera-wall/config.yaml
```

Protect that dataset and do not expose the admin UI outside your LAN. The UI requires HTTP Basic Auth via `CAMERA_WALL_ADMIN_USER` and `CAMERA_WALL_ADMIN_PASSWORD`.

Use environment variables:

```yaml
inputs:
  - name: camera-1
    url: ${CAMERA_1_URL}
```

Or Docker secrets:

```yaml
inputs:
  - name: camera-1
    url: ${secret:camera_1_url}
```

With Compose:

```yaml
services:
  camera-wall:
    secrets:
      - camera_1_url

secrets:
  camera_1_url:
    file: ./secrets/camera_1_url
```

The app masks credentials when it logs FFmpeg commands.

## TrueNAS SCALE Installation

These steps target TrueNAS SCALE 26 custom apps. TrueNAS documents two custom app paths: the guided Custom App wizard and the advanced `Install via YAML` editor for Docker Compose syntax. Use the YAML path for this app.

1. Build and publish the image to a registry that TrueNAS can pull, for example GHCR:

```sh
docker build -t ghcr.io/YOUR_GITHUB_USER/truenas-camera-wall:0.12.1 .
docker push ghcr.io/YOUR_GITHUB_USER/truenas-camera-wall:0.12.1
```

2. On TrueNAS, create a dataset for the app config, for example:

```text
/mnt/tank/apps/camera-wall
```

3. Optionally seed your private config as:

```text
/mnt/tank/apps/camera-wall/config.yaml
```

If the file is missing, the container stays up and lets you create it from the admin UI.

4. In go2rtc, create the empty ingest stream:

```yaml
streams:
  camera_wall:
```

If you enable worker slots with `slot_transport: rtsp`, add the generated worker slots here too, for example `camera_wall_camera-1`, `camera_wall_camera-2`, and `camera_wall_camera-3`. The recommended `slot_transport: udp_mpegts` mode does not need go2rtc intermediate worker slots.

5. In TrueNAS, open `Apps`.

6. Open `Discover`.

7. Use the three-dot menu and choose `Install via YAML`.

8. Set the app name to:

```text
camera-wall
```

9. Paste this Compose YAML, replacing the admin password and URLs:

```yaml
services:
  camera-wall:
    image: ghcr.io/mrtamaskiss/truenas-camera-wall:0.12.1
    container_name: camera-wall
    restart: unless-stopped
    network_mode: host
    environment:
      CAMERA_WALL_CONFIG: /config/config.yaml
      CAMERA_WALL_WEB_ENABLED: "true"
      CAMERA_WALL_WEB_HOST: 0.0.0.0
      CAMERA_WALL_WEB_PORT: "8088"
      CAMERA_WALL_ADMIN_USER: admin
      CAMERA_WALL_ADMIN_PASSWORD: change-this-password
      CAMERA_WALL_LOG_BUFFER_LINES: "500"
      CAMERA_WALL_GPU_STATS_ENABLED: "true"
      CAMERA_WALL_GPU_DEVICE: /dev/dri/renderD128
      CAMERA_WALL_GPU_SAMPLE_SECONDS: "5"
      CAMERA_WALL_INPUT_PREFLIGHT_ENABLED: "true"
      CAMERA_WALL_INPUT_PREFLIGHT_TIMEOUT: "5"
      CAMERA_WALL_INPUT_REPROBE_SECONDS: "30"
      OUTPUT_URL: rtsp://192.168.64.10:8554/camera_wall
      CAMERA_WALL_BITRATE: 5M
      CAMERA_WALL_ENCODER: vaapi
      CAMERA_WALL_VAAPI_QP: "23"
      CAMERA_WALL_INPUT_HWACCEL: vaapi
      CAMERA_1_URL: rtsp://192.168.64.10:8554/cam_a40ca720_1
      CAMERA_2_URL: rtsp://192.168.64.10:8554/cam_a70cabd8_1
      CAMERA_3_URL: rtsp://192.168.64.10:8554/cam_a60caa40_1
      LIBVA_DRIVER_NAME: iHD
    devices:
      - /dev/dri:/dev/dri
    volumes:
      - /mnt/tank/apps/camera-wall:/config
```

Use `CAMERA_WALL_ENCODER: vaapi` or `CAMERA_WALL_ENCODER: qsv` in the environment block.

If the Status panel shows GPU load as unavailable but VAAPI encode works, enable privileged mode in the TrueNAS custom app or add the equivalent perf counter capability settings if your TrueNAS UI exposes them. Keep the app LAN-only when using elevated container permissions.

If you use the guided Custom App wizard instead of YAML, set the same image, environment variables, writable config mount, restart policy, host networking or equivalent port access, and GPU passthrough. TrueNAS shows non-NVIDIA GPU passthrough under the app resource settings when hardware is detected.

10. Click `Save`.

11. Open the admin UI:

```text
http://TRUENAS-IP:8088
```

12. Check logs. A healthy startup logs a masked FFmpeg command and `FFmpeg started with pid ...`.

13. Test from another machine:

```sh
ffplay rtsp://192.168.64.10:8554/camera_wall
```

## Compatibility Notes

- go2rtc RTSP ingest supports incoming RTSP, but the target stream must exist first with an empty source.
- Browser compatibility is simplest with H.264 video. This app encodes `yuv420p` for software mode and `nv12` for hardware encoders.
- RTSP input is forced to TCP by default for camera stability.
- FFmpeg reconnect options are strongest for HTTP inputs. For direct RTSP inputs without workers, the supervisor restarts the whole pipeline after FFmpeg exits. `ffmpeg.input_timeout_seconds` is disabled by default because some FFmpeg builds reject `-rw_timeout`.
- Input preflight prevents startup failure of one direct RTSP input from blocking the whole wall. With compose workers, `workers.wall_input_preflight` is ignored so camera recovery does not restart the final wall encoder.
- Compose workers are the recommended mode when VLC should keep the final wall stream open while one camera fails or recovers. They drop the last accepted frame immediately when a camera decoder restarts, use low-latency input flags, and hold reconnecting tiles offline for `workers.freeze_timeout_seconds`.
- Stable slot workers are useful for diagnostics and lower memory copying, but RTSP/UDP slot interruptions can still make the final FFmpeg input reconnect.
- Remux workers reduce load, but they still republish the camera bitstream and may briefly interrupt a wall input when switching between live and fallback publishers.
- Stream diagnostics use `ffprobe` with a Python-side timeout. A passing probe confirms that FFmpeg can read the camera stream, but it does not guarantee the long-running wall pipeline will never reconnect later.
- VAAPI uses CQP by default for broad Intel driver compatibility. In this mode `output.bitrate` is only a soft configuration value for non-VAAPI encoders; use `output.vaapi_qp` to tune VAAPI quality.
- VAAPI input decode can lower CPU use, but it still downloads frames before the CPU filter graph. It is intentionally optional because camera codecs and Intel driver support vary.
- GPU load is sampled with `intel_gpu_top`; unsupported metrics or missing perf counter permissions are reported as unavailable instead of failing the service.
- Hardware acceleration depends on the host kernel, `/dev/dri`, driver support, and the FFmpeg build. Use `software` as the baseline.

## References

- TrueNAS SCALE Custom App Screens: https://www.truenas.com/docs/scale/26/apps/installcustomappscreens/
- go2rtc streaming ingest and codecs: https://go2rtc.org/
- go2rtc streams examples: https://go2rtc.org/internal/streams/
- go2rtc hardware notes: https://go2rtc.org/internal/ffmpeg/hardware/
- intel_gpu_top manual: https://manpages.debian.org/bookworm/intel-gpu-tools/intel_gpu_top.1.en.html

## Development

Run unit tests:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```

Print the generated FFmpeg command without starting FFmpeg:

```sh
PYTHONPATH=src OUTPUT_URL=rtsp://192.168.64.10:8554/camera_wall \
CAMERA_1_URL=rtsp://user:pass@192.168.64.21/stream1 \
CAMERA_2_URL=rtsp://user:pass@192.168.64.22/stream1 \
CAMERA_3_URL=rtsp://user:pass@192.168.64.23/stream1 \
python3 -m camera_wall --config config.example.yaml --print-command
```
