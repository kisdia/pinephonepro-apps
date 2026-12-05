# PinePoint — Location-Based X-COM Resistance Game Design Notes

**Version**: 0.2 Alpha  
**Platform**: PinePhone Pro (Mobian / Debian / Phosh Wayland, ARM64 RK3399S)  
**Engine Stack**: Native Rust + GTK4 + Libadwaita + Cairo 2D Canvas + Cached OpenStreetMap Tiles + Overpass API Building Cover + ModemManager / GeoClue2 GPS

---

## 1. High-Level Concept & Core Fantasy

**PinePoint** turns the real Earth into an alien-occupied resistance theatre. You lead an independent Resistance Cell anchored to your actual home GPS coordinates, taking encrypted operational directives from **Pine Point** — the codename of the mysterious, secret central command whose true location and operators remain unknown even to cell leaders. Every street corner, transit hub, industrial block, and park outside your door becomes the physical ground truth for tactical turn-based skirmishes against alien occupation forces (*Advent Patrols*, *Alien Enforcers*, and *Collaborator Agents*).

### Lore & Premise: Who is "Pine Point"?
- When the alien occupation shattered conventional militaries and hijacked public telecoms, fragmented survivor groups began receiving burst-encrypted orders signed only **`PINE POINT`**.
- Nobody in the field knows whether Pine Point is a subterranean bunker command, an orbital relay ghosts-net, or a surviving coalition AI — only that its orbital/signal intercepts predict alien convoys with eerie precision.
- Your cell operates strictly on need-to-know: receive a **Pine Point Directive** (`Sabotage`, `Gather Intel`, `Extract VIP`, `Eliminate Agent`, `Collect Supply`, `Spread Propaganda`), execute it on the ground with your local squad, and adapt when things go sideways.

Unlike arcade AR games where a distant avatar taps targets safely from a couch, **you are physically on the battlefield as the Cell Commander**. Your squad of operatives fights in turns on a stylized OpenStreetMap tactical grid spanning a bounded **240 m × 240 m** city block around the engagement—and your real-world movement governs command link integrity, survival, and extraction.

---

## 2. World Architecture, Home Base & Real GPS Loop

### A. Title Screen, Base Creation & Outposts
- **Title Screen**: Launches to a dedicated command title screen offering **Start New Cell** (when none exists) or **Continue Cell** (resuming straight into any active Ironman mission or directive board).
- **Establishing the Home Base**: Players physically travel to their chosen starting location and **must acquire an active live GNSS/GPS lock** (no default/fallback coordinates are permitted) before naming the Cell/Base and selecting **4 founding operatives** from a localized regional candidate pool.
- **Outposts**: Players can establish forward **Outposts** (`>= 500 m` apart, costing `12 Salvage + 4 Tech`) at other real-world locations, expanding the sectors where Pine Point dispatches directives.
- **Home Base Functions**:
  - **Command Hub & Infirmary**: Automatically heals wounded operatives after victories and tracks campaign records.
  - **Workshop**: Converts scavenged *Salvage*, *Alien Alloys*, *Electronics*, and *Regional Specialties* into tactical consumables and hardware (**Explosives**, **Medkits**, **Signal Boosters**).
  - **Intel Archive**: Tracks every country/sector visited and cross-cell knowledge synced with nearby players.

### B. Weekly Pine Point Directives & Mandatory Ironman Mode
- **Pine Point Directives**: Central command broadcasts 5 weekly-refreshing directives (`4` local within `0.6–9.8 km` of Home Base or an Outpost, `1` high-reward long-range op within `12–30 km`), each with a starting GPS coordinate, mission brief, deadline, and reward packet.
- **GPS Proximity Staging**: Players must physically travel within **`<= 120 m`** of a directive's starting coordinate to accept it, pick up to **4** squad operatives, and launch onto the `240 m × 240 m` OSM tactical map anchored at that real location.
- **Mandatory Single-Cell Ironman**: Every action—base creation, outpost construction, tactical turns, GPS movement, and mission outcomes—autosaves immediately to one save file (`~/.local/share/pinepoint/save.json`) with no save-scumming or reload slots. A confirmed **Abandon Cell** option in the Sync menu permanently erases the active cell to start anew.

### B. GPS Hardware Integration & Indoor Fallback
- Queries Mobian's `ModemManager` (`mmcli -m any --location-get`, EG25-G GNSS/A-GPS) and `GeoClue2` cleanly in the background without blocking the GTK main loop.
- **Indoor / GPS-Shadow Resilience**: Because testing and base management often happen indoors, PinePoint supports an optional **Walk-Sim** (`±20 m` N/S/E/W step controls on the Mission HUD) so the Commander can verify Command Range, cover mechanics, and perimeter escape even without satellite lock, while switching seamlessly back to live GNSS when stepping outside.

---

## 3. OpenStreetMap Ground Truth + Tactical Blueprint Aesthetics

- **Real Street Truth without Web Overhead**: Instead of embedding a 600 MB Chromium/MapLibre engine, PinePoint asynchronously fetches standard 256×256 OpenStreetMap Slippy Map PNGs (Zoom 17, ~1.19 m/pixel) to `~/.cache/pinepoint/tiles/`.
- **Real-Time X-COM Nocturnal Blueprint Filter**: Loaded tiles undergo an in-memory `cairo::ImageSurface` pixel pass (`< 4 ms` on RK3399S):
  - High-luminance road networks are re-mapped to crisp **tactical cyan/teal contour lines**.
  - Building footprints and urban structures are darkened into **deep midnight slate** with amber structural highlights.
  - A sharp **12×12 tactical grid (20 m per cell)**, cyan **Command Radio Radius**, and crimson **Engagement Perimeter** are composited cleanly above the stylized street truth.
- **Tactical Cover Extraction**: Real-world **OpenStreetMap Overpass API** (`way["building"]`, `way["barrier"]`, cached locally per sector in `~/.cache/pinepoint/cover/`) aligns **Full Cover** (`█`) and **Half Cover** (`◐`) with actual neighborhood structures, falling back seamlessly to deterministic procedural cover when offline (`GRID COVER` vs `OSM COVER` badge).

---

## 3A. v0.2 Alpha Gameplay & Visual Additions
- **5-Act Pine Point Central Command Story Campaign**: Progressive priority story directives (*Blackout Relay* → *Ghost Frequency* → *Iron Curtain* → *Cleaner Protocol* → *Signal Horizon*) complete with encrypted radio transmissions. Clearing **Act 3 (`Iron Curtain`)** permanently upgrades max deployment capacity from `4` to `5` operatives.
- **Operative Rank Titles & Active Class Perks**: Operatives advance through *Rookie*, *Veteran*, *Specialist*, *Captain*, and *Ghost* ranks and wield class passives (*Ranger* Shadow Step `+1 Mobility, +10% Flank`; *Sniper* Deadeye `+10% Aim & Crit`; *Demolitions* Heavy Ordnance `7 Blast DMG`; *Medic* Field Triage `+6 HP` Medkits).
- **Strategic Sector Radar & Tactical Canvas Overlays**:
  - `10 km` Sector Radar on the Directives board plots Home Base, Outposts, weekly ops, active Story Directive, and live GPS crosshair.
  - Tactical map renders reachable blue movement tiles, unit class badges + HP bars, Overwatch halos, live enemy hit-% / `FLK` badges, crimson Commander sightline warnings within `100 m`, and event-driven 33 ms combat VFX (tracers, blast shockwaves, heal pulses, floating damage numbers) with zero idle CPU draw.

---

## 4. Field Commander Rules & Turn-Based Tactical Combat

Each tactical mission carves out a **240 m × 240 m** (12×12 tile) sector centered on the mission start coordinate.

### Rule 1 — Limited Command Radio Range
- Your operatives only operate at peak efficiency while within your **Command Radio Range**:
  - **Base Radio Radius**: `90 m` (`+25 m` per equipped/crafted **Signal Booster**).
  - **Inside Radius**: Full **2 Action Points (AP)** per turn (`Move + Shoot`, `Dash`, `Overwatch`, `Throw Explosive`, or `Use Objective`).
  - **Outside Radius (*Signal Weak*)**: Reduced to **1 AP** per turn.
- Consequently, the player cannot stand 200 m away outside an alley—you must **physically advance alongside your operatives** as they push across the block.

### Rule 2 — Commander Vulnerability & Instant Mission Failure
- The Commander has **no armor and cannot fight directly**: your live GPS pin is visible to enemy AI units within `100 m` line-of-sight.
- If an alien unit shoots and hits the **Commander**, the **mission ends immediately in Failure (`CommanderHitFailed`)** as the surviving operatives pop emergency smoke, forfeit the objective, and extract the wounded Commander back to Home Base.
- Keeping cover between your GPS position and alien sightlines (or keeping operatives pinned forward on Overwatch) is vital.

### Rule 3 — Physical Retreat ("Running Off the Map")
- If things go south, the player does not press a magic teleport button: to retreat, the player physically **walks outside the 240 m × 240 m engagement boundary** (`|dx| > 120 m` or `|dy| > 120 m` from mission center).
- Crossing the red dashed perimeter immediately triggers **`MissionOutcome::Escaped`**, saving injured operatives and loot already pocketed, while leaving the uncompleted mission behind.

### Rule 4 — The Six Pine Point Directives (Mission Objectives)
1. **Sabotage (`Sabotage`)**: Advance an operative to the alien relay node (within 2 tiles) and destroy it using a **crafted Explosive** (`Blast`).
2. **Gather Intelligence (`GatherIntel`)**: Reach the occupied data terminal (`Obj`), breach the uplink, and transmit encrypted alien patrol tables.
3. **Extract VIP (`ExtractVip`)**: Locate the captured scientist/defector at the target marker (`Obj` to link up) and escort them safely to any **perimeter edge tile**.
4. **Eliminate Enemy Agent (`EliminateAgent`)**: Track down and neutralize the armored Alien Field Officer leading the garrison.
5. **Collect Supply (`CollectSupply`)**: Secure alien weapon/alloy drop pods (`Obj`) for extra *Salvage*, *Alloys*, and *Electronics*.
6. **Spread Resistance Propaganda (`SpreadPropaganda`)**: Deploy a pirated holo-beacon in the town square (`Obj`), inspiring local resistance and yielding *Intel* + new recruitment prospects.

### Tactical X-COM Core Systems
- **Cover & Flanking**: Units behind Full Cover gain `-40%` incoming hit defense; Half Cover gives `-20%`. Attacking an enemy on an uncovered angle grants a `+25%` **Flank Bonus**.
- **Consumables**: **Explosives** deal `5` AoE damage across a 1-tile blast radius, shred enemy cover down to `None`, and detonate Sabotage targets; **Medkits** restore `+4 HP`.

---

## 5. Travel, Scavenging & Regional Archetypes

When the player physically travels across cities or countries, PinePoint unlocks region-specific resources and recruits without requiring an always-on central server:
- An offline coarse bounding-box **World Region Database** identifies the player's current country/region (e.g., *United Kingdom*, *France*, *Germany*, *United States*, *Canada*, *Japan*, *Australia*, etc., with *International Sector* fallback).
- Each region awards distinct **Regional Specialty Resources** (e.g., *Isle Signal Mesh*, *Alpine Optics*, *Pacific Micro-Chips*, *Outback Solar Cells*) and spawns **Regional Operative Recruits** carrying authentic local origin tags and subtle trait bonuses (e.g., *Sniper +Aim* or *Scout +Mobility*).
- Visiting new regions adds them to the Cell's **World Knowledge Atlas**, which increases global resistance intel bonuses and becomes shareable during P2P syncs.

---

## 6. Local GPS-Proximity Cell-to-Cell Sync (Single-Player + P2P)

PinePoint is strictly **single-player by default**, avoiding mandatory account servers or remote tracking. However, when two players meet in person (over local Wi-Fi LAN, Phone Hotspot, or ad-hoc peer IP):
1. Both devices exchange a compact JSON `SyncPayload` over TCP (`port 47719`).
2. **Mandatory GPS Proximity Gate**: Both cells verify `haversine_meters(cell_a.gps, cell_b.gps) <= 150.0`. If the cells are farther than `150 m` apart, the sync is rejected—preventing remote item cloning or global teleport trading.
3. Once verified in person, the two cells:
   - **Merge World Knowledge**: Share discovered countries/regions (`+3 Intel` per newly learned sector).
   - **Share Resources**: Transfer a chosen packet of *Salvage* and *Alien Alloys*.
   - **Exchange Operatives**: Optionally transfer a veteran squad member (preserving their origin country, XP, and rank) to bolster the allied cell.

---

## 7. PinePhone Pro Performance & Power Budget

- **Binary & Memory**: Pure compiled Rust binary + GTK4/Cairo (`< 1 MB` binary, `~25–35 MB` RSS RAM), instant launch under Phosh.
- **CPU & Battery**: Zero 3D WebGL shaders or background game-loop timers ticking at 60 FPS; the Cairo tactical map redraws **on-demand only** when GPS updates, tiles finish arriving, or a turn action occurs.
- **Offline First**: Everything—base management, tactical turns, regional database, saved progress, and previously visited OSM tiles—works offline inside `/media/sd` or `~/.local/share/pinepoint`.
