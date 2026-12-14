#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Ensure rustup's cargo is on PATH even in non-login shells
if [ -d "$HOME/.cargo/bin" ]; then
  export PATH="$HOME/.cargo/bin:$PATH"
fi

# Share one Cargo target directory across all Rust apps so gtk4/libadwaita/serde
# compile once instead of 11 separate times (saves ~45 min and prevents RAM OOM).
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$REPO_DIR/.cargo-target}"
if [ -z "${CARGO_BUILD_JOBS:-}" ]; then
  _mem_kb=$(awk '/MemTotal/ {print $2}' /proc/meminfo 2>/dev/null || echo 4000000)
  if [ "$_mem_kb" -ge 5000000 ]; then
    export CARGO_BUILD_JOBS=4
  else
    export CARGO_BUILD_JOBS=3
  fi
fi

SKIP_RUST=0
for arg in "$@"; do
  case "$arg" in
    --skip-rust) SKIP_RUST=1 ;;
    -h|--help)
      echo "Usage: ./install.sh [--skip-rust]"
      echo "Installs all Python apps, Rust apps, Phosh Screenshot quick setting,"
      echo "desktop icons, wallpapers, GeoClue2/Polkit rules, and systemd user units."
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

echo "Installing PinePhone Pro Apps from: $REPO_DIR"

# 1. Install Python CLI wrappers into BOTH /usr/local/bin and ~/.local/bin
sudo install -d /usr/local/bin /etc/geoclue/conf.d /etc/polkit-1/rules.d /etc/NetworkManager/dispatcher.d
mkdir -p "$HOME/.local/bin"

install_py_wrapper() {
  local cmd="$1"
  local module="$2"
  local extra_args="${3:-}"

  local content
  if [ -n "$extra_args" ]; then
    content="#!/usr/bin/env bash
export PYTHONPATH=\"$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}\"
exec /usr/bin/python3 -m $module $extra_args \"\$@\""
  else
    content="#!/usr/bin/env bash
export PYTHONPATH=\"$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}\"
exec /usr/bin/python3 -m $module \"\$@\""
  fi

  printf '%s\n' "$content" | sudo tee "/usr/local/bin/$cmd" > /dev/null
  sudo chmod 0755 "/usr/local/bin/$cmd"
  printf '%s\n' "$content" > "$HOME/.local/bin/$cmd"
  chmod 0755 "$HOME/.local/bin/$cmd"
}

install_py_wrapper pinecamera   pinecamera.main
install_py_wrapper pinenav      pinenav
install_py_wrapper pinecloud    pinecloud.main nextcloud
install_py_wrapper pinetalk     pinecloud.main talk
install_py_wrapper pinenet      pinenet.main
install_py_wrapper pinetube     pinetube.main
install_py_wrapper pineide      pineide.main
install_py_wrapper pinemail     pinemail.main
install_py_wrapper pinecal      pinecal.main
install_py_wrapper pinewhatsapp pinewhatsapp.main
install_py_wrapper pinedoctor   pinedoctor.main
install_py_wrapper pinetrip     pinetrip.main
install_py_wrapper pinecall     pinecall.main
install_py_wrapper pinestyle    pinestyle.main
install_py_wrapper pinedocs     pinedocs.main
install_py_wrapper pineclock    pineclock.main
install_py_wrapper pineweather  pineweather.main

# 2. Build & install all native Rust apps into /usr/local/bin and ~/.local/bin
RUST_APPS=(
  pinebrowse
  pinepdf
  pinefit
  pineguard
  pinenews
  pinenotes
  pineterm
  pineshark
  pinepoint
  pinecontacts
  shardline
)

if [ "$SKIP_RUST" -eq 0 ]; then
  if command -v cargo >/dev/null 2>&1; then
    echo "Building ${#RUST_APPS[@]} native Rust apps (CARGO_TARGET_DIR=$CARGO_TARGET_DIR, jobs=$CARGO_BUILD_JOBS)..."
    for app in "${RUST_APPS[@]}"; do
      if [ -f "$REPO_DIR/$app/Cargo.toml" ]; then
        echo "  -> Building $app..."
        (cd "$REPO_DIR/$app" && cargo build --release)
        bin_path="$CARGO_TARGET_DIR/release/$app"
        if [ ! -f "$bin_path" ]; then
          bin_path="$REPO_DIR/$app/target/release/$app"
        fi
        sudo install -m 0755 "$bin_path" "/usr/local/bin/$app"
        install -m 0755 "$bin_path" "$HOME/.local/bin/$app"
      fi
    done
  else
    echo "Warning: 'cargo' not found on PATH; skipping native Rust app builds." >&2
    echo "         Run './deploy.sh' to install Rust via rustup and build all Rust apps." >&2
  fi
fi

# 3. Install GeoClue2, Polkit & NetworkManager hotspot forwarding permissions
sudo install -m 0644 "$REPO_DIR/pinecamera/packaging/geoclue/pinecamera.conf" /etc/geoclue/conf.d/pinecamera.conf
sudo install -m 0644 "$REPO_DIR/pinenav/packaging/geoclue/pinenav.conf" /etc/geoclue/conf.d/pinenav.conf
sudo install -m 0644 "$REPO_DIR/pinepoint/packaging/geoclue/pinepoint.conf" /etc/geoclue/conf.d/pinepoint.conf
sudo install -m 0644 "$REPO_DIR/pinecontacts/packaging/geoclue/pinecontacts.conf" /etc/geoclue/conf.d/pinecontacts.conf
sudo install -m 0644 "$REPO_DIR/pinenav/packaging/polkit/50-pinenav-gps.rules" /etc/polkit-1/rules.d/50-pinenav-gps.rules
sudo install -m 0644 "$REPO_DIR/pinenet/packaging/polkit/51-pinenet-network.rules" /etc/polkit-1/rules.d/51-pinenet-network.rules
sudo install -m 0755 -o root -g root "$REPO_DIR/pinenet/packaging/dispatcher/90-hotspot-docker-forward" /etc/NetworkManager/dispatcher.d/90-hotspot-docker-forward
sudo systemctl restart geoclue.service 2>/dev/null || true

# 4. Install desktop entries, SVG icons, systemd user units, and wallpapers
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
WALLPAPER_DIR="${XDG_PICTURES_DIR:-$HOME/Pictures}/Wallpapers"
mkdir -p "$APP_DIR" "$ICON_DIR" "$WALLPAPER_DIR"

DESKTOP_FILES=(
  pinecamera/packaging/org.pinephone.PineCamera.desktop
  pinenav/packaging/org.pinephone.PineNav.desktop
  pinecloud/packaging/org.pinephone.PineCloud.desktop
  pinecloud/packaging/org.pinephone.PineTalk.desktop
  pinenet/packaging/org.pinephone.PineNet.desktop
  pinetube/packaging/org.pinephone.PineTube.desktop
  pineide/packaging/org.pinephone.PineIDE.desktop
  pinemail/packaging/org.pinephone.PineMail.desktop
  pinecal/packaging/org.pinephone.PineCal.desktop
  pinewhatsapp/packaging/org.pinephone.PineWhatsApp.desktop
  pinebrowse/packaging/org.pinephone.PineBrowse.desktop
  pinedoctor/packaging/org.pinephone.PineDoctor.desktop
  pinetrip/packaging/org.pinephone.PineTrip.desktop
  pinepdf/packaging/org.pinephone.PinePDF.desktop
  pinefit/packaging/org.pinephone.PineFit.desktop
  pineguard/packaging/org.pinephone.PineGuard.desktop
  pinenews/packaging/org.pinephone.PineNews.desktop
  pinenotes/packaging/org.pinephone.PineNotes.desktop
  pineterm/packaging/org.pinephone.PineTerm.desktop
  pineshark/packaging/org.pinephone.PineShark.desktop
  pinepoint/packaging/org.pinephone.PinePoint.desktop
  pinecontacts/packaging/org.pinephone.PineContacts.desktop
  pinecall/packaging/org.pinephone.PineCall.desktop
  pinestyle/packaging/org.pinephone.PineStyle.desktop
  pinedocs/packaging/org.pinephone.PineDocs.desktop
  pineclock/packaging/org.pinephone.PineClock.desktop
  pineweather/packaging/org.pinephone.PineWeather.desktop
  shardline/packaging/org.pinephone.Shardline.desktop
)

ICON_FILES=(
  pinecamera/packaging/org.pinephone.PineCamera.svg
  pinenav/packaging/org.pinephone.PineNav.svg
  pinecloud/packaging/org.pinephone.PineCloud.svg
  pinecloud/packaging/org.pinephone.PineTalk.svg
  pinenet/packaging/org.pinephone.PineNet.svg
  pinetube/packaging/org.pinephone.PineTube.svg
  pineide/packaging/org.pinephone.PineIDE.svg
  pinemail/packaging/org.pinephone.PineMail.svg
  pinecal/packaging/org.pinephone.PineCal.svg
  pinewhatsapp/packaging/org.pinephone.PineWhatsApp.svg
  pinebrowse/packaging/org.pinephone.PineBrowse.svg
  pinedoctor/packaging/org.pinephone.PineDoctor.svg
  pinetrip/packaging/org.pinephone.PineTrip.svg
  pinepdf/packaging/org.pinephone.PinePDF.svg
  pinefit/packaging/org.pinephone.PineFit.svg
  pineguard/packaging/org.pinephone.PineGuard.svg
  pinenews/packaging/org.pinephone.PineNews.svg
  pinenotes/packaging/org.pinephone.PineNotes.svg
  pineterm/packaging/org.pinephone.PineTerm.svg
  pineshark/packaging/org.pinephone.PineShark.svg
  pinepoint/packaging/org.pinephone.PinePoint.svg
  pinecontacts/packaging/org.pinephone.PineContacts.svg
  pinecall/packaging/org.pinephone.PineCall.svg
  pinestyle/packaging/org.pinephone.PineStyle.svg
  pinedocs/packaging/org.pinephone.PineDocs.svg
  pineclock/packaging/org.pinephone.PineClock.svg
  pineweather/packaging/org.pinephone.PineWeather.svg
  shardline/packaging/org.pinephone.Shardline.svg
)

for df in "${DESKTOP_FILES[@]}"; do
  base="$(basename "$df")"
  # Adapt any /home/mobian/.local/bin path to the current user's $HOME
  sed "s|/home/mobian/.local/bin/|$HOME/.local/bin/|g" "$REPO_DIR/$df" > "$APP_DIR/$base"
  chmod 0644 "$APP_DIR/$base"
done

for ic in "${ICON_FILES[@]}"; do
  install -m 0644 "$REPO_DIR/$ic" "$ICON_DIR/"
done

SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$SYSTEMD_USER_DIR"
sed "s|/home/mobian/.local/bin/|$HOME/.local/bin/|g" \
  "$REPO_DIR/pinecall/packaging/pinecall-daemon.service" > "$SYSTEMD_USER_DIR/pinecall-daemon.service"
chmod 0644 "$SYSTEMD_USER_DIR/pinecall-daemon.service"
systemctl --user daemon-reload 2>/dev/null || true

install -m 0644 "$REPO_DIR/wallpapers/"*.jpg "$WALLPAPER_DIR/"

if command -v gsettings >/dev/null 2>&1; then
  gsettings set org.gnome.desktop.background picture-uri "file://$WALLPAPER_DIR/pinephone-space.jpg" 2>/dev/null || true
  gsettings set org.gnome.desktop.background picture-uri-dark "file://$WALLPAPER_DIR/pinephone-space.jpg" 2>/dev/null || true
  gsettings set org.gnome.desktop.background picture-options "zoom" 2>/dev/null || true
  gsettings set org.gnome.desktop.screensaver picture-uri "file://$WALLPAPER_DIR/pinephone-space.jpg" 2>/dev/null || true
  gsettings set org.gnome.desktop.screensaver picture-options "zoom" 2>/dev/null || true
  gsettings set sm.puri.phosh.plugins quick-settings "['wifi-hotspot-quick-setting', 'mobile-data-quick-setting', 'screenshot-quick-setting']" 2>/dev/null || true
fi

# 5. Build userspace Phosh Screenshot Quick Setting plugin & configure systemd user drop-in
if command -v gcc >/dev/null 2>&1 && [ -d "$REPO_DIR/phosh-screenshot-qs" ]; then
  if make -C "$REPO_DIR/phosh-screenshot-qs"; then
    SYSTEMD_DROPIN_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/mobi.phosh.Shell.service.d"
    mkdir -p "$SYSTEMD_DROPIN_DIR"
    cat > "$SYSTEMD_DROPIN_DIR/user-plugins.conf" << EOF
[Service]
Environment=GIO_EXTRA_MODULES=$HOME/.local/lib/phosh/plugins
EOF
    systemctl --user daemon-reload 2>/dev/null || true
  fi
fi

# 6. Refresh desktop/icon caches and set default handlers
update-desktop-database "$APP_DIR" 2>/dev/null || true
gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/icon-theme.cache"

if command -v gio >/dev/null 2>&1; then
  gio mime x-scheme-handler/http org.pinephone.PineBrowse.desktop 2>/dev/null || true
  gio mime x-scheme-handler/https org.pinephone.PineBrowse.desktop 2>/dev/null || true
  gio mime text/html org.pinephone.PineBrowse.desktop 2>/dev/null || true
  gio mime application/pdf org.pinephone.PinePDF.desktop 2>/dev/null || true
fi

echo "Done! All 28 PinePhone Pro apps and system integrations installed."
echo "Launch from the Phosh app grid or terminal (e.g. 'pinecamera', 'pinenav', 'pinebrowse', 'pinedoctor', etc.)."
