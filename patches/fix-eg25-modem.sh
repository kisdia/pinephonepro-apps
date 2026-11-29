#!/usr/bin/env bash
set -euo pipefail

DRY_RUN=0
FORCE_RECOVER=0

for arg in "$@"; do
  case "$arg" in
    --dry-run|--check) DRY_RUN=1 ;;
    --recover) FORCE_RECOVER=1 ;;
    -h|--help)
      cat <<'USAGE'
Usage: fix-eg25-modem.sh [--dry-run] [--recover]

Diagnoses Quectel EG25-G (2c7c:0125) disconnects on PinePhone Pro and installs:
  1. /etc/udev/rules.d/81-modem-eg25-ppp.rules
       Sets power/control="on", autosuspend_delay_ms="-1", power/persist="1"
       (overrides Mobian's community_fw-only 80-modem-eg25.rules defaults)
  2. /etc/systemd/system/eg25-manager.service.d/restart.conf
       Sets Restart=always and RestartSec=5s for automatic daemon recovery
  3. Live sysfs update for any attached 2c7c:0125 USB device (no reboot required)

Options:
  --dry-run, --check   Inspect modem state and print planned changes without root
  --recover            Restart eg25-manager + ModemManager and wait for modem
USAGE
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

UDEV_RULE_PATH="/etc/udev/rules.d/81-modem-eg25-ppp.rules"
SYSTEMD_DROPIN_DIR="/etc/systemd/system/eg25-manager.service.d"
SYSTEMD_DROPIN_PATH="${SYSTEMD_DROPIN_DIR}/restart.conf"

UDEV_CONTENT='# PinePhone Pro Quectel EG25-G (2c7c:0125): disable 3s USB autosuspend and enable persist on stock/all firmware
ACTION=="add|change|bind", SUBSYSTEM=="usb", ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0125", TEST=="power/control", ATTR{power/control}="on"
ACTION=="add|change|bind", SUBSYSTEM=="usb", ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0125", TEST=="power/autosuspend_delay_ms", ATTR{power/autosuspend_delay_ms}="-1"
ACTION=="add|change|bind", SUBSYSTEM=="usb", ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0125", TEST=="power/persist", ATTR{power/persist}="1"
ACTION=="add|change|bind", SUBSYSTEM=="usb", ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0125", TEST=="power/wakeup", ATTR{power/wakeup}="enabled"
'

DROPIN_CONTENT='[Unit]
StartLimitIntervalSec=0

[Service]
Restart=always
RestartSec=5s
'

find_eg25_sysfs_dirs() {
  for dev in /sys/bus/usb/devices/*; do
    [ -f "$dev/idVendor" ] && [ -f "$dev/idProduct" ] || continue
    if [ "$(cat "$dev/idVendor" 2>/dev/null)" = "2c7c" ] && \
       [ "$(cat "$dev/idProduct" 2>/dev/null)" = "0125" ]; then
      echo "$dev"
    fi
  done
}

echo "=== 1. Modem Hardware & Service Diagnostics ==="
lsusb 2>/dev/null | grep -i "2c7c:0125" || echo "Warning: Quectel EG25-G (2c7c:0125) not currently on USB bus"
echo "mmcli: $(mmcli -L 2>&1 | tr '\n' ' ')"
echo "nmcli wwan radio: $(nmcli radio wwan 2>&1 || true)"
nmcli device status 2>/dev/null | grep -E 'DEVICE|gsm|cdc-wdm' || true

for dev in $(find_eg25_sysfs_dirs); do
  echo "USB device $dev:"
  for attr in power/control power/autosuspend_delay_ms power/persist power/runtime_status power/connected_duration; do
    [ -r "$dev/$attr" ] && echo "  $attr=$(cat "$dev/$attr" 2>/dev/null)"
  done
done

if [ "$(id -u)" -eq 0 ] && [ "$DRY_RUN" -eq 0 ]; then
  echo "=== Recent kernel USB/EG25 events ==="
  dmesg 2>/dev/null | grep -iE '2c7c|0125|usb 3-1|eg25|qmi_wwan|option|dwc3' | tail -n 20 || true
  echo "=== Recent eg25-manager / ModemManager logs ==="
  journalctl -u eg25-manager -u ModemManager -n 30 --no-pager 2>/dev/null || true
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "=== DRY-RUN: Would write $UDEV_RULE_PATH ==="
  printf '%s' "$UDEV_CONTENT"
  echo "=== DRY-RUN: Would write $SYSTEMD_DROPIN_PATH ==="
  printf '%s' "$DROPIN_CONTENT"
  echo "=== DRY-RUN: Would update live sysfs power/{control=on,autosuspend_delay_ms=-1,persist=1,wakeup=enabled} ==="
  exit 0
fi

if [ "$(id -u)" -ne 0 ]; then
  echo "Error: root privileges required to install udev/systemd rules and update sysfs." >&2
  echo "Run: sudo $0" >&2
  exit 1
fi

echo "=== 2. Installing persistent udev & eg25-manager rules ==="
printf '%s' "$UDEV_CONTENT" > "$UDEV_RULE_PATH"
chmod 0644 "$UDEV_RULE_PATH"
mkdir -p "$SYSTEMD_DROPIN_DIR"
printf '%s' "$DROPIN_CONTENT" > "$SYSTEMD_DROPIN_PATH"
chmod 0644 "$SYSTEMD_DROPIN_PATH"

udevadm control --reload-rules
systemctl daemon-reload

echo "=== 3. Applying USB power settings to live EG25-G device ==="
for dev in $(find_eg25_sysfs_dirs); do
  [ -w "$dev/power/control" ] && echo "on" > "$dev/power/control" || true
  [ -w "$dev/power/autosuspend_delay_ms" ] && echo "-1" > "$dev/power/autosuspend_delay_ms" || true
  [ -w "$dev/power/persist" ] && echo "1" > "$dev/power/persist" || true
  [ -w "$dev/power/wakeup" ] && echo "enabled" > "$dev/power/wakeup" || true
done

MODEM_FOUND=0
if mmcli -L 2>/dev/null | grep -q '/org/freedesktop/ModemManager1/Modem/'; then
  MODEM_FOUND=1
fi

if [ "$FORCE_RECOVER" -eq 1 ] || [ "$MODEM_FOUND" -eq 0 ]; then
  echo "=== 4. Recovering stopped modem (restarting eg25-manager & ModemManager) ==="
  nmcli radio wwan on 2>/dev/null || true
  systemctl restart eg25-manager
  sleep 4
  systemctl restart ModemManager
  echo "Waiting up to 30s for EG25-G enumeration..."
  for _ in $(seq 1 30); do
    if mmcli -L 2>/dev/null | grep -q '/org/freedesktop/ModemManager1/Modem/'; then
      MODEM_FOUND=1
      break
    fi
    sleep 1
  done
  # Re-apply sysfs settings if modem re-enumerated on USB
  for dev in $(find_eg25_sysfs_dirs); do
    [ -w "$dev/power/control" ] && echo "on" > "$dev/power/control" || true
    [ -w "$dev/power/autosuspend_delay_ms" ] && echo "-1" > "$dev/power/autosuspend_delay_ms" || true
    [ -w "$dev/power/persist" ] && echo "1" > "$dev/power/persist" || true
    [ -w "$dev/power/wakeup" ] && echo "enabled" > "$dev/power/wakeup" || true
  done
fi

echo "=== 5. Verification ==="
for dev in $(find_eg25_sysfs_dirs); do
  echo "USB device $dev:"
  for attr in power/control power/autosuspend_delay_ms power/persist power/runtime_status; do
    [ -r "$dev/$attr" ] && echo "  $attr=$(cat "$dev/$attr" 2>/dev/null)"
  done
done
mmcli -L 2>&1 || true
mmcli -m any 2>&1 | grep -E 'state:|power state:|access tech:|signal quality:|operator|registration|packet service' || true
nmcli device status 2>&1 | grep -E 'DEVICE|gsm|wifi' || true
