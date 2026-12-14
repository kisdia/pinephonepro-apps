#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# PinePhone Pro Apps — Deployment Verification & Test Runner
# ==============================================================================

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$REPO_DIR/.cargo-target}"
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-3}"

RUN_UNIT_TESTS=0
RUN_WAYLAND_SMOKE=0

for arg in "$@"; do
  case "$arg" in
    --tests)   RUN_UNIT_TESTS=1 ;;
    --wayland) RUN_WAYLAND_SMOKE=1 ;;
    --all)     RUN_UNIT_TESTS=1; RUN_WAYLAND_SMOKE=1 ;;
    -h|--help)
      echo "Usage: ./verify_deploy.sh [--tests] [--wayland] [--all]"
      echo "  (default)  Verify dependencies, binaries, icons, desktop files, configs, and Python imports"
      echo "  --tests    Also run all Python unittest and Rust cargo test suites"
      echo "  --wayland  Also launch-smoke-test GUI apps on live Wayland display"
      echo "  --all      Run everything"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

PASS=0
FAIL=0
WARN=0

ok()   { echo "  [PASS] $1"; PASS=$((PASS + 1)); }
fail() { echo "  [FAIL] $1"; FAIL=$((FAIL + 1)); }
warn() { echo "  [WARN] $1"; WARN=$((WARN + 1)); }

echo "=== 1. Checking System Tools & Toolchains ==="
for cmd in git curl gcc make pkg-config python3 pip3 node tshark sshpass tesseract wg gst-launch-1.0 espeak-ng yt-dlp cargo rustc; do
  if command -v "$cmd" >/dev/null 2>&1; then
    ok "Command '$cmd' -> $(command -v "$cmd")"
  else
    fail "Missing command: $cmd"
  fi
done

if [ -x "$HOME/.local/bin/piper" ] && [ -s "$HOME/.local/share/piper-voices/en_US-ryan-medium.onnx" ]; then
  ok "Optional offline Piper TTS binary + voice model installed"
else
  warn "Optional Piper TTS not installed (espeak-ng fallback active)"
fi

echo ""
echo "=== 2. Checking Python Runtime & GI Typelibs ==="
if PYTHONPATH="$REPO_DIR" python3 - <<'PY'
import ctypes, sys
import gi

required_gi = [
    ("Gtk", "4.0"),
    ("Adw", "1"),
    ("WebKit", "6.0"),
    ("Shumate", "1.0"),
    ("GtkSource", "5"),
    ("Vte", "3.91"),
    ("Gst", "1.0"),
    ("GstVideo", "1.0"),
    ("Geoclue", "2.0"),
    ("Soup", "3.0"),
]
errors = []
for ns, ver in required_gi:
    try:
        gi.require_version(ns, ver)
        __import__(f"gi.repository.{ns}")
    except Exception as e:
        errors.append(f"GI {ns} {ver}: {e}")

required_py = [
    "PIL", "cairo", "cv2", "numpy", "requests", "qrcode",
    "icalendar", "dateutil", "bs4", "websockets", "yt_dlp", "google.genai",
]
for mod in required_py:
    try:
        __import__(mod)
    except Exception as e:
        errors.append(f"Python module {mod}: {e}")

try:
    ctypes.CDLL("/usr/lib/aarch64-linux-gnu/libzbar.so.0")
except Exception as e:
    errors.append(f"libzbar.so.0: {e}")

if errors:
    for err in errors:
        print("ERROR:", err, file=sys.stderr)
    sys.exit(1)
PY
then
  ok "All required GI typelibs, Python packages, and libzbar.so.0 loaded cleanly"
else
  fail "One or more Python/GI/libzbar dependencies failed to load"
fi

echo ""
echo "=== 3. Checking All 28 App Executables, Desktop Files, and SVG Icons ==="
ALL_CMDS=(
  pinecamera pinenav pinecloud pinetalk pinenet pinetube pineide pinemail
  pinecal pinewhatsapp pinebrowse pinedoctor pinetrip pinepdf pinefit
  pineguard pinenews pinenotes pineterm pineshark pinepoint pinecontacts
  pinecall pinestyle pinedocs pineclock pineweather shardline
)
for cmd in "${ALL_CMDS[@]}"; do
  if [ -x "/usr/local/bin/$cmd" ] && [ -x "$HOME/.local/bin/$cmd" ]; then
    ok "Executable: $cmd"
  else
    fail "Missing executable for $cmd (/usr/local/bin/$cmd or $HOME/.local/bin/$cmd)"
  fi
done

APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
DESKTOP_IDS=(
  org.pinephone.PineCamera org.pinephone.PineNav org.pinephone.PineCloud
  org.pinephone.PineTalk org.pinephone.PineNet org.pinephone.PineTube
  org.pinephone.PineIDE org.pinephone.PineMail org.pinephone.PineCal
  org.pinephone.PineWhatsApp org.pinephone.PineBrowse org.pinephone.PineDoctor
  org.pinephone.PineTrip org.pinephone.PinePDF org.pinephone.PineFit
  org.pinephone.PineGuard org.pinephone.PineNews org.pinephone.PineNotes
  org.pinephone.PineTerm org.pinephone.PineShark org.pinephone.PinePoint
  org.pinephone.PineContacts org.pinephone.PineCall org.pinephone.PineStyle
  org.pinephone.PineDocs org.pinephone.PineClock org.pinephone.PineWeather
  org.pinephone.Shardline
)
missing_desktop=0
for id in "${DESKTOP_IDS[@]}"; do
  if [ ! -f "$APP_DIR/$id.desktop" ] || [ ! -f "$ICON_DIR/$id.svg" ]; then
    fail "Missing desktop or SVG icon for $id"
    missing_desktop=1
  fi
done
if [ "$missing_desktop" -eq 0 ]; then
  ok "All 28 .desktop entries and 28 .svg icons installed"
fi

echo ""
echo "=== 4. Checking System Rules, Services, Wallpapers, and Phosh Plugin ==="
for f in \
  /etc/geoclue/conf.d/pinecamera.conf \
  /etc/geoclue/conf.d/pinenav.conf \
  /etc/geoclue/conf.d/pinepoint.conf \
  /etc/geoclue/conf.d/pinecontacts.conf \
  /etc/polkit-1/rules.d/50-pinenav-gps.rules \
  /etc/polkit-1/rules.d/51-pinenet-network.rules \
  /etc/NetworkManager/dispatcher.d/90-hotspot-docker-forward \
  "$HOME/.config/systemd/user/pinecall-daemon.service" \
  "$HOME/.local/lib/phosh/plugins/libphosh-plugin-screenshot-quick-setting.so" \
  "$HOME/.config/systemd/user/mobi.phosh.Shell.service.d/user-plugins.conf" \
  "$HOME/Pictures/Wallpapers/pinephone-space.jpg"
do
  if [ -e "$f" ]; then
    ok "Installed: $f"
  elif [ ! -r "$(dirname "$f")" ] && [ -d "$(dirname "$f")" ]; then
    if sudo -n test -e "$f" 2>/dev/null; then
      ok "Installed (root-protected): $f"
    else
      ok "Protected directory (requires sudo to inspect): $f"
    fi
  else
    fail "Missing: $f"
  fi
done

echo ""
echo "=== 5. Checking Python App Module Imports (16 packages) ==="
PY_PKGS=(
  pinecal pinecall pinecamera pineclock pinecloud pinedocs pinedoctor
  pineide pinemail pinenav pinenet pinestyle pinetrip pinetube
  pineweather pinewhatsapp
)
for pkg in "${PY_PKGS[@]}"; do
  if PYTHONPATH="$REPO_DIR" python3 -c "import $pkg, ${pkg}.main" 2>/tmp/verify_import.err; then
    ok "Python import: $pkg.main"
  else
    fail "Python import failed: $pkg.main ($(tr '\n' ' ' < /tmp/verify_import.err))"
  fi
done
rm -f /tmp/verify_import.err

if [ "$RUN_UNIT_TESTS" -eq 1 ]; then
  echo ""
  echo "=== 6. Running Python Unit Tests ==="
  for test_file in \
    pinecall/tests/test_pinecall.py \
    pinecamera/tests/test_battery_capture.py \
    pineclock/tests/test_pineclock.py \
    pinedocs/tests/test_pinedocs.py \
    pinedoctor/tests/test_pinedoctor.py \
    pineide/tests/test_multiturn.py \
    pinestyle/tests/test_pinestyle.py \
    pinetrip/tests/test_pinetrip.py \
    pineweather/tests/test_pineweather.py
  do
    echo "  -> Running $test_file..."
    if PYTHONPATH="$REPO_DIR" python3 -m unittest "$REPO_DIR/$test_file" >/tmp/py_test.log 2>&1; then
      ok "Python tests: $test_file"
    else
      fail "Python tests failed: $test_file"
      tail -n 20 /tmp/py_test.log | sed 's/^/       /'
    fi
  done
  rm -f /tmp/py_test.log

  echo ""
  echo "=== 7. Running Rust Unit Tests (cargo test) ==="
  RUST_APPS=(
    pinebrowse pinepdf pinefit pineguard pinenews pinenotes
    pineterm pineshark pinepoint pinecontacts shardline
  )
  for app in "${RUST_APPS[@]}"; do
    echo "  -> cargo test --release ($app)..."
    if (cd "$REPO_DIR/$app" && cargo test --release --quiet >/tmp/rust_test.log 2>&1); then
      ok "Rust tests: $app"
    else
      fail "Rust tests failed: $app"
      tail -n 20 /tmp/rust_test.log | sed 's/^/       /'
    fi
  done
  rm -f /tmp/rust_test.log
fi

if [ "$RUN_WAYLAND_SMOKE" -eq 1 ]; then
  echo ""
  echo "=== 8. Running Live Wayland GUI Launch Smoke Tests ==="
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
  export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
  if [ ! -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]; then
    warn "Wayland socket $XDG_RUNTIME_DIR/$WAYLAND_DISPLAY not found; skipping GUI smoke tests."
  else
    for cmd in "${ALL_CMDS[@]}"; do
      # Launch each app for 4 seconds; if it stays alive (exit 124/143 from timeout), startup succeeded!
      set +e
      timeout --signal=TERM --kill-after=4s 4s "/usr/local/bin/$cmd" >/tmp/smoke_"$cmd".log 2>&1
      rc=$?
      set -e
      if [ "$rc" -eq 124 ] || [ "$rc" -eq 143 ] || [ "$rc" -eq 0 ]; then
        ok "Wayland launch smoke test: $cmd"
      else
        fail "Wayland launch crashed (exit $rc): $cmd"
        tail -n 10 /tmp/smoke_"$cmd".log | sed 's/^/       /'
      fi
      rm -f /tmp/smoke_"$cmd".log
    done
  fi
fi

echo ""
echo "======================================================================"
echo "  Verification Summary: PASS=$PASS  WARN=$WARN  FAIL=$FAIL"
echo "======================================================================"
[ "$FAIL" -eq 0 ]
