# PinePhone Pro Apps

Native, mobile-first GTK4 + Libadwaita applications tailored for the **PinePhone Pro** and **OnePlus 6 (`sdm845`, `oneplus` branch)** running Debian / Mobian / Armbian on Phosh (Wayland).

## Screenshots

<table>
  <tr>
    <td align="center"><img src="screenshots/home-screen.jpg" alt="Phosh Home Screen" width="210" /><br /><sub><b>Phosh Home Screen</b></sub></td>
    <td align="center"><img src="screenshots/pinecamera-viewfinder.png" alt="PineCamera Viewfinder" width="210" /><br /><sub><b>PineCamera Viewfinder</b></sub></td>
    <td align="center"><img src="screenshots/pinecamera-pro-controls.png" alt="PineCamera Pro & 13MP" width="210" /><br /><sub><b>PineCamera Pro &amp; 13MP</b></sub></td>
    <td align="center"><img src="screenshots/pinenav.png" alt="PineNav OSM Routing" width="210" /><br /><sub><b>PineNav OSM Routing</b></sub></td>
  </tr>
</table>

<table>
  <tr>
    <td align="center"><img src="screenshots/pinetube-browse.png" alt="PineTube Explore" width="210" /><br /><sub><b>PineTube Explore</b></sub></td>
    <td align="center"><img src="screenshots/pinetube-player.png" alt="PineTube 720p HW Player" width="210" /><br /><sub><b>PineTube 720p HW Player</b></sub></td>
    <td align="center"><img src="screenshots/pineide.png" alt="PineIDE Mobile AI IDE" width="210" /><br /><sub><b>PineIDE Mobile AI IDE</b></sub></td>
    <td align="center"><img src="screenshots/pinefit.jpg" alt="PineFit Anime Coach" width="210" /><br /><sub><b>PineFit Anime Coach</b></sub></td>
  </tr>
</table>

<table>
  <tr>
    <td align="center"><img src="screenshots/pineguard.jpg" alt="PineGuard Security Cam" width="210" /><br /><sub><b>PineGuard Security Cam</b></sub></td>
    <td align="center"><img src="screenshots/pinenews.jpg" alt="PineNews Bias & Blindspots" width="210" /><br /><sub><b>PineNews Bias &amp; Blindspots</b></sub></td>
    <td align="center"><img src="screenshots/pinenotes.png" alt="PineNotes Fast Scratchpad" width="210" /><br /><sub><b>PineNotes Fast Scratchpad</b></sub></td>
    <td align="center"><img src="screenshots/pineclock.png" alt="PineClock 3D Globe" width="210" /><br /><sub><b>PineClock 3D Globe</b></sub></td>
  </tr>
</table>

<table>
  <tr>
    <td align="center"><img src="screenshots/pineweather.png" alt="PineWeather 3D Globe" width="210" /><br /><sub><b>PineWeather 3D Globe</b></sub></td>
  </tr>
</table>

## Included Apps

### 1. PineCamera (`org.pinephone.PineCamera`)
Fast, zero-freeze camera application built around PipeWire + `libcamera` + `gtk4paintablesink`:
- Dual sensor support: rear (`imx258`, `sensor_rotation=270`) and front (`ov8858`, `sensor_rotation=90`) cameras with seamless switching
- On-demand full-resolution Sony IMX258 capture up to **`4208×3120` (13MP)** (probing native `libcamerasrc` with multi-frame super-resolution `2104×1560` burst fallback) and **`2104×1560` native** alongside fast `pipewiresrc` stills with 10-frame AWB/AGC warmup
- Hardware LED flash (`off` / `on` / `torch`) and latency-aware 3-stage Tenengrad+Laplacian `dw9714` autofocus with **Close-Up presets** (`Auto`, `Macro`, `Documents`) + manual focus slider
- **Pro Controls**: White Balance presets (`Auto`, `Daylight`, `Cloudy`, `Shade`, `Tungsten`, `Fluorescent`), Exposure (`Auto` `-2.0..+2.0 EV` + soft-knee highlight roll-off; `Manual` rear Shutter & ISO), and toggleable **ColorChecker-calibrated 3×3 CCMs** for both **rear `imx258` and front `ov8858`** (`color_calib.py`)
- Video recording with optional microphone audio (`MP4`), live QR/barcode scanner (`libzbar`), rule-of-thirds / crosshair grid, self-timer, zoom, automatic GeoClue2 / ModemManager GPS EXIF geo-tagging, and selectable Internal or **SD Card (`/media/sd`)** photo/video storage
- Responsive portrait (`360x720`) and landscape (`720x360`) layouts with proper rear/front orientation handling

### 2. PineNav (`org.pinephone.PineNav`)
OpenStreetMap GPS navigation app with downloadable offline maps (`Libshumate` + SQLite tile store):
- OpenStreetMap tiles backed by local SQLite caching (`~/.local/share/pinenav/tiles.db`)
- **Offline Maps Manager**: download visible bounding boxes at selectable zoom detail levels, track cache storage size, toggle strict Offline Mode (zero network access), view downloaded region overlays, and delete saved regions
- Real-time GeoClue2 / ModemManager GPS tracking with accuracy halo, heading cone, and auto-follow mode
- Online Nominatim place search & reverse geocoding plus offline coordinate (`lat, lon`), saved-place, and offline-region search
- OSRM turn-by-turn routing (`Car`, `Bike`, `Walk`) with route caching for offline reuse and direct-bearing fallback offline
- Responsive portrait and landscape HUD with live turn banner, remaining distance, ETA, and clean window/signal quit handling

### 3. Nextcloud & Nextcloud Talk (`org.pinephone.PineCloud` & `org.pinephone.PineTalk`)
Mobile-first GTK4 + Libadwaita Nextcloud and Nextcloud Talk apps powered by isolated WebKitGTK 6.0 sessions:
- **Nextcloud (`pinecloud`)**: quick-jump mobile menu for Files, Photos, Calendar, Contacts, Notes, and Dashboard
- **Nextcloud Talk (`pinetalk`)**: dedicated chat, audio, and video call app with WebRTC, persistent media permissions, and automatic screensaver/idle inhibition during calls
- Unified server configuration (`~/.config/pinecloud/config.json`) with optional Talk URL override and self-signed HTTPS trust management
- Isolated per-app persistent SQLite cookie & credential stores (`~/.local/share/pinecloud/`), Phosh notifications, and `~/Downloads` integration

### 4. VPN & Hotspot (`org.pinephone.PineNet`)
Mobile GTK4 + Libadwaita WireGuard VPN and cellular Wi-Fi Hotspot controller:
- **WireGuard VPN Menu (`pinenet`)**: import `.conf` files or paste WireGuard configurations, toggle tunnels on/off, configure autoconnect, and delete profiles via NetworkManager (integrated with Phosh's Quick Settings)
- **Hotspot & Cellular Internet Sharing**: one-tap Mobile Data (`WWAN`) and Wi-Fi AP Hotspot (`ipv4.method=shared`) controls, customizable SSID / WPA2 passphrase / 2.4 GHz or 5 GHz band, connected client counter, Docker-compatible NAT forwarding dispatcher, and scannable Wi-Fi QR code
- **Wallpapers**: custom PinePhone Pro background artwork in `wallpapers/` (`pinephone-space.jpg` default, plus `pinephone-camp.jpg`, `pinephone-cyber-night.jpg`, `pinephone-forest-dusk.jpg`, `pinephone-hike.jpg`, `pinephone-park.jpg`, `pinephone-pilot.jpg`, `pinephone-specialops.jpg`, and `pinephone-study.jpg`)

### 5. PineTube (`org.pinephone.PineTube`)
Lightweight, hardware-accelerated YouTube app built directly on GStreamer (`rkvdec` `v4l2slh264dec` / `v4l2slvp9dec` + `gtk4paintablesink`) and `yt-dlp`:
- Zero heavy Chromium/Electron/WebKit browser overhead (~70 MB RAM footprint vs. 600+ MB web players)
- Excludes CPU-bound AV1 streams so RK3399 hardware-decodes H.264/VP9 at `360p`–`1080p`
- Fast YouTube search, pasted-URL playback, local SQLite **Subscriptions** (synced concurrently via YouTube Atom RSS feeds), **Watch Later**, and **Watch History** with playback resume
- Tap HUD overlay, seekbar, playback speed (`0.75×`–`2.0×`), background Audio-Only toggle, mini-player, and automatic screensaver inhibition during active video playback

### 6. PineIDE (`org.pinephone.PineIDE`)
Lightweight, native GTK4 + Libadwaita mobile Gemini IDE built around `GtkSourceView 5`, `VTE 4`, PipeWire audio, and PipeWire `libcamera`:
- **Multimodal Gemini Chat & Tool Agent (`pineide`)**: supports **`gemini-4-neon`** via the official `google-genai` SDK **Interactions API** (`client.interactions.create` with stateful `previous_interaction_id` chaining, long decodes, and native `function_call`/`function_result` tool execution) alongside Flash models (`gemini-3.5-flash-lite`, `gemini-3.8-flash`, `gemini-3.5-flash`), open editor file context, `list_files` / `read_file` / `write_file` / `edit_file` / `run_command`, and automatic editor reload
- **Push-to-Talk Voice Input**: hold the mic button to record 16 kHz mono WAV via PipeWire (`pw-record` / `parecord`) and release to send natively to Gemini or transcribe into the prompt box
- **Direct Camera Input**: in-app PipeWire + `gtk4paintablesink` camera capture modal (with rear/front camera switch and file picker fallback) that attaches live photos straight into Gemini prompts
- **Session-Only Root (`sudo`) Mode**: verify and hold a user-entered root/sudo password strictly in memory (never written to disk, never sent to Gemini), with per-command confirmation dialogs
- **Syntax Editor & Embedded Terminal**: `GtkSourceView 5` editor + `VTE 4` bash terminal with mobile quick-key strip (`Ctrl+C`, `Tab`, `Esc`, arrows)

### 7. PineMail (`org.pinephone.PineMail`)
Lightweight native GTK4 + Libadwaita IMAP & SMTP email client (`imaplib` + `smtplib` + SQLite cache + pure-Python MIME/HTML-to-text, zero heavy WebKit rendering):
- Multi-account IMAP (SSL/STARTTLS) and SMTP support with presets (Custom, Gmail, Fastmail, Outlook, iCloud, Proton Bridge) and `0600` credential storage
- Incremental UID header caching in SQLite (`~/.local/share/pinemail/pinemail.db`), folder switcher, live search, attachment download/compose, Reply / Reply All / Forward, and Sent folder append

### 8. PineCal (`org.pinephone.PineCal`)
Lightweight GTK4 + Libadwaita Nextcloud CalDAV & local calendar (`requests` + `xml.etree.ElementTree` + `icalendar` + `dateutil.rrule` + SQLite cache):
- Auto-detects `~/.config/pinecloud/config.json` Nextcloud server URL, discovers calendars via `/.well-known/caldav` -> `/remote.php/dav/`, and syncs `VEVENT`s + `RRULE` recurrences
- Mobile Today, Month (`Gtk.Calendar` event marks), and 30-day Agenda views, plus full event create/edit/delete sync (`PUT`/`DELETE`) and offline local calendar support

### 9. PineWhatsApp (`org.pinephone.PineWhatsApp`)
Lightweight GTK4 + Libadwaita + WebKitGTK 6.0 WhatsApp Web client tailored for the 360×680 portrait display:
- Isolated persistent SQLite cookies/credentials (`~/.local/share/pinewhatsapp/`), Chrome desktop UA compatibility, and `WEBKIT_DISABLE_DMABUF_RENDERER=1` stability on RK3399 Panfrost
- Injected **Mobile Fit** responsive CSS + Back-to-Chats HeaderBar toggle so chat lists and threads fit portrait screens cleanly without hiding the QR / phone-number linking screen
- Native unread count subtitle, Phosh notifications, per-prompt camera/mic WebRTC permissions, `~/Downloads` attachment saving, and external link dispatch to default browser

### 10. PineBrowse (`org.pinephone.PineBrowse`)
Fast, lightweight GTK4 + Libadwaita + WebKitGTK 6.0 mobile browser built as the Firefox replacement for 4 GB RAM hardware:
- **Hard 5-Tab Cap (`MAX_TABS = 5`)**: enforces at most 5 simultaneous WebViews (`1/5`–`5/5` tab drawer) with conservative `DOCUMENT_VIEWER` cache model and `MemoryPressureSettings` (384 MB ceiling)
- Built-in WebKit `UserContentFilterStore` ad/tracker blocker (`doubleclick.net`, `googlesyndication.com`, analytics, telemetry), Mobile UA default (with Desktop toggle), Find in Page, Bookmarks, and click-to-play media (`media-playback-requires-user-gesture=True`)

### 11. Phosh Screenshot Quick Setting (`phosh-screenshot-qs`)
Userspace Phosh swipe-down menu tile adding one-tap full-screen screenshots (`libphosh-plugin-screenshot-quick-setting.so`):
- Folds the quick-settings drawer before capturing via `org.gnome.Shell.Screenshot` to `~/Pictures/Screenshots/` with desktop notifications (see [`phosh-screenshot-qs/README.md`](phosh-screenshot-qs/README.md))

### 12. PineDoctor (`org.pinephone.PineDoctor`)
Comprehensive native GTK4 + Libadwaita system diagnostics, warning, and one-tap optimization app for the **PinePhone Pro**:
- **Live Telemetry Dashboard**: displays real-time RK818 battery percentage, voltage, current draw, wear, and temperature; EG25-G 4G modem registration, access technology, signal strength, and USB power control state; CPU/GPU thermals & load average; RAM/ZRAM swap usage; and root filesystem capacity
- **Non-Destructive System Checks & One-Tap Optimizations**: verifies patched 6.18-rockchip kernel features (`rk818_battery.patch` + `dwc3_core.patch` for accurate SoC and USB DWC3 S3 deep sleep), battery health & brownout margin, **`Deep` vs `s2idle` sleep mode switcher** (`/etc/systemd/sleep.conf.d/10-pinedoctor-sleep.conf`), **`brcmfmac` `systemd-sleep` Wi-Fi teardown hook** (`/usr/lib/systemd/system-sleep/50-pinephone-brcmfmac.sh`), Broadcom `BCM4345C0.hcd` RPi BT patch conflict guard, `power-profiles-daemon` status, EG25-G modem / `ModemManager` / USB power persistence (`81-modem-eg25-ppp.rules`), `mmsd-tng` MMS carrier settings, CPU `schedutil` & Panfrost GPU devfreq rate limits, THP `madvise` + MGLRU, VM watermark/writeback tuning, eMMC/SD `none` flash I/O scheduling, MPU6500 IMU polling rate, Wi-Fi `brcmfmac` power save + TCP congestion control, `earlyoom`, disk space, `journald` limits, background service bloat, and PipeWire / GeoClue / Polkit health ([Kernel & Driver Review](docs/KERNEL_DRIVER_REVIEW.md))
- **Session-Only Root (`sudo`) Mode & Report Export**: holds root credentials strictly in memory (never written to disk), asks confirmation before running any privileged fix, records full command output, and exports Markdown diagnostic reports

### 13. PineTrip (`org.pinephone.PineTrip`)
Lightweight mobile-first GTK4 + Libadwaita + WebKitGTK 6.0 Trip.com travel client tailored for PinePhone Pro (`360×680`):
- **Mobile Travel Navigation**: Android Mobile UA, automatic preservation of regional `*.trip.com` hosts (`uk.trip.com`, etc.), compact bottom quick-jump bar (`Home`, `Hotels`, `Flights`, `Trains`), full-screen toggle, zoom persistence, and persistent SQLite cookies/credentials
- **RK3399 Resource Tuning & Privacy**: `DOCUMENT_VIEWER` cache model, `MemoryPressureSettings` (384 MB limit), WebRTC/media-stream disabled, static CSS-only hiding of mobile app-download banners (zero JS observer loops or background timers), native app-store deep-link blocking (`ctripglobal://`, `trip://`, `tripcom.go.link`), geolocation permission prompts, and `~/Downloads/` itinerary/boarding-pass downloads

### 14. PineFit (`org.pinephone.PineFit`)
Native Rust GTK4 + Libadwaita mobile workout & habit coach tailored for the `360×680` PinePhone Pro display:
- **Customizable Sessions**: configurable intensity, workout duration, sessions per day and days per week, indoors (standing/mat) or outdoors (walk/run/interval), plus optional equipment (`weights`, `elastic`)
- **Anime Coach, TTS & Music**: procedural vector anime exercise illustrations, PipeWire offline Piper voice cues switching between exercises, heavy-bass 124 BPM workout synth beat or background music folder playback, weekly schedule & reminders, and gradual XP/stars/ranks/achievements progression

### 15. PineGuard (`org.pinephone.PineGuard`)
Native Rust GTK4 + Libadwaita + GStreamer stationary security camera application for PinePhone Pro:
- **Motion Detection & Capture**: AE-compensated motion detector with configurable **Motion Trigger (%)** threshold (`1%–80%`), pixel sensitivity (`Low`/`Medium`/`High`), bounding-box overlay, rear/front camera switch, stealth dim screen, wake lock, selectable Internal or **SD Card (`/media/sd`)** save location, and automatic H.264/AAC `.mp4` video + microphone voice recording with clip retention pruning
- **Timelapse Photography**: configurable automatic interval (`1–120 min`) and total duration (`0–72 hours`, or `0` to run until stopped) saving timestamped JPEG/PNG snapshots alongside security clips
- **Arm Delay & Alerts**: configurable `0–120s` arm delay countdown, desktop notifications, optional spoken Piper TTS deterrent, and optional ModemManager (`mmcli`) SMS text alerts with rate-limiting cooldown and test SMS trigger

### 16. PineNews (`org.pinephone.PineNews`)
Fast-loading native Rust GTK4 + Libadwaita news aggregator pulling 24 RSS/Atom/RDF feeds across the political spectrum:
- **Fast Clean Front Page**: loads cached headlines instantly and refreshes in ~3 seconds, showing only headline, visual bias spectrum bar, source count, age, and Left/Right Blindspot or Balanced badges
- **On-Demand Story Analysis**: tapping a story opens full Left/Center/Right outlet distribution, plain-English blindspot callouts, media ownership categories & parent-owner notes, and filterable outlet links

### 17. PineNotes (`org.pinephone.PineNotes`)
Minimalist, pure-Rust GTK4 + Libadwaita single-page note pad focused on instant startup and zero-friction capture:
- **Fast Single-Page Editor**: launches straight into the restored note page with debounced (`400ms`), unfocus, and exit autosave to `~/.local/share/pinenotes/notes.txt`
- **Write-Only Daily Backups & Explicit Clear**: writes daily backups (`backups/YYYY-MM-DD.txt`) and pre-clear snapshots automatically without any in-app backup viewer or deletion UI, plus a confirmed Clear button when the user wants a fresh page

### 18. PineTerm (`org.pinephone.PineTerm`)
Fast native Rust GTK4 + Libadwaita + VTE 4 mobile console terminal tailored for the PinePhone Pro:
- **Always-Visible Navigation & Search**: dedicated on-screen arrow keys (`←`, `↓`, `↑`, `→`), `Ctrl+R` reverse history search shortcut, a user-friendly `grep` search modal (history & files), `Tab`, `Esc`, and `^C`
- **SSH Manager & 5 Custom Shortcuts**: saved SSH profiles with stored username and password (`0600` config, launched safely via `sshpass -f`), plus 5 user-customizable quick command shortcut buttons

### 19. PineShark (`org.pinephone.PineShark`)
Mobile-first native Rust GTK4 + Libadwaita Wireshark packet analyzer powered by Debian `tshark`:
- **Live Capture & PCAP Inspection**: non-promiscuous (`-p`) local interface capture (`any`, `wlan0`, `wwu1i4`, `usb0`, `lo`), `.pcap`/`.pcapng` file browser, quick demo diagnostic capture, Wireshark display filter chips (`dns`, `tcp`, `tls`, `http`, `udp`), protocol hierarchy stats, and full `tshark -V`/`-x` packet dissection tree & hex dump inspector

### 20. PineContacts (`org.pinephone.PineContacts`)
Fast native Rust GTK4 + Libadwaita contacts book, encrypted Black Book vault, and password manager:
- **Simple Fast Address Book**: clean name + avatar list hiding contact details until tapped, optional photos, notes, WhatsApp, WeChat ID, LinkedIn, Instagram, Matrix ID with in-person SAS verification + GPS proof, and Business Marketing / CRM opt-in + CSV export
- **Encrypted Black Book & Password Manager**: PBKDF2-HMAC-SHA256 + RFC 8439 ChaCha20-Poly1305 AEAD encrypted `blackbook.enc` (with vault-embedded private photos) and `passwords.enc` featuring a CSPRNG generator, strength meter, 30s auto-clearing clipboard copy, and live RFC 6238 2FA TOTP codes
- **AI Context Metadata & Capture**: automatically records added time/day, GPS coordinates, Nominatim place, and Open-Meteo weather with natural-language search (e.g. `"Hilton stormy night"`), plus rear-camera business card scanning (`tesseract-ocr` / Gemini), voice recording capture, public web auto-fill, vCard import, and daily SD card backup (`/media/sd/Backups/PineContacts/`)

### 21. PineCall (`org.pinephone.PineCall`)
Native GTK4 + Libadwaita AI Phone Call Screening & Autonomous Outbound Call Agent linked directly into PinePhone Pro telephony (`ModemManager1.Modem.Voice`, `callaudiod`, RT5640 ALSA mixer bridge, PipeWire, and `PineContacts`):
- **Pluggable Voice Model API**: supports **Gemini 4 Neon (`gemini-4-neon`)** via the official `google-genai` SDK **Interactions API** (`client.interactions.create` stateful multi-turn calls & tool loops), **Google Gemini Live** & **OpenAI Realtime** low-latency bidirectional audio WebSockets, plus **Gemini REST** and **OpenAI-compatible STT + LLM + TTS** (with local offline Piper TTS / OpenAI TTS / ElevenLabs) and one-tap Gemini API key import from PineIDE
- **Background Knowledge & Priority Screening**: answers incoming calls instead of voicemail after a configurable ring delay, stores user background knowledge & callback hours, enforces editable intention rules (e.g., DHL/parcel deliveries -> High Priority, Hospital/GP -> Critical, Estate Agents -> Polite Decline & End), generates text summaries + full transcripts, and triggers urgent Phosh notifications
- **Persistent Outbound Call Missions**: dials goal-driven tasks (book restaurant/hairdresser, find out why a parcel is held, book hospital appointments, navigate customer support menus, request callbacks), presses IVR DTMF tones (`SendDtmf`), waits patiently on silent or music hold, automatically schedules retries on no-answer/voicemail, supports optional `pinecall-daemon.service`, mid-call whispers, one-tap human **Take Over Call**, and an interactive dry-run simulator

### 22. PineStyle (`org.pinephone.PineStyle`)
Fast native GTK4 + Libadwaita home-screen organizer, app icon customizer, and Phosh styling app:
- **Home-Screen Favorites Organizer**: re-arranges `sm.puri.phosh favorites` live with drag-and-drop, touch Move Up/Down/Top/Remove controls, A–Z sort, Undo history, `+ Add App` picker, and a live 4-column Phosh home grid preview
- **Per-App Icon Customizer & SVG Icon Studio**: swaps any system or user app's icon safely via `~/.local/share/applications/` overrides (with one-tap Reset to Original) using custom `.svg`/`.png`/`.jpg`/`.webp` images, an instant **Custom SVG Icon Studio** (20 glyphs × 8 gradient palettes × 3 shapes), or installed system/theme icon names
- **Wallpaper & Shell Styling**: one-tap wallpaper switcher synced to both home and lockscreen, Light/Dark color-scheme toggle, icon theme switcher, and text scaling factor control

### 23. PineDocs (`org.pinephone.PineDocs`)
Fast, 100% offline GTK4 + Libadwaita PinePhone Pro documentation browser and full-text search reference (`SQLite FTS5`):
- **Pre-Bundled Complete Reference (`pinedocs/data/bundled_docs.json.gz`)**: works completely offline out of the box with all 78+ sections of official PINE64 Single-Page documentation (`pine64.org/documentation/PinePhone_Pro/_full/`), PINE64 Wiki hardware/modem/AT/VoLTE/GPS guides, Tow-Boot SPI & USB recovery docs, megi's (`xnux.eu`) EG25-G power sequence docs, plus curated guides for **Mobian**, **Building `linux-rockchip` & mainline kernels**, **RK3399S/RK818/FUSB302/brcmfmac/IMX258 drivers**, **complete firmware matrix & RPi `bluez-firmware` compatibility guard**, **DIP privacy switches (1–6)**, and local repo docs
- **Instant SQLite FTS5 Search & Native Reader**: BM25-ranked instant prefix search with highlighted context snippets, category filter chips, `A-`/`A+` zoom, in-article Find highlight, bookmarks, Prev/Next chapter navigation, horizontally scrollable hardware tables, one-tap Copy on every command block, and optional online sync without ever overwriting local docs when offline

### 24. PineClock (`org.pinephone.PineClock`)
Mobile-first GTK4 + Libadwaita World Clock, Gentle Wake-Up Alarms, Tasks, Stopwatch & Timer powered by an offline 3D **globe.gl** WebGL globe (`pineclock/assets/`):
- **3D Day/Night Globe World Clock**: interactive `globe.gl` Earth blending day terrain, warm twilight terminator, and glowing city lights (`earth-day.jpg` + `earth-night.jpg`) computed from live subsolar coordinates (`solar.py`), with a `-12h … +12h` solar preview scrub slider and editable city list (70+ built-in cities + custom coordinates/timezones)
- **Alarms & Gentle Wake-Up (`audio.py`)**: 10 procedural PipeWire/PCM alarm tones (*Sunrise Harp*, *Tibetan Bowl*, *Ocean Chimes*, *Forest Dawn*, *Crystal Marimba*, *Cosmic Pulse*, *Classic Bell*, *Digital Radar*, *Beacon Alert*, *Zen Piano*) with multi-stage **Gentle Wake-Up** that gradually ramps both volume and harmonic brightness/harshness over `30s–5m` (plus 12s test ramp & snooze/haptics)
- **Tasks, Stopwatch & Timer**: quick-add tasks with priorities, due times & reminders; high-precision Cairo sweep Stopwatch with Fastest/Slowest lap detection; and Cairo countdown Timer with quick presets and selectable completion tone

### 25. PineWeather (`org.pinephone.PineWeather`)
Mobile-first GTK4 + Libadwaita 3D Weather Globe, 72-Hour Forecast, Storm Alerts & NOAA Space Weather monitor built on **globe.gl** + Open-Meteo + NOAA SWPC + GDACS:
- **Interactive 3D Weather Globe (`globe_view.py`)**: real-time sRGB Day/Night + city-lights globe with bilinearly interpolated global **Temperature**, **Cloud Cover**, **Rain Intensity**, **Wind Flow** (animated directional arcs), and geomagnetic **Aurora Oval** space-weather overlays, tap-to-inspect anywhere on Earth, and non-overlapping stacked city temperature pills
- **Hourly Slider & Next 3-Day Forecast**: interactive `0..71h` hourly scrub slider + timelapse playback driving both the 3D globe layers/solar terminator and live Temperature, Cloud Cover, Rain (`mm/h` & `%`), and Wind speed/gust cards alongside the Today + Next 3-Day forecast
- **Storm Alerts & Live Space Weather (`weather_api.py`)**: severe storm/gale/flood/cyclone detection from Open-Meteo + GDACS plus live NOAA SWPC `R`/`S`/`G` scales, planetary `Kp` index, aurora edge latitude, solar wind speed, IMF `Bt`/`Bz`, GOES X-ray flare class, and 3-day space-weather outlook

## Documentation, Proposals & Kernel Patches

- **Changelog**: [`CHANGELOG.md`](CHANGELOG.md) — detailed log of recent app, game, UI, and shell additions.
- **Game Design — PinePoint**: [`docs/PINEPOINT_DESIGN.md`](docs/PINEPOINT_DESIGN.md) — full design & lore notes for our real-world GPS X-COM resistance game receiving directives from secret central command **Pine Point**.
- **Game Concept Proposal — Dennou Grid**: [`docs/DENNOU_GRID_PROPOSAL.md`](docs/DENNOU_GRID_PROPOSAL.md) — full design & architecture proposal for a privacy-first semantic-vision cyberspace exploration game inspired by *Dennou Coil*, *Pokémon GO*, and *Ingress*.
- **New Phone Deployment Guide**: [`DEPLOYMENT.md`](DEPLOYMENT.md) — complete step-by-step setup instructions for flashing/provisioning a fresh Mobian Trixie PinePhone Pro from scratch.
- **Full Replication & System Tuning Guide**: [`SETUP_AND_TUNING.md`](SETUP_AND_TUNING.md) — covers package cleanup, `schedutil`, ZRAM, EarlyOOM, journald limits, GeoClue2/Polkit rules, Docker-compatible hotspot NAT forwarding, Phosh quick settings, and wallpapers.
- **Battery & Suspend Kernel Patches**: [`patches/README.md`](patches/README.md) — archives `dwc3_core.patch` and `rk818_battery.patch` alongside a hardware telemetry assessment and recommended kernel improvements.
- **Kernel & Driver Optimization Review**: [`docs/KERNEL_DRIVER_REVIEW.md`](docs/KERNEL_DRIVER_REVIEW.md) — hardware-grounded review of CPU/GPU DVFS, THP/MGLRU, VM writeback, flash MMC I/O, IMU sensor IRQs, `brcmfmac`/TCP BBR, and kernel patch refinements integrated into PineDoctor.
- **EG25-G 4G Modem Recovery & Persistence**: [`patches/MODEM_FIX.md`](patches/MODEM_FIX.md) — documents `fix-eg25-modem.sh` (USB autosuspend/persist udev rules, `eg25-manager` restart drop-in, and MMS APN configuration).

## Quick Deployment (Brand-New PinePhone Pro)

Follow the beginner-friendly step-by-step guide in [`DEPLOYMENT.md`](DEPLOYMENT.md), or run the all-in-one deployment script on a fresh Mobian (Debian 13 Trixie / Phosh) installation:

```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/kisdia/pinephonepro-apps.git ~/pinephonepro-apps
cd ~/pinephonepro-apps
chmod +x deploy.sh
./deploy.sh
```

`./deploy.sh` automatically installs all APT runtime/build dependencies (including `libzbar0t64`, GTK4/Libadwaita/WebKitGTK/Poppler/GStreamer/VTE dev libs, `tshark`, `sshpass`, `tesseract-ocr`, `wireguard-tools`, `nodejs`), `yt-dlp` and `google-genai`, latest stable Rust via `rustup` (`>= 1.92`), optional offline Piper TTS, system & EG25-G modem tuning, builds all 11 native Rust apps + 17 Python apps + Phosh Screenshot Quick Setting, and verifies the deployment with `./verify_deploy.sh`.

To update an already-deployed phone later:

```bash
cd ~/pinephonepro-apps
git pull
./install.sh
```

Then launch `PineCamera`, `PineNav`, `Nextcloud`, `Nextcloud Talk`, `VPN & Hotspot`, `PineTube`, `PineIDE`, `PineMail`, `PineCal`, `PineWhatsApp`, `PineBrowse`, `PineDoctor`, `Trip.com`, `PineFit`, `PineGuard`, `PineNews`, `PineNotes`, `PineTerm`, `PineShark`, `PineContacts`, `PineCall`, `PineStyle`, `PineDocs`, `PineClock`, `PineWeather`, `SHARDLINE`, or `PinePoint` from Phosh or via CLI (`pinecamera`, `pinenav`, `pinecloud`, `pinetalk`, `pinenet`, `pinetube`, `pineide`, `pinemail`, `pinecal`, `pinewhatsapp`, `pinebrowse`, `pinedoctor`, `pinetrip`, `pinefit`, `pineguard`, `pinenews`, `pinenotes`, `pineterm`, `pineshark`, `pinecontacts`, `pinecall`, `pinestyle`, `pinedocs`, `pineclock`, `pineweather`, `shardline`, `pinepoint`). See [`DEPLOYMENT.md`](DEPLOYMENT.md) for the full beginner walkthrough.

---

## OnePlus 6 (`sdm845` / `oneplus` Branch) Hardware Support & Kernel Notes

The `oneplus` branch extends all 28 apps, `deploy.sh`, `install.sh`, and `PineDoctor` with automatic **Qualcomm Snapdragon 845 (`oneplus,enchilada`)** hardware detection while preserving full PinePhone Pro compatibility:

### Hardware Adaptations Included
- **Cameras, Autofocus & Flash (`pinecamera`, `pineguard`, `pinecontacts`, `pineide`)**:
  - Dynamically discovers all 3 Qualcomm CAMSS `libcamera` sensors via PipeWire (`pw-dump`) with exact hardware-matched resolution profiles and flexible SoftISP caps (`width=[w-16,w],height=[h-8,h]` to accommodate 8-pixel SoftISP debayer border trimming):
    - **Rear (`imx376`, default)**: `1280×720`, `1600×1200`, `1920×1080`, `2048×1536`, **`2584×1940` (5MP Native)** via direct `libcamerasrc` RGBA capture.
    - **Rear (`imx519`, secondary)**: `1280×720`, `1600×1200`, `1920×1080`, `2320×1744` (4MP Native), `3840×2160` (4K UHD), **`4648×3496` (16MP Full)**.
    - **Front (`imx371`)**: `1280×720`, `1600×1200`, `1920×1080`, `2048×1536`, `3200×2400`, `3840×2160`, **`4648×3496` (16MP Full)** via direct `libcamerasrc` RGBA capture.
  - Detects the OnePlus 6 **`lc898217xc`** VCM autofocus actuator (`0..2047` range, scaled automatically across focus presets).
  - Scales `/sys/class/leds/white:flash/brightness` against `max_brightness` (`255` on OnePlus 6 vs `1` on PinePhone Pro).
  - Restricts PinePhone Pro RKISP1 CCM matrices and `ov8858`/`imx258` PipeWire AE/AWB overrides so they are not applied to Qualcomm sensors.
- **UFS Storage Reset & `ext4` Corruption Fix on Kernel `6.12-sdm845` ([`patches/99-oneplus6-ufs.rules`](patches/99-oneplus6-ufs.rules))**:
  - On OnePlus 6 (`enchilada`) running Mobian `6.12-sdm845`, the Qualcomm UFS controller (`ufshcd-qcom 1d84000.ufshc`, Samsung `KLUCG2K1EA-B0C1`) can hit repeated `pa_err=0x80000010`, `dl_err`, and `host_reset` link drops every ~2 seconds even with healthy NAND wear (`eol_info=0x01`, `life_time_estimation_a/b=0x04`). Under heavy write I/O (builds, `depmod`, IDE/Node workers), these link resets can cause `ext4` directory/journal/bitmap checksum corruption and 0-byte truncated files.
  - Disabling UFS clock gating, devfreq clock scaling, auto-hibern8, and runtime PM stops the `host_reset` storm completely. Install the udev rule (also installed automatically by `deploy.sh` on SDM845):
    ```bash
    sudo install -m 644 patches/99-oneplus6-ufs.rules /etc/udev/rules.d/99-oneplus6-ufs.rules
    sudo udevadm control --reload-rules
    sudo udevadm trigger --action=change /sys/bus/platform/devices/1d84000.ufshc
    sync
    ```
  - Verify `dmesg | grep -iE 'ufshcd.*host_reset: total|ext4' | tail -n 10` stops incrementing and check live sysfs values (`clkgate_enable=0`, `clkscale_enable=0`, `auto_hibern8=0`, `power/control=on`).
- **Speaker Audio Fix on Kernel `6.12.117+` ([`patches/fix-oneplus6-audio.sh`](patches/fix-oneplus6-audio.sh))**:
  - On Mobian's `linux-image-6.12-sdm845` (`6.12.117-1`), Qualcomm Q6AFE returns error `-22` (`DSP returned error[9]`) when enabling `SLIMBUS_1_TX` (Top Mic, `hw:0,3`) and `SLIMBUS_2_TX` (Headset Mic, `hw:0,5`), causing PipeWire's ALSA UCM prober to reject the entire `HiFi` profile and fall back to `Voice Call` (earpiece only).
  - `patches/fix-oneplus6-audio.sh` (also wired into `deploy.sh` and `PineDoctor`) backs up `/usr/share/alsa/ucm2/OnePlus/enchilada/HiFi.conf` and restores a working `HiFi` profile with **Speaker (`hw:0,2`)**, **Headphones (`hw:0,4`)**, and **Bottom Microphone (`hw:0,1`)**.
- **Diagnostics, Modem & Telephony (`pinedoctor`, `pinecall`, `deploy.sh`)**:
  - `PineDoctor` auto-detects `bq27411-0` + `pmi8998-charger`, SDM845 CPU/GPU thermal zones, Adreno `5000000.gpu` devfreq, native `s2idle` PSCI/RPMh suspend, `ath10k_snoc` Wi-Fi / `btqca` Bluetooth, UFS `/dev/sda` I/O, and the integrated `qcom-soc` modem (`qrtr-ns`, `pd-mapper`, `rmtfs`, `tqftpserv`, `ModemManager`).
  - `PineCall` supports Qualcomm SDM845 `VoiceMMode1` (`SLIMBUS_0_RX Voice Mixer VoiceMMode1` / `VoiceMMode1 Capture Mixer SLIMBUS_0_TX`) ALSA controls alongside PinePhone Pro RT5640.
  - `deploy.sh` skips PinePhone Pro-only EG25-G USB modem rules, U-Boot config, and RK3399 thermal overrides on SDM845, and protects Qualcomm modem daemons in EarlyOOM.

### `imx519` Rear Main Camera (MIPI C-PHY) Kernel Status & Upstream Patches
On Mobian's stock `6.12.117-1` kernel, `imx376` (rear) and `imx371` (front) use **4-lane MIPI D-PHY** (`bus-type = <4>`) and stream cleanly at 30 fps, whereas the primary rear **`imx519`** sensor (`16-001a` on `msm_csiphy0`) uses **3-trio MIPI C-PHY** (`bus-type = <1>`, `data-lanes = <1 2 3>`, `link-frequencies = 500399375 Hz`) and currently delivers **0 frames** (only CSID/VFE reset interrupts fire; no frame-done DMA interrupts arrive).

An active upstream/community patch set exists in **`codeberg.org/sdm845/linux`** (`sdm845-next`, updated Dec 13, 2026):
1. **`b34eeba370`** (`media: i2c: Add imx519 image sensor driver`, branch `b4/downstream-cameras`):
   - Rewritten `imx519.c` with an explicit `imx519_cphy_regs[]` register sequence (`CCS_R_CSI_SIGNALING_MODE = CSI_2_CPHY`, dual-PLL setup, `CCS_R_REQUESTED_LINK_RATE = 0x0ce40000`, and C-PHY vendor registers including `0x3e37`, `0x3e3b`, `0x3fbc`, `0x3c06=0x0048`, and 16-bit `0x3f78=0x0040`).
   - Mobian's `6.12.117-1` `imx519.ko` still uses the older register table that writes 1-byte `0x3f78=0x00` (the D-PHY value).
2. **`fb225e25de`** (`[PATCH v10] heads/b4/qcom-cphy`, branch `sdm845-next`):
   - Full MIPI C-PHY configuration in `drivers/media/platform/qcom/camss/` (`camss-csid-gen2.c`, `camss-csid.c`, `camss-csid.h`, `camss-csiphy-3ph-1-0.c`, `camss-csiphy.c`, `camss-csiphy.h`, `camss.c`, `camss.h`) — including `CSID_PHY_SEL_CPHY`, `csiphy_get_lane_mask` `offset = 1` for C-PHY, `lane_regs_sdm845_3ph`, and C-PHY link-frequency calculation.
3. **`4742099892`** (`arm64: dts: qcom: sdm845-oneplus: Camera bringup`):
   - Adds `bus-type = <MEDIA_BUS_TYPE_CSI2_CPHY>` on `camera@1a`'s endpoint and fixes `rotation = <270>` (currently `90` in Mobian's DTB).
   - When backporting `imx519.c` as an out-of-tree module against `linux-headers-6.12-sdm845`, inferring C-PHY when `num_lanes == 3` or `link_freq == 500399375` avoids needing to reflash the DTB/boot partition.
4. **Safe Out-of-Tree Module Testing Rules (`6.12-sdm845`)**:
   - Build in `/tmp` (RAM `tmpfs`) with throttled jobs (`make -j2`), never on UFS storage; validate `[ -s file.ko ]`, ARM64 ELF (`file`), and matching `6.12-sdm845` `vermagic` (`modinfo`), and run `sync` before any module operation.
   - Test `imx519.ko` and `qcom-camss.ko` strictly via `sudo insmod /tmp/...` (after stopping `wireplumber`/`pipewire`, unloading stock `qcom_camss`/`imx519`, and `sudo modprobe videobuf2-dma-sg`). Do **not** install experimental modules into `/lib/modules/6.12-sdm845/updates/` across reboots until proven boot-safe so reboots always fall back to stock modules.
   - Do **not** run live `modprobe -r qcom_camss` after a camera app has already used it on `6.12-sdm845`; reboot cleanly (`sudo sync && sudo reboot`) before reloading.

---

## Games

Alongside the native system and productivity apps above, this repository includes three PinePhone Pro game projects at different stages of development:

### 1. SHARDLINE — v0.1 Alpha (`org.pinephone.Shardline` — `shardline/`)
- **Concept**: Serverless persistent-world MMO and creature/automata card battler built in native Rust (`eframe`/`egui`), featuring customizable spaceship base-building (hulls, accommodation units, hardpoints), equipment & creature inventory, procedural visuals and menu animations, and synthesized music/SFX (`src/audio.rs`) tailored for `360×680` portrait play.
- **Current Build Status (`v0.1 Alpha`)**: Playable native ARM64 release build (`~/.local/bin/shardline`) running cleanly on PinePhone Pro Wayland/HiDPI.
- **Upcoming Next Steps**: Combat and card balance tuning, expanded creature/automata roster, persistent world events, and P2P/serverless state synchronization enhancements.

### 2. PinePoint — v0.2 Alpha (`org.pinephone.PinePoint` — `pinepoint/`, [`docs/PINEPOINT_DESIGN.md`](docs/PINEPOINT_DESIGN.md))
- **Concept**: Real-world GPS X-COM-style tactical resistance game set during an alien invasion. Players launch from a dedicated Title Screen, create a **single mandatory Ironman cell** locked behind an active **live real-world GPS fix** (zero fallback coordinates), expand with **Outposts**, monitor a live **10 km Sector Radar**, and take weekly-refreshing directives alongside a **5-Act Pine Point Story Campaign** (*Blackout Relay* through *Signal Horizon*, with Act 3 unlocking **5-operative squads**). Players physically walk to a directive's starting GPS (`<= 120 m`), deploy a team onto `240 m × 240 m` OpenStreetMap blueprint maps enriched with real Overpass API building cover, leverage operative class perks (*Ranger*, *Sniper*, *Demolitions*, *Medic*), manage Commander Radio Range and crimson threat sightlines, and share intel/resources/operatives via `<= 150 m` local P2P sync.
- **Current Build Status (`v0.2 Alpha`)**: Native Rust (`GTK4` / `Libadwaita` / `Cairo`) release build with live GNSS/GeoClue2 Base Creation gate, Outposts, 10 km Sector Radar, 5-Act Pine Point Story Campaign, cached OSM Overpass building/barrier cover extraction, tactical reach/hit-%/sightline overlays, event-driven combat VFX (tracers, explosions, heals, floating damage), Ironman autosave + Abandon Cell, and TCP local proximity sync.
- **Upcoming Next Steps (`v0.3 Alpha`)**: Enemy AI archetype diversity (Psionic Spotters, Heavy Mechs, Reinforcements pods), multi-tile Pan/Zoom strategic overworld map beyond the 10 km radar, operative equipment loadouts (armor plates, scopes, emp grenades), sound effects via PipeWire, and ambient background regional event chains.

### 3. Dennou Grid — v0.1 Alpha ([`docs/DENNOU_GRID_PROPOSAL.md`](docs/DENNOU_GRID_PROPOSAL.md))
- **Concept**: Privacy-first geolocation and semantic-vision cyberspace exploration game (*"Pixels Die in RAM"*) inspired by *Dennou Coil*, transforming real-world streets and landmarks into a cyber-augmented territory grid using H3 geospatial cells and ephemeral on-device computer vision without ever saving or uploading raw camera photos.
- **Current Build Status (`v0.1 Alpha`)**: Full game design and technical architecture proposal complete; implementation not yet started.
- **Upcoming Next Steps**: Prototype the on-device ONNX Runtime semantic tag extractor (discarding raw camera frames immediately in RAM), build the local H3 cell store and stylized multi-scale map renderer, and stand up the lightweight anonymous cyberspace sync backend.
