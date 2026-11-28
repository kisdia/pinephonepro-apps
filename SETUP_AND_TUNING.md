# PinePhone Pro Setup, Tuning & Replication Guide

Complete reproducible documentation of all OS cleanups, system tuning, permissions, Phosh UI customizations, custom native apps, and kernel patches applied on this **Pine64 PinePhone Pro** running **Mobian (Debian 13 Trixie / `aarch64`)** with **Phosh (Wayland)**.

> For a single end-to-end checklist tailored to provisioning a brand-new PinePhone Pro from scratch, see [`DEPLOYMENT.md`](DEPLOYMENT.md).

---

## 1. Remove Duplicate / Problematic Preinstalled Apps

Remove competing stock camera/map apps while marking shared runtime libraries manual so `apt autoremove` does not break custom apps:

```bash
sudo apt-mark manual gir1.2-shumate-1.0 libshumate-1.0-1 libshumate-common gstreamer1.0-gtk4
sudo apt purge -y ppp-camera gnome-maps gnome-snapshot megapixels || true
```

---

## 2. System Performance, Memory & Log Tuning

### 2.1 CPU Frequency Governor (`schedutil`)
Switch both big.LITTLE clusters (`policy0` A53 cores & `policy4` A72 cores) to `schedutil` across boots:

```bash
sudo tee /etc/tmpfiles.d/cpufreq-schedutil.conf > /dev/null <<'EOF'
w /sys/devices/system/cpu/cpufreq/policy0/scaling_governor - - - - schedutil
w /sys/devices/system/cpu/cpufreq/policy4/scaling_governor - - - - schedutil
EOF
sudo systemd-tmpfiles --create /etc/tmpfiles.d/cpufreq-schedutil.conf
```

### 2.2 Compressed ZRAM Swap + Kernel VM Sysctls
Configure `systemd-zram-generator` (`lzo-rle`, up to 75% RAM / 4 GiB) and zero-readahead zram sysctls:

```bash
sudo apt install -y systemd-zram-generator
sudo tee /etc/systemd/zram-generator.conf > /dev/null <<'EOF'
[zram0]
zram-size = min(ram * 0.75, 4096)
compression-algorithm = lzo-rle
EOF

sudo tee /etc/sysctl.d/99-pinephonepro-zram.conf > /dev/null <<'EOF'
vm.page-cluster = 0
vm.swappiness = 100
EOF
sudo sysctl --system
sudo systemctl daemon-reload
sudo systemctl start systemd-zram-setup@zram0.service
```

### 2.3 EarlyOOM Protection (Protecting Core Phosh & Telephony Daemons)
Prevent hard 4 GB RAM freezes while protecting Phosh, PipeWire, and modem/call daemons:

```bash
sudo apt install -y earlyoom
sudo tee /etc/default/earlyoom > /dev/null <<'EOF'
EARLYOOM_ARGS="-m 5 -s 10 -r 60 --avoid '(^|/)(phosh|phoc|pipewire|wireplumber|dbus-daemon|systemd|ModemManager|eg25-manager|sshd)$'"
EOF
sudo systemctl enable --now earlyoom
```

### 2.4 Cap Systemd Journal Size
Keep eMMC writes & disk consumption bounded:

```bash
sudo mkdir -p /etc/systemd/journald.conf.d
sudo tee /etc/systemd/journald.conf.d/50-size.conf > /dev/null <<'EOF'
[Journal]
SystemMaxUse=100M
RuntimeMaxUse=32M
EOF
sudo systemctl restart systemd-journald
```

### 2.5 Disable Background `gnome-software` Autostart (Saves ~150–250 MB Idle RAM)

```bash
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/org.gnome.Software.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Software
Hidden=true
EOF
```

---

## 3. Permissions, Sensors & Cellular Hotspot Networking

The repository's `./install.sh` installs all of the following automatically, or you can inspect their locations:

- **GeoClue2 Desktop Whitelists** (`max-accuracy=exact`, `system=false`):
  - `/etc/geoclue/conf.d/pinecamera.conf`
  - `/etc/geoclue/conf.d/pinenav.conf`
- **Polkit EG25-G ModemManager GNSS Access** (`/etc/polkit-1/rules.d/50-pinenav-gps.rules`):
  - Grants `mobian` / `sudo` / `plugdev` passwordless access to `org.freedesktop.ModemManager1.Location` so `PineNav` and `PineCamera` read hardware GPS NMEA fixes without GeoIP city-level fallbacks.
- **Polkit NetworkManager VPN & Hotspot Permissions** (`/etc/polkit-1/rules.d/51-pinenet-network.rules`):
  - Grants `mobian` / `netdev` / `sudo` passwordless control over `network-control`, `enable-disable-wifi`, `enable-disable-wwan`, `wifi.share.protected`, `wifi.share.open`, `settings.modify.own`, `settings.modify.system`, and `wifi.scan`.
- **Docker-Compatible Wi-Fi Hotspot NAT Dispatcher** (`/etc/NetworkManager/dispatcher.d/90-hotspot-docker-forward`):
  - Because `dockerd` sets iptables `FORWARD` default policy to `DROP`, shared AP interfaces (`ipv4.method=shared`) lose internet forwarding unless `DOCKER-USER` accepts packets from `$IFACE` and `RELATED,ESTABLISHED` return traffic. This dispatcher automatically inserts/removes those rules on `up`/`down`.

---

## 4. Phosh Quick Settings & Wallpapers

Enable Phosh's native Wi-Fi Hotspot & Mobile Data quick settings and apply the included custom PinePhone Pro wallpaper (`wallpapers/pinephone-cyber-night.jpg`):

```bash
WALLPAPER_DIR="$HOME/Pictures/Wallpapers"
mkdir -p "$WALLPAPER_DIR"
cp wallpapers/*.jpg "$WALLPAPER_DIR/"

gsettings set org.gnome.desktop.background picture-uri "file://$WALLPAPER_DIR/pinephone-cyber-night.jpg"
gsettings set org.gnome.desktop.background picture-uri-dark "file://$WALLPAPER_DIR/pinephone-cyber-night.jpg"
gsettings set org.gnome.desktop.background picture-options "zoom"
gsettings set org.gnome.desktop.screensaver picture-uri "file://$WALLPAPER_DIR/pinephone-cyber-night.jpg"
gsettings set org.gnome.desktop.screensaver picture-options "zoom"
gsettings set sm.puri.phosh.plugins quick-settings "['wifi-hotspot-quick-setting', 'mobile-data-quick-setting']"
```

> **Optional Standby Suspend Toggle:** If `sm.puri.phosh enable-suspend` is `false` on your image and you want auto-sleep with the patched `6.18-rockchip` kernel, enable it in Phosh Settings or run `gsettings set sm.puri.phosh enable-suspend true`.

---

## 5. Custom Native Mobile App Suite

Install all APT and Python dependencies, then run `./install.sh`:

```bash
sudo apt update
sudo apt install -y \
  python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-shumate-1.0 gir1.2-webkit-6.0 \
  gir1.2-gtksource-5 gir1.2-vte-3.91 gir1.2-gst-plugins-base-1.0 gir1.2-geoclue-2.0 \
  gstreamer1.0-tools gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-gtk4 \
  libcamera-tools libcamera-ipa v4l-utils libzbar0 wireguard-tools nodejs \
  python3-pil python3-numpy python3-opencv python3-requests python3-cairo python3-qrcode \
  python3-icalendar python3-dateutil

pip3 install --user --break-system-packages --upgrade "yt-dlp[default]"

chmod +x install.sh
./install.sh
```

### Notable Hardware & Stability Engineering Choices Inside the Apps

1. **PineCamera (`pinecamera/`)**:
   - Keeps PipeWire preview fixed at `1280x720` (`gtk4paintablesink`) while capturing still photos on demand up to sensor max (`3200x2400` rear / `2048x1536` front) and explicitly calling `gc.collect()` to release `rkisp1` / PipeWire refs without stalling.
   - `FrontExposureHelper` overrides `ov8858` under-exposed defaults via `pw-cli set-param ... Props`.
   - Separate rear/front orientation transforms matched to PinePhone Pro sensor mounting; Phosh `IDLE` + `org.gnome.SessionManager` screensaver inhibition while open; swipe-down settings drawer; dedicated **QR** mode with full-res `libzbar` + OpenCV fallback and automatic web link launching.
2. **PineNav (`pinenav/`)**:
   - `Libshumate` backed by local SQLite OSM tile caching, offline region downloader, OSRM routing with offline cache, and direct ModemManager EG25-G NMEA GPS polling (rejecting coarse GeoIP fallbacks > 500 m).
3. **Nextcloud & Nextcloud Talk (`pinecloud/`)**:
   - WebKitGTK 6.0 with `WEBKIT_DISABLE_DMABUF_RENDERER=1` (prevents Panfrost + `phoc` DMA-BUF compositor crashes), isolated per-app SQLite `NetworkSession` directories, `index.php` fallback routing for Nextcloud instances without Apache `mod_rewrite`, WebRTC media/camera permissions, Phosh notifications, and active-call screensaver inhibition.
4. **VPN & Hotspot (`pinenet/`)**:
   - NetworkManager-backed WireGuard `.conf` import/paste + per-tunnel toggles + Mobile Data + AP Hotspot (`ipv4.method=shared`) + scannable Wi-Fi QR code.
5. **PineTube (`pinetube/`)**:
   - Native GStreamer (`rkvdec` `v4l2slh264dec` / `v4l2slvp9dec` into `gtk4paintablesink`), excluding CPU-bound AV1 streams, paired with `nodejs` V8 (~1.8 s stream resolution vs ~53 s on QuickJS).
6. **PineIDE (`pineide/`)**:
   - Pure REST multimodal Gemini client + tool loop (`list_files`, `read_file`, `write_file`, `edit_file`, `run_command`), `pw-record` Push-to-Talk WAV voice capture (avoids `parecord`'s 2 s `fragsize` short-clip loss), on-demand PipeWire camera modal, `GtkSourceView 5`, `VTE 4`, and strict in-memory `SudoSession`.
7. **PineMail (`pinemail/`)**:
   - Pure-stdlib `imaplib` + `smtplib` + MIME parser + zero-WebKit HTML-to-text converter backed by SQLite UID caching (`~/.local/share/pinemail/pinemail.db`) and `0600` multi-account storage.
8. **PineCal (`pinecal/`)**:
   - Lightweight Nextcloud CalDAV (`/.well-known/caldav` -> `/remote.php/dav/`) + `icalendar`/`dateutil.rrule` recurrence engine with SQLite offline cache, auto-inheriting server URLs from `~/.config/pinecloud/config.json`.
9. **PineWhatsApp (`pinewhatsapp/`)**:
   - Isolated WebKitGTK 6.0 session with persistent SQLite cookies, `WEBKIT_DISABLE_DMABUF_RENDERER=1` stability, injected Mobile Fit stylesheet/script for 360px chat navigation, external link dispatch via `Gtk.UriLauncher`, and Phosh notifications.

---

## 6. Kernel Battery & Suspend Patch Installation (`6.18-rockchip`)

See [`patches/README.md`](patches/README.md) for the full technical analysis, build instructions, battery assessment, and recommended improvements. To install a built `.deb` alongside stock `6.12-rockchip`:

```bash
sudo dpkg -i linux-image-6.18-rockchip_6.18.7-1_arm64.deb
sudo u-boot-update
```

Reboot and confirm `uname -r` reports `6.18-rockchip`. If needed, use the U-Boot boot menu to boot back into `6.12-rockchip`.
