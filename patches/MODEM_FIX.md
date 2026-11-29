# PinePhone Pro 4G Cellular Modem (Quectel EG25-G) Investigation & Fix

## Root Causes Observed

1. **Repeated 3-second USB runtime autosuspend + `power/persist=0` disconnects**
   - `/usr/lib/udev/rules.d/80-modem-eg25.rules` only enables `power/control="on"` and `power/persist="1"` when `ATTRS{serial}=="community_fw"`.
   - Stock Quectel firmware (`EG25GGBR07A08M2G`, `ID_SERIAL=Quectel_EG25-G`) receives:
     - `power/control="auto"`
     - `power/autosuspend_delay_ms="3000"`
     - `power/persist="0"`
   - Combined with `ModemManager --test-quick-suspend-resume` (`mobile-tweaks.conf`) and `6.18-rockchip` USB suspend behavior, runtime-suspending `usb3/3-1` (`2c7c:0125`) every 3 seconds with `persist=0` causes the kernel to drop the USB device on resume/RF state transitions (`/org/freedesktop/ModemManager1/Modem/0` disappears and later re-enumerates as `Modem/1` after `eg25-manager` resets it, interrupting 4G/calls/SMS for ~30–120s).

2. **MMS Daemon (`mmsd-tng`) / Chatty APN Error (Three UK `23420`)**
   - `/home/mobian/.mms/modemmanager/mms` had unconfigured defaults (`CarrierMMSC=http://mms.invalid`, `MMS_APN=apn.invalid`), while Three UK data bearer uses `3internet` (`three.co.uk` on default attach).
   - Updated `/home/mobian/.mms/modemmanager/mms` (already applied in user space) to:
     - `CarrierMMSC=http://mms.um.three.co.uk:10021/mmsc`
     - `MMS_APN=3internet`
     - `CarrierMMSProxy=mms.three.co.uk:8799`
   - Restarting `systemctl --user restart mmsd-tng` eliminated the startup `Operator ID '23420' ... not found` and `chatty` `Bearer Handler` errors.

---

## Apply System Fix (`udev` + `eg25-manager` + live `sysfs`)

Run with `sudo`:

```bash
sudo /home/mobian/pinephonepro-apps/patches/fix-eg25-modem.sh
```

To force a clean daemon + modem recovery immediately as well:

```bash
sudo /home/mobian/pinephonepro-apps/patches/fix-eg25-modem.sh --recover
```

### What `fix-eg25-modem.sh` installs

1. `/etc/udev/rules.d/81-modem-eg25-ppp.rules` — keeps `2c7c:0125` out of runtime autosuspend (`power/control="on"`, `power/autosuspend_delay_ms="-1"`) and enables `power/persist="1"`.
2. `/etc/systemd/system/eg25-manager.service.d/restart.conf` — sets `Restart=always` and `RestartSec=5s`.
3. Immediately writes those power settings to the attached `/sys/bus/usb/devices/*` entry without needing a reboot.

---

## Optional Check / Rollback

- If the modem still disconnects specifically after deep sleep, inspect `/usr/lib/systemd/system/ModemManager.service.d/mobile-tweaks.conf` (`--test-quick-suspend-resume`), which can be overridden via `/etc/systemd/system/ModemManager.service.d/override.conf` to reset cleanly on resume if needed.
- To roll back system changes:

```bash
sudo rm -f /etc/udev/rules.d/81-modem-eg25-ppp.rules /etc/systemd/system/eg25-manager.service.d/restart.conf
sudo udevadm control --reload-rules
sudo systemctl daemon-reload
```
