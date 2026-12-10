# DisplayWall v1 specification draft

DisplayWall v1 is a local wall display system for households with Home Assistant. Owners can combine ESP32 control panels and Raspberry Pi camera displays in the same house. Installers pair each panel, assign its view, and configure the home's devices and cameras through local settings. A new house gets the same release for each supported hardware target. The original installation and its runbooks are in [DisplayWall deployment and operations](DISPLAYWALL.md).

## Scope and outcomes

- The ESP32 and Pi share the home-panel layout, card definitions, icons and Home Assistant behavior. The Pi adds a camera wall and a house button that opens the home panel. A camera button returns to the wall.
- A household can run a camera-only Pi, an ESP32 home panel or a mix of both. Direct camera RTSP and local HA supply runtime data. The local camera wall continues if Home Assistant, the internet connection or a NAS is unavailable.
- A homeowner can enable or remove a card, select its inputs, reorder supported cards or assign devices to a room through household configuration. An installer can add, reorder or replace a Pi camera through its local settings. Both changes apply without an app or firmware release.
- The same firmware binary can be paired to different houses on the same supported ESP32 board. Each device has its own identity and credentials. Each supported board or display wiring has its own build target.
- The Pi app, Pi OS and ESP32 have independent update paths. Household settings survive ordinary updates and can be restored separately. A release must support installations where panel updates happen at different times.

V1 starts with the existing Waveshare ESP32 panel, the Pi's local four-stream viewer, one shared home layout and site-specific configuration. Additional layout templates, camera hardware and Pi performance profiles can be added after this combination passes the installation and recovery tests.

## Runtime architecture

```mermaid
flowchart LR
    CN["Direct LAN cameras"] --> RP["Pi VLC and camera controller"]
    RP --> DS["Pi touchscreen"]
    HA["Household Home Assistant"] <--> E["ESP32 LVGL home panel"]
    HA <--> L["Pi LVGL home panel"]
    L --> DS
    CP["Private Pi camera settings"] --> RP
    R["Versioned release channel"] -. Updates .-> E
    R -. Updates .-> RP
    R -. Updates .-> L
```

### Shared code and hardware targets

Start with the existing ESPHome packages. Use common LVGL definitions and the existing model/parser code for the house UI. Give the ESP32 and Pi separate entrypoints. The ESP32 target retains the board-specific display, touch, backlight, PSRAM and network settings. The Pi target supplies a Linux window, touch handling, its own device identity and a desktop-controlled display. Test ESPHome `host` with SDL2 as the first Linux path. Start by building the existing Home view and its HA state import. Check touch on the rotated DSI output, window geometry, RAM use and operation with four live VLC sessions. If the host target needs a separate renderer, retain the shared data model and HA behavior and record the cost of maintaining two UI implementations before choosing it. [ESPHome Host](https://esphome.io/components/host/) · [SDL2 display](https://esphome.io/components/display/sdl/)

The Pi camera controller owns the video sessions and their health. A local view controller owns transitions between the grid, one enlarged camera and the home panel. It can reuse the existing labwc routing and VLC window activation while the UI bridge is proven on hardware. An HA event can update the panel content but has no authority over video process recovery. The Pi can start with the camera view before Home Assistant is ready.

### Household data and device profile

| Layer | Owner | Examples |
| --- | --- | --- |
| Household | The local HA instance | Room names and icons, labels, selected devices, card availability, entity bindings, names, thresholds and allowed actions |
| Panel profile | The local house administrator | Stable profile ID, title, allowed views, ordered card IDs, start view, status strip fields and display-specific preferences |
| Device and private settings | The physical device or its local setup flow | Unique identity and credentials, assigned profile, output mapping and touch transform. The Pi also owns camera stream URLs and credentials. |
| Release | The software build | Card types, styling, protocol versions, per-target code and drivers, safe defaults |

Use the existing Home Assistant area and label import paths. Expand the HA package to offer a small versioned view description that combines site data and a panel profile. V1 can ship a default profile and let devices select a named profile from the household's available profiles. Keep profile IDs independent of a device's MAC address so a replacement can inherit the same views. The home house may use one profile for both devices or select different profiles where the displays serve different rooms.

Existing identifiers such as `sensor.fali_panel_helyisegek` and the established `wp*1:` state bundles are already in use. Preserve their meaning while adding the new descriptor and move remaining house-specific bindings into HA incrementally. The versioned descriptor selects and orders prebuilt card types, plus the names, safe action targets and relevant settings. The HA integration validates the configuration on save and the device validates received data before using it. The precise descriptor ID, schema and limits are decided after the first host/ESP prototype. Use compact payloads and keep catalog-only state out of the Recorder where practical.

Treat an explicitly disabled card, an absent required binding, and a temporarily unavailable entity as different conditions. A disabled or unconfigured card reserves no space. When a configured sensor goes offline, keep the card and mark the value unavailable. Reject malformed or incomplete configuration updates as a unit and keep the last valid layout. After reconnect, refresh state before enabling controls that depend on availability. HA must validate the current target and action at execution time using the existing script allowlist approach. A disconnected panel can display cached layout with unavailable indicators and drops unconfirmed control requests on reconnect.

**Example.** Each house maps its own boiler sensors to the boiler card's named roles. In House A, the administrator assigns flow and return sensors and enables the card. In House B, the administrator leaves the card disabled. The same binary renders a boiler card in House A and fills that space with the next card in House B. Updating a sensor mapping or moving the card takes effect through HA. Adding a new renderer, such as a future battery card, is a release change.

### ESP32 capacity and provisioning

V1 targets the existing 800×480 Waveshare ESP32-S3 board with the checked display timings, 8 MB flash and PSRAM. At runtime, allocate widgets for active cards and use paged lists and bounded payloads. Treat the current 12-room and 48-list-entry limits as documented application limits. Benchmark the most demanding supported layout with transitions, alerts, charts and any image activity. Record the generated firmware size against the actual OTA slot, minimum free internal heap and its largest contiguous block, free PSRAM and view responsiveness. The base firmware should retain installation and update headroom before optional card variants are considered. [ESPHome LVGL buffering](https://esphome.io/components/lvgl/) · [ESP32 flash and partitions](https://esphome.io/components/esp32/)

On fresh devices, use a physical or time-bounded pairing flow. Provision Wi-Fi and the per-device native API key at installation time and give each device a unique identity. Confirm that settings survive an ordinary OTA and reboot before distributing a common image. The release artifact must be independent of household Wi-Fi, RTSP and API credentials. The current secret-compiled production firmware has a separate migration path with a private backup and local recovery method. [ESPHome provisioning](https://esphome.io/components/provisioning/) · [ESPHome Wi-Fi persistence](https://esphome.io/components/wifi/)

## Camera view and settings

### Navigation and geometry

In the grid, tapping a camera opens that camera. In the enlarged view, tapping the video returns to the grid. The dedicated house control takes priority in its own touch region and opens the home panel. Tapping the camera control on that panel returns to the grid. The view state determines who receives the touch, so one tap invokes only one action. Camera sessions remain warm through enlargement and return. With the optional NAS zoom service, the enlarged view also pans by dragging and cycles zoom levels by double tap, so the single tap that returns to the grid waits briefly for a possible second tap. Faint zoom/return buttons are shown in the enlarged view and a screen-off button in the grid (any touch wakes); a future home strip should reuse the same controller-side hit-testing. The NAS stream is an enhancement only: the local grid and enlarged substream must work without it. Keeping them warm behind the home panel is the first pilot setting and needs a resource check on the target Pi.

On the logical 1280×800 Waveshare output, four 16:9 feeds occupy a 1280×720 region, with two 640×360 tiles per row. Combining the unused space leaves about 80 pixels for a bottom strip. The current 848×480 sources have a slightly different ratio and can leave about 76 pixels before rounding or margins. The strip shows the house control, clock and up to two selected household readings in v1. A separate touch hit region and an explicit video viewport keep the strip from selecting a tile. Fit each video without stretching or cutting edges by default. On 16:9 outputs a full-width wall already uses the full height. A strip on those displays requires reducing the video viewport or using an overlay. Base the choice on the actual Wayland output geometry and preserve the calibrated transform.

### Camera enrollment and replacement

Provide a local, authenticated settings screen for stable camera IDs, labels, tile order and direct RTSP endpoints. Keep credentials in protected Pi configuration. The screen may report a stream's probed codec, dimensions and nominal frame rate and should mask credentials in logs, status and exports. A probe timeout or offline source is visible per tile. Unassigned slots have an explicit empty state during setup.

Apply valid changes atomically and retain the last valid configuration. Add or replace one source through its own decoder slot. A failure in a replacement stream should show the affected status while the other sessions keep their PIDs and continue advancing. Defer a general auto-discovery and arbitrary-size grid until basic direct camera enrollment and recovery are proven. Optional main and substream policies can use the same camera ID when a site needs an instant low-resolution preview followed by a sharper fullscreen stream.

### Codec and performance choices

Start replacement cameras with a Pi-tested direct stream profile. For the existing Pi 3B, the documented baseline is three direct H.264 Vigi substreams and the small go2rtc Tapo alias. A suitably encoded direct fourth camera can remove that alias dependency after a mixed-grid test. On a Pi 4 or Pi 5, test hardware HEVC with the exact VLC build, camera feeds, output and renderer. These models both specify 4K/60 HEVC decode. Pi 5 has more general CPU/GPU headroom and has software H.264 decoding. [Raspberry Pi processors](https://www.raspberrypi.com/documentation/computers/processors.html)

For four 2880×1620 Vigi main streams, the aggregate pixel rates at 25, 20 and 15 fps are approximately 94%, 75% and 56% of 3840×2160 at 60 fps. These are estimates based on pixels per second. The actual four-stream limit also depends on codec complexity, bitrate, memory, hardware decode, scaling and the compositor. Start evaluating full-resolution streams at 20 fps if the cameras allow it. Measure the direct substream option separately as a low-load fallback. Use sustained counters, end-to-end delay, temperatures, free CMA, network and electrical power rather than the SoC spec alone. [Recorded Vigi probes](raspberry-player/measurements/vigi-main-20261126/probes.json) · [Parallel decode discussion from Raspberry Pi engineering](https://forums.raspberrypi.com/viewtopic.php?t=382874)

Prefer wired network baselines. If the owner uses Wi-Fi, repeat the same test across the installed APs and at busy times. Size UPS or solar capacity using the measured total of the Pi, screen, camera power, network and HA. The release service and build machine can be offline while the local panels and direct cameras operate.

## Install and replace a display

### First install in a house

1. Install the versioned Home Assistant package and load it using the documented package workflow. Select rooms and devices through areas, labels and explicit bindings. Choose optional cards and an initial panel profile.
2. Flash the matching ESP32 factory image or install the Pi package on the supported Raspberry Pi OS image. The Pi image includes the desktop stack and supports the documented panel and rotation profiles.
3. Join the local network, pair the device to this household, and assign a profile. Grant panel actions in HA where needed and confirm a harmless test action with its returned state.
4. On a camera Pi, enter local camera settings, test each source and verify the grid and fullscreen views.
5. Confirm the software version and update policy. Store a household configuration backup and a recovery image or previous app package.

### Replacement and relocation

To replace a failed display, pair a new device to HA and assign the old profile ID. Restore device-specific camera mappings or enter them again for a replacement Pi. Check display geometry and controls, then retire the previous identity and credentials. Moving a device to another house requires using the local setup reset to clear its old pairing, network and camera settings before enrollment. An app rollback leaves the household configuration intact and uses the saved compatible configuration snapshot where a schema migration occurred.

## Release and update management

The release build produces versioned artifacts by hardware target. Keep the release identifier, target board/architecture, compatible schema range, checksum and changes with each artifact. Publish the generic images from a trusted source. Keep private site configuration outside build artifacts and release metadata. Select a controlled release channel per device so a pilot can predate the wider rollout.

| Layer | V1 update path | Recovery policy |
| --- | --- | --- |
| Pi application | Versioned ARM package, with a signed APT repository for distribution. A limited local operation installs an available known package version. Start with one-click installation followed by optional automatic updates for the stable channel. | Retain the previous package and config snapshot. Verify the app heartbeat, display and saved configuration after restart. A failed local app update can reinstall the previous version. A failed camera or unavailable HA alone is an external dependency condition. |
| Pi OS | APT within the supported OS release. Start automatic security updates from selected OS origins and handle required reboots in the configured maintenance window. Test installer and rollback against compatibility-sensitive video and desktop changes. | Keep an OS image and restore procedure for boot or major OS changes. The previous application package alone covers app rollback. |
| ESP32 | A versioned, signed OTA image per hardware target and an ESPHome update entity for the one-click workflow. The first release exercises a trusted OTA path and a recovery method on the actual display. | Retain signed working firmware and verify USB or supported safe-mode recovery. Confirm rollback behavior for the actual bootloader and partition setup before enabling unattended updates. |
| Home Assistant package | Install a versioned package independently of device updates. Keep the previous compatible version of each needed state contract during a rolling upgrade. | Back up the package and household settings. Restore compatible definitions and reload the affected HA components according to their normal procedure. |

Verify OTA artifacts against a configured trusted signing key. An HTTPS manifest identifies the appropriate release and image. Use authenticated, narrowly scoped update actions and show the version, outcome and any reboot requirement locally. Test interrupted installation, reboot and a failed app health check on a spare device before enabling automatic update on household panels. [ESPHome managed updates](https://esphome.io/components/update/http_request/) · [ESP32 signed OTA](https://esphome.io/components/esp32/) · [Raspberry Pi OS upgrades](https://www.raspberrypi.com/documentation/computers/os.html) · [APT repository signing](https://manpages.debian.org/trixie/apt/sources.list.5.en.html)

For compatibility, allow at least one adjacent software release on each side of an ordinary rolling upgrade. Old software continues to render the known cards and skips types introduced later. Validate required fields and reject unsupported major schema changes without losing the previous layout. Upgrade and rollback should work with a mixture of ESP32, Pi and HA package versions across the supported range. Keep migrations explicit and versioned, with a saved prior configuration.

## Implementation sequence

| Stage | Deliverable | Exit condition |
| --- | --- | --- |
| 1. Shared home prototype | Build the existing home view for Linux and the reference ESP32, using the same sample HA data. Add the Pi house and camera navigation controls. | Same supported cards render and respond correctly on both. Pi four-stream frame counters continue advancing during the test. |
| 2. Household and profile | Versioned descriptor, card visibility and order, reusable profiles, and remapping of remaining house-specific bindings beginning with boiler and outdoor readings. | Two HA configurations with different equipment work with the same ESP32 image and Pi build. Editing supported settings takes effect at runtime. |
| 3. Camera enrollment | Authenticated local setup, source probing, per-slot changes, viewport and status strip. | Replacing a direct source affects only its own slot. A direct-camera setup passes without TrueNAS, including restart and outages. |
| 4. Packaging and maintenance | Reproducible target builds, Pi package, ESP32 provisioning and OTA, HA package versions, update and backup procedures. | A fresh install and a replacement install both work. Versions and outcomes are visible. A deliberately broken release recovers with saved config. |
| 5. Mixed pilot | Use the test matrix below at the reference installation and a second independent HA environment. | Document pass/fail results, tested hardware and stream limits, and open issues before wider distribution. |

### Acceptance checks

- **Portable installation.** Set up an unprovisioned ESP32 with the same binary in two isolated household environments, each with its own Wi-Fi and API key. Verify both support the shipped layout without a house-specific build.
- **Dynamic cards.** In one house enable the boiler card and supply valid bindings. In the other omit it. Change order and area/label assignments, simulate an unavailable sensor, and verify both device types update at runtime. Try invalid configuration and check that the previous working layout remains.
- **Panel replacement.** Pair a spare and select the old profile. Verify the replacement receives the expected views and that the previous identity can be retired.
- **Touch and geometry.** On the rotated 1280×800 DSI panel and a 16:9 panel, verify every quadrant, fullscreen return, house and camera controls, adjacent boundary taps and the strip. Verify a separate touch output keeps its own input mapping when two screens are attached.
- **Video and isolation.** Watch all four session frame counters and PIDs through repeated grid, fullscreen and Home transitions. Disconnect a camera while enlarged and check return and recovery. Remove HA, internet and NAS connectivity separately while four direct RTSP streams remain locally reachable.
- **Sustained playback.** Run each supported board and stream profile with actual cameras, capture-to-display latency checks, busy network periods, thermal and memory sampling, and repeated source drops. Record the worst observed results before deciding which profile to ship as default.
- **Updates and loss of power.** Exercise one-click installation, mixed-version operation, rejection of a wrong-target or invalidly signed artifact, interruption and recovery. Verify all credentials, camera settings and profiles persist when expected. Test restoration from a backup and document which steps require local access.

## Decisions pending the pilot

Compare Pi 4/5 playback headroom, runtime power and thermals with target streams and displays. Choose defaults per board and reserve a short direct-stream baseline for diagnosing camera or Wi-Fi issues. Determine the home UI's SDL2 integration and memory cost with the live grid. Set payload and card limits from the reference ESP32's measured heap and OTA slot. Choose the release host, signing-key ownership, installer UI and update channel policies after the local installation and recovery path works.
