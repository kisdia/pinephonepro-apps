#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Installing PinePhone Pro Apps from: $REPO_DIR"

# 1. Install CLI wrappers into /usr/local/bin (pointing at repo packages)
sudo install -d /usr/local/bin /etc/geoclue/conf.d

sudo tee /usr/local/bin/pinecamera > /dev/null << EOF
#!/bin/sh
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinecamera.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinecamera

sudo tee /usr/local/bin/pinenav > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m pinenav "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinenav

sudo tee /usr/local/bin/pinecloud > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinecloud.main nextcloud "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinecloud

sudo tee /usr/local/bin/pinetalk > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinecloud.main talk "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinetalk

sudo tee /usr/local/bin/pinenet > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinenet.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinenet

sudo tee /usr/local/bin/pinetube > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinetube.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinetube

sudo tee /usr/local/bin/pineide > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pineide.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pineide

sudo tee /usr/local/bin/pinemail > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinemail.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinemail

sudo tee /usr/local/bin/pinecal > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinecal.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinecal

sudo tee /usr/local/bin/pinewhatsapp > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinewhatsapp.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinewhatsapp

sudo tee /usr/local/bin/pinedocs > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinedocs.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinedocs

sudo tee /usr/local/bin/pineclock > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pineclock.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pineclock

sudo tee /usr/local/bin/pineweather > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pineweather.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pineweather

sudo tee /usr/local/bin/pineagent > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pineagent.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pineagent

if [ -f "$REPO_DIR/pinebrowse/Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  (cd "$REPO_DIR/pinebrowse" && cargo build --release)
  sudo install -m 0755 "$REPO_DIR/pinebrowse/target/release/pinebrowse" /usr/local/bin/pinebrowse
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$REPO_DIR/pinebrowse/target/release/pinebrowse" "$HOME/.local/bin/pinebrowse"
fi

if [ -f "$REPO_DIR/pinepdf/Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  (cd "$REPO_DIR/pinepdf" && cargo build --release)
  sudo install -m 0755 "$REPO_DIR/pinepdf/target/release/pinepdf" /usr/local/bin/pinepdf
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$REPO_DIR/pinepdf/target/release/pinepdf" "$HOME/.local/bin/pinepdf"
fi

if [ -f "$REPO_DIR/pinefit/Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  (cd "$REPO_DIR/pinefit" && cargo build --release)
  sudo install -m 0755 "$REPO_DIR/pinefit/target/release/pinefit" /usr/local/bin/pinefit
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$REPO_DIR/pinefit/target/release/pinefit" "$HOME/.local/bin/pinefit"
fi

if [ -f "$REPO_DIR/pineguard/Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  (cd "$REPO_DIR/pineguard" && cargo build --release)
  sudo install -m 0755 "$REPO_DIR/pineguard/target/release/pineguard" /usr/local/bin/pineguard
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$REPO_DIR/pineguard/target/release/pineguard" "$HOME/.local/bin/pineguard"
fi

if [ -f "$REPO_DIR/pinenews/Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  (cd "$REPO_DIR/pinenews" && cargo build --release)
  sudo install -m 0755 "$REPO_DIR/pinenews/target/release/pinenews" /usr/local/bin/pinenews
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$REPO_DIR/pinenews/target/release/pinenews" "$HOME/.local/bin/pinenews"
fi

if [ -f "$REPO_DIR/pinenotes/Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  (cd "$REPO_DIR/pinenotes" && cargo build --release)
  sudo install -m 0755 "$REPO_DIR/pinenotes/target/release/pinenotes" /usr/local/bin/pinenotes
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$REPO_DIR/pinenotes/target/release/pinenotes" "$HOME/.local/bin/pinenotes"
fi

if [ -f "$REPO_DIR/pineterm/Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  (cd "$REPO_DIR/pineterm" && cargo build --release)
  sudo install -m 0755 "$REPO_DIR/pineterm/target/release/pineterm" /usr/local/bin/pineterm
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$REPO_DIR/pineterm/target/release/pineterm" "$HOME/.local/bin/pineterm"
fi

if [ -f "$REPO_DIR/pineshark/Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  (cd "$REPO_DIR/pineshark" && cargo build --release)
  sudo install -m 0755 "$REPO_DIR/pineshark/target/release/pineshark" /usr/local/bin/pineshark
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$REPO_DIR/pineshark/target/release/pineshark" "$HOME/.local/bin/pineshark"
fi

if [ -f "$REPO_DIR/pinepoint/Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  (cd "$REPO_DIR/pinepoint" && cargo build --release)
  sudo install -m 0755 "$REPO_DIR/pinepoint/target/release/pinepoint" /usr/local/bin/pinepoint
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$REPO_DIR/pinepoint/target/release/pinepoint" "$HOME/.local/bin/pinepoint"
fi

if [ -f "$REPO_DIR/pinecontacts/Cargo.toml" ] && command -v cargo >/dev/null 2>&1; then
  (cd "$REPO_DIR/pinecontacts" && cargo build --release)
  sudo install -m 0755 "$REPO_DIR/pinecontacts/target/release/pinecontacts" /usr/local/bin/pinecontacts
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$REPO_DIR/pinecontacts/target/release/pinecontacts" "$HOME/.local/bin/pinecontacts"
fi

sudo tee /usr/local/bin/pinedoctor > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinedoctor.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinedoctor

sudo tee /usr/local/bin/pinetrip > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinetrip.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinetrip

sudo tee /usr/local/bin/pinecall > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinecall.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinecall

sudo tee /usr/local/bin/pinestyle > /dev/null << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinestyle.main "\$@"
EOF
sudo chmod 0755 /usr/local/bin/pinestyle

# 2. Install GeoClue2, Polkit & NetworkManager hotspot forwarding permissions
sudo install -m 0644 "$REPO_DIR/pinecamera/packaging/geoclue/pinecamera.conf" /etc/geoclue/conf.d/pinecamera.conf
sudo install -m 0644 "$REPO_DIR/pinenav/packaging/geoclue/pinenav.conf" /etc/geoclue/conf.d/pinenav.conf
sudo install -m 0644 "$REPO_DIR/pinepoint/packaging/geoclue/pinepoint.conf" /etc/geoclue/conf.d/pinepoint.conf
sudo install -m 0644 "$REPO_DIR/pinecontacts/packaging/geoclue/pinecontacts.conf" /etc/geoclue/conf.d/pinecontacts.conf
sudo install -d /etc/polkit-1/rules.d /etc/NetworkManager/dispatcher.d
sudo install -m 0644 "$REPO_DIR/pinenav/packaging/polkit/50-pinenav-gps.rules" /etc/polkit-1/rules.d/50-pinenav-gps.rules
sudo install -m 0644 "$REPO_DIR/pinenet/packaging/polkit/51-pinenet-network.rules" /etc/polkit-1/rules.d/51-pinenet-network.rules
sudo install -m 0755 -o root -g root "$REPO_DIR/pinenet/packaging/dispatcher/90-hotspot-docker-forward" /etc/NetworkManager/dispatcher.d/90-hotspot-docker-forward
sudo systemctl restart geoclue.service || true

# 3. Install desktop entries, SVG icons, and wallpapers for current user
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
WALLPAPER_DIR="${XDG_PICTURES_DIR:-$HOME/Pictures}/Wallpapers"
mkdir -p "$APP_DIR" "$ICON_DIR" "$WALLPAPER_DIR"

install -m 0644 "$REPO_DIR/pinecamera/packaging/org.pinephone.PineCamera.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinenav/packaging/org.pinephone.PineNav.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinecloud/packaging/org.pinephone.PineCloud.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinecloud/packaging/org.pinephone.PineTalk.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinenet/packaging/org.pinephone.PineNet.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinetube/packaging/org.pinephone.PineTube.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pineide/packaging/org.pinephone.PineIDE.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinemail/packaging/org.pinephone.PineMail.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinecal/packaging/org.pinephone.PineCal.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinewhatsapp/packaging/org.pinephone.PineWhatsApp.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinebrowse/packaging/org.pinephone.PineBrowse.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinedoctor/packaging/org.pinephone.PineDoctor.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinetrip/packaging/org.pinephone.PineTrip.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinepdf/packaging/org.pinephone.PinePDF.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinefit/packaging/org.pinephone.PineFit.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pineguard/packaging/org.pinephone.PineGuard.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinenews/packaging/org.pinephone.PineNews.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinenotes/packaging/org.pinephone.PineNotes.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pineterm/packaging/org.pinephone.PineTerm.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pineshark/packaging/org.pinephone.PineShark.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinepoint/packaging/org.pinephone.PinePoint.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinecontacts/packaging/org.pinephone.PineContacts.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinecall/packaging/org.pinephone.PineCall.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinestyle/packaging/org.pinephone.PineStyle.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinedocs/packaging/org.pinephone.PineDocs.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pineclock/packaging/org.pinephone.PineClock.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pineweather/packaging/org.pinephone.PineWeather.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pineagent/packaging/org.pinephone.PineAgent.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinecamera/packaging/org.pinephone.PineCamera.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinenav/packaging/org.pinephone.PineNav.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinecloud/packaging/org.pinephone.PineCloud.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinecloud/packaging/org.pinephone.PineTalk.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinenet/packaging/org.pinephone.PineNet.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinetube/packaging/org.pinephone.PineTube.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pineide/packaging/org.pinephone.PineIDE.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinemail/packaging/org.pinephone.PineMail.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinecal/packaging/org.pinephone.PineCal.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinewhatsapp/packaging/org.pinephone.PineWhatsApp.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinebrowse/packaging/org.pinephone.PineBrowse.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinedoctor/packaging/org.pinephone.PineDoctor.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinetrip/packaging/org.pinephone.PineTrip.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinepdf/packaging/org.pinephone.PinePDF.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinefit/packaging/org.pinephone.PineFit.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pineguard/packaging/org.pinephone.PineGuard.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinenews/packaging/org.pinephone.PineNews.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinenotes/packaging/org.pinephone.PineNotes.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pineterm/packaging/org.pinephone.PineTerm.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pineshark/packaging/org.pinephone.PineShark.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinepoint/packaging/org.pinephone.PinePoint.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinecontacts/packaging/org.pinephone.PineContacts.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinecall/packaging/org.pinephone.PineCall.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinestyle/packaging/org.pinephone.PineStyle.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinedocs/packaging/org.pinephone.PineDocs.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pineclock/packaging/org.pinephone.PineClock.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pineweather/packaging/org.pinephone.PineWeather.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pineagent/packaging/org.pinephone.PineAgent.svg" "$ICON_DIR/"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$SYSTEMD_USER_DIR"
install -m 0644 "$REPO_DIR/pinecall/packaging/pinecall-daemon.service" "$SYSTEMD_USER_DIR/"
install -m 0644 "$REPO_DIR/pineagent/packaging/pineagent-daemon.service" "$SYSTEMD_USER_DIR/"
systemctl --user daemon-reload 2>/dev/null || true
install -m 0644 "$REPO_DIR/wallpapers/"*.jpg "$WALLPAPER_DIR/"

if command -v gsettings >/dev/null 2>&1; then
  gsettings set org.gnome.desktop.background picture-uri "file://$WALLPAPER_DIR/pinephone-space.jpg" || true
  gsettings set org.gnome.desktop.background picture-uri-dark "file://$WALLPAPER_DIR/pinephone-space.jpg" || true
  gsettings set org.gnome.desktop.background picture-options "zoom" || true
  gsettings set org.gnome.desktop.screensaver picture-uri "file://$WALLPAPER_DIR/pinephone-space.jpg" || true
  gsettings set org.gnome.desktop.screensaver picture-options "zoom" || true
  gsettings set sm.puri.phosh.plugins quick-settings "['wifi-hotspot-quick-setting', 'mobile-data-quick-setting', 'screenshot-quick-setting']" || true
fi

# 4. Optional: build userspace Phosh Screenshot Quick Setting plugin & configure systemd user drop-in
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

# 5. Optional: install SHARDLINE desktop entry and release binary (if Rust cargo is available)
if [ -d "$REPO_DIR/shardline" ]; then
  install -m 0644 "$REPO_DIR/shardline/packaging/org.pinephone.Shardline.desktop" "$APP_DIR/"
  install -m 0644 "$REPO_DIR/shardline/packaging/org.pinephone.Shardline.svg" "$ICON_DIR/"
  if command -v cargo >/dev/null 2>&1; then
    mkdir -p "$HOME/.local/bin"
    (cd "$REPO_DIR/shardline" && cargo build --release && cp target/release/shardline "$HOME/.local/bin/shardline") || true
  fi
fi

update-desktop-database "$APP_DIR" 2>/dev/null || true
gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/icon-theme.cache"

if command -v gio >/dev/null 2>&1; then
  gio mime x-scheme-handler/http org.pinephone.PineBrowse.desktop || true
  gio mime x-scheme-handler/https org.pinephone.PineBrowse.desktop || true
  gio mime text/html org.pinephone.PineBrowse.desktop || true
  gio mime application/pdf org.pinephone.PinePDF.desktop || true
fi

# 6. Ensure user-local ~/.local/bin wrappers exist (matches desktop Exec paths)
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/pinedoctor" << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinedoctor.main "\$@"
EOF
chmod 0755 "$HOME/.local/bin/pinedoctor"

cat > "$HOME/.local/bin/pinetrip" << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinetrip.main "\$@"
EOF
chmod 0755 "$HOME/.local/bin/pinetrip"

cat > "$HOME/.local/bin/pinecall" << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinecall.main "\$@"
EOF
chmod 0755 "$HOME/.local/bin/pinecall"

cat > "$HOME/.local/bin/pinestyle" << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinestyle.main "\$@"
EOF
chmod 0755 "$HOME/.local/bin/pinestyle"

cat > "$HOME/.local/bin/pinedocs" << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pinedocs.main "\$@"
EOF
chmod 0755 "$HOME/.local/bin/pinedocs"

cat > "$HOME/.local/bin/pineclock" << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pineclock.main "\$@"
EOF
chmod 0755 "$HOME/.local/bin/pineclock"

cat > "$HOME/.local/bin/pineweather" << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pineweather.main "\$@"
EOF
chmod 0755 "$HOME/.local/bin/pineweather"

cat > "$HOME/.local/bin/pineagent" << EOF
#!/usr/bin/env bash
export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m pineagent.main "\$@"
EOF
chmod 0755 "$HOME/.local/bin/pineagent"

echo "Done! Launch with 'pinecamera', 'pinenav', 'pinecloud', 'pinetalk', 'pinenet', 'pinetube', 'pineide', 'pinemail', 'pinecal', 'pinewhatsapp', 'pinebrowse', 'pinedoctor', 'pinetrip', 'pinepdf', 'pinefit', 'pineguard', 'pinenews', 'pinenotes', 'pineterm', 'pineshark', 'pinecontacts', 'pinecall', 'pinestyle', 'pinedocs', 'pineclock', 'pineweather', 'pineagent', or 'pinepoint' (or via the app grid)."
