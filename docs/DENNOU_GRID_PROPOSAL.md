# Game Concept & Architecture Proposal: **Dennou Grid**
### A Privacy-First Geolocation & Semantic-Vision Cyberspace Game for PinePhone Pro
**Version**: 0.1 Alpha

---

## 1. High-Level Vision

**Dennou Grid** is a real-world geolocation exploration and creature/signal-hunting game inspired by *Pokémon GO* and *Ingress*, reimagined around **zero-photo privacy** and a **shared, persistent hidden cyberspace layer ("The Dennou Layer")** draped over the real Earth.

Players walk through the real world with their phone and point their camera at objects, architecture, parks, transit stops, graffiti, storefronts, or night skies to **scan** them. Instead of storing or uploading photographs, the device extracts a lightweight **Semantic Vector** locally in RAM — object classes, dominant color palette, lighting/time-of-day mood, geometric texture density, and OpenStreetMap land-use context — then **immediately discards the image pixels**.

Only that tiny anonymous semantic signature (`~300 bytes`), quantized to a geospatial cell (H3 / S2 grid), is sent to a **central shared cyberspace server**. Every scan physically reshapes the persistent cyber-layer for **all players**: real-world parks bloom into glowing emerald data-groves, train stations hum as high-voltage relay hubs, and recurring scans of real objects spawn, mutate, and evolve localized **Cyber-Entities ("Daemons" / "Echoes")** tied to real places.

---

## 2. How the Four Referenced Projects Shape the Visual & Map Architecture

**Dennou Grid** combines four distinct zoom/rendering tiers directly inspired by the referenced open-source geospatial projects, giving PinePhone Pro smooth performance from global scale down to a single street corner:

| Scale / Layer | Reference Project | What We Adopt for Dennou Grid |
| :--- | :--- | :--- |
| **1. Global Macro Map & Offline Fallback** (Zoom 0–11) | **[tinyworldmap/tiny-world-map](https://github.com/tinyworldmap/tiny-world-map)** | `~450 KB` gzipped offline-first world map covering 10,000+ cities with zero lag on low-end mobile hardware. Acts as Dennou Grid's instant global cyber-atlas (showing global faction control, Mega-Nodes, and roaming anomalies) and seamless offline fallback when cellular signal drops. |
| **2. Regional Stylized Cyber-Terrain** (Zoom 11–15) | **[Autodiscovery/Low-poly-world-map](https://github.com/Autodiscovery/Low-poly-world-map)** *(Note: URL returned HTTP 404 on GitHub; referencing the low-poly faceted world-map paradigm)* | Flat-shaded, triangulated low-poly terrain and land/water/elevation facets rendered in dark-mode cyber palettes (obsidian land, neon gridlines, faceted elevation peaks). Ultra-low triangle count ensures crisp 30–60 FPS rendering on PinePhone Pro's RK3399S Mali-T860 GPU. |
| **3. Local 3D Streetscape & Building Geometry** (Zoom 15–19, 100 m – 500 m radius) | **[OpenGeoWorld](https://urbangeoanalytics.com/algorithms-softwares/opengeoworld/)** *(Urban Geo Analytics)* | Client-side procedural generation of real local surroundings from open geographic data (OpenStreetMap building footprints, real building heights/roofs, roads, sidewalks, railways, trees, water). Instead of heavy photorealistic textures, we extrude OpenGeoWorld-style local geometry into translucent neon wireframes and low-poly cyber-monoliths around the player's live GPS position. |
| **4. District Art Style & Community Landmarks** | **[PennyroyalTea/tiny-world](https://github.com/PennyroyalTea/tiny-world)** (*tiny.london/world* & *Isometric NYC*) | Adopts the charming **isometric / pixel-art miniature city** aesthetic for neighborhood "Cyber-Districts" and player-discovered landmarks. As players scan real places in a block, the central server synthesizes isometric cyber-tiles (neon trees, glowing vending towers, holographic transit arches) and supports a community-indexed `maps.json`-style registry of handcrafted or server-evolved city hubs. |

---

## 3. Core Privacy Guarantee: "Pixels Die in RAM"

No real-world photograph is ever saved to storage, cached to `/tmp`, or transmitted over the network.

```
[Sony IMX258 Camera Frame in RAM]
        │
        ▼  (On-device, <400 ms on RK3399S using already-installed onnxruntime 1.23 + OpenCV)
  ┌──────────────────────────────────────────────────────────┐
  │ Local Semantic Extractor (Ephemeral RAM Buffer Only)     │
  │  1. Quantized Object/Scene Net (MobileNetV3 / YOLOv8n)   │
  │     -> top-3 semantic tags + confidence                  │
  │  2. OpenCV Structural & Color Telemetry                  │
  │     -> 3-color HSV palette, edge density, sky/green ratio│
  │  3. Ambient Context                                      │
  │     -> luminance (day/dusk/night), compass heading       │
  └──────────────────────────────────────────────────────────┘
        │
        ├─▶ Raw frame buffer zeroed & freed immediately
        │
        ▼  (~300-byte JSON payload)
  {
    "cell_h3": "891f1d48993ffff",      // ~174m hex (or H3 res-10 ~65m)
    "tags": ["tree", "bench", "path"], // coarse ontology (faces/plates/text stripped)
    "palette": ["#1f7a4c", "#40e0d0"], // dominant hue signature
    "structure": 0.42,                 // geometric/architectural edge density
    "luminance": "dusk",               // day | dusk | night
    "osm_biome": "park"                // derived from local OSM vector data
  }
        │
        ▼
[Central Shared Cyberspace Server]
```

**Anti-PII & Safety Filters**:
- Human/face/license-plate classes are explicitly excluded from the semantic ontology (mapped to generic `"crowd_static"` or ignored).
- No OCR/text strings are extracted or uploaded.
- Coordinates are snapped to discrete **H3 hexagonal cells** (`~65 m` radius for cyber-nodes) rather than storing raw exact GPS trails.

---

## 4. Core Gameplay Loop

### A. Walk & Explore the Dual-Layer Map
- Your live location (via Mobian's **GeoClue2 / ModemManager GPS**, reusing the proven `gps.py` stack from PineCamera) moves your avatar across a stylized **low-poly / isometric cyber-rendering** of real streets and buildings.
- Unscanned blocks appear as dark, misty **"Unindexed Static"**. Scanned blocks light up in the shared cyberspace with glowing biome motifs reflecting what players collectively discovered there.

### B. Semantic Scanning ("Pinging the Grid")
- Tap **Scan** to open a stylized cyberpunk viewfinder (edge-highlighted HUD overlay; raw feed is never saved).
- Aim at real-world features and trigger a **Semantic Pulse**:
  - **Nature / Greenery + Park** -> feeds the **Verdant Mesh** (spawns *Bio-Sprites*, restores energy).
  - **Brick / Glass / High Edge Density + Urban** -> feeds the **Monolith Grid** (spawns *Constructs*, yields *Cipher Shards*).
  - **Water / Reflections + River/Coast** -> feeds the **Tidal Conduit** (spawns *Phase-Eels*, *Cryo Protocols*).
  - **Neon / Warm Night Lights + Commercial** -> feeds the **Pulse Market** (spawns *Volt-Phantoms*, boosts rare drops).
  - **Rare Semantic Combos** (e.g., `"bridge" + "water" + "night"` or `"fountain" + "clock" + "dusk"`) trigger **Glitch Anomalies** — limited-time shared encounters visible to every nearby player.

### C. Collect, Synthesize & Deploy Cyber-Entities ("Echoes")
- **Capture / Synchronize**: Instead of flicking balls over a live camera feed, encountering an Echo opens a crisp cyber-viewfinder mini-game (aligning frequency rings or matching the Echo's semantic resonance).
- **Procedural Appearance**: Echo sprites/low-poly meshes are generated deterministically from the **semantic tags + color palette + H3 cell seed** where they were born — so a creature spawned near a red-brick library at night looks completely distinct from one born in a sunlit botanical garden.
- **Persistent World Shapers**: Players can deploy **Relays**, **Beacons**, or **Isometric Cyber-Monuments** into H3 cells. Other players walking past that street hours or months later see the monument on their isometric/low-poly map, can harvest Resonance from it, challenge its guardian Echo, or contribute scans to evolve the cell's district tier (`Static -> Indexed -> Neon Hub -> Sovereign Citadel`).

### D. Shared Persistent Geo-Information Space (Central Server)
Because the cyberspace layer is shared globally across all players:
- **Collective World Painting**: Every scan nudges a cell's persistent **Semantic Profile** (rolling weighted vector of tags, dominant cyber-color, and energy level). A real neighborhood gradually builds a living digital mythos shaped purely by what locals notice and scan.
- **Dynamic Weather & Time Sync**: Nighttime scans amplify *Shadow/Neon* layers; rainy/overcast luminance shifts spawn tables globally.
- **Seasonal Drift & Decay**: Unvisited cells slowly fade back toward static over weeks unless maintained by local explorers, rewarding active walking without permanently locking out newcomers.

---

## 5. System Architecture (PinePhone Pro Client + Central Server)

### Client (PinePhone Pro / Mobian Linux)
- **Language / UI Options**:
  - **Option A — Rust Native (`eframe`/`egui` + OpenGL/glow)** (like SHARDLINE): Ultra-low RAM (`<90 MB`), native Wayland HiDPI (`360×720` logical), custom low-poly/isometric 2D/2.5D renderer, calling a tiny Python/C++ `onnxruntime` semantic worker for scans.
  - **Option B — Python + GTK4/OpenGL or WebView/Leaflet+Canvas**: Direct reuse of `pinecamera`'s `gps.py` (GeoClue2), `hardware.py`/`pipeline.py` (IMX258 capture), and `onnxruntime 1.23.2` already installed on the phone, plus native integration with `tiny-world-map` (Leaflet) and isometric/low-poly tile layers.
- **Offline Queue**: Scans taken without mobile data are queued locally (only the 300-byte semantic JSON + H3 cell + timestamp) and synced automatically once back online.

### Central Server (Lightweight, Self-Hostable)
- **Stack**: Rust (`axum`) or Python (`FastAPI`) + **PostgreSQL + PostGIS** (or SQLite + spatial R-Tree / H3 index for ultra-lightweight self-hosting).
- **Core API Endpoints**:
  - `GET /v1/world/cells?lat=&lon=&radius=500` — Fetch nearby H3 cells, persistent Cyber-District biomes, deployed monuments, active Glitch Anomalies, and nearby Echo spawns.
  - `POST /v1/scan` — Submit a signed, rate-limited 300-byte semantic signature; returns XP, spawned Echo encounter, and updated cell cyberspace state.
  - `POST /v1/encounter/resolve` — Complete capture/battle, mint procedural Echo to player inventory.
  - `POST /v1/monument/deploy` — Place or upgrade a persistent cyber-structure in a scanned cell.
  - `WS /v1/stream?cell=` — Optional real-time WebSocket feed for nearby players' pulses and shared Anomaly raids.
- **Anti-Spoof & Anti-Spam**:
  - Plausible travel-speed checks between consecutive H3 cells.
  - Per-cell scan cooldowns + perceptual hash of the *semantic vector* (preventing farming the exact same desk 50 times/minute without storing images).
  - Signed player identity (`Ed25519`, same lightweight approach as SHARDLINE) with optional account recovery.

---

## 6. Phased Implementation Roadmap

1. **Phase 1 — Semantic Vision Engine & Local Map Prototype (On-Device)**
   - Build the RAM-only camera semantic extractor (`onnxruntime` quantized MobileNetV3 + OpenCV color/edge/luminance analyzer) verified to drop frames immediately and run `<500 ms` on PinePhone Pro.
   - Build the dual-scale map view: `tiny-world-map` for macro zoom + local OSM-fetched low-poly / isometric district grid (inspired by OpenGeoWorld & `tiny-world`) centered on live GeoClue2 GPS.
2. **Phase 2 — Central Cyberspace Server & Persistent Shared World**
   - Deploy the lightweight H3 spatial API server (`FastAPI` or Rust `axum` + SQLite/PostGIS) storing cell semantic vectors, evolving district biomes, and persistent player monuments.
   - Sync live world state, player scans, and procedural Echo encounters over HTTPS/WebSockets.
3. **Phase 3 — Isometric Cyber-District Graphics & Multiplayer Layer**
   - Add stylized isometric pixel/low-poly tile rendering for scanned blocks, procedurally generated Echo visuals & audio, shared Glitch Anomaly events, and a `maps.json`-style community district showcase.
