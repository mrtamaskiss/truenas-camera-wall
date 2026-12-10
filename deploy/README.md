# Standalone go2rtc on TrueNAS SCALE

This deployment replaces Frigate and its embedded go2rtc. It keeps the stream
names used by the Raspberry Pi player, the camera_wall zoom service and VLC
(`cam_N_M`, `cam_N_S`, `cam_4_pi`, `camera_zoom`, `camera_wall` on
`rtsp://192.168.64.10:8554/...`). Object detection, review and recording are
not replaced; the owner chose to drop them on 2026-12-10. The pinned image is
`alexxit/go2rtc:1.9.14`; it includes FFmpeg for the small Tapo transcode.

## What changes for the display system

- Vigi grid tiles on the Pi read the cameras directly and are unaffected.
- The Tapo tile reads `cam_4_pi`, a 640×360 software transcode, now from
  standalone go2rtc. It stays empty during the switch.
- The zoom service reads `rtsp://127.0.0.1:8554/cam_N_M` and publishes
  `camera_zoom`; both keep working with the same names.
- Browser live view moves from the Frigate UI to `http://192.168.64.10:1984/`.

## Before switching

1. Keep a private copy of the Frigate configuration. Its `go2rtc: streams:`
   block already contains the direct camera URLs for `cam_1_M` … `cam_4_M`.
2. Sources must point to the cameras themselves. Never use
   `rtsp://192.168.64.10:8554/...` relay outputs as sources (that would loop).
   `cam_4_S` and `cam_4_pi` intentionally reference the local `cam_4_M`.
3. Create a persistent dataset, for example `<pool>/apps/go2rtc`, and note its
   `/mnt/...` path. Include it in snapshots/backups.
4. go2rtc needs TCP 1984 (web/API), TCP 8554 (RTSP) and TCP/UDP 8555 (WebRTC),
   which Frigate currently holds. Stop Frigate first (do not delete it), so
   rollback stays possible. Expect a short interruption of the Tapo tile and
   of the zoom service.

## Install

1. In TrueNAS, open **Apps > Discover Apps > menu > Install via YAML**.
2. Name the app `go2rtc`. Use `go2rtc.compose.yaml`, replacing
   `/mnt/CHANGE_ME/apps/go2rtc` with the dataset path.
3. Install the app. On first start only, it creates `/config/go2rtc.yaml` with
   empty `camera_zoom` and `camera_wall` receivers. It never replaces an
   existing config.
4. Open `http://192.168.64.10:1984/config.html`. Keep the `api`, `rtsp` and
   `webrtc` settings and fill `streams` as in `go2rtc.example.yaml`: copy each
   `cam_N_M` / `cam_N_S` URL from Frigate's `go2rtc: streams:` (without the
   outer `go2rtc` key). Do not copy Frigate's test entries (`cam_N_zoom`,
   `cam_1_zoom_vaapi`, `cam_1_zoom_cpu`) or the unused `camera_wall_slot_N`.
5. Click **Save & Restart**. The dataset mount preserves the edits.

Live `go2rtc.yaml` and `.env` files are gitignored; keep config exports private.
The web/API and RTSP endpoints have no authentication and are for the trusted
LAN only; do not forward them to the Internet.

## Verify

1. On `http://192.168.64.10:1984/`, open each `cam_N_M`, `cam_N_S` and
   `cam_4_pi`. `camera_zoom` and `camera_wall` stay empty until published.
2. Restart the `camwall` (zoom) app if it does not reconnect by itself, then
   enlarge a tile on the Pi and check the sharp picture, pan and zoom.
3. Check that the Pi's fourth tile returns (`cam_4_pi`, H.264 640×360).
4. Restart go2rtc once to confirm the config persists and clients reconnect.
5. Leave Frigate stopped. To roll back: stop go2rtc, start Frigate, restart the
   zoom app. Delete Frigate only after a few days without problems.

## References

- [TrueNAS custom app installation](https://apps.truenas.com/managing-apps/installing-custom-apps/)
- [go2rtc Docker deployment](https://github.com/AlexxIT/go2rtc/blob/v1.9.14/docker/README.md)
