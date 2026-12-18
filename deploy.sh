#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# PinePhone Pro (Mobian Trixie / Phosh) All-in-One Deployment Script
# Installs all OS dependencies, Python/Rust toolchains, system tuning,
# modem fixes, Phosh screenshot quick setting, and all 28 native apps.
# ==============================================================================

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

SKIP_UPGRADE=0
SKIP_PURGE=0
SKIP_TUNING=0
SKIP_PIPER=0
SKIP_VERIFY=0
RUN_TESTS=0

for arg in "$@"; do
  case "$arg" in
    --skip-upgrade) SKIP_UPGRADE=1 ;;
    --skip-purge)   SKIP_PURGE=1 ;;
    --skip-tuning)  SKIP_TUNING=1 ;;
    --skip-piper)   SKIP_PIPER=1 ;;
    --skip-verify)  SKIP_VERIFY=1 ;;
    --run-tests)    RUN_TESTS=1 ;;
    -h|--help)
      cat <<'USAGE'
Usage: ./deploy.sh [options]

All-in-one deployment script for a brand-new PinePhone Pro running Mobian (Debian 13 Trixie / Phosh).

Options:
  --skip-upgrade   Skip 'apt full-upgrade' (still runs 'apt update' and installs dependencies)
  --skip-purge     Keep stock apps (Firefox ESR, GNOME Maps, Megapixels, etc.)
  --skip-tuning    Skip system performance/ZRAM/EarlyOOM/modem tuning
  --skip-piper     Skip downloading optional offline Piper TTS voice (~89 MB)
  --skip-verify    Skip post-install verification checks
  --run-tests      Also run full Python + Rust unit test suites after installation
  -h, --help       Show this help message
USAGE
      exit 0
      ;;
    *)
      echo "Unknown option: $arg (use --help for usage)" >&2
      exit 2
      ;;
  esac
done

# Helper formatting
banner() {
  echo ""
  echo "======================================================================"
  echo "  $1"
  echo "======================================================================"
}

info() { echo "[INFO] $1"; }
warn() { echo "[WARN] $1" >&2; }

if [ "$(id -u)" -eq 0 ]; then
  echo "ERROR: Do NOT run ./deploy.sh with 'sudo' or as root!" >&2
  echo "       Run it as your normal user (e.g. 'mobian'): ./deploy.sh" >&2
  echo "       The script will ask for your sudo password automatically when needed." >&2
  exit 1
fi

banner "PinePhone Pro / OnePlus 6 Apps — Full Deployment"
IS_SDM845=0
if uname -r | grep -qiE 'sdm845|qcom' || grep -qiE 'oneplus|sdm845' /proc/device-tree/compatible 2>/dev/null; then
  IS_SDM845=1
fi
DEVICE_MODEL="$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo 'Unknown')"
info "Repository: $REPO_DIR"
info "User:       $USER (HOME=$HOME)"
info "Device:     $DEVICE_MODEL (sdm845=$IS_SDM845)"
info "Kernel:     $(uname -r) ($(uname -m))"

# Request sudo upfront and keep the credential alive until script exit
info "Checking administrator (sudo) access — enter your phone PIN/password if prompted..."
sudo -v
(
  while true; do
    sudo -n true
    sleep 50
    kill -0 "$$" 2>/dev/null || exit
  done
) 2>/dev/null &
SUDO_KEEPALIVE_PID=$!
cleanup() {
  kill "$SUDO_KEEPALIVE_PID" 2>/dev/null || true
}
trap cleanup EXIT

# ------------------------------------------------------------------------------
# Step 1: Update system package lists (and optionally upgrade base OS)
# ------------------------------------------------------------------------------
banner "[1/8] Updating Mobian package lists"
sudo apt-get update
if [ "$SKIP_UPGRADE" -eq 0 ]; then
  info "Upgrading installed OS packages (this may take a few minutes on a fresh phone)..."
  sudo DEBIAN_FRONTEND=noninteractive apt-get full-upgrade -y
else
  info "Skipping apt full-upgrade (--skip-upgrade)."
fi

# ------------------------------------------------------------------------------
# Step 2: Install all APT runtime & build dependencies
# ------------------------------------------------------------------------------
banner "[2/8] Installing system, GUI, multimedia, and build dependencies"

# Allow non-root packet capture for PineShark without interactive debconf prompts
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y debconf-utils
echo "wireshark-common wireshark-common/install-setuid boolean true" | sudo debconf-set-selections

# Pick Debian Trixie libzbar0t64 if available, otherwise fallback to libzbar0
ZBAR_PKG="libzbar0t64"
if ! apt-cache show "$ZBAR_PKG" >/dev/null 2>&1; then
  ZBAR_PKG="libzbar0"
fi

APT_PACKAGES=(
  # Core build & download tools
  git curl ca-certificates build-essential pkg-config
  # Native C/Rust GTK4, Libadwaita, WebKitGTK 6.0, Poppler, GStreamer, VTE, Wayland dev libs
  libgtk-4-dev libadwaita-1-dev libwebkitgtk-6.0-dev libsoup-3.0-dev
  libpoppler-glib-dev libcairo2-dev
  libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev
  libvte-2.91-gtk4-dev libwayland-dev libxkbcommon-dev libegl1-mesa-dev
  # Python & GObject Introspection runtime bindings
  python3-pip python3-gi python3-gi-cairo
  gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-shumate-1.0 gir1.2-webkit-6.0
  gir1.2-gtksource-5 gir1.2-vte-3.91 gir1.2-gst-plugins-base-1.0
  gir1.2-geoclue-2.0 gir1.2-soup-3.0
  # Camera, GStreamer, QR decoding, WireGuard, YouTube JS runtime, audio/video
  gstreamer1.0-tools gstreamer1.0-plugins-good gstreamer1.0-plugins-bad
  gstreamer1.0-plugins-ugly gstreamer1.0-gtk4 gstreamer1.0-libcamera gstreamer1.0-pipewire
  libcamera-tools libcamera-ipa v4l-utils "$ZBAR_PKG"
  wireguard-tools nodejs ffmpeg
  # Python libraries
  python3-pil python3-numpy python3-opencv python3-requests python3-cairo
  python3-qrcode python3-icalendar python3-dateutil python3-bs4 python3-websockets
  # App helper tools (OCR, SSH manager, packet capture, offline speech fallback, ZRAM/OOM)
  tesseract-ocr tesseract-ocr-eng sshpass tshark espeak-ng
  systemd-zram-generator earlyoom
)

sudo DEBIAN_FRONTEND=noninteractive apt-get install -y "${APT_PACKAGES[@]}"

if getent group wireshark >/dev/null 2>&1; then
  sudo usermod -aG wireshark "$USER" || true
fi

# ------------------------------------------------------------------------------
# Step 3: Install Python pip user packages (yt-dlp & google-genai)
# ------------------------------------------------------------------------------
banner "[3/8] Installing Python packages (yt-dlp and google-genai)"
mkdir -p "$HOME/.local/bin"
export PATH="$HOME/.local/bin:$PATH"

pip3 install --user --break-system-packages --upgrade "yt-dlp[default]" google-genai

# Ensure ~/.local/bin and ~/.cargo/bin are added to ~/.profile for future logins
if ! grep -q 'HOME/.local/bin' "$HOME/.profile" 2>/dev/null; then
  cat >> "$HOME/.profile" <<'EOF'

# Added by pinephonepro-apps deploy.sh
if [ -d "$HOME/.local/bin" ]; then
    PATH="$HOME/.local/bin:$PATH"
fi
EOF
fi

# ------------------------------------------------------------------------------
# Step 4: Install / update Rust toolchain via rustup (requires rustc >= 1.92)
# ------------------------------------------------------------------------------
banner "[4/8] Setting up Rust toolchain (rustup stable >= 1.92)"
if [ -d "$HOME/.cargo/bin" ]; then
  export PATH="$HOME/.cargo/bin:$PATH"
fi

rust_meets_min() {
  if ! command -v rustc >/dev/null 2>&1; then
    return 1
  fi
  local ver major minor
  ver="$(rustc --version | awk '{print $2}')"
  major="${ver%%.*}"
  minor="${ver#*.}"; minor="${minor%%.*}"
  [ "$major" -gt 1 ] || { [ "$major" -eq 1 ] && [ "$minor" -ge 92 ]; }
}

if rust_meets_min; then
  info "Rust already meets requirement: $(rustc --version)"
else
  if command -v rustup >/dev/null 2>&1; then
    info "Updating existing rustup toolchain to latest stable..."
    rustup update stable
    rustup default stable
  else
    info "Installing latest stable Rust via rustup (Debian's apt rustc is too old for gtk4 0.11)..."
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain stable
  fi
  # shellcheck disable=SC1091
  [ -f "$HOME/.cargo/env" ] && . "$HOME/.cargo/env"
  export PATH="$HOME/.cargo/bin:$PATH"
  info "Installed Rust: $(rustc --version)"
fi

# ------------------------------------------------------------------------------
# Step 5: Optional offline Piper TTS engine + voice model
# ------------------------------------------------------------------------------
banner "[5/8] Setting up offline Piper TTS voice (for PineFit, PineGuard, PineCall)"
PIPER_BIN="$HOME/.local/bin/piper"
PIPER_DIR="$HOME/.local/share/piper"
PIPER_VOICES="$HOME/.local/share/piper-voices"
PIPER_MODEL="$PIPER_VOICES/en_US-ryan-medium.onnx"
PIPER_MODEL_JSON="$PIPER_VOICES/en_US-ryan-medium.onnx.json"

if [ "$SKIP_PIPER" -eq 1 ]; then
  info "Skipping Piper TTS download (--skip-piper); apps will use espeak-ng fallback."
elif [ "$(uname -m)" = "aarch64" ]; then
  mkdir -p "$PIPER_DIR" "$PIPER_VOICES"
  if [ ! -x "$PIPER_BIN" ]; then
    info "Downloading Piper ARM64 binary (~26 MB)..."
    if curl -4 -fsSL --retry 3 --retry-all-errors -o /tmp/piper_aarch64.tar.gz \
      "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_aarch64.tar.gz" || \
       curl -fsSL --retry 3 -o /tmp/piper_aarch64.tar.gz \
      "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_aarch64.tar.gz"; then
      tar -xzf /tmp/piper_aarch64.tar.gz -C "$PIPER_DIR" --strip-components=1
      ln -sf "$PIPER_DIR/piper" "$PIPER_BIN"
      rm -f /tmp/piper_aarch64.tar.gz
      info "Installed Piper binary at $PIPER_BIN"
    else
      warn "Could not download Piper binary; falling back to espeak-ng."
    fi
  else
    info "Piper binary already installed at $PIPER_BIN"
  fi

  if [ ! -s "$PIPER_MODEL" ] || [ ! -s "$PIPER_MODEL_JSON" ]; then
    info "Downloading en_US-ryan-medium voice model (~63 MB)..."
    if (curl -4 -fsSL --retry 3 --retry-all-errors -o "$PIPER_MODEL" \
      "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/ryan/medium/en_US-ryan-medium.onnx" && \
        curl -4 -fsSL --retry 3 --retry-all-errors -o "$PIPER_MODEL_JSON" \
      "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/ryan/medium/en_US-ryan-medium.onnx.json") || \
       (curl -fsSL --retry 3 -o "$PIPER_MODEL" \
      "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/ryan/medium/en_US-ryan-medium.onnx" && \
        curl -fsSL --retry 3 -o "$PIPER_MODEL_JSON" \
      "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/ryan/medium/en_US-ryan-medium.onnx.json"); then
      info "Installed Piper voice model at $PIPER_MODEL"
    else
      rm -f "$PIPER_MODEL" "$PIPER_MODEL_JSON"
      warn "Could not download Piper voice model; falling back to espeak-ng."
    fi
  else
    info "Piper voice model already installed at $PIPER_MODEL"
  fi
else
  warn "Non-aarch64 architecture ($(uname -m)); skipping prebuilt Piper ARM64 download."
fi

# ------------------------------------------------------------------------------
# Step 6: Remove competing stock apps & apply PinePhone Pro system tuning
# ------------------------------------------------------------------------------
banner "[6/8] Applying PinePhone Pro cleanups, tuning, and modem fix"

if [ "$SKIP_PURGE" -eq 0 ]; then
  info "Marking shared libraries manual and removing competing stock apps (Firefox ESR, GNOME Maps, etc.)..."
  sudo apt-mark manual gir1.2-shumate-1.0 libshumate-1.0-1 libshumate-common gstreamer1.0-gtk4 2>/dev/null || true
  PURGE_CANDIDATES=(ppp-camera gnome-maps gnome-snapshot megapixels firefox-esr firefox-esr-mobile-config webext-ublock-origin-firefox)
  TO_PURGE=()
  for pkg in "${PURGE_CANDIDATES[@]}"; do
    if dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q "install ok installed"; then
      TO_PURGE+=("$pkg")
    fi
  done
  if [ "${#TO_PURGE[@]}" -gt 0 ]; then
    sudo DEBIAN_FRONTEND=noninteractive apt-get purge -y "${TO_PURGE[@]}" || true
  else
    info "No competing stock apps installed."
  fi
else
  info "Skipping stock app cleanup (--skip-purge)."
fi

if [ "$SKIP_TUNING" -eq 0 ]; then
  info "Configuring CPU schedutil governor, thermal power_allocator, MGLRU, ZRAM, EarlyOOM, and journald limits..."

  # CPU schedutil governor + balanced DVFS rate limits (and GPU devfreq polling if present)
  if [ -d /sys/devices/system/cpu/cpufreq/policy0 ]; then
    {
      echo "w /sys/devices/system/cpu/cpufreq/policy0/scaling_governor - - - - schedutil"
      echo "w /sys/devices/system/cpu/cpufreq/policy4/scaling_governor - - - - schedutil"
      echo "w /sys/devices/system/cpu/cpufreq/policy0/schedutil/rate_limit_us - - - - 10000"
      echo "w /sys/devices/system/cpu/cpufreq/policy4/schedutil/rate_limit_us - - - - 5000"
      if [ -f /sys/class/devfreq/ff9a0000.gpu/polling_interval ]; then
        echo "w /sys/class/devfreq/ff9a0000.gpu/polling_interval - - - - 100"
      elif [ -f /sys/class/devfreq/5000000.gpu/polling_interval ]; then
        echo "w /sys/class/devfreq/5000000.gpu/polling_interval - - - - 100"
      fi
    } | sudo tee /etc/tmpfiles.d/cpufreq-schedutil.conf > /dev/null
    sudo systemd-tmpfiles --create /etc/tmpfiles.d/cpufreq-schedutil.conf 2>/dev/null || true
  fi

  # Thermal policy (RK3399 only) + MGLRU 1000 ms working-set protection
  if [ "$IS_SDM845" -eq 1 ]; then
    sudo tee /etc/tmpfiles.d/pinephonepro-thermal-vm.conf > /dev/null <<'EOF'
w /sys/kernel/mm/lru_gen/min_ttl_ms - - - - 1000
EOF
  else
    sudo tee /etc/tmpfiles.d/pinephonepro-thermal-vm.conf > /dev/null <<'EOF'
w /sys/class/thermal/thermal_zone0/policy - - - - power_allocator
w /sys/class/thermal/thermal_zone1/policy - - - - power_allocator
w /sys/class/thermal/thermal_zone2/policy - - - - power_allocator
w /sys/kernel/mm/lru_gen/min_ttl_ms - - - - 1000
EOF
  fi
  sudo systemd-tmpfiles --create /etc/tmpfiles.d/pinephonepro-thermal-vm.conf 2>/dev/null || true

  # THP madvise + MGLRU enabled
  if [ -f /sys/kernel/mm/transparent_hugepage/enabled ]; then
    sudo tee /etc/tmpfiles.d/pinephonepro-kernel-mm.conf > /dev/null <<'EOF'
w /sys/kernel/mm/transparent_hugepage/enabled - - - - madvise
w /sys/kernel/mm/transparent_hugepage/defrag - - - - defer+madvise
w /sys/kernel/mm/lru_gen/enabled - - - - y
EOF
    sudo systemd-tmpfiles --create /etc/tmpfiles.d/pinephonepro-kernel-mm.conf 2>/dev/null || true
  fi

  # Quiet kernel console in U-Boot if u-boot-update is installed (PinePhone Pro only)
  if [ "$IS_SDM845" -eq 0 ] && command -v u-boot-update >/dev/null 2>&1; then
    sudo mkdir -p /etc/u-boot-menu/conf.d
    sudo tee /etc/u-boot-menu/conf.d/99-pinephonepro.conf > /dev/null <<'EOF'
U_BOOT_DEFAULT="l0"
U_BOOT_PARAMETERS="consoleblank=0 loglevel=3 ro quiet splash plymouth.ignore-serial-consoles vt.global_cursor_default=0 reboot=panic_warm"
EOF
    sudo u-boot-update || true
  fi

  # ZRAM swap + VM sysctl tuning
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
  sudo tee /etc/sysctl.d/99-pinephonepro-kernel-opt.conf > /dev/null <<'EOF'
vm.watermark_boost_factor = 0
vm.watermark_scale_factor = 125
vm.dirty_writeback_centisecs = 1500
vm.dirty_expire_centisecs = 3000
EOF
  sudo sysctl --system >/dev/null 2>&1 || true
  sudo systemctl daemon-reload
  sudo systemctl start systemd-zram-setup@zram0.service 2>/dev/null || true

  # EarlyOOM protection (protects Phosh, PipeWire, and cellular modem daemons on both PPP and SDM845)
  sudo tee /etc/default/earlyoom > /dev/null <<'EOF'
EARLYOOM_ARGS="-m 5 -s 10 -r 60 --avoid '(^|/)(phosh|phoc|pipewire|wireplumber|dbus-daemon|systemd|ModemManager|eg25-manager|qrtr-ns|pd-mapper|rmtfs|tqftpserv|sshd)$'"
EOF
  sudo systemctl enable --now earlyoom 2>/dev/null || true

  # Bounded journald disk usage
  sudo mkdir -p /etc/systemd/journald.conf.d
  sudo tee /etc/systemd/journald.conf.d/50-size.conf > /dev/null <<'EOF'
[Journal]
SystemMaxUse=100M
RuntimeMaxUse=32M
EOF
  sudo systemctl restart systemd-journald 2>/dev/null || true

  # Disable slow boot/idle system services
  sudo systemctl disable --now NetworkManager-wait-online.service 2>/dev/null || true
  sudo systemctl disable --now fwupd-refresh.timer 2>/dev/null || true
  sudo systemctl stop fwupd.service fwupd-refresh.service 2>/dev/null || true
  sudo systemctl mask fwupd.service fwupd-refresh.service 2>/dev/null || true
  if systemctl list-unit-files docker.service >/dev/null 2>&1; then
    sudo systemctl disable --now docker.service containerd.service 2>/dev/null || true
    sudo systemctl enable --now docker.socket 2>/dev/null || true
  fi

  # Disable heavy/unused desktop session daemons (keeps evolution-addressbook-factory for Calls/Contacts)
  mkdir -p "$HOME/.config/autostart"
  cat > "$HOME/.config/autostart/org.gnome.Software.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Software
Hidden=true
EOF
  cat > "$HOME/.config/autostart/org.gnome.Evolution-alarm-notify.desktop" <<'EOF'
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
    systemctl --user mask "$u" 2>/dev/null || true
  done

  # Apply Quectel EG25-G 4G modem USB persist fix only on PinePhone / EG25 hardware
  if [ "$IS_SDM845" -eq 0 ] && [ -x "$REPO_DIR/patches/fix-eg25-modem.sh" ]; then
    info "Applying Quectel EG25-G modem USB persistence rules..."
    sudo "$REPO_DIR/patches/fix-eg25-modem.sh" || warn "Modem fix script reported a non-fatal warning."
  elif [ "$IS_SDM845" -eq 1 ]; then
    info "Skipping EG25-G USB modem fix on Qualcomm SDM845 (integrated qcom-soc modem)."
    # Prevent ufshcd-qcom 1d84000.ufshc pa_err/dl_err/host_reset storms that corrupt ext4 under I/O
    if [ -f "$REPO_DIR/patches/99-oneplus6-ufs.rules" ]; then
      info "Installing OnePlus 6 UFS stability udev rule (/etc/udev/rules.d/99-oneplus6-ufs.rules)..."
      sudo install -m 644 "$REPO_DIR/patches/99-oneplus6-ufs.rules" /etc/udev/rules.d/99-oneplus6-ufs.rules
      sudo udevadm control --reload-rules
      sudo udevadm trigger --action=change /sys/bus/platform/devices/1d84000.ufshc 2>/dev/null || true
      sync
    fi
    # On OnePlus 6 kernel 6.12.117+, SLIMBUS_1_TX/2_TX fail Q6AFE enable (-22), causing PipeWire to drop HiFi/Speaker
    if [ -x "$REPO_DIR/patches/fix-oneplus6-audio.sh" ] && command -v pactl >/dev/null 2>&1; then
      if ! pactl list sinks short 2>/dev/null | grep -qi "Speaker"; then
        info "Speaker sink missing in PipeWire; applying OnePlus 6 HiFi UCM audio fix..."
        sudo "$REPO_DIR/patches/fix-oneplus6-audio.sh" || warn "OnePlus 6 audio fix reported a non-fatal warning."
        systemctl --user restart pipewire pipewire-pulse wireplumber 2>/dev/null || true
      fi
    fi
  fi
else
  info "Skipping system tuning (--skip-tuning)."
fi

# ------------------------------------------------------------------------------
# Step 7: Build & install all 28 apps, icons, rules, wallpapers, and Phosh plugin
# ------------------------------------------------------------------------------
banner "[7/8] Building and installing all 28 PinePhone Pro apps"
info "Compiling the 11 native Rust apps takes about 35-45 minutes on first run on PinePhone Pro."
info "Subsequent updates reuse the shared Cargo cache and are much faster."
chmod +x "$REPO_DIR/install.sh"
"$REPO_DIR/install.sh"

# ------------------------------------------------------------------------------
# Step 8: Post-deployment verification
# ------------------------------------------------------------------------------
banner "[8/8] Verifying installation"
if [ "$SKIP_VERIFY" -eq 0 ] && [ -x "$REPO_DIR/verify_deploy.sh" ]; then
  if [ "$RUN_TESTS" -eq 1 ]; then
    "$REPO_DIR/verify_deploy.sh" --tests
  else
    "$REPO_DIR/verify_deploy.sh"
  fi
else
  info "Skipping verification (--skip-verify)."
fi

banner "Deployment Complete!"
echo "Recommended next step: reboot your PinePhone Pro so Phosh loads the new"
echo "Screenshot quick setting, wireshark group permissions, and boot tuning:"
echo ""
echo "    sudo reboot"
echo ""
