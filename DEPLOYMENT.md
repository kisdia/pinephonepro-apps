# Deploying `pinephonepro-apps` on a New PinePhone Pro

Step-by-step instructions to provision a fresh **Pine64 PinePhone Pro** running **Mobian (Debian 13 Trixie / `aarch64`) + Phosh (Wayland)** with the full custom app suite, hardware permissions, performance tuning, wallpapers, and optional suspend/battery kernel patches.

---

## 1. Fresh Phone Preparation

1. Flash or boot **Mobian Trixie (`aarch64` / Phosh)** on eMMC or microSD and complete initial onboarding.
2. Connect to Wi-Fi and update the base OS:
   ```bash
   sudo apt update && sudo apt full-upgrade -y
   ```
3. Verify system time synchronization (`timedatectl status`) — accurate UTC time is required for HTTPS certificates (Nextcloud, CalDAV, IMAP/SMTP, WhatsApp Web).
4. Optional: enable SSH if deploying from a computer:
   ```bash
   sudo systemctl enable --now ssh
   ```

---

## 2. Remove Competing Stock Apps & Apply System Tuning

Remove heavy/conflicting stock apps (including Firefox ESR, replaced by `PineBrowse`) while keeping shared libraries installed:

```bash
sudo apt-mark manual gir1.2-shumate-1.0 libshumate-1.0-1 libshumate-common gstreamer1.0-gtk4
sudo apt purge -y ppp-camera gnome-maps gnome-snapshot megapixels firefox-esr firefox-esr-mobile-config webext-ublock-origin-firefox || true
```

Apply the recommended PinePhone Pro responsiveness, thermal, boot & 4 GB RAM protections (detailed further in [`SETUP_AND_TUNING.md`](SETUP_AND_TUNING.md)):

```bash
# A53/A72 schedutil CPU governor + 2000 us rate limit across reboots
sudo tee /etc/tmpfiles.d/cpufreq-schedutil.conf > /dev/null <<'EOF'
w /sys/devices/system/cpu/cpufreq/policy0/scaling_governor - - - - schedutil
w /sys/devices/system/cpu/cpufreq/policy4/scaling_governor - - - - schedutil
w /sys/devices/system/cpu/cpufreq/policy0/schedutil/rate_limit_us - - - - 2000
w /sys/devices/system/cpu/cpufreq/policy4/schedutil/rate_limit_us - - - - 2000
EOF
sudo systemd-tmpfiles --create /etc/tmpfiles.d/cpufreq-schedutil.conf

# Smooth power_allocator thermal policy + MGLRU 1000ms working-set protection
sudo tee /etc/tmpfiles.d/pinephonepro-thermal-vm.conf > /dev/null <<'EOF'
w /sys/class/thermal/thermal_zone0/policy - - - - power_allocator
w /sys/class/thermal/thermal_zone1/policy - - - - power_allocator
w /sys/class/thermal/thermal_zone2/policy - - - - power_allocator
w /sys/kernel/mm/lru_gen/min_ttl_ms - - - - 1000
EOF
sudo systemd-tmpfiles --create /etc/tmpfiles.d/pinephonepro-thermal-vm.conf

# Quiet kernel console (loglevel=3) + default entry (6.18-rockchip once installed)
sudo tee /etc/u-boot-menu/conf.d/99-pinephonepro.conf > /dev/null <<'EOF'
U_BOOT_DEFAULT="l0"
U_BOOT_PARAMETERS="consoleblank=0 loglevel=3 ro quiet splash plymouth.ignore-serial-consoles vt.global_cursor_default=0 reboot=panic_warm"
EOF
sudo u-boot-update

# Compressed ZRAM swap + eMMC dirty-page & quiet printk sysctls
sudo apt install -y systemd-zram-generator earlyoom
sudo tee /etc/systemd/zram-generator.conf > /dev/null <<'EOF'
[zram0]
zram-size = min(ram * 0.75, 4096)
compression-algorithm = lzo-rle
EOF
sudo tee /etc/sysctl.d/99-pinephonepro-zram.conf > /dev/null <<'EOF'
vm.page-cluster = 0
vm.swappiness = 100
vm.dirty_background_ratio = 5
vm.dirty_ratio = 10
vm.vfs_cache_pressure = 50
kernel.printk = 3 4 1 3
EOF
sudo sysctl --system
sudo systemctl daemon-reload
sudo systemctl start systemd-zram-setup@zram0.service

# Socket-activate Docker (if installed), stop wait-online & fwupd auto-start
sudo systemctl disable --now NetworkManager-wait-online.service
sudo systemctl disable --now fwupd-refresh.timer || true
sudo systemctl stop fwupd.service fwupd-refresh.service 2>/dev/null || true
sudo systemctl mask fwupd.service fwupd-refresh.service
if systemctl list-unit-files docker.service >/dev/null 2>&1; then
  sudo systemctl disable --now docker.service containerd.service
  sudo systemctl enable --now docker.socket
fi

# EarlyOOM protection (protects Phosh, PipeWire, and cellular modem daemons)
sudo tee /etc/default/earlyoom > /dev/null <<'EOF'
EARLYOOM_ARGS="-m 5 -s 10 -r 60 --avoid '(^|/)(phosh|phoc|pipewire|wireplumber|dbus-daemon|systemd|ModemManager|eg25-manager|sshd)$'"
EOF
sudo systemctl enable --now earlyoom

# Bounded journald disk usage
sudo mkdir -p /etc/systemd/journald.conf.d
sudo tee /etc/systemd/journald.conf.d/50-size.conf > /dev/null <<'EOF'
[Journal]
SystemMaxUse=100M
RuntimeMaxUse=32M
EOF
sudo systemctl restart systemd-journald

# Disable background gnome-software, Evolution alarm/calendar & unused desktop session daemons
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/org.gnome.Software.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Software
Hidden=true
EOF
cat > ~/.config/autostart/org.gnome.Evolution-alarm-notify.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Evolution Alarm Notify
Hidden=true
EOF
for u in \
  org.gnome.SettingsDaemon.Smartcard.service \
  org.gnome.SettingsDaemon.PrintNotifications.service \
  org.gnome.SettingsDaemon.Wacom.service \
  org.gnome.SettingsDaemon.Sharing.service \
  org.gnome.SettingsDaemon.Color.service \
  gvfs-afc-volume-monitor.service \
  gvfs-gphoto2-volume-monitor.service \
  gvfs-goa-volume-monitor.service \
  evolution-calendar-factory.service \
  evolution-source-registry.service; do
  systemctl --user stop "$u" 2>/dev/null || true
  systemctl --user mask "$u"
done
```

---

## 3. Install Runtime Dependencies

Install all required GTK4, Libadwaita, GStreamer, Libcamera, WebKitGTK 6.0, SourceView, VTE, WireGuard, Python, and `yt-dlp` packages:

```bash
sudo apt install -y \
  git python3-pip \
  python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-shumate-1.0 gir1.2-webkit-6.0 \
  gir1.2-gtksource-5 gir1.2-vte-3.91 gir1.2-gst-plugins-base-1.0 gir1.2-geoclue-2.0 \
  gstreamer1.0-tools gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-gtk4 \
  libcamera-tools libcamera-ipa v4l-utils libzbar0 wireguard-tools nodejs \
  python3-pil python3-numpy python3-opencv python3-requests python3-cairo \
  python3-qrcode python3-icalendar python3-dateutil

pip3 install --user --break-system-packages --upgrade "yt-dlp[default]"
```

---

## 4. Clone Repository & Run `./install.sh`

```bash
git clone https://github.com/kisdia/pinephonepro-apps.git ~/pinephonepro-apps
cd ~/pinephonepro-apps
chmod +x install.sh
./install.sh
```

What `./install.sh` sets up automatically:
1. Installs CLI wrappers in `/usr/local/bin/`:
   - `pinecamera`, `pinenav`, `pinecloud`, `pinetalk`, `pinenet`, `pinetube`, `pineide`, `pinemail`, `pinecal`, `pinewhatsapp`, `pinebrowse`
2. Registers `PineBrowse` (`org.pinephone.PineBrowse.desktop`) as the default web browser (`http`/`https`/`html`).
2. Installs GeoClue2 exact-accuracy configs (`/etc/geoclue/conf.d/pinecamera.conf`, `pinenav.conf`) and Polkit GPS rules (`/etc/polkit-1/rules.d/50-pinenav-gps.rules`).
3. Installs NetworkManager Polkit rules (`/etc/polkit-1/rules.d/51-pinenet-network.rules`) and Docker-compatible hotspot NAT forwarding (`/etc/NetworkManager/dispatcher.d/90-hotspot-docker-forward`).
4. Installs `.desktop` entries into `~/.local/share/applications/` and scalable `.svg` icons into `~/.local/share/icons/hicolor/scalable/apps/`.
5. Copies `wallpapers/*.jpg` into `~/Pictures/Wallpapers/`, applies `pinephone-cyber-night.jpg`, enables Phosh's Wi-Fi Hotspot & Mobile Data quick settings, and refreshes the desktop/icon caches.

---

## 5. Optional Battery & Suspend Kernel Patches (`6.18-rockchip`)

For deeper suspend power savings on RK3399 + RK818 hardware, see [`patches/README.md`](patches/README.md) (`dwc3_core.patch` and `rk818_battery.patch`). After installing a patched kernel `.deb`:

```bash
sudo dpkg -i linux-image-6.18-rockchip_*.deb
sudo u-boot-update
sudo reboot
```

After reboot, verify `uname -r` reports the patched kernel and enable Phosh auto-suspend if desired:

```bash
gsettings set sm.puri.phosh enable-suspend true
```

---

## 6. First-Run Setup Per App

| App | Command | First-Run Setup Notes |
| --- | --- | --- |
| **PineCamera** | `pinecamera` | Ready out of the box (`imx258` rear / `ov8858` front, QR scanner, hardware LED flash, GPS EXIF). |
| **PineNav** | `pinenav` | Open menu -> **Offline Maps** to cache your home region over Wi-Fi; GPS uses ModemManager NMEA automatically. |
| **Nextcloud & Talk** | `pinecloud`, `pinetalk` | Enter your Nextcloud base URL (e.g. `https://nextcloud.autodiscovery.co.uk`) and sign in; Talk uses isolated WebRTC storage. Both `/apps/...` and `/index.php/apps/...` servers are supported. |
| **VPN & Hotspot** | `pinenet` | Import or paste a WireGuard `.conf` tunnel; toggle Mobile Data and Wi-Fi Hotspot (`2.4 GHz` or `5 GHz`) with QR sharing. |
| **PineTube** | `pinetube` | Ready immediately; uses RK3399 `v4l2slh264dec`/`v4l2slvp9dec` hardware decoding. Update `yt-dlp` periodically with `pip3 install --user --break-system-packages -U "yt-dlp[default]"`. |
| **PineIDE** | `pineide` | Open Settings (gear icon) and paste your Gemini API key (stored locally with `0600` permissions in `~/.config/pineide/config.json`). Hold the mic button for push-to-talk; optionally enter session-only `sudo` password in the lock menu. |
| **PineMail** | `pinemail` | Pick a provider preset (Gmail/Fastmail/Outlook/iCloud/Proton Bridge/Custom IMAP+SMTP), enter credentials or App Password, tap **Test & Save Account**. |
| **PineCal** | `pinecal` | Automatically pre-fills the Nextcloud URL from PineCloud if already configured; open menu -> **Nextcloud & Calendars** and enter your Nextcloud username + App Password (`/.well-known/caldav`). Local offline events work without an account. |
| **PineWhatsApp** | `pinewhatsapp` | On first launch, scan the WhatsApp Web QR code with your primary phone (`WhatsApp -> Linked Devices -> Link a Device`) or tap **Link with phone number**. Tap the top-left Back arrow inside Mobile Fit mode to return from a chat to the chat list. |
| **PineBrowse** | `pinebrowse` | Ready immediately as the default browser; capped at 5 simultaneous tabs (`1/5`–`5/5` drawer) with built-in ad/tracker blocking and mobile User-Agent by default. |

---

## 7. Updating an Installed Phone

Pull updates from GitHub and re-run `./install.sh` (all `~/.config/*` credentials and `~/.local/share/*` offline databases remain intact):

```bash
cd ~/pinephonepro-apps
git pull
./install.sh
```

---

## 8. Troubleshooting Checklist

- **App icons missing in Phosh grid:** run `update-desktop-database ~/.local/share/applications && gtk-update-icon-cache -f ~/.local/share/icons/hicolor`.
- **WebKitGTK black screen or crash in `pinecloud`/`pinetalk`/`pinewhatsapp`:** ensure launch goes through `/usr/local/bin/*` or set `WEBKIT_DISABLE_DMABUF_RENDERER=1`.
- **Camera busy (`libcamera` / `PipeWire` error):** only one camera consumer (`pinecamera`, `pinetalk` video call, or `pineide` camera modal) can hold the active sensor at a time; close other camera apps before capturing.
- **No internet behind Wi-Fi Hotspot when Docker is installed:** verify `/etc/NetworkManager/dispatcher.d/90-hotspot-docker-forward` has mode `0755` owned by `root:root`.
