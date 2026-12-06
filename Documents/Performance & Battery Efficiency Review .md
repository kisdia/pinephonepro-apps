Performance & Battery Efficiency Review (All 13 Apps)

Ordered from highest battery/CPU impact on PinePhone Pro (RK3399 + Panfrost + 4 GB RAM) down to lighter wins. No files were modified for this review.

Highest-Impact Battery & CPU Wins

SHARDLINE (shardline/) — Highest continuous idle drain

Unconditional 30 FPS idle redraw loop: mod.rs calls ctx.request_repaint_after(Duration::from_millis(33)) on every frame even when nothing is animating or touched, and uses uncapped ctx.request_repaint() during transitions. On idle screens (menu/planet/ship/inventory), switch to request_repaint_after(Duration::from_millis(500)) (or event-driven repaints only when audio/network/UI state changes), and cap transition repaints to 16–33 ms only when the window is focused.
Audio worker streams silent PCM continuously: audio.rs only blocks on rx.recv() when muted is true. When unmuted with music_enabled == false and no active SFX playing, it still spawns/keeps open pw-cat/paplay/aplay and wakes every ~23 ms (sleep_for capped at 25 ms) to mix and pipe zeros. Park on rx.recv() whenever music_enabled == false and all SFX voices are idle, and stop spawning the sink process until audio is actually non-silent.
80 ms TCP poll loop & unconditional UDP beacon: net.rs polls non-blocking accept() every 80 ms (12.5 Hz) forever, and net.rs wakes every 300 ms on UDP recv timeout and broadcasts every 4 s even during solo play. Use blocking accept() (unblock on shutdown via self-connect or poll() with longer timeout) and defer starting TCP/UDP threads until multiplayer/sync is opened or enabled.

PineBrowse (pinebrowse/), PineWhatsApp (pinewhatsapp/), PineCloud & PineTalk (pinecloud/) — WebKitGTK 6.0 memory & compositor load

DOM layout thrashing on WhatsApp Web: In app.py, the MutationObserver on document.body (subtree: true, childList: true) triggers relayout() via requestAnimationFrame on every DOM change (typing indicator, timestamps, message arrivals). layoutLogin() runs querySelectorAll('div, section, main') with getComputedStyle() + getBoundingClientRect() inside loops, and clearTags() removes/re-adds data-pinewa attributes unconditionally, forcing repeated full style+layout recalculations. Debounce/throttle MutationObserver when #main/#side already exist, observe only shallow container changes once logged in, and only mutate data-pinewa attributes when the target element actually changes.
Missing WebKit memory/cache caps in PineWhatsApp & PineCloud: pinebrowse/app.py sets WebKit.CacheModel.DOCUMENT_VIEWER and WebKit.MemoryPressureSettings (384 MB limit), but pinewhatsapp/app.py and pinecloud/app.py omit both, leaving default WEB_BROWSER fat RAM caches.
WebRTC/media overhead in standard Nextcloud mode: pinecloud/app.py enables enable-media-stream, enable-webrtc, and enable-encrypted-media for both Nextcloud Files (nextcloud) and Nextcloud Talk (talk). Keep enable-webrtc and enable-media-stream off in nextcloud mode unless mode == "talk".
Background tab & unfocused throttling in PineBrowse: pinebrowse/app.py keeps up to 5 WebProcesses alive simultaneously; when switching away or losing window focus (notify::is-active), mute non-active tabs and throttle background JS timers (or suspend/terminate idle WebProcesses after a grace period).

PineNav (pinenav/) — Continuous main-loop & GNSS wakeups

300 ms size/orientation polling forever: ui.py runs GLib.timeout_add(300, self._poll_size_orientation) (3.3 wakeups/sec for the entire app lifetime) alongside notify::default-width/height. Replace the 300 ms timer with GTK4 allocation/surface size notifications (map/resize signal or Gdk.Surface notify::width/height + D-Bus orientation monitor), eliminating all idle UI wakeups.
1.5 s ModemManager GNSS D-Bus poll: gps.py polls ModemManager every 1500 ms unconditionally while open. Pause or slow polling when not window.is_active and active turn-by-turn navigation is off (or rely on GeoClue2 LocationUpdated signals alone when stationary).
Uncached HTTP/TLS connections for geocoding & routing: routing.py, L221, and L379 call standalone requests.get(...) instead of reusing a requests.Session(), paying repeated TCP + TLS handshakes per search/route/reverse-geocode over 4G LTE.

PineCamera (pinecamera/) — Background timers, per-frame CPU filters, and pw-cli forks

3 timers keep ticking while viewfinder is paused: ui.py registers QR (2000 ms), watchdog (3500 ms), and front-AE (600 ms) timers unconditionally, and _pause_if_inactive() (ui.py) stops GStreamer without removing those timers. Also _poll_front_ae (600 ms) keeps firing even when the rear camera is selected. Remove all three timers during _pause_if_inactive(), restart only when active, and run _ae_timer_id exclusively on the front camera.
Always-in-path CPU videobalance & videocrop: pipeline.py inserts videobalance and videocrop on every frame even when brightness/contrast/saturation/hue are neutral (0, 1, 1, 0) and zoom <= 1.02. Omit them from the preview pipeline string when at defaults (rebuilding only if Pro controls or zoom change) to eliminate full-frame CPU math at 24–30 fps.
Repeated pw-cli / pw-dump subprocess spawns: hardware.py forks pw-cli on every AE/AF step; rate-limit or coalesce slider updates and keep node_id cached per session.

PineTube (pinetube/) — Continuous player timer & adaptive decode overhead

500 ms position timer never stops when idle: ui.py starts GLib.timeout_add(500, self._poll_player_position) at window launch and keeps it ticking at 2 Hz on the Browse tab, while paused, or when minimized (ui.py). Start it only on transition to "playing" and remove it on "paused" / "stopped" / EOS.
Forced videoconvert in adaptive mode + no background video drop: player.py always inserts software videoconvert before gtk4paintablesink on adaptive DASH streams (whereas playbin3 lets gtk4paintablesink negotiate zero-copy GL conversion when supported). Also add a notify::is-active hook to disable video decoding (GST_PLAY_FLAG_VIDEO off or lower cap) when backgrounded in audio-only listening.
Medium & Startup/Sync Wins (Other 6 Apps)

PineCal (pinecal/) — Ignores its own ctag cache & opens duplicate sessions

caldav_client.py creates one requests.Session() in discover_calendars() (L372) and a second new requests.Session() in sync_all() (L430), doubling TLS handshakes. More importantly, calendars.ctag is stored in SQLite (db.py) but never compared in sync_all(): every sync issues a full REPORT per calendar and replaces all events instead of skipping unchanged calendars when ctag matches. Also add PRAGMA synchronous=NORMAL; alongside WAL in db.py.

PineMail (pinemail/) — Per-action IMAP reconnects & sequential STATUS flood

mail_client.py is stateless-per-call: fetch_folders() opens a fresh TLS/IMAP login and sequentially sends STATUS for every single folder on every folder refresh before logging out. Reuse a short-lived pooled IMAP connection (or send LIST-STATUS when server supports it) and add PRAGMA synchronous=NORMAL; to db.py.

PineIDE (pineide/) — Heavy eager startup & unpooled Gemini HTTP connections

Startup latency & RAM: ui.py imports CameraCaptureDialog at startup—which initializes GStreamer (Gst.init(None)) immediately—and ui.py spawns the VTE /bin/bash PTY child before the Terminal tab is ever opened. Lazy-import CameraCaptureDialog on first camera button tap and defer _spawn_terminal() until the user first views the Terminal tab (or sends a command).
Multi-handshake tool-calling turns: gemini_client.py uses top-level requests.post(...) rather than a persistent requests.Session(), paying a fresh TCP+TLS handshake on every tool-call round-trip.

PineNet (pinenet/) — 5 s background timer & repeated nmcli subprocesses

app.py keeps GLib.timeout_add_seconds(5, self._on_periodic_refresh) scheduled even while unfocused; remove the source when not self.is_active() and re-add when active. Inside refresh_all(), replace repeated nmcli subprocess calls per 5 s tick (backend.py) with cached interface state refreshed on NetworkManager D-Bus property changes (or read /sys/class/net/<iface>/statistics/{rx,tx}_bytes directly for WireGuard/interface counters when available instead of spawning nmcli/wg).

PineDoctor (pinedoctor/) — 5 s background timer & invariant subprocesses

Same pattern in ui.py and L277-L292: unregister _telem_timer_id when notify::is-active becomes False and re-register on True. In collect_telemetry(), cache invariant fields (like uname -r) once instead of spawning subprocesses every 5 s, and throttle mmcli -m any to every 15–30 s (or read ModemManager D-Bus properties directly).

Phosh Screenshot Quick Setting (phosh-screenshot-qs/) — Already optimal

screenshot-quick-setting.c uses zero background timers or polling loops and only fires a single one-shot g_timeout_add(500, ...) upon tap; no performance or battery changes needed.