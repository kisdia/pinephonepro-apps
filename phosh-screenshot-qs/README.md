# Phosh Screenshot Quick Setting (`phosh-screenshot-qs`)

Userspace Phosh Quick Setting plugin adding a **Screenshot** tile to the swipe-down quick-settings drawer on Mobian / Debian Phosh without modifying root system directories.

## Behavior

- Registers the `PhoshScreenshotQuickSetting` (`screenshot-quick-setting`) extension on Phosh's `phosh-quick-setting-widget` GIO extension point with the `screenshot-portrait-symbolic` icon and `"Screenshot"` label.
- Tapping the tile locates the parent `PhoshSettings` widget, emits `"setting-done"` so the swipe-down drawer folds cleanly, waits `500 ms` for the fold animation to finish, and calls `org.gnome.Shell.Screenshot.Screenshot(include_cursor=false, flash=true, ...)`.
- Saves full-screen PNGs to `~/Pictures/Screenshots/Screenshot_YYYYMMDD_HHMMSS.png` and sends a desktop notification (`Screenshot saved`) via `org.freedesktop.Notifications.Notify`.

## Build & Enable (Userspace)

```bash
make -C phosh-screenshot-qs
```

This compiles `~/.local/lib/phosh/plugins/libphosh-plugin-screenshot-quick-setting.so` and runs `/usr/bin/gio-querymodules ~/.local/lib/phosh/plugins`.

Create `~/.config/systemd/user/mobi.phosh.Shell.service.d/user-plugins.conf`:

```ini
[Service]
Environment=GIO_EXTRA_MODULES=/home/mobian/.local/lib/phosh/plugins
```

Reload and enable the quick setting tile:

```bash
systemctl --user daemon-reload
gsettings set sm.puri.phosh.plugins quick-settings \
  "['wifi-hotspot-quick-setting', 'mobile-data-quick-setting', 'screenshot-quick-setting']"
```

Log out and back in (or reboot) for `mobi.phosh.Shell.service` to load `GIO_EXTRA_MODULES`.
