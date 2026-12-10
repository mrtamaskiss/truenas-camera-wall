# Raspberry Pi overlap measurements — 2026-09-23

Pi 3 Model B, four cores, 1 GB RAM, 64-bit Raspberry Pi OS / Debian 13,
VLC 3.0.23 with DRM hardware decoding, labwc/Wayland, HDMI7 at 1024×600.
Sources came from Frigate's RTSP listener at `192.168.64.10:8554`.

## Controlled playback

Each row is a 25-second run sampled once per second. The normal touch controller
was stopped to keep the selected sources fixed. Standalone VLC processes used
the production decoder/output settings, with the candidate window lowered
behind the visible stream. No screenshots were taken during these intervals.
Cameras 1–3 are H.264 848×480; Tapo/camera 4 is H.264 1280×720.
Network caching was 300 ms for cameras 1–3 and 1500 ms for Tapo.

| Sources | Total CPU mean / peak | VLC CPU, one-core scale | VLC PSS mean | Free CMA mean |
| --- | ---: | ---: | ---: | ---: |
| Camera 1 | 10.45% / 27.80% | 21.11% | 27.54 MiB | 62.89 MiB |
| Cameras 1 + 2 | 17.02% / 36.06% | 45.01% | 38.29 MiB | 35.53 MiB |
| Tapo only | 15.37% / 31.59% | 42.44% | 30.11 MiB | 53.02 MiB |
| Camera 1 + Tapo | 23.91% / 40.38% | 70.55% | 41.44 MiB | 25.93 MiB |

Compared with camera 1 alone, adding camera 2 cost **6.57 percentage points**
of total CPU and **10.75 MiB** of VLC proportional RAM. Adding Tapo cost
**13.46 percentage points** and **13.90 MiB**. Compared with Tapo alone,
adding camera 1 cost 8.54 percentage points and 11.33 MiB.

Total CPU uses 100% for the entire four-core machine. The separate process CPU
column uses 100% per core, so 70.55% there is about 17.64% of total CPU capacity.
PSS is not total video memory: GPU/DRM allocations are not all charged to process
PSS. Free CMA is included separately and is affected by allocation history;
do not interpret a difference between these short runs as exact GPU usage.
Available RAM stayed above 499 MiB in the camera 1 + Tapo run. The highest
measured temperature was 59.07°C, and all firmware throttle flags were zero.

Raw results are in `controlled-*.json`. `dual-tapo-stats.json` contains VLC
counters before/after approximately five seconds with both streams active:
both advanced; Tapo reported zero frames lost at both endpoints. Camera 1's
lost-frame counter increased by three. These counters establish active decoding,
not a guarantee of perfect frame pacing or a reliable source-FPS measurement.

## Actual controller handovers

The deployed controller was then measured for 35 seconds while switching
`1 → 2 → 3 → 4 → 1 → 4 → 1`, with one second between completed switches.
All six succeeded. The old player stayed alive until the new player reported
at least two displayed frames and its window was activated. A 200 ms guard
then preceded stopping the old player. At most two VLC processes were observed
in both the resource samples and the status polling.

| Target | New player ready and activated | Request to old player fully stopped, observed |
| --- | ---: | ---: |
| 2 | 2647 ms | 3121 ms |
| 3 | 1447 ms | 1816 ms |
| 4 | 2151 ms | 2521 ms |
| 1 | 1756 ms | 2118 ms |
| 4 | 3463 ms | 3933 ms |
| 1 | 1547 ms | 2018 ms |

The second column measures candidate startup to activation. The third also
includes controller polling, the compositor guard, process termination and
100 ms observation granularity. Two-stream overlap therefore lasts roughly
1.8–3.9 seconds in this run; only one stream runs between switches. Startup
depends on buffer filling and when a decodable keyframe arrives.

Across the mixed single/dual playback interval, total CPU averaged 15.16%, with
a one-second peak of 29.38%. Player plus controller PSS averaged 47.53 MiB and
peaked at 60.10 MiB. Available memory remained at least 498.96 MiB. The highest
temperature was 58.53°C, with `throttled=0x0`. This mixed average is not a
steady-state two-stream measurement; use the controlled table for that.

Raw results: `live-switches.json`; transitions and status samples: `handovers.json`.
A separate visual check confirmed camera 1 remained on screen during Tapo
loading and Tapo was visible afterward. Screenshots were excluded from the
performance runs and kept out of the repository because they contain private
camera images. These are short functional/load checks, not a long-duration
stability test or a frame-by-frame recording proving zero black frames.

## Reproduce

Run `measure_resources.py` on the Pi under the desktop user:

```sh
python3 ~/raspberry-player/measure_resources.py --seconds 30 \
  --label normal-playback --output /tmp/normal-playback.json
```

Use the controller's SIGUSR1/SIGUSR2 commands from the parent README during a
handover run. For a controlled steady overlap benchmark, stop the controller,
launch two VLC processes with distinct `Camwall-*` titles and oldrc UNIX sockets,
and keep one below the other with the installed labwc rule. Use
`--intf=dummy --extraintf=oldrc --rc-fake-tty --no-one-instance --fullscreen`,
`--no-audio --rtsp-tcp --avcodec-hw=any --play-and-exit`, per-camera caching,
`--video-title=Camwall-BenchN`, and a unique `--rc-unix` path. Stop these temporary
processes before restarting `camwall-player.service`.

The sampler includes all VLC processes and the Camwall Python controller when
running. CPU from processes starting/exiting between sample boundaries may be
missing from the process CPU field, but is included in total system CPU.
GPU utilization and network bandwidth are not measured.

## Vigi stutter and GPU diagnostics

A subsequent user-reported stutter check found camera 3 running alone: the
previous handover had finished and there was only one VLC process. The initial
10-second spot check increased VLC's lost-frame counter by 22. Controlled
follow-up measurements were:

| Camera 3 configuration | Sample duration | VLC frames-lost increase |
| --- | ---: | ---: |
| 300 ms cache, Wi-Fi power save on | 30 s | 15 |
| 300 ms cache, Wi-Fi power save off, same running player | 30 s | 15 |
| 1000 ms cache, Wi-Fi power save restored on | 30 s | 0 |
| Same 1000 ms player, confirmation | 45 s | 0 |

This points to buffering/timing sensitivity, rather than establishing GPU
saturation as the cause. The exact upstream camera/restream/network timing
source is not isolated. Wi-Fi power save was restored to its original enabled
state because disabling it did not improve the measured counter. The Vigi
cache override was increased to 1000 ms, with approximately 700 ms of additional
buffering. Tapo remains at 1500 ms. These newer overrides supersede the settings
used for the CPU benchmark above; that benchmark has not been rerun with the
larger Vigi buffers.

GPU observability on this installed kernel/driver:

- The inspected labwc and VLC DRM `fdinfo` did not expose engine busy-time
  counters, so no GPU utilization percentage was obtained.
- `vcgencmd measure_clock v3d` and `measure_clock h264` return frequency only.
  Sampled values were about 267–300 MHz; one V3D snapshot was 0. None of those
  values should be converted to a utilization percentage.
- H.264 decoding used DRM hardware acceleration, as confirmed in VLC logs.
- `/sys/kernel/debug/dri/0/hvs_underrun` stayed at 0; firmware throttle flags were
  `0x0`. These exclude the reported counter conditions, not every GPU bottleneck.
- Raw before/after counters are in `vigi3-cache*.json`. Counter increments are
  not a frame-perfect measurement of visual smoothness or exact source FPS.

The earlier CPU headroom result did not prove smooth playback. In particular,
GPU memory, 3D rendering, fixed-function decoding and display scanout are
different measurements and should not be described as one measured GPU load.

Reference: [Raspberry Pi vcgencmd documentation](https://www.raspberrypi.com/documentation/computers/os.html#vcgencmd).

After applying the override to the normal touch controller, each Vigi camera
was checked again for 30 seconds after startup: cameras 1, 2 and 3 all reported
**zero additional frames lost**. Raw results are `vigiN-production1000.json`.
The temporary probe was stopped, normal touch navigation was restored, and the
Pi was left on camera 3. The deployed configuration was backed up before editing.

## Continuous next-camera preloading

`PRELOAD_NEXT=1` was enabled for a live trial on 2026-09-23, with the newer
1000 ms Vigi and 1500 ms Tapo buffers. Unlike the earlier overlap-only test,
the normal Python touch controller ran throughout. Each pair was measured for
30 nominal one-second samples, after both streams became ready. Resource
sampling adds some wall-clock overhead. Both VLC frame counters were read
before and after, and the process IDs were checked to remain unchanged.

| Visible + background | Total CPU mean / peak | Player + controller PSS mean | Lost-frame increment, both streams |
| --- | ---: | ---: | ---: |
| Camera 1 + camera 2 | 18.19% / 37.59% | 55.18 MiB | 0 / 0 |
| Camera 3 + Tapo | 25.83% / 36.53% | 59.54 MiB | 0 / 0 |
| Tapo + camera 1 | 27.40% / 54.65% | 59.38 MiB | 0 / 0 |

All samples had exactly two VLC processes. Available RAM stayed above 468 MiB;
maximum temperature was 59.61°C. Firmware throttle flags and the HVS underrun
counter were zero. This is not a measurement of GPU utilization, nor a
long-duration stability guarantee. See `preload-camera1.json`,
`preload-camera3.json`, and `preload-camera4.json` for raw samples.

Four warm forward switches (`1 → 2 → 3 → 4 → 1`) reused the preloaded process
in every case. Signal request to observed active-camera status took 138, 107,
122 and 177 ms respectively. The controller's own request-processing to window
activation took 22–30 ms. These are software-observed timings, not a camera
recording of physical touch-to-photon latency. Data: `preload-switches.json`.

The updated timeout/retry handling was subsequently deployed and checked with
21 passing unit tests, a cold reverse switch and a warm forward return. Details
are recorded in `preload-final-smoke.json`. Preloading remains enabled on the
Pi for the user trial. Set `PRELOAD_NEXT=0` in the live `player.conf` and restart
`camwall-player.service` to return to one stream between switches.

## Four-stream trial — 2026-10-19

The user requested a live test of keeping all four cameras running for fast
switching in both directions. The same Pi 3 Model B was running kernel
`6.18.50+rpt-rpi-v8`, with **256 MiB total CMA**. A fresh post-trial probe found
cameras 1–3 now sending **HEVC/H.265, 848×480, 25 fps**; camera 4 was still
H.264, 1280×720, 15 fps. The older H.264 results above therefore do not describe
the current Vigi sources. VLC logged hardware initialization failures for the
HEVC streams and continued with software-frame output. See
[probes](four-stream-20261019/probes.json),
[decoder excerpt](four-stream-20261019/decoder-excerpt.log), and
[environment metadata](four-stream-20261019/metadata.json).

The normal controller was stopped during the experiment. Standalone production
`Decoder` instances were started one at a time, with cameras 2–4 initially
lowered behind camera 1. Caches remained 1000 ms for cameras 1–3 and 1500 ms
for camera 4. Sampling used `measure_resources.snapshot()` without its firmware
query, and no screenshots were taken. The trial ran in a temporary user service
with a 240-second runtime cap and an `ExecStopPost` action to restart the normal
controller. The trial script also stopped its VLC children and restarted the
controller in `finally`.

| Run | Samples | Total CPU mean / peak | Temperature peak | Free CMA minimum | Lost-frame increments, cameras in order |
| --- | ---: | ---: | ---: | ---: | --- |
| Cameras 1 + 2 + 3 | 45 | 47.21% / 81.90% | 70.91°C | 64.56 MiB | 0 / 0 / 0 |
| All four, before switching | 90 | 75.81% / 98.16% | 81.67°C | 3.32 MiB | 5 / 5 / 6 / 23 |
| All four, after switching | 30 | 80.59% / 98.07% | 82.21°C | 9.29 MiB | 1 / 1 / 0 / 7 |
| Restored controller, cameras 1 + 2 | 20 | 27.73% / 51.46% | 71.98°C | 52.33 MiB | 0 / 0 |

Each sample follows a one-second sleep; process-memory reads and socket polling
add overhead. Sample counts are not exact elapsed seconds. The restored-controller
run records 21.54 seconds elapsed for 20 samples. Its temperature was still
cooling after the heavier trial, so these are not thermal steady-state comparisons.
Every row retained exactly its expected VLC process count. Available RAM stayed
above 297 MiB in the four-stream runs, but that did not prevent low free CMA.
Free CMA depends on allocation history, and CPU/PSS is not decoder utilization.
Firmware throttling flags were deliberately not queried; no inference about
throttling is made from temperature alone.

With all four decoders running, `1 → 2 → 3 → 4 → 1 → 4 → 3 → 2 → 1` reused
the same processes. All eight window activations succeeded in **28.5–91.2 ms**.
These are direct `Decoder.activate()` timings, excluding touch handling and
controller polling, not physical touch-to-photon measurements. All four frame
counters continued progressing. This establishes that the four-player experiment
worked, while the lost frames, high CPU, rising temperature and limited CMA
headroom argue against enabling it continuously with these source settings.
It is not a long-duration stability test.

The trial finished normally and the production service was verified healthy
on camera 1 with camera 2 preloaded, two VLC processes, no error and advancing
frames. Production code and configuration were not changed. SHA-256 hashes of
the installed player and tests match the local files, recorded in the metadata.
An experimental local all-camera controller was discarded after the load trial;
the normal 31-test suite still passes. Changing the Vigi substreams to H.264
and possibly reducing their frame rate is a candidate for a new trial, not a
change made as part of this experiment.

Artifacts: [trial samples, counters and switches](four-stream-20261019/trial.json),
[restored-controller samples](four-stream-20261019/baseline-two.json), and
[the one-off executed trial script](four-stream-20261019/bench.py). The script
is archived for reproduction and stops normal playback when executed; use the
bounded transient-service setup described above rather than importing it.

## Wall added as the fifth stream — 2026-10-19

The user asked for the current CPU load and to append
`rtsp://192.168.64.10:8554/camera_wall` to the selectable list. A fresh probe
confirmed that the wall is **H.264, 1920×1080, 15 fps**. The live configuration
was backed up privately on the Pi before updating only `STREAM_URLS`, preserving
the original four entries and appending the wall. The production controller code
and `PRELOAD_NEXT=1` setting were unchanged. The wall uses the existing 300 ms
default cache; Vigi and Tapo retain their 1000/1500 ms overrides. The repository's
example configuration was updated to match the five-entry order.

The Pi 3 has no dedicated HEVC decoder; the current Vigi playback falls back
to software, as recorded in the earlier trial. This hardware limitation is also
confirmed by a [Raspberry Pi engineer](https://forums.raspberrypi.com/viewtopic.php?t=243541).
It explains why hardware H.264 support should not be assumed to apply to H.265.
These measurements do not isolate a codec-only CPU penalty: the compared wall
also has a much larger frame size than the individual camera substreams.

| Visible + preloaded stream | Samples / elapsed | Total CPU mean / peak | Temperature peak | Minimum free CMA | Lost-frame increments |
| --- | ---: | ---: | ---: | ---: | --- |
| Tapo + Vigi 1, before adding the wall | 25 / 27.06 s | 31.51% / 36.00% | 68.22°C | 48.71 MiB | Not sampled |
| Wall + Vigi 1 | 20 / 22.41 s | 54.53% / 57.44% | 73.06°C | 8.95 MiB | Wall 0 / Vigi 1 |
| Tapo + wall | 20 / 22.41 s | 57.20% / 61.10% | 74.14°C | 26.95 MiB | Tapo 2 / wall 1 |

Total CPU uses 100% for all four cores together. Sampling used the existing
Linux snapshot function, with no firmware queries or screenshots. CPU includes
the full system, not only video decoding. Each interval retained exactly two
VLC processes; both frame counters advanced without process-ID changes in the
wall-pair runs. These short samples are not a long-duration stability test or
a physical recording of display smoothness. Small lost-frame increments were
observed, so zero-loss playback is not claimed.

Live navigation verified `1 → wall → Tapo → wall → Tapo`. The cold selections
took approximately 2.5–3.8 seconds from signal to observed active status. The
warm Tapo → wall change took **220.5 ms**, including signal handling and status
polling; the controller reported **53 ms** from processed request to activation.
The final state was healthy on Tapo with the wall ready in the background, count
5, two VLC processes, no controller error and no recoveries. Current VLC logs
confirmed DRM hardware decoding for both Tapo and the wall. Startup messages
included dimension/buffer warnings, followed by advancing frame counters.
The subsequent [last status check](wall-added-20261019/final-status.json) found
the wall visible and Vigi 1 preloaded, still healthy with two VLC processes.

Artifacts: [baseline samples](wall-added-20261019/baseline.json),
[wall probe](wall-added-20261019/wall-probe.json),
[switches, resource samples and frame counters](wall-added-20261019/verification.json),
[decoder excerpt](wall-added-20261019/decoder-excerpt.log), and the archived
[one-off update/verification script](wall-added-20261019/update.py). The last
file changes live configuration when executed; it is retained as trial evidence.

## Wall drop investigation — 2026-10-19

The user reported intermittent drops and asked whether they originated in the
composed wall or the Raspberry Pi. The production state was wall visible with
Vigi 1 decoding behind it. Both VLC counters were advancing, with no controller
recoveries. Historical lost-frame totals alone were not used as a current rate.

Fresh comparisons sampled the same running processes before and after each
interval. Only `measure_resources.snapshot()` was used: no firmware queries,
screenshots or camera-image recordings. New sessions settled for five seconds
after becoming ready before resource/counter sampling. The first row measured
the existing long-running session; subsequent rows restarted playback. These
are sequential practical comparisons, not randomized trials or thermal
steady-state measurements.

| Wall cache / playback | Samples / elapsed | Total CPU mean / peak | Wall lost-frame increase | Vigi lost-frame increase | Temperature peak |
| --- | ---: | ---: | ---: | ---: | ---: |
| 300 ms, wall + Vigi 1 | 60 / 72.13 s | 56.52% / 74.84% | 4 | 0 | 78.44°C |
| 1000 ms, wall + Vigi 1 | 60 / 72.53 s | 55.58% / 75.10% | 7 | 2 | 77.90°C |
| 1000 ms, wall alone | 60 / 67.69 s | 30.61% / 55.01% | 0 | — | 73.60°C |
| 300 ms, wall alone | 90 / 101.58 s | 31.09% / 53.03% | 6 | — | 70.91°C |
| Deployed fix: 1000 ms, wall excluded from preloading | 60 / 67.52 s | 30.38% / 44.95% | 0 | — | 69.83°C |

Total CPU uses 100% for all four cores. All rows maintained the expected one
or two VLC processes, unchanged process IDs and advancing frame counters.
The 1000 ms wall-only checks had zero *additional* lost frames after settling;
their startup lost-frame totals were nonzero and were not reset. This is not a
claim of zero losses during cold startup or handover. The final free CMA
minimum was 87.42 MiB, compared with 37.42 MiB in the original dual-player run.

A separate Mac VLC decoded the same live wall with VideoToolbox and dummy
video output, at a 300 ms cache. Two independent monitoring intervals of
approximately 210 and 150 seconds had zero reported lost frames and continuous
decoded/displayed counter progress. This supports a Pi playback-side component
to the observed drops. Dummy output does not test physical display smoothness,
and these counters cannot detect a frozen camera tile already encoded into
otherwise valid wall frames. The compositor's authenticated status endpoint
returned HTTP 401; its private internal state was not inspected or modified.

The Mac log contained a startup warning about a frame exceeding the initial
250000-byte RTSP receive buffer, and dummy-interface/window startup warnings.
VLC's [Live555 module](https://github.com/videolan/vlc/blob/3.0.x/modules/access/live555.cpp)
grows that receive buffer after truncation. This is distinct from the playback
cache in milliseconds, and zero lost-frame counters do not prove every startup
NAL unit was retained. Neither receive-buffer code nor the server encoder was
changed in this investigation.

Pi journal entries included late PCR, missing reference-clock and buffer-reset
messages. In VLC's [input timing code](https://github.com/videolan/vlc/blob/3.0.x/src/input/es_out.c),
a late clock update can reset timing and rebuffer, discarding buffered data.
The experiments indicate that a larger wall cache **and** avoiding concurrent
background decoding provide more playback margin here. They do not isolate the
precise CPU thread, codec driver, network-jitter or compositor contribution.
CPU headroom alone is not proof of decoder/display headroom.

Wi-Fi signal was approximately −54 to −55 dBm. Every interval had zero new RX
errors and TX errors. The generic `rx_dropped` counter increased by roughly one
per second even in the zero-video-loss runs; it was not treated as a count of
missing RTSP frames or proof of the cause. No Wi-Fi or firmware settings changed.

### Applied fix and validation

The player now supports `PRELOAD_EXCLUDE`, a whitespace-separated list of stream
basenames. When either the visible or next stream is excluded, persistent
background preloading is skipped. Requested handovers still use the existing
old-picture/first-frame activation flow and at most two decoders. The deployed
configuration is `PRELOAD_NEXT=1`, `PRELOAD_EXCLUDE=camera_wall`, and a 1000 ms
wall cache. Existing Vigi/Tapo buffers and the five-stream order are preserved.
The wall and Tapo (whose next entry is the wall) run alone between switches;
ordinary camera pairs retain forward preloading. An omitted exclusion setting
preserves the original behavior.

The larger wall cache adds approximately 700 ms of buffering over its previous
300 ms setting. Wall entry now loads on demand: measured request-to-active
times were 4.68–6.48 seconds, and wall exits to an individual camera took about
2.7–3.0 seconds. The warm `1 → 2` selection still took 241.5 ms observed, with
29 ms inside the controller. Seven requested selections succeeded, and the
final 67.52-second deployed-config sample had zero additional lost frames.
The last check showed the wall visible, one VLC process, fresh frame progress,
no error and no recoveries.

All **35** player tests passed locally and on the Pi, including the four new
exclusion tests plus the existing handover, decoder-limit and recovery checks.
Source and installed controller files were backed up before deployment; private
config backups remain only on the Pi. Live config permissions are still 0600.
The installed source hash is recorded in the deployment metadata.

Artifacts: [original 300 ms dual run](wall-drops-20261019/cache300.json),
[1000 ms dual run](wall-drops-20261019/cache1000.json),
[1000 ms single run](wall-drops-20261019/cache1000-single.json),
[300 ms single control](wall-drops-20261019/cache300-single.json),
[deployed-config confirmation](wall-drops-20261019/deployed-wall-excluded.json),
[Mac monitor 1](wall-drops-20261019/mac-monitor.json),
[Mac monitor 2](wall-drops-20261019/mac-single-monitor.json),
[Pi timing messages](wall-drops-20261019/timing-logs.json),
[deployment/navigation](wall-drops-20261019/deployment.json), and
[final metadata](wall-drops-20261019/metadata.json). This is a bounded diagnostic
and regression check, not a long-duration guarantee or a frame-by-frame visual
analysis of the wall's individual camera tiles.

## Touch loading feedback — 2026-10-28

The user requested immediate feedback after a camera-selection tap while a cold
stream loads. A static, small GTK3/gtk-layer-shell overlay now shows the target
camera name at the bottom of the old live picture. It is an overlay-layer surface
with keyboard mode `NONE` and an empty pointer input region. It clears after
candidate activation or cancellation, and briefly reports a requested-camera
failure for three seconds. Background preloading does not show it.

The helper runs its own GTK loop in a child process; the controller sends only
changed labels over a nonblocking pipe. This allows an acknowledged label to
render while the controller is stopping an obsolete VLC process. The controller
retains its existing touch-release recognition, two-decoder limit, handover,
buffer overrides, wall-preload exclusion and watchdog behavior. The live config
was byte-for-byte unchanged during deployment. Backups remain privately on the Pi.
The only missing runtime packages were the GtkLayerShell typelib and Python
GI/Cairo bridge; both were installed without a system upgrade.

All **44 tests passed locally and on the Pi**. New tests cover feedback before
obsolete-player shutdown, hiding only after activation, cancellation, silent
background preloads, brief failure feedback, nonblocking/failed pipes and bounded
helper shutdown. Shell syntax checks passed for the installer and launcher.

Live validation wrote absolute-coordinate and touch press/release events to the
actual BTT HDMI7 input device, using the normal controller input path. Three
ordinary cold-request acknowledgments were observed in **22.5–24.1 ms** after
release. A second quick request during cancellation updated the target label in
528.1 ms. These are software-observed status timings, not physical
touch-to-photon measurements. The old camera's displayed counter advanced by
22 frames while the wall's loading label was visible. Further selections,
including a warm forward change and a rapid change of destination, completed
with at most two VLC processes. The final state was the wall visible with one
decoder, the helper hidden, no error and no recoveries.

Temporary cropped screenshots were visually inspected during loading and after
activation: the dark label and yellow dot were above the old picture, then absent
from the new picture. The crops contain private camera imagery and were kept
outside the repository. They were taken before the separate idle-resource check.
Over a 20-second hidden-helper interval, the helper used **0 measured CPU ticks**
and **28.46 MiB PSS**; the wall's lost-frame counter did not increase. The static
label has no continuous animation. This short check is not a long-duration
playback stability test, and existing sampler player totals exclude this separate
GUI helper unless its PID is accounted for explicitly.

Evidence: [deployment and source hashes](loading-20261028/deployment.json),
[touch/resource validation](loading-20261028/validation.json),
[Pi test output](loading-20261028/tests.log), and
[last service/player/overlay status](loading-20261028/final-status.json).

## Offline camera skipping — 2026-10-28

The user reported getting stuck on unavailable cameras during navigation. Live
inspection found camera 3 playing normally, while camera 4 repeatedly failed to
become ready. The previous implementation retried the failed background stream
roughly every eight seconds and returned a failed requested selection to the
visible camera, rather than continuing in the chosen direction.

Failed candidates now enter a 30-second in-memory unavailability cooldown.
Forward/reverse selection and forward preloading skip entries in that cooldown.
A failed selected attempt advances to the next eligible camera in the same
direction, keeping the old picture live until a replacement is ready. Each
attempt has its own 15-second deadline, and a search never retries the same
failed entry twice. If the current live stream is the only available choice,
the player retains it and briefly reports that no other picture is available.
All-offline startup backs off instead of looping continuously. Once a cooldown
expires, normal selection/preloading can try that camera again; successful frame
progress clears its unavailability. Camera numbering and private live config
remain unchanged. State JSON adds `unavailable_indices`, using one-based indices.

The last working controller and tests were backed up before deployment. All
**55 tests passed locally and on the Pi**. Coverage includes both directions,
multiple unavailable entries, accumulated taps, background failures, cooldown
expiry/recovery, all-offline startup, retaining the only live stream, fresh
per-attempt deadlines, cancellation/reversal, old warm-player reuse and bounded
termination before any new decoder can be launched. A healthy return to the
visible camera does not show a false all-offline error when other choices remain.

Live validation used actual touch press/release events on the BTT input device,
with the genuinely unavailable camera 4 and the production five-entry list.
It verified:

- `3 → 4 unavailable → camera_wall` completed automatically after one tap, in
  12.07 seconds including the initial failed attempt and cold wall startup.
- `camera_wall → 3` skipped the known-unavailable camera 4 in reverse, in 3.22 s.
- `3 → camera_wall` skipped it forward on the next tap, in 6.30 s; the wall still
  loads on demand because of its existing preload exclusion.
- Camera 3's displayed-frame counter advanced by 30 while the failed attempt
  was being handled. The loading overlay followed the target changes and hid
  after activation. At most two VLC processes were reported throughout.

The validation returned to camera 3, then the pre-deployment selection, camera 2,
was restored. A later status check found camera 1 with camera 2 preloaded and
both progressing. The final deployed-code check preserved the then-visible
selection and recorded the current status separately. No camera, RTSP broker,
compositor, cache override, loading-overlay setting or watchdog configuration
was modified. First-time failure recognition can still require the readiness
timeout; the cooldown prevents repeatedly waiting on an already detected outage.
This is functional validation, not a long-duration availability guarantee or
image-content detection for a broker that keeps emitting frozen imagery.

Evidence: [deployment/source hash](offline-skip-20261028/deployment.json),
[native touch transitions](offline-skip-20261028/validation.json),
[Pi test results](offline-skip-20261028/tests.log),
[service/player/overlay status](offline-skip-20261028/final-status.json), and
[settled analytics after the initial validation](offline-skip-20261028/final-analytics.json).

## Late display power / fallback output mode — 2026-11-13

The Pi had been up for about two hours while the separately powered HDMI7 was
unavailable for an extended period. After panel power-on, labwc still reported
an unknown make/model and **1024×768 at 60.004 Hz**, with no native 1024×600 mode
in its cached mode list. The EDID could now be read: both 128-byte checksums were
valid and its detailed timings specified 1024×600. This is consistent with the
compositor retaining fallback output configuration from an unavailable display;
the precise driver/hotplug failure was not reproduced with a physical power cycle.

VLC itself was progressing: in the initial ten-second sample camera 1 displayed
247 additional frames and camera 2 displayed 249, with no additional losses.
Both processes remained alive, and the controller had no frame-stall recoveries.
An initial `grim` capture timed out after eight seconds. Applying
`wlr-randr --output HDMI-A-1 --on --custom-mode 1024x600@60Hz --pos 0,0 --scale 1
--transform normal` restored the native mode and screenshot capture without
restarting VLC, labwc or the Pi. The resulting private screenshots showed the
camera image filling the native output normally. This points to display/output
state rather than a stopped RTSP decoder; it does not directly measure physical
panel scanout. The touchscreen USB device was also absent during this visit;
HDMI mode correction does not restore an unplugged/unpowered USB data connection.

Added the independent desktop-user `camwall-display.service` / `display_guard.py`.
The deployed config now sets `DISPLAY_OUTPUT=HDMI-A-1` and
`DISPLAY_MODE=1024x600@60Hz`; all other config lines were preserved, mode 0600.
It polls output state every five seconds, verifies mode/position/scale/orientation,
repairs drift and reapplies after an observed disconnect/reconnect. Each command
has a two-second timeout; failed applications back off for 30 seconds. Missing
outputs wait. It does not capture images, query firmware, restart decoders or
reboot. The player service starts/stops this separate service, so compositor
queries cannot block touch handling. `wlr-randr` is now an installer dependency;
older configs remain unchanged by the installer and need both settings added.
See the [wlr-randr output configuration implementation](https://github.com/emersion/wlr-randr/blob/master/main.c)
and [labwc output integration guidance](https://labwc.github.io/integration.html).

All **67 tests passed locally and on the Pi**, including twelve new display
tests for fallback/custom modes, disabled/shifted/scaled/rotated outputs,
reconnects, timeouts, application verification and failed-application backoff.
Shell syntax and both installed systemd units also validated. The installed
helper SHA-256 is `d20a02849c619f36a8fce9dd28c688e24dc45523c892d0d2433774f3cc5f083a`.
The player Python file retained its prior
`4e1e83db7d8508daadeddc79e3488774e935a2d17d325b6b1292fea5d94cdb4e` hash.

For live regression, an attempt to inject the original fallback resolution was
rejected by the output API after the repair. That result is retained separately;
it is not counted as a successful fault injection. A subsequent supported
injection moved the output to `168,0`. The running guard restored `0,0` and
verified the native mode in **1.631 seconds**. VLC PIDs remained identical;
camera 1/2 displayed another 296/294 frames with **zero additional losses**
across the test and its ten-second follow-up. Final state was camera 1 visible,
camera 2 preloaded/ready, two VLCs, no player error and a hidden loading label.
The guard reported one verified repair and no error. A new physical
disconnect/reconnect remains untested; the same-mode frozen-scanout case cannot
be detected merely by checking reported output configuration.

A separate 20-second idle sample measured the entire display service, including
its `wlr-randr` children, at **0.182% of one CPU core / 0.045% of total four-core
capacity**. The persistent helper used **7.00 MiB PSS**. No screenshot was taken
during that interval; these are short samples, not long-term bounds.

Evidence: [original output state](display-20261113/wlr-randr.txt),
[EDID metadata](display-20261113/edid-metadata.json),
[manual mode repair](display-20261113/mode-apply.json),
[deployment and backup metadata](display-20261113/deployment.json),
[rejected resolution injection](display-20261113/mode-injection-rejected.json),
[automatic repair and video continuity](display-20261113/validation.json),
[live verification script](display-20261113/verify_display.py),
[service overhead](display-20261113/overhead.json),
[Pi tests](display-20261113/tests.log),
[final display status](display-20261113/final-camwall-display.json), and
[final analytics](display-20261113/final-analytics.json).
Private config backups and camera screenshots remain outside the repository.

## Automatic display recognition — 2026-11-13 follow-up

Replaced the production fixed-panel policy with `DISPLAY_MODE=auto`, retaining
fixed mode as an explicit override. The guard now reads checksum-validated EDID
from the selected DRM connector and identifies each display by a SHA-256 hash.
It selects the preferred progressive timing, with supported EDID alternatives
when that exceeds the Pi 3B automatic limit of 1920×1080 at about 60 Hz. New
identities need two matching observations. Missing/corrupt EDID or no understood
supported mode waits without applying the former display's configuration.
This preserves the late-power-on repair even when the compositor's cached mode
list still contains the original fallback modes. Decoder/controller code and
the independent service arrangement remain unchanged.

The reader covers EDID 1.x detailed, standard and several established timings,
CTA detailed timings and common progressive CTA VICs. It is not a full DisplayID
or EDID quirk implementation. Fixed overrides remain available for unusual
hardware. The field layout and timing interpretation are documented in the
[Linux EDID definitions](https://github.com/torvalds/linux/blob/master/include/drm/drm_edid.h)
and [DRM EDID reader](https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/drm_edid.c).

All **83 tests passed locally and on the Pi**. Sixteen added tests exercise the
actual 256-byte HDMI7 EDID, synthetic Full HD identification, HDMI7 → Full HD →
HDMI7 without config edits, identity debounce, incomplete/corrupt EDID, absent
outputs, a new display during failed-application backoff, interlaced rejection,
4K/high-refresh limits and CTA/standard timings. Previous fixed-mode and player
regressions continue to pass. A real Full HD monitor has not yet been connected;
those swap scenarios use simulated EDIDs and output commands, not physical swaps.

Production recognized the real panel as `Lontium Semi`, selecting
**1024×600 at 59.993 Hz** from its EDID in **5.668 seconds** after helper restart.
The already working 60 Hz output is within the matching tolerance and was left
alone. The player controller and both VLC PIDs remained identical throughout
deployment. Only `DISPLAY_MODE` changed in private config, preserving mode 0600
and all other lines; the previous helper, config and source files were backed up
on the Pi. Installed helper SHA-256:
`ff87bffe18a49c27db10a7e2566c44356ec4fd010cc753e8ea26f430edac22aa`.

Live regression in automatic mode then shifted output origin to `168,0`.
The running guard restored the native configuration in **4.862 seconds**,
with unchanged VLC PIDs. Both frame counters advanced by **374**, with **zero
additional losses**, across that test and its ten-second follow-up. This verifies
repair under the new recognition policy on the existing panel; physical cable or
power cycling remains separate from the simulated display-swap tests.

A separate screenshot-free 20-second idle sample measured the display service,
including its child queries, at **0.200% of one core / 0.050% of total four-core
CPU capacity**. Persistent helper memory was **9.03 MiB PSS**. This is a short
overhead sample rather than a long-term performance bound.

Evidence: [deployment and unchanged player PIDs](display-auto-20261113/deployment.json),
[actual panel identification](display-auto-20261113/edid-detection.json),
[automatic repair and video continuity](display-auto-20261113/validation.json),
[Pi test results](display-auto-20261113/tests.log),
[live regression script](display-auto-20261113/verify_display.py),
[helper overhead](display-auto-20261113/overhead.json), and
[final display state](display-auto-20261113/final-camwall-display.json).
No screenshots, credentials or private config copies are included in these artifacts.

## Black output after unplug/replug — 2026-11-22

The Pi was still running after about nine days of uptime. Following display
disconnect/reconnect, its EDID was valid and unchanged, but Wayland reported the
HDMI head **disabled**, DRM reported disabled scanout / DPMS Off, and no CRTC was
active. The player still reported fresh frame progress. This differs from the
earlier wrong-resolution case: frame-progress watchdogs cannot detect an inactive
physical output while VLC keeps accepting frames.

Every tested output-enable/mode request failed, including custom 59.993/60 Hz,
the advertised fallback mode and plain `--on`. `wlopm` had no enabled Wayland
output to target, and reconfiguring labwc did not restore it. The compositor log
repeated `drmCrtcGetSequence: Invalid argument` and swapchain test failures.
These identify a failed graphics/output state; they do not establish the precise
upstream driver defect or a power-supply cause. A transient undervoltage entry
was present from the previous day, not proof of the cause of this incident.

Restarting **lightdm / display-manager.service** restored the graphical session
without a machine reboot. The native panel mode returned as preferred
1024×600 at 59.993 Hz, and screenshot capture worked again. The user confirmed
that the picture was visible and continuous. Subsequent user navigation was
preserved during the helper deployment; the player code itself was unchanged.

The display helper now exposes output `enabled` state, the failed operation,
activation failure count and first failure time. The existing root recovery
guard separately checks this incident class even when video statistics are healthy.
Automatic desktop reset requires fresh auto-mode diagnostics, an identified
connected but disabled output, three failed activation attempts, and 60 seconds
of continuous observation. The root guard independently checks actual DRM
connected/disabled state and the same checksum-valid EDID. A root-owned persistent
ten-minute cooldown prevents rapid desktop-reset loops. A missing panel/EDID,
query error, ordinary enabled-output mode drift, or a camera/network failure does
not request that reset. The existing kernel-stall-only reboot gate is unchanged.
Desktop autostart restarts playback, initially at the first camera.

All **92 tests passed locally and on the Pi**. The added cases cover the
60-second/three-failure gate, independently healthy video, stale/future status,
disconnects, identity changes, query errors, boot grace, physical EDID/DRM
verification, persistent cooldown and failed desktop restart. Linux unit
validation also passed. Both installed helpers were backed up; private stream
config and the player Python hash remained unchanged. Updating the helpers/root
service did not change the running VLC PID.

The captured incident EDID and disabled-connector fixture were replayed through
the installed policy: no desktop reset was requested at 0, 30 or 59 seconds;
three failures at 60 seconds qualified. This replay did not call the restart
action. The actual desktop-restart command had already restored the original
incident; another complete desktop reset was not induced after the user confirmed
recovery. This is functional verification of this incident class, not proof that
every possible physical black-screen or future hotplug failure will be repaired.

Final production state had the wall selected, one VLC, healthy native output,
no helper/player errors and all three services active. The final video interval
advanced by **165 displayed frames with zero additional losses**. Installed hashes:
`display_guard.py` = `3d54cebc5232a324c0645852216143e20e694f250edff364356b9ab70903657b`,
`recovery_guard.py` = `a749995a8b6b24dcdce2dac008eea61446e05925745f43b5e8838f2b48b7ef0c`.

Evidence: [initial output state](black-screen-20261122/output.txt),
[failed enable/mode attempts](black-screen-20261122/enable-attempts.json),
[compositor error extract](black-screen-20261122/compositor-errors.txt),
[output after session restart](black-screen-20261122/after-session-output.json),
[deployment and backups](black-screen-20261122/deployment.json),
[Pi tests](black-screen-20261122/tests.log),
[recorded incident replay](black-screen-20261122/recorded-incident-replay.json),
[final video progress](black-screen-20261122/final-video-progress.json), and
[root guard's read-only diagnosis](black-screen-20261122/final-recovery-check.json).
Screenshots and private configurations remain outside the repository.

## Waveshare 10.1-DSI-TOUCH-A activation — 2026-11-26

The user connected a Waveshare `10.1-DSI-TOUCH-A`, including its separate 5 V/GND
supply, alongside the existing HDMI panel. Initially, the Pi exposed only HDMI
and no backlight/Goodix input. `display_auto_detect=1` was present, but the explicit
Waveshare overlay was absent. The installed 6.18 kernel already included the
matching stock overlay and drivers.

Backed up `/boot/firmware/config.txt` on the Pi, preserved its existing content,
and added `dtoverlay=vc4-kms-dsi-waveshare-panel-v2,10_1_inch_a` under `[all]`,
then rebooted once. This selects the Pi 3B's DSI1 / two-lane panel variant.
The previous configuration remains in
`/home/pi/.local/state/camwall-player/dsi-waveshare-20261126/config.txt.before-1795713448772894233`.
No legacy vendor installer, firmware upgrade or player-code change was required.

After reboot, DRM and Wayland reported **DSI-1 connected/enabled at 800×1280,
60.080 Hz**, with backlight `10-0045` at 255/255 and power enabled. Kernel logs
identified `waveshare,10.1-dsi-touch-a`, two lanes, and Goodix ID 9271. The
`10-005d Goodix Capacitive TouchScreen` input was present. HDMI-A-1 remained
enabled at 1024×600, and player status was healthy with two decoders and no error.
The user confirmed that the DSI panel was lit and displaying an image.

This was a boot-configuration/hardware activation, validated on the actual Pi;
no application-code tests were added. DSI is a second portrait desktop output,
positioned to the right of HDMI. Mirroring, landscape rotation, DSI camera-touch
selection and EDID-less DSI guarding were not configured by this change. Existing
HDMI guarding and BTT touch configuration remain in place.

Evidence: [native output, backlight, touch, kernel and player status](dsi-waveshare-20261126/after-boot.json).

## Camera playback moved to the larger DSI display — 2026-11-26

Moved all camera/preload windows to DSI-1 through the existing preserving labwc
`Camwall-*` rule. Its action order is now `UnsetFullscreen`, `MoveToOutput
output="DSI-1"`, `SetFullscreen`, `Lower`. Keeping `Lower` last retains the
two-decoder first-frame handover behavior. This is persistent compositor config
and survives player/login restarts; the existing installer leaves the rule intact.
Only the player service was restarted for the move; no Pi reboot was needed.

The loading helper now supports `LOADING_OUTPUT` and resolves the selected
Wayland output's position to a GDK monitor at startup. Production sets
`LOADING_OUTPUT=DSI-1`, and switches the grabbed camera-control device to
`Goodix Capacitive TouchScreen`. Labwc also maps that named Goodix device to
DSI-1. The original HDMI touch mapping and HDMI display guard were preserved.
All other stream configuration was kept, mode 0600. Prior labwc config, player
config and helper/source copies were backed up on the Pi.

Both private output captures were visually inspected: camera 1 appeared on
the DSI panel, while HDMI displayed the desktop. Portrait orientation and video
aspect ratio were retained, so the landscape video is letterboxed vertically.
No mirroring or output rotation was introduced.

All **92 existing tests passed locally and on the Pi**. Native Goodix event
injection verified **1 → wall → 1**, with the wall taking 7.178 seconds and the
return 2.161 seconds in this short check. A visible loading state reported
DSI-1 with a selected GDK monitor, and hid after activation. At most two VLC
processes were observed. Settled playback returned to camera 1; the loading
label was hidden. These are functional handover checks, not a latency guarantee.

Installed helper SHA-256:
`fa8b95e81cbfa249f1d66659003a19e4ba783db500c99d12ee6027f72611b7f0`.
Player/controller code retained its prior
`4e1e83db7d8508daadeddc79e3488774e935a2d17d325b6b1292fea5d94cdb4e` hash.

Evidence: [deployment and backup metadata](dsi-camera-20261126/deployment.json),
[native Goodix transitions](dsi-camera-20261126/native-touch.json),
[persistent window rule](dsi-camera-20261126/labwc-rule.xml),
[Pi tests](dsi-camera-20261126/tests.log), and
[final player state](dsi-camera-20261126/final-camwall-player.json).
Camera screenshots and private player configuration remain outside the repository.

## DSI landscape orientation and rotated touch — 2026-11-26

Changed DSI-1 from portrait to **transform 90**, providing a **1280×800 logical
surface** while retaining the native 800×1280 panel mode. The existing desktop
kanshi process now loads persistent `camwall_both` and `camwall_dsi` profiles;
SIGHUP applied the saved layout without a Pi reboot. With HDMI attached, DSI
remains to its right at 1024,0; the DSI-only profile uses origin 0,0. HDMI's
native mode and its independent guard remain unchanged. The user confirmed the
physical orientation was correct.

Goodix desktop touch uses a device-specific labwc matrix `0 -1 1 1 0 0`.
The camera controller grabs raw evdev events before that calibration, so added
`TOUCH_ROTATION` (0/90/180/270, default 0). At 90 degrees the visual horizontal
coordinate comes from inverted normalized ABS_Y, rather than ABS_X. Dropped
reports resynchronize that same selected axis, and unchanged coordinates remain
stateful across repeated taps. Production sets `TOUCH_ROTATION=90`; other stream
config is preserved. The prior controller/config/layout files were backed up.

All **96 tests passed locally and on the Pi**, including rotation direction,
axis selection, repeated taps, dropped-report resynchronization and invalid
rotation values. Native Goodix injection held raw X at 80% while changing raw Y:
80% Y selected the visual left half (**1 → wall**, 4.165 s); 20% Y selected the
visual right half (**wall → 1**, 5.205 s). At most two VLC processes were observed,
and the final player and HDMI guard had no error. The loading helper still
selected DSI-1 and hid after activation. These handover timings are short checks,
not performance bounds.

Installed player SHA-256:
`d5eb3cbfb4d984b46c2e756a45eacb3592913f49ef6f9aeb078b51a6d14d8405`.
Evidence: [deployment and backup metadata](dsi-landscape-20261126/deployment.json),
[saved kanshi layout](dsi-landscape-20261126/kanshi.conf),
[Goodix calibration/window routing](dsi-landscape-20261126/labwc.xml),
[native rotated touch](dsi-landscape-20261126/rotated-touch.json),
[output state](dsi-landscape-20261126/outputs.json), and
[Pi tests](dsi-landscape-20261126/tests.log).
Private screenshots and stream configuration are excluded.

## DSI landscape stutter — 2026-11-26

After the landscape change, the user reported a nearly frozen picture. The
selected stream was `camera_wall`, with one VLC process and no background
preload. Player heartbeats and frame counters remained fresh; no persistent
kernel D-state or HVS underrun was observed. Free CMA was about 74 MiB, so this
was not the earlier four-decoder CMA exhaustion.

The actual desktop process inherited `WLR_RENDERER=pixman` from the installed
`/usr/bin/labwc-pi`: that launcher forces software rendering for models which
its `gpu_has_mmu` check classifies below Pi 4. A 20.13-second wall-only sample
measured **53.92% total CPU**, **97.90% of one core for labwc**, **96.51% of one
core for VLC**, and **81.67 °C** at the end. VLC still counted 332 displayed
frames with no additional losses. Those counters did not describe the visible
stutter reported by the user. The graphics trace reported zero GPU job activity.

Backed up the user labwc environment, preserved keyboard settings, and added
`WLR_RENDERER=gles2`. Stopped the player and restarted only the display manager;
the existing desktop launcher brought the player back. The native panel mode,
transform 90, Goodix calibration, touch rotation, HDMI guard and two-decoder
limit were preserved. The user confirmed the picture was smoother.

The first stable GLES2 wall-only sample covered **42.77 seconds**:

| Measurement | Pixman before | GLES2 after |
| --- | ---: | ---: |
| Total CPU, all cores | 53.92% | 8.57% |
| labwc CPU, one core | 97.90% | 6.56% |
| VLC CPU, one core | 96.51% | 6.28% |
| Temperature | 81.67 °C at end | 75.21 °C mean |
| Additional VLC lost frames | 0 | 0 |

The after sample counted 644 displayed frames, about 15 fps, with one decoder.
The VC4 graphics collector reported active GPU jobs (23.43% in its final
two-second window). The sampler adds some CPU overhead; screenshots were taken
only outside measurement intervals. This is an observed before/after including
a desktop restart, not an isolated renderer microbenchmark or a guarantee that
the source itself never freezes. It does not add HEVC hardware decoding.

A second stable wall-only run covered **58.70 seconds**, with **8.59% total
CPU**, **6.64% of one core for labwc**, **6.08% of one core for VLC** and
**73.29 °C mean temperature**. It counted another **879 displayed frames and
zero additional lost frames**, with one decoder throughout.

The session log also exposed two unsupported actions in the previously saved
DSI routing rule. Removed `UnsetFullscreen` / `SetFullscreen`, which labwc had
been ignoring, and retained `MoveToOutput output="DSI-1"` followed by `Lower`.
No player code or decoder configuration was changed.

After reloading that cleaned rule, a forward selection from the wall loaded
camera 1 in **1.575 s**, and a reverse selection restored the wall in **6.089 s**.
At most two VLC processes were observed during handover. The final state had
one wall decoder, fresh frame progress, hidden loading feedback and both user
services active. A private DSI capture verified the landscape wall picture;
the HVS underrun counter remained zero. No Python or shell code changed, so
verification used these live measurements, XML/routing checks and user feedback
rather than rerunning the unchanged application test suite.

Evidence is in [dsi-stutter-20261126/](dsi-stutter-20261126/): the initial
resource sample, after samples, deployed renderer/routing settings and final
status. Private camera captures and player configuration are excluded. The
[labwc configuration reference](https://github.com/labwc/labwc/blob/0.20.1/docs/labwc-config.5.scd)
documents the environment file, and the
[action reference](https://github.com/labwc/labwc/blob/0.20.1/docs/labwc-actions.5.scd)
lists the supported routing actions.

## Next-camera preloading after the GLES2 fix — 2026-11-26

Retested capacity on the same Pi 3B / landscape Waveshare DSI setup after
switching the compositor from Pixman to GLES2. The production list contains
five selectable streams: cameras 1–4 and the composed wall. The isolated trial
stopped the normal controller, started the wall first, then added cameras 1,
2, 3 and 4 one at a time. Production player code and private configuration were
backed up or fingerprinted; the trial's `finally` stopped all five decoders and
successfully restarted the unchanged service.

The executed [bench.py](preload-gles2-20261126/bench.py) bounds each command and
readiness wait, samples CPU/PSS/CMA/temperature without firmware queries, and
stops on stale counters, ten additional lost frames, low available/CMA memory,
or sustained CPU/temperature limits. A transient user unit also had a five-minute
runtime limit. No screenshots were taken during performance measurements.

| Simultaneous streams | Total CPU mean / peak | Temperature peak | Minimum free CMA | Additional lost frames |
| --- | ---: | ---: | ---: | --- |
| Wall alone | 8.72% / 16.35% | 70.91 °C | 71.03 MiB | Wall 1 |
| Wall + camera 1 | 27.25% / 51.97% | 76.83 °C | 68.89 MiB | Wall 0; camera 1: 2 |
| Wall + cameras 1–2 | 45.58% / 69.48% | 80.59 °C | 64.73 MiB | All 0 |
| Wall + cameras 1–3 | 82.84% / 96.56% | 84.90 °C | 59.20 MiB | Camera 3: 3; others 0 |
| All five, aborted after two samples | 96.69% / 96.99% | 84.90 °C | 10.05 MiB | Cameras 1/2/3: 1/10/6; wall and camera 4: 0 |

The five-stream stage stopped on its loss guard. The four-stream stage already
had little CPU/thermal headroom. GLES2 improved display composition substantially,
but does not make permanent all-stream preloading a stable choice with these
sources. No all-stream mode was added to the production controller. The last
stage is a short overload observation, not a sustained-capacity estimate.

The next-camera alternative uses the existing two-decoder controller. Its
production change is only `PRELOAD_EXCLUDE=` (empty), retaining `PRELOAD_NEXT=1`,
the existing cache overrides, offline cooldown/skipping, loading feedback and
watchdogs. This permits `4 → wall` and `wall → 1` to preload too. The installer
example retains the conservative wall exclusion for installations without a
verified GPU compositor; the live GLES2 Pi uses the measured override.

Validated the configuration with the unchanged production controller, including
the actual forward handovers. The executed
[profile_next.py](preload-gles2-20261126/profile_next.py) waited for each next
camera to be ready, excluded a further three seconds of startup, sampled each
pair, and finally restored the wall with camera 1 preloaded.

| Visible → next | Total CPU mean / peak | Temperature peak | Minimum free CMA | Additional visible / background losses |
| --- | ---: | ---: | ---: | ---: |
| 1 → 2 | 33.87% / 48.17% | 80.05 °C | 141.81 MiB | 0 / 1 |
| 2 → 3 | 33.47% / 54.61% | 80.59 °C | 134.81 MiB | 0 / 0 |
| 3 → 4 | 22.75% / 37.50% | 78.98 °C | 115.81 MiB | 0 / 0 |
| 4 → wall | 14.03% / 36.34% | 77.36 °C | 49.24 MiB | 0 / 5 |
| Wall → 1 | 27.02% / 54.55% | 80.05 °C | 77.05 MiB | 0 / 1 |

The first four pairs used 25 one-second sample iterations each; the last used
55. The elapsed intervals are slightly longer because sampling and statistics
reads take time. Every pair stayed at two decoders and fresh visible counters,
with no recorded player recoveries. A few background frame losses remain,
including five while the wall was hidden behind camera 4; these results do not
claim loss-free background playback or long-duration stability. The visible wall
counted 914 additional displayed frames with zero additional losses in its
longer sample.

Forward request-to-active observations were **158.7, 153.7, 148.3, 149.7 and
203.3 ms** for `1 → 2 → 3 → 4 → wall → 1`, respectively. Controller-internal
handover times were 25–59 ms; neither metric measures physical touch-to-photon
latency. Reverse selection still loads on demand: restoring `1 → wall` took
5.091 s inside the controller. No all-stream pool or reverse preload was added.

All **96 existing player tests passed locally**. The production Python, cache
configuration and two-decoder handover logic were unchanged; only the exclusion
value was cleared in the private 0600 config. Final state: wall selected, camera
1 preloaded/ready, two decoders, no error and no recovery. Evidence:
[trial counters/resources](preload-gles2-20261126/trial.json),
[all production pairs and switches](preload-gles2-20261126/next-pairs.json),
[deployment metadata](preload-gles2-20261126/deployment.json) and
[tests](preload-gles2-20261126/tests.log).

## Vigi main-stream preview — 2026-11-26

The user retained the two-decoder design and requested a higher-resolution
Vigi preview. Live probes confirmed the actual production substreams and their
main aliases:

| Vigi entries | Codec | Resolution | Source frame rate |
| --- | --- | ---: | ---: |
| `cam_1_S`, `cam_2_S`, `cam_3_S` | HEVC Main, 4:2:0 | 848×480 | 25 fps |
| `cam_1_M`, `cam_2_M`, `cam_3_M` | HEVC Main, 4:2:0 | 2880×1620 | 25 fps |

The probes used bounded ffprobe calls with two workers. They inspected all six
aliases without changing the camera, go2rtc, NAS or player configuration. The
main streams carry about 11.5 times as many pixels per frame as the substreams.

The executed [bench.py](vigi-main-20261126/bench.py) stopped the normal player
and activated `cam_1_M` alone on the existing landscape DSI output, retaining
GLES2, automatic VLC hardware selection, RTSP TCP, disabled audio and a 1000 ms
cache. It was prepared to try two mains only if the first reached at least
20 displayed fps without substantial losses. The trial had bounded readiness,
memory/temperature/CPU guards, cleanup and a 150-second transient-unit limit.
No screenshots were taken during resource measurements.

The single-main sample ran for **32.87 seconds** (25 sampling iterations):

| Measurement | Result |
| --- | ---: |
| Total CPU mean / peak, all four cores | 83.99% / 99.25% |
| VLC CPU mean, 100% = one core | 246.96% |
| Temperature mean / peak | 84.16 / 85.43 °C |
| VLC PSS mean / peak | 152.63 / 160.51 MiB |
| Minimum available RAM / free CMA | 372.02 / 80.22 MiB |
| Additional displayed / lost frames | 538 / 30 |
| Displayed rate from counters | 16.37 fps, from a 25 fps source |

The decoder first logged `Using DRM Video Accel`, then failed HEVC `drm_prime`
initialization and continued in software. Repeated VLC warnings reported video
more than five seconds late and dropped frames. This is decoder-reported
lateness, not a separately measured end-to-end camera latency. Displayed
counters likewise do not measure physical panel scanout. The higher-resolution
picture appeared, but the quality guard rejected its frame rate; a second main
decoder was not started. Main aliases 2/3 were probed only, not playback-tested.

The trial stopped its decoder, restarted the normal player and restored the
wall with camera 1 preloaded. The private 0600 config remained byte-identical,
including `cam_1_S`–`cam_3_S`, `PRELOAD_NEXT=1`, empty `PRELOAD_EXCLUDE` and
existing cache overrides. The production player code was unchanged. All
**96 existing player tests passed locally**; final live playback/status checks
verified two decoders and fresh wall/next-camera progress after cleanup.

Evidence: [live probes](vigi-main-20261126/probes.json),
[trial resources and counters](vigi-main-20261126/trial.json),
[decoder excerpt](vigi-main-20261126/decoder-excerpt.log),
[final metadata](vigi-main-20261126/final-metadata.json) and
[test output](vigi-main-20261126/tests.log). Private configs and camera captures
are excluded.

## H.264 Vigi substreams with two decoders — 2026-11-26

The user changed the Vigi substream encoders and retained the two-stream
design. Fresh bounded probes confirmed all three `cam_1_S`–`cam_3_S` sources
as **H.264 High, 848×480, 25 fps**, level 3.0. The earlier HEVC measurements
describe the sources before this user change. The main aliases were not
re-probed or selected in this retest. Tapo remained H.264 1280×720 (15 fps
average / 20 fps nominal in ffprobe); the wall was H.264 1920×1080/15.

Restarted only the normal player to open fresh RTSP sessions. No application
code or private player configuration changed: GLES2, cache values, source
aliases, `PRELOAD_NEXT=1`, empty `PRELOAD_EXCLUDE`, touch mappings and watchdogs
were preserved. No all-stream mode was enabled or tested.

Hardware verification included both decoder messages and the actual process
file descriptors. Each Vigi VLC opened **`/dev/video10`**, whose sysfs device
name is **`bcm2835-codec-decode`**, while its displayed-frame counters advanced
near 25 fps. This is stronger evidence than the initial `Using DRM Video Accel`
message alone, which had been followed by HEVC initialization errors before
the codec change. The VC4 graphics activity collector is still not an H.264
decoder-utilization meter.

The executed [profile_next.py](preload-h264-20261126/profile_next.py) sampled
the existing production controller and kept at most two VLC processes. The
first three pairs each completed 25 sample iterations:

| Visible → next | Previous mixed-HEVC CPU mean | H.264 CPU mean / peak | H.264 temperature peak | Minimum free CMA | Visible / background frame losses |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 → 2 | 33.87% | 14.12% / 37.77% | 67.68 °C | 121.87 MiB | 0 / 0 |
| 2 → 3 | 33.47% | 14.15% / 38.22% | 67.68 °C | 123.26 MiB | 0 / 1 |
| 3 → 4 | 22.75% | 13.97% / 36.98% | 67.68 °C | 108.28 MiB | 0 / 0 |

CPU percentages describe all four cores. The Vigi 1/2 pair used about 58% less
total CPU than the earlier same-layout mixed-HEVC run. New-run temperatures
were around 67 °C; thermal starting conditions differed between the runs, so
this is not a controlled temperature-reduction benchmark. Actual resource
intervals were slightly longer than the sample-iteration counts. No screenshots
or firmware queries were used during performance runs.

The first cycle reached the Tapo/wall pair but stopped its measurement guard
after one sample reported **4.91 MiB free CMA**, below the diagnostic 10 MiB
reserve. Both decoders remained ready and their counters continued to advance;
this was a conservative measurement stop, not an observed playback failure.
Follow-up observation showed around 11 MiB while that pair remained active.
Switching to the wall with Vigi 1 preloaded restored about 30 MiB free CMA.
The output modes were unchanged. This demonstrates why low CPU alone does not
establish spare multi-stream capacity: hardware decoding allocates CMA buffers.

The first-cycle guard result is retained in
[next-pairs.json](preload-h264-20261126/next-pairs.json). The separate
[followup.py](preload-h264-20261126/followup.py) rechecked only the two wall pairs,
allowing 20 seconds after the Tapo/wall pair became ready before sampling. The
production memory allocation, boot configuration and decoder limits were not
changed for the follow-up.

The settled Tapo/wall follow-up completed 25 sample iterations: **13.95% mean
total CPU**, **67.14 °C peak**, **31.40 MiB minimum free CMA** and **zero additional
lost frames** on both streams. Displayed counters ran near 20 fps for Tapo and
15 fps for the wall. The warm `4 → wall` switch took 189.6 ms externally and
49 ms inside the controller.

The wall/Vigi follow-up completed 47 sample iterations before its stricter
diagnostic freshness guard stopped at **3.85 seconds frame age**. It averaged
**13.36% total CPU**, peaked at **67.68 °C** and retained at least **46.27 MiB
free CMA**. Wall counters added 732 displayed frames with zero lost frames;
background Vigi 1 added 1261 displayed and six lost frames. Both decoders
subsequently recovered fresh progress without a controller recovery. This
short pause is retained as a limitation, not described as loss-free playback.

The NAS route uses the Pi's `wlan0`. Kernel logs during the run contain
`brcmf_sdio_readframes` / `brcmf_sdio_rxfail` errors (-5), including around the
last wall observation. Wi-Fi power saving was enabled, signal was -64 dBm on
2.4 GHz, and TCP showed retransmissions/jitter. These observations suggest a
separate transport issue but do not prove the cause of the wall pause.

Saved the prior NetworkManager power-save policy privately (global default,
effective runtime on), changed only the active connection's
`802-11-wireless.powersave` to **2 / disabled**, and applied `iw ... power_save off`
live. No reconnect, credentials, SSID or route change was needed. The public
measurement record omits the connection UUID and other private network details.
The [NetworkManager reference](https://www.networkmanager.dev/docs/api/latest/settings-802-11-wireless.html)
documents this setting; the player guide has rollback commands. This is a
reversible mitigation, not a proven cure for the brcmfmac driver errors.

The final unchanged wall/Vigi pair was observed for **59.34 seconds** after
disabling power saving. It used **14.31% mean / 36.98% peak total CPU**, averaged
**66.91 °C** (67.68 °C peak), and retained **46.96 MiB minimum free CMA**. There
were exactly two VLCs throughout. The wall added **890 displayed frames**,
Vigi 1 added **1485**, and **neither added lost frames**. Maximum visible
frame age was **0.82 seconds**, with no controller recovery. No new brcmfmac
error lines appeared between the mitigation and final evidence export. This
short window supports the final working state, not a long-term network-fix
guarantee.

Final verification confirmed the private player config and installed controller
were byte-identical to their pretest fingerprints, both services active, the
wall selected with Vigi 1 preloaded/ready, two live hardware-decoding processes,
and zero HVS underruns. All **96 existing player tests passed locally**; the
diagnostic scripts were parsed/compiled separately. No CMA/boot or all-stream
configuration change was made.

Evidence: [source probes](preload-h264-20261126/probes.json),
[initial cycle](preload-h264-20261126/next-pairs.json),
[settled wall-pair follow-up](preload-h264-20261126/followup-pairs.json),
[final wall sample](preload-h264-20261126/wifi-off-wall.json),
[sanitized Wi-Fi policy change](preload-h264-20261126/wifi-change.json),
[final metadata and decoder devices](preload-h264-20261126/final-metadata.json),
and [existing tests](preload-h264-20261126/tests.log). Decoder/kernel excerpts
and the executed diagnostic scripts are in the same directory. Private network
profiles/identifiers and camera captures are excluded.

## Power warning with two displays — 2026-11-26

The user reported a desktop power warning and confirmed that the Waveshare's
5 V/GND lead draws from the Pi's power header. This is a separate power lead,
not an independently powered display. The Pi uses a reported official micro-USB
supply; the label/rating was not inspected because the user wanted to keep it
connected. The HDMI panel's power source remains unconfirmed.

The current boot's kernel log contained one pair of voltage events:

- **22:18:13 CET:** `Undervoltage detected!`
- **22:18:19 CET:** `Voltage normalised`

Five subsequent samples, two seconds apart, read **0** from the `rpi_volt`
hwmon `in0_lcrit_alarm` attribute. This is a cached firmware-poll result in the
[installed-version driver source](https://github.com/raspberrypi/linux/blob/rpi-6.18.y/drivers/hwmon/raspberrypi-hwmon.c),
so this diagnostic did not issue a new firmware ioctl or call `vcgencmd`.
The alarm is not an ADC measurement of the exact 5 V rail voltage. The six-second
log interval does not prove that the voltage stayed low continuously for six
seconds. No load/stress test, display power cycling, dimming or runtime setting
change was performed.

The event happened before the earlier task disabled Wi-Fi power saving at
**22:19:49 CET**, so that setting change cannot explain this particular warning.
No active undervoltage alarm was observed during this check, and the two-stream
player remained running with fresh frame progress.

A later read-only follow-up again found the same two kernel entries, no new
undervoltage event, cached alarm 0, and fresh wall/next-camera progress. See
[followup.json](power-20261126/followup.json) for its timestamp and status.

The [model-specific Waveshare specifications](https://www.waveshare.com/wiki/10.1-DSI-TOUCH-A)
list 5 V / 0.8 A typical input (about 4 W), carried through the Pi's input power
path in this wiring. The [Raspberry Pi power documentation](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#power-supply)
describes undervoltage detection below approximately 4.63 V (with tolerance),
and supply/cable/peripheral-load causes. The added display load makes limited
power margin plausible; the log alone does not establish the exact cause or
prove that both displays are powered by the Pi. Any physical supply/wiring test
should be planned separately, with GPIO/DSI wiring changed only while unpowered.

Evidence: [kernel voltage events](power-20261126/power-kernel.log),
[cached alarm samples](power-20261126/alarm-samples.json) and
[observation metadata](power-20261126/metadata.json).

## Grid tuning, sharp zoom and CMA — 2026-12-10

Decoder buffer reduction (`num_capture_buffers=8`), removal of VLC's
Xwayland-starting screensaver inhibition, the optional sharp zoom decoder and
the 256 → 320 MiB CMA change are recorded in
[zoom-cma-20261210.md](zoom-cma-20261210.md). It also explains why `CmaFree`
understates decoder headroom and measures the GPU collector's CPU cost.
