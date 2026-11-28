# PinePhone Pro Apps

Native, mobile-first GTK4 + Libadwaita applications tailored for the **PinePhone Pro** running Debian / Mobian / Armbian on Phosh (Wayland).

## Included Apps

### 1. PineCamera (`org.pinephone.PineCamera`)
Fast, zero-freeze camera application built around PipeWire + `libcamera` + `gtk4paintablesink`:
- Dual sensor support: rear (`imx258`) and front (`ov8858`) cameras with seamless switching
- On-demand full-resolution still capture (up to `3200x2400` / `2048x1536`) without freezing the live viewfinder
- Hardware LED flash (`off` / `on` / `torch`) and `dw9714` V4L2 tap-to-focus sweep + manual focus slider
- Video recording with optional microphone audio (`MP4`/`mkv`)
- Live QR/barcode scanner (`libzbar`), rule-of-thirds / crosshair grid, self-timer, zoom, and brightness control
- Automatic GeoClue2 / ModemManager GPS EXIF geo-tagging (`GPSLatitude`, `GPSLongitude`, altitude, timestamp)
- Responsive portrait (`360x720`) and landscape (`720x360`) layouts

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
- **Wallpapers**: custom PinePhone Pro background artwork in `wallpapers/` (`pinephone-cyber-night.jpg` and `pinephone-forest-dusk.jpg`)

### 5. PineTube (`org.pinephone.PineTube`)
Lightweight, hardware-accelerated YouTube app built directly on GStreamer (`rkvdec` `v4l2slh264dec` / `v4l2slvp9dec` + `gtk4paintablesink`) and `yt-dlp`:
- Zero heavy Chromium/Electron/WebKit browser overhead (~70 MB RAM footprint vs. 600+ MB web players)
- Excludes CPU-bound AV1 streams so RK3399 hardware-decodes H.264/VP9 at `360p`–`1080p`
- Fast YouTube search, pasted-URL playback, local SQLite **Subscriptions** (synced concurrently via YouTube Atom RSS feeds), **Watch Later**, and **Watch History** with playback resume
- Tap HUD overlay, seekbar, playback speed (`0.75×`–`2.0×`), background Audio-Only toggle, mini-player, and automatic screensaver inhibition during active video playback

### 6. PineIDE (`org.pinephone.PineIDE`)
Lightweight, native GTK4 + Libadwaita mobile Gemini IDE built around `GtkSourceView 5`, `VTE 4`, PipeWire audio, and PipeWire `libcamera`:
- **Multimodal Gemini Chat & Tool Agent (`pineide`)**: supports text prompts, open editor file context, multi-turn function calling (`list_files`, `read_file`, `write_file`, `edit_file`, `run_command`), and automatic editor reload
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

## Documentation & Kernel Patches

- **New Phone Deployment Guide**: [`DEPLOYMENT.md`](DEPLOYMENT.md) — complete step-by-step setup instructions for flashing/provisioning a fresh Mobian Trixie PinePhone Pro from scratch.
- **Full Replication & System Tuning Guide**: [`SETUP_AND_TUNING.md`](SETUP_AND_TUNING.md) — covers package cleanup, `schedutil`, ZRAM, EarlyOOM, journald limits, GeoClue2/Polkit rules, Docker-compatible hotspot NAT forwarding, Phosh quick settings, and wallpapers.
- **Battery & Suspend Kernel Patches**: [`patches/README.md`](patches/README.md) — archives `dwc3_core.patch` and `rk818_battery.patch` alongside a hardware telemetry assessment and recommended kernel improvements.

## Dependencies (Debian / Mobian / Armbian)

```bash
sudo apt install \
  python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-shumate-1.0 gir1.2-webkit-6.0 \
  gir1.2-gtksource-5 gir1.2-vte-3.91 gir1.2-gst-plugins-base-1.0 gir1.2-geoclue-2.0 \
  gstreamer1.0-tools gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-gtk4 \
  libcamera-tools libcamera-ipa v4l-utils libzbar0 wireguard-tools nodejs \
  python3-pil python3-numpy python3-opencv python3-requests python3-cairo python3-qrcode \
  python3-icalendar python3-dateutil
pip3 install --user --upgrade "yt-dlp[default]"
```

## Installation

```bash
chmod +x install.sh
./install.sh
```

Then launch `PineCamera`, `PineNav`, `Nextcloud`, `Nextcloud Talk`, `VPN & Hotspot`, `PineTube`, `PineIDE`, `PineMail`, `PineCal`, `PineWhatsApp`, or `PineBrowse` from Phosh or via CLI (`pinecamera`, `pinenav`, `pinecloud`, `pinetalk`, `pinenet`, `pinetube`, `pineide`, `pinemail`, `pinecal`, `pinewhatsapp`, `pinebrowse`). See [`DEPLOYMENT.md`](DEPLOYMENT.md) for a full new-phone walkthrough.
