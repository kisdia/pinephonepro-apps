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

# 2. Install GeoClue2 & Polkit ModemManager GNSS permissions
sudo install -m 0644 "$REPO_DIR/pinecamera/packaging/geoclue/pinecamera.conf" /etc/geoclue/conf.d/pinecamera.conf
sudo install -m 0644 "$REPO_DIR/pinenav/packaging/geoclue/pinenav.conf" /etc/geoclue/conf.d/pinenav.conf
sudo install -d /etc/polkit-1/rules.d
sudo install -m 0644 "$REPO_DIR/pinenav/packaging/polkit/50-pinenav-gps.rules" /etc/polkit-1/rules.d/50-pinenav-gps.rules
sudo systemctl restart geoclue.service || true

# 3. Install desktop entries & SVG icons for current user
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
mkdir -p "$APP_DIR" "$ICON_DIR"

install -m 0644 "$REPO_DIR/pinecamera/packaging/org.pinephone.PineCamera.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinenav/packaging/org.pinephone.PineNav.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinecloud/packaging/org.pinephone.PineCloud.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinecloud/packaging/org.pinephone.PineTalk.desktop" "$APP_DIR/"
install -m 0644 "$REPO_DIR/pinecamera/packaging/org.pinephone.PineCamera.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinenav/packaging/org.pinephone.PineNav.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinecloud/packaging/org.pinephone.PineCloud.svg" "$ICON_DIR/"
install -m 0644 "$REPO_DIR/pinecloud/packaging/org.pinephone.PineTalk.svg" "$ICON_DIR/"

update-desktop-database "$APP_DIR" 2>/dev/null || true
gtk-update-icon-cache -f "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || true

echo "Done! Launch with 'pinecamera', 'pinenav', 'pinecloud', or 'pinetalk' (or via the app grid)."
