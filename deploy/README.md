# Standalone go2rtc on TrueNAS SCALE

This deployment replaces Frigate's embedded go2rtc while preserving the camera
stream names and `rtsp://192.168.64.10:8554/camera_wall` used by camwall and VLC.
It relays streams without adding a transcoder, GPU mapping, or privileged mode.
The pinned image is `alexxit/go2rtc:1.9.14`.

## Before switching

1. Download the camwall configuration and keep a private copy of the Frigate
   configuration. In Frigate, find `go2rtc: streams:` and preserve the direct
   sources for `cam_a40ca720_1`, `cam_a70cabd8_1`, and `cam_a60caa40_1`.
   Include other cameras, such as `tapo`, if still used.
2. Sources must point to the cameras themselves. The existing
   `rtsp://192.168.64.10:8554/cam_...` URLs are relay outputs, not camera sources.
   Using these as inputs on the replacement server would create a loop.
   Likewise, a Frigate `rtsp://127.0.0.1:8554/...` input is not a direct source.
3. Create a persistent dataset in the TrueNAS UI, for example
   `<pool>/apps/go2rtc`. Note its actual `/mnt/...` path. The directory must be
   writable by the container. Include the dataset in your snapshots/backups.
4. Stop camwall and Frigate. Do not delete Frigate yet. The new server uses
   TCP 1984 (web/API), TCP 8554 (RTSP), and TCP/UDP 8555 (WebRTC), so these ports
   must be free on the NAS. Expect a stream interruption during the migration.

## Install

1. In TrueNAS, open **Apps > Discover Apps > menu > Install via YAML**.
2. Name the app `go2rtc`. Use the contents of `go2rtc.compose.yaml`, replacing
   `/mnt/CHANGE_ME/apps/go2rtc` with the dataset path you created.
3. Install the app. On first start only, it creates `/config/go2rtc.yaml` with
   an empty `camera_wall` receiver. It never replaces an existing config.
4. Open `http://192.168.64.10:1984/config.html`. In the built-in YAML editor,
   retain the `api`, `rtsp`, and `webrtc` settings. Add the camera entries from
   Frigate under the top-level `streams` key; do not copy the outer `go2rtc` key.
   Keep `camera_wall: []`. Use `go2rtc.example.yaml` as the structural reference.
5. Click **Save & Restart**. The writable directory mount preserves these edits
   across container restarts and replacements.

For a camera entry, replace `[]` with its real source, for example:

```yaml
streams:
  cam_a40ca720_1:
    - "rtsp://CAMERA_USER:URL_ENCODED_PASSWORD@CAMERA_IP:554/stream1"
  camera_wall: []
```

The example camera address is a placeholder, not a discovered URL. Prefer the
already working direct URL from Frigate. Resolve any Frigate-specific secret or
environment references locally: that container's environment is not inherited.
Do not add `ffmpeg:` transcoding sources unless the camera actually requires one.
Never commit real credentials. Live `go2rtc.yaml` and `.env` files are gitignored;
keep config exports private too.

The initial web/API and RTSP endpoints have no authentication and are intended
for a trusted LAN only; do not forward them to the Internet. If you enable API
authentication, update the HTTP healthcheck accordingly. The healthcheck tests
server responsiveness, not camera availability.

## Verify and switch back if necessary

1. On `http://192.168.64.10:1984/`, check each configured camera with its stream
   link. The empty `camera_wall` will not play until camwall starts publishing.
2. Start camwall. Its existing camera URLs and output publish URL can stay as
   they are, provided go2rtc runs on the same NAS/IP with the same stream names.
3. Open `rtsp://192.168.64.10:8554/camera_wall` in VLC. Check that the wall works,
   then restart go2rtc once to verify configuration persistence and reconnection.
4. Compare CPU and RAM usage with the same cameras and camwall settings. This
   migration removes Frigate processing; it does not change camwall encoding.
5. Leave Frigate stopped after verification. To roll back, stop standalone
   go2rtc first, start Frigate, and restart camwall if it has not reconnected.

Docker is not required on the workstation to edit these examples. Deploy and
verify the actual camera streams on TrueNAS; the example alone cannot verify
NAS permissions, camera passwords, port availability, or hardware acceleration.

## References

- [TrueNAS custom app installation](https://apps.truenas.com/managing-apps/installing-custom-apps/)
- [go2rtc Docker deployment](https://github.com/AlexxIT/go2rtc/blob/v1.9.14/docker/README.md)
- [go2rtc RTSP and publishing](https://github.com/AlexxIT/go2rtc/blob/v1.9.14/internal/rtsp/README.md)
