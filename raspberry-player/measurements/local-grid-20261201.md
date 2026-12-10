# Pi 3 local four camera grid — 2026-12-01

Tested on the deployed Pi 3 Model B with both displays connected, the rotated
Waveshare DSI as the grid output, labwc using GLES2, and Wi-Fi. Four independent
VLC processes received RTSP directly from the cameras over TCP. Temporary labwc
rules placed one window in each quadrant. There was no wall RTSP input or wall
encoder. All four VLC processes opened `/dev/video10` and advanced their display
counters. Tile placement was checked before resource sampling, with no camera
images retained.

| Grid inputs | Four-stream sample | Mean / peak total CPU | Minimum free CMA | Peak temperature | Additional lost frames |
| --- | ---: | ---: | ---: | ---: | --- |
| Vigi 1–3 + Tapo (H.264 1280×720) | 7.13 s | 33.83% / 51.46% | 5.07 MiB | 72.52 °C | 0 / 0 / 0 / 0 |
| Vigi 1–3 + independent Vigi 1 session | 115.32 s | 34.26% / 64.38% | 43.02 MiB | 74.14 °C | 1 / 0 / 0 / 0 |

The first run stopped at the 10 MiB free CMA guard after all four tiles started.
The second used four H.264 848×480 streams at 25 fps, with 1000 ms VLC caching.
The displayed frame counts were 2883, 2887, 2889 and 2880 in the four-tile
sample. The user confirmed that all four tiles were visible. No new undervoltage,
SDIO Wi-Fi error or display underrun was logged during the all-Vigi run.

The duplicate was a separate RTSP connection and decoder. This measures the
decode and display load of a fourth similarly configured Vigi, but a different
scene and bitrate may affect the final network and decoding load. The trial
did not establish long-term stability or measure watts.

Both trials restored the original labwc configuration byte-for-byte, removed
the private test playlists and VLC logs, and returned to the normal player and
display services with two VLC windows. No camera or production player settings
were changed.

## Follow-up with a downscaled Tapo stream

After the Frigate configuration was saved and restarted, a live probe from the
Pi confirmed that `cam_4_pi` delivered H.264 High at 640×360 and 20 fps. Three
Vigi substreams ran directly from the cameras, and the Tapo used this go2rtc
output. All four VLC processes used `/dev/video10` and occupied their respective
quadrants on the Waveshare.

Over 100.05 seconds with four visible tiles, total CPU averaged 34.64% and
peaked at 59.43%. Free CMA stayed above 75.68 MiB and the temperature reached
73.06 °C. Display counts were 2502, 2502, 2499 and 2017, with one additional
lost frame on the Tapo and none on the Vigies. There were no new undervoltage,
SDIO Wi-Fi error or display underrun entries during the trial.

The original desktop config was restored byte-for-byte; the normal player
and display services returned with two VLC windows. This trial confirms
local grid playback with the downscaled Tapo, not the TrueNAS power or CPU
cost, or the long-term stability of a persistent grid mode.

## Touch and recovery validation

The installed grid implementation was first run under a bounded trial on the
Pi. Synthetic Goodix reports used the live rotation settings. Each quadrant
opened its corresponding VLC window fullscreen and returned to the grid on
the second tap. The four VLC PIDs stayed the same throughout. While camera 1
was fullscreen for about 19 seconds, the displayed-frame counters advanced by
468, 474, 479 and 385 frames. Free CMA stayed above 71.44 MiB and the peak SoC
temperature was 71.98 °C during this test.

Stopping the zoomed Tapo player returned the view to the grid. A second failed
connection left the Tapo tile unavailable while the three Vigi sessions kept
their original PIDs. When the valid Tapo source was restored, the fourth tile
became ready again.

A physical tap exposed a stacking issue. Labwc reported the selected window
fullscreen while newer tiles could still cover it. The player now raises the
selected VLC window before fullscreen, and the labwc rules lower newly mapped
tiles. After deployment, four in-memory display captures each matched the
selected camera across the enlarged view. All four VLC PIDs survived those
switches, and the final state was the four-tile grid. No captures were saved.
