# Simple Step-by-Step Deployment Guide (Brand-New PinePhone Pro)

This guide walks you through setting up **all 28 PinePhone Pro apps** and recommended phone optimizations on a **brand-new Mobian (Debian 13 Trixie / Phosh)** installation.

No prior Linux experience is required — just follow the steps in order.

---

## Before You Start

Make sure you have:

1. A **PinePhone Pro** freshly booted into **Mobian** (Phosh).
2. **Wi-Fi connected** (swipe down from the top bar -> tap Wi-Fi -> connect to your network).
3. **Your phone plugged into a charger** (the full installation takes about **45–60 minutes** on a fresh PinePhone Pro, mostly upgrading Mobian packages and compiling the 11 native Rust apps).
4. **Your Mobian PIN / password** handy (on a fresh Mobian install, the default password is usually `1234` unless you changed it during setup).

> **Tip for beginners:** Whenever you type a password after a `sudo` command, **no dots or stars appear on the screen** — this is normal in Linux for security. Just type your password and press **Enter**.

---

## Step 1: Open the Terminal

You can run these commands in either of two ways:

- **On the phone screen:** Swipe up to open the app drawer and tap **Terminal** (or **Console**).
- **From a computer (easier to copy & paste):**
  1. On the phone, open **Settings -> Sharing** (or run `sudo systemctl enable --now ssh` in Terminal) and check your phone's Wi-Fi IP address.
  2. From your computer's terminal, connect with `ssh mobian@<phone-ip-address>`.

---

## Step 2: Install `git`

On a brand-new Mobian phone, `git` may not be installed yet. Run this command to update the software list and install `git`:

```bash
sudo apt update && sudo apt install -y git
```

Enter your password when asked, then press **Enter**. Wait until the command finishes and returns you to the prompt (`mobian@mobian:~$`).

---

## Step 3: Download (Checkout) the Repository

Download the `pinephonepro-apps` folder into your home directory using `git clone`:

```bash
git clone https://github.com/kisdia/pinephonepro-apps.git ~/pinephonepro-apps
```

Move into the newly downloaded folder:

```bash
cd ~/pinephonepro-apps
```

*(If you want to make sure you are on the latest `main` branch, you can also run `git checkout main`.)*

---

## Step 4: Run the All-in-One Deployment Script

Start the automated deployment script. **Do not put `sudo` in front of this command** — the script will ask for your password once at the beginning and handle everything else for you:

```bash
chmod +x deploy.sh
./deploy.sh
```

### What `./deploy.sh` does automatically (8 steps)

1. **Updates Mobian** (`apt update` and `apt full-upgrade`).
2. **Installs all required packages** — GTK4, Libadwaita, WebKitGTK 6.0, GStreamer, camera/libcamera tools, QR decoder (`libzbar`), WireGuard, Node.js, Tesseract OCR, `tshark` (for PineShark), `sshpass` (for PineTerm), `espeak-ng`, Python libraries, and C/GTK4 development libraries.
3. **Installs Python extras** (`yt-dlp` for PineTube and `google-genai` for PineIDE/PineCall).
4. **Installs the Rust compiler (`rustup`)** — automatically installs the latest stable Rust (`1.92+`, required to compile the GTK4 Rust apps).
5. **Downloads offline voice speech (Piper TTS)** — downloads the offline voice engine and `en_US-ryan-medium` voice (~89 MB) used by PineFit, PineGuard, and PineCall.
6. **Applies PinePhone Pro optimizations** — removes heavy duplicate stock apps (like Firefox ESR), sets up ZRAM swap, EarlyOOM freeze protection, smooth CPU/thermal scaling, bounded logs, and the Quectel EG25-G 4G modem stability fix.
7. **Builds and installs all 28 apps** — compiles all 11 native Rust apps (using a shared build cache so it only builds shared libraries once), installs all 17 Python apps, installs icons/wallpapers/permissions, sets PineBrowse as default browser and PinePDF as default PDF viewer, and builds the Phosh **Screenshot** quick-setting tile.
8. **Runs automatic verification** (`./verify_deploy.sh`) to confirm every dependency, binary, icon, and app installed cleanly.

> **Optional flags** (advanced users only):
> - `./deploy.sh --skip-purge` — keep stock apps (Firefox ESR, GNOME Maps, etc.)
> - `./deploy.sh --skip-tuning` — install apps only without changing OS/ZRAM/modem settings
> - `./deploy.sh --skip-piper` — skip the ~89 MB offline voice download (uses `espeak-ng` instead)
> - `./deploy.sh --run-tests` — also run all Python and Rust unit tests after installing

---

## Step 5: Reboot Your Phone

Once `./deploy.sh` prints **`Deployment Complete!`**, restart your PinePhone Pro so Phosh loads the new **Screenshot** quick-setting button, packet-capture permissions, and boot optimizations:

```bash
sudo reboot
```

After the phone restarts, unlock your screen and swipe up — all **28 apps** will appear in your app grid!

---

## Step 6: Verify & Test (Optional)

If you ever want to double-check your installation or run the full automated test suite:

```bash
cd ~/pinephonepro-apps

# Quick check of all dependencies, binaries, icons, and Python imports
./verify_deploy.sh

# Run full Python + Rust unit tests AND live Wayland GUI launch checks
./verify_deploy.sh --all
```

---

## Step 7: Quick First-Run Guide for Key Apps

Most apps work immediately with zero setup. A few apps ask for your own account or key on first launch:

| App | What it does | First-Run Setup |
| --- | --- | --- |
| **PineBrowse** | Fast 5-tab mobile web browser (default) | Ready immediately |
| **PineCamera** | 13 MP rear / front camera, QR scanner, LED flash | Ready immediately |
| **PineNav** | OpenStreetMap GPS & offline maps | Open menu -> **Offline Maps** over Wi-Fi to save your area |
| **PineTube** | Lightweight hardware-decoded YouTube | Ready immediately |
| **PinePDF** | Fast native PDF viewer (default) | Ready immediately |
| **PineNotes** | Instant single-page notepad with daily backups | Ready immediately |
| **PineTerm** | Mobile terminal with arrow keys & SSH manager | Ready immediately |
| **PineDoctor** | Battery, modem & system diagnostics | Tap the lock icon to enter `sudo` password for one-tap fixes |
| **PineDocs** | Offline PinePhone Pro documentation & search | Ready immediately (100% offline) |
| **PineClock** | 3D globe world clock, gentle alarms, timer | Ready immediately |
| **PineWeather** | 3D weather globe, 72h forecast & space weather | Ready immediately |
| **PineStyle** | Home-screen favorites, icons & wallpaper editor | Ready immediately |
| **PineFit** | Offline workout coach with voice & music | Ready immediately |
| **PineGuard** | Motion-detection security camera & timelapse | Ready immediately |
| **PineNews** | Political bias & blindspot RSS news reader | Ready immediately |
| **PineShark** | Mobile packet analyzer (`tshark`) | Ready immediately after reboot |
| **PineContacts** | Contacts, encrypted Black Book & password vault | Ready immediately |
| **PinePoint** | Real-world GPS X-COM resistance game | Needs live GPS fix outdoors |
| **SHARDLINE** | Mobile sci-fi card battler & ship builder game | Ready immediately |
| **PineTrip** | Mobile Trip.com travel app | Ready immediately |
| **Nextcloud / Talk** | Nextcloud files & WebRTC video calls | Enter your Nextcloud server URL and sign in |
| **VPN & Hotspot** | WireGuard VPN & Wi-Fi hotspot sharing | Import or paste a WireGuard `.conf` file |
| **PineMail** | Fast IMAP/SMTP email client | Pick your email provider and enter login / App Password |
| **PineCal** | Nextcloud CalDAV & local calendar | Works offline, or connect Nextcloud in menu |
| **PineWhatsApp** | Mobile-fitted WhatsApp Web | Scan the QR code with your primary phone |
| **PineIDE** | Mobile AI coding IDE (Gemini + voice + camera) | Open Settings (gear icon) and paste your Gemini API key |
| **PineCall** | AI call screening & autonomous outbound calls | Import Gemini API key from PineIDE or enter in Settings |

---

## How to Update Apps Later

Whenever new updates are published, open Terminal and run:

```bash
cd ~/pinephonepro-apps
git pull
./install.sh
```

Your saved settings, accounts, offline maps, notes, and databases in `~/.config/` and `~/.local/share/` are never deleted during updates.

---

## Simple Troubleshooting

- **Command says `Permission denied` when running `./deploy.sh`:**
  Run `chmod +x deploy.sh install.sh verify_deploy.sh` and try `./deploy.sh` again.
- **Screen went to sleep during installation:**
  Keep the phone plugged in. If SSH disconnected partway through, just run `./deploy.sh` again — it safely skips what is already installed and resumes where it left off.
- **App icons do not show up right away:**
  Run:
  ```bash
  update-desktop-database ~/.local/share/applications
  gtk-update-icon-cache -f ~/.local/share/icons/hicolor
  ```
  Or reboot (`sudo reboot`).
- **Screenshot button missing from top swipe-down menu:**
  Reboot once (`sudo reboot`) so Phosh picks up the new user plugin folder.
- **Need to keep YouTube working in PineTube after YouTube changes:**
  Update `yt-dlp`:
  ```bash
  pip3 install --user --break-system-packages -U "yt-dlp[default]"
  ```
- **Want deeper battery/suspend kernel patches (advanced):**
  See [`patches/README.md`](patches/README.md) and [`SETUP_AND_TUNING.md`](SETUP_AND_TUNING.md).
