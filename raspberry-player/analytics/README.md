# Camwall analytics for Raspberry Pi 3

A lightweight, read-only dashboard with VC4 3D job activity, total CPU, available
RAM, free CMA memory, temperature, throttling flags and per-stream VLC counters.
It does not serve camera video, RTSP URLs, credentials or control endpoints.
The deployed LAN address is **http://192.168.65.19:8090/**.

## What GPU activity means

This Pi's VC4 DRM driver does not export the usual per-engine busy-time fields
in `/proc/PID/fdinfo`. Generic GPU monitors therefore cannot supply those values.
This collector instead uses the existing kernel tracepoints:

- `vc4_submit_cl`: hardware submission of a binning (BCL) or rendering (RCL) job.
- `vc4_bcl_end_irq` and `vc4_rcl_end_irq`: completion interrupt handling.

Every two seconds it calculates the union of the BCL/RCL active intervals,
clipped to that time window. Overlapping jobs count once, so 100% means at least
one tracked graphics stage was active throughout the window. This is an
**estimate of VC4 3D job activity**, not shader occupancy, theoretical GPU
capacity usage, or total VideoCore utilization. It includes interrupt latency.
Trace overruns, stale collector output and jobs left incomplete for over ten
seconds yield an unavailable value rather than a fabricated percentage.

**H.264 decoder utilization is unavailable.** The hardware video decoder,
3D engine and display scanout are different blocks. Native VLC playback can
show continuous video with near-zero tracked 3D activity. Clock frequencies
are shown separately and are never converted into load percentages. VLC frame
counter deltas help detect playback trouble but do not measure codec load or
calibrated source FPS.

A bounded five-second `glxgears` run from Debian's `mesa-utils` was used to
verify that these tracepoints actually emit BCL/RCL events on the installed
Pi kernel. `glxinfo -B` confirmed hardware-accelerated VC4 V3D 2.1 rendering.
The graphics test is not part of normal analytics operation.

Sources: [VC4 trace definitions](https://github.com/raspberrypi/linux/blob/rpi-6.18.y/drivers/gpu/drm/vc4/vc4_trace.h),
[hardware submission calls](https://github.com/raspberrypi/linux/blob/rpi-6.18.y/drivers/gpu/drm/vc4/vc4_gem.c),
[completion IRQ handling](https://github.com/raspberrypi/linux/blob/rpi-6.18.y/drivers/gpu/drm/vc4/vc4_irq.c),
[Mesa VC4 performance documentation](https://docs.mesa3d.org/drivers/vc4.html#performance-debugging).

## Installation

Copy the repository's `raspberry-player/analytics/` folder to the Pi. Run as the
desktop user (not root):

```sh
cd ~/raspberry-player/analytics
sh install.sh 192.168.65.19 8090
```

With no arguments it binds to `127.0.0.1:8090`. The installer validates the
address and port, requests sudo for the collector files, preserves a backup
of an existing `analytics.conf`, installs both services and starts them. The
Python standard library is sufficient; no database, Node.js or Grafana is needed.

- Root system service: `camwall-gpu-collector.service`, collector code under
  `/usr/local/lib/camwall-analytics/`, output `/run/camwall-analytics/gpu.json`.
- Desktop-user service: `camwall-analytics.service`, reads the collector output
  and the same user's VLC sockets. It is enabled at user-manager startup.
- Bind settings: `~/.config/camwall-player/analytics.conf`.
- Browser: `/` dashboard; `/api` read-only JSON, with latest metrics and a compact
  CPU/GPU history. Only the web process listens on TCP; it runs as the desktop user.

The dashboard has no authentication and is intended for the private LAN. It
binds only to the address supplied to the installer; no router, firewall or
internet publishing changes are made. Two-second samples and up to 30 minutes
of history remain in RAM. History clears when the web service restarts; there
is no continuous SD-card metrics log. The root collector uses its own tracefs
instance named `camwall-analytics`, never the global trace buffer or other
instances. It does not write hardware registers or install kernel modules.

The existing camera player, preload setting and its services are independent.
Stopping analytics does not stop camera playback.

## Status, restart and removal

```sh
sudo systemctl status camwall-gpu-collector.service --no-pager
systemctl --user status camwall-analytics.service --no-pager
cat /run/camwall-analytics/gpu.json
curl -fsS http://192.168.65.19:8090/api

sudo systemctl restart camwall-gpu-collector.service
systemctl --user restart camwall-analytics.service
```

Disable both:

```sh
systemctl --user disable --now camwall-analytics.service
sudo systemctl disable --now camwall-gpu-collector.service
```

After disabling, uninstall only the analytics files:

```sh
rm -f ~/.config/systemd/user/camwall-analytics.service \
      ~/.config/camwall-player/analytics.conf
sudo rm -f /etc/systemd/system/camwall-gpu-collector.service
sudo rm -f /usr/local/lib/camwall-analytics/gpu_trace.py \
           /usr/local/lib/camwall-analytics/dashboard.py \
           /usr/local/lib/camwall-analytics/index.html
systemctl --user daemon-reload
sudo systemctl daemon-reload
```

## Validation

From the repository root:

```sh
python3 -m unittest discover -s raspberry-player -p 'test_*.py' -v
sh -n raspberry-player/analytics/install.sh
```

The analytics tests cover real trace-line parsing, overlapping stages,
window boundaries, trace loss, incomplete jobs and attachment mid-job. Live
validation must also confirm that a known graphics workload produces events:
an idle zero alone is not sufficient to verify the collector.

### Live validation, 2026-09-24

The installed collector was checked again with a bounded six-second graphics
probe. Its two-second VC4 activity estimate rose to **1.288%**, with zero trace
overruns, then returned to 0% during native video playback. The dashboard was
rendered and visually inspected at its actual LAN URL.

After caching camera-name lookups, a 30.27-second check measured the two analytics
processes plus reaped child commands at **0.35% of total four-core CPU capacity**.
Their combined RSS was **31.44 MiB** (shared pages counted in both processes).
Both video streams continued advancing without lost-frame increments during
that interval. These are short checks, not a long-term overhead guarantee.
Raw results are `../measurements/analytics-gpu-validation.json` and
`../measurements/analytics-overhead.json`.

## Firmware-stall resilience

Since the September 28 recovery update, automatic `vcgencmd` clock and throttling
queries are disabled. A firmware ioctl was observed stuck in uninterruptible
kernel sleep, which also trapped Python's timeout cleanup and froze sampling.
These fields now return null; CPU, memory, temperature, VC4 tracing and video
counters remain available. The player API also exposes frame age and recovery
counts. This is a resilience change, not proof that querying clocks caused the
firmware failure.
