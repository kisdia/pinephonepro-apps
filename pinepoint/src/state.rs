//! Persistent Resistance Cell campaign state: Home Base, resources, workshop crafting, and regional operatives.

use crate::geo::{detect_region, haversine_meters, offset_point, GeoPoint};
use crate::tactical::{MissionKind, TacticalMission};
use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::io::ErrorKind;
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};

pub const WEEK_SECS: u64 = 7 * 24 * 3600;
pub const MISSION_START_RADIUS_M: f64 = 120.0;
pub const OUTPOST_MIN_SPACING_M: f64 = 500.0;
pub const INITIAL_TEAM_SIZE: usize = 4;

pub fn now_unix_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(1_760_000_000)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OperativeClass {
    Ranger,
    Sniper,
    Demolitions,
    Medic,
}

impl OperativeClass {
    pub fn label(self) -> &'static str {
        match self {
            Self::Ranger => "Ranger",
            Self::Sniper => "Sniper",
            Self::Demolitions => "Demolitions",
            Self::Medic => "Medic",
        }
    }

    pub fn base_stats(self) -> (i32, i32, i32, i32) {
        // (max_hp, aim, weapon_damage, range_tiles)
        match self {
            Self::Ranger => (8, 72, 4, 4),
            Self::Sniper => (6, 82, 5, 7),
            Self::Demolitions => (8, 66, 4, 4),
            Self::Medic => (7, 70, 3, 4),
        }
    }

    pub fn perk_short(self) -> &'static str {
        match self {
            Self::Ranger => "Shadow Step (+1 Mob, +10% Flank)",
            Self::Sniper => "Deadeye (+10% Aim & Crit)",
            Self::Demolitions => "Heavy Ordnance (+2 Blast DMG)",
            Self::Medic => "Field Triage (+2 Medkit Heal)",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Operative {
    pub id: String,
    pub name: String,
    pub class: OperativeClass,
    pub origin_country: String,
    pub hp: i32,
    pub max_hp: i32,
    pub aim: i32,
    pub mobility: i32,
    pub xp: u32,
    pub rank: u8,
}

impl Operative {
    pub fn rank_title(&self) -> &'static str {
        match self.rank {
            0..=1 => "Rookie",
            2 => "Veteran",
            3 => "Specialist",
            4 => "Captain",
            _ => "Ghost",
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct Resources {
    pub salvage: u32,
    pub alloys: u32,
    pub electronics: u32,
    pub intel: u32,
    pub regional_spec: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Inventory {
    pub explosives: u32,
    pub medkits: u32,
    pub signal_boosters: u32,
}

impl Default for Inventory {
    fn default() -> Self {
        Self {
            explosives: 1,
            medkits: 2,
            signal_boosters: 0,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Outpost {
    pub id: String,
    pub name: String,
    pub location: GeoPoint,
    pub country: String,
    pub created_epoch: u64,
}

#[derive(Debug, Clone, Copy, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct MissionRewards {
    pub salvage: u32,
    pub alloys: u32,
    pub electronics: u32,
    pub intel: u32,
    pub regional_spec: u32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DirectiveStatus {
    Available,
    Completed,
    Failed,
    Escaped,
    Expired,
}

impl DirectiveStatus {
    pub fn label(self) -> &'static str {
        match self {
            Self::Available => "ACTIVE",
            Self::Completed => "CLEARED",
            Self::Failed => "FAILED",
            Self::Escaped => "ESCAPED",
            Self::Expired => "EXPIRED",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct PinePointDirective {
    pub id: String,
    pub codename: String,
    pub kind: MissionKind,
    pub brief: String,
    pub anchor_name: String,
    pub start_gps: GeoPoint,
    pub distance_from_anchor_km: f64,
    pub is_long_range: bool,
    pub deadline_epoch: u64,
    pub rewards: MissionRewards,
    pub status: DirectiveStatus,
    pub is_story: bool,
    pub story_act: u8,
    pub transmission: String,
}

impl Default for PinePointDirective {
    fn default() -> Self {
        Self {
            id: String::new(),
            codename: String::new(),
            kind: MissionKind::Sabotage,
            brief: String::new(),
            anchor_name: String::new(),
            start_gps: GeoPoint::default(),
            distance_from_anchor_km: 0.0,
            is_long_range: false,
            deadline_epoch: 0,
            rewards: MissionRewards::default(),
            status: DirectiveStatus::Available,
            is_story: false,
            story_act: 0,
            transmission: String::new(),
        }
    }
}

fn default_story_act() -> u8 {
    1
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct CellState {
    pub initialized: bool,
    pub cell_name: String,
    pub home_base: Option<GeoPoint>,
    pub current_gps: GeoPoint,
    pub max_team_size: usize,
    pub outposts: Vec<Outpost>,
    pub directives: Vec<PinePointDirective>,
    pub directives_week: u64,
    pub weekly_refresh_epoch: u64,
    pub active_mission: Option<TacticalMission>,
    pub resources: Resources,
    pub inventory: Inventory,
    pub operatives: Vec<Operative>,
    pub discovered_regions: Vec<String>,
    pub missions_won: u32,
    pub missions_failed: u32,
    pub missions_escaped: u32,
    pub next_op_seq: u32,
    #[serde(default = "default_story_act")]
    pub story_act: u8,
}

impl Default for CellState {
    fn default() -> Self {
        let gps = GeoPoint::default();
        let region = detect_region(gps);
        Self {
            initialized: false,
            cell_name: "Vanguard-01".to_string(),
            home_base: None,
            current_gps: gps,
            max_team_size: INITIAL_TEAM_SIZE,
            outposts: Vec::new(),
            directives: Vec::new(),
            directives_week: 0,
            weekly_refresh_epoch: 0,
            active_mission: None,
            resources: Resources {
                salvage: 24,
                alloys: 8,
                electronics: 8,
                intel: 12,
                regional_spec: 2,
            },
            inventory: Inventory::default(),
            operatives: vec![
                make_operative(1, "Rook", OperativeClass::Ranger, region.country, 0, 1),
                make_operative(2, "Vesper", OperativeClass::Sniper, region.country, 4, 0),
                make_operative(3, "Anvil", OperativeClass::Demolitions, region.country, 0, 0),
                make_operative(4, "Suture", OperativeClass::Medic, region.country, 0, 1),
            ],
            discovered_regions: vec![region.country.to_string()],
            missions_won: 0,
            missions_failed: 0,
            missions_escaped: 0,
            next_op_seq: 5,
            story_act: 1,
        }
    }
}

/// Generate a pool of 6 initial candidate operatives localized to `gps` for Base Creation.
pub fn generate_initial_recruit_pool(gps: GeoPoint, seed: u64) -> Vec<Operative> {
    let reg = detect_region(gps);
    let callsigns = [
        "Rook", "Vesper", "Anvil", "Suture", "Kestrel", "Flint", "Cipher", "Vector", "Echo",
        "Briar",
    ];
    let classes = [
        OperativeClass::Ranger,
        OperativeClass::Sniper,
        OperativeClass::Demolitions,
        OperativeClass::Medic,
        OperativeClass::Ranger,
        OperativeClass::Sniper,
    ];
    let offset = (seed as usize) % callsigns.len();
    classes
        .iter()
        .enumerate()
        .map(|(i, &cls)| {
            let name = callsigns[(offset + i) % callsigns.len()];
            let bonus_aim = reg.bonus_aim + ((i as i32) % 3);
            let bonus_mob = if i % 2 == 0 { reg.bonus_mobility } else { 0 };
            make_operative(
                (i + 1) as u32,
                name,
                cls,
                reg.country,
                bonus_aim,
                bonus_mob,
            )
        })
        .collect()
}

pub fn make_operative(
    seq: u32,
    name: &str,
    class: OperativeClass,
    country: &str,
    bonus_aim: i32,
    bonus_mob: i32,
) -> Operative {
    let (max_hp, aim, _, _) = class.base_stats();
    if bonus_mob >= 0 {
        // Keep base mobility 3; Rangers gain +1 Shadow Step passive bonus
    }
    let mob_bonus_cls = if class == OperativeClass::Ranger { 1 } else { 0 };
    Operative {
        id: format!("op_{seq}"),
        name: name.to_string(),
        class,
        origin_country: country.to_string(),
        hp: max_hp,
        max_hp,
        aim: (aim + bonus_aim).clamp(55, 95),
        mobility: 3 + bonus_mob.clamp(0, 2) + mob_bonus_cls,
        xp: 0,
        rank: 1,
    }
}

impl CellState {
    pub fn create_new_cell(
        name: String,
        home_gps: GeoPoint,
        recruits: Vec<Operative>,
        now_epoch: u64,
    ) -> Self {
        let trimmed = name.trim();
        let clean_name = if trimmed.is_empty() {
            "Vanguard-01".to_string()
        } else {
            trimmed.to_string()
        };
        let mut cell = Self {
            initialized: true,
            cell_name: clean_name,
            home_base: Some(home_gps),
            current_gps: home_gps,
            max_team_size: INITIAL_TEAM_SIZE,
            ..Self::default()
        };
        if !recruits.is_empty() {
            cell.operatives = recruits
                .into_iter()
                .enumerate()
                .map(|(i, mut op)| {
                    op.id = format!("op_{}", i + 1);
                    op
                })
                .collect();
            cell.next_op_seq = (cell.operatives.len() as u32) + 1;
        }
        cell.record_current_region();
        cell.refresh_weekly_directives(now_epoch);
        cell
    }

    pub fn establish_outpost(&mut self, name: &str, now_epoch: u64) -> Result<String, String> {
        let Some(hb) = self.home_base else {
            return Err("Anchor your Home Base first".to_string());
        };
        if self.resources.salvage < 12 || self.resources.electronics < 4 {
            return Err("Need 12 Salvage + 4 Tech to establish an Outpost".to_string());
        }
        if haversine_meters(self.current_gps, hb) < OUTPOST_MIN_SPACING_M {
            return Err(format!(
                "Too close to {} HQ (need >= {:.0}m spacing)",
                self.cell_name, OUTPOST_MIN_SPACING_M
            ));
        }
        for op in &self.outposts {
            if haversine_meters(self.current_gps, op.location) < OUTPOST_MIN_SPACING_M {
                return Err(format!(
                    "Too close to {} (need >= {:.0}m spacing)",
                    op.name, OUTPOST_MIN_SPACING_M
                ));
            }
        }
        self.resources.salvage -= 12;
        self.resources.electronics -= 4;
        let idx = self.outposts.len() + 1;
        let clean = name.trim();
        let op_name = if clean.is_empty() {
            format!("Outpost-{idx:02}")
        } else {
            clean.to_string()
        };
        let reg = detect_region(self.current_gps);
        self.outposts.push(Outpost {
            id: format!("outpost_{idx}_{now_epoch}"),
            name: op_name.clone(),
            location: self.current_gps,
            country: reg.country.to_string(),
            created_epoch: now_epoch,
        });
        let _ = self.record_current_region();
        Ok(format!("Outpost '{op_name}' operational ({})", reg.country))
    }

    /// Expire overdue Pine Point directives and generate a fresh weekly slate when the week rolls over.
    pub fn refresh_weekly_directives(&mut self, now_epoch: u64) -> bool {
        let mut changed = false;
        for d in &mut self.directives {
            if d.status == DirectiveStatus::Available && now_epoch >= d.deadline_epoch {
                d.status = DirectiveStatus::Expired;
                changed = true;
            }
        }
        let Some(hb) = self.home_base else {
            return changed;
        };
        let week = now_epoch / WEEK_SECS;
        let next_refresh = (week + 1) * WEEK_SECS;
        if self.directives_week == week && !self.directives.is_empty() {
            if self.ensure_story_directive(now_epoch) {
                changed = true;
            }
            return changed;
        }

        let mut anchors: Vec<(String, GeoPoint)> =
            vec![(format!("{} HQ", self.cell_name), hb)];
        for op in &self.outposts {
            anchors.push((op.name.clone(), op.location));
        }

        let codenames = [
            "PINE-AMBER",
            "PINE-CIPHER",
            "PINE-LANCE",
            "PINE-SPECTER",
            "PINE-HORIZON",
        ];
        let kinds = MissionKind::ALL;

        let mut seed = week
            .wrapping_mul(6_364_136_223_846_793_005)
            ^ hb.lat.to_bits()
            ^ hb.lon.to_bits()
            ^ 0x9E37_79B9_7F4A_7C15;
        let mut generated = Vec::with_capacity(5);
        for i in 0..5usize {
            seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1);
            let is_long_range = i == 4;
            let (anchor_name, anchor_pt) = &anchors[i % anchors.len()];
            // Normal missions stay inside 10km (0.6 - 9.4 km); occasional long-range hits 12 - 28 km
            let dist_km = if is_long_range {
                12.0 + ((seed % 160) as f64) * 0.1
            } else {
                0.6 + ((seed % 88) as f64) * 0.1
            };
            seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1);
            let angle = ((seed % 360) as f64).to_radians();
            let dist_m = dist_km * 1000.0;
            let start_gps = offset_point(*anchor_pt, dist_m * angle.cos(), dist_m * angle.sin());

            let kind = kinds[(i + (week as usize)) % kinds.len()];
            let codename = codenames[i % codenames.len()].to_string();
            let days_valid = (2 + ((i as u64 + seed) % 6)).min(7);
            let deadline_epoch = (now_epoch + days_valid * 24 * 3600).min(next_refresh);

            let rewards = if is_long_range {
                MissionRewards {
                    salvage: 22,
                    alloys: 7,
                    electronics: 6,
                    intel: 15,
                    regional_spec: 2,
                }
            } else {
                MissionRewards {
                    salvage: 12 + (i as u32) * 2,
                    alloys: 3 + (i as u32 % 3),
                    electronics: 3 + (i as u32 % 2),
                    intel: 8 + (i as u32) * 2,
                    regional_spec: 1,
                }
            };
            let range_tag = if is_long_range {
                "Long-range strike corridor"
            } else {
                "Local cell sector"
            };
            let brief = format!(
                "Pine Point Intercept: {} near {} ({:.1} km). Move to start coordinates (<=120m) to deploy.",
                kind.instruction(),
                anchor_name,
                dist_km
            );
            generated.push(PinePointDirective {
                id: format!("dir_{week}_{i}"),
                codename,
                kind,
                brief: format!("{range_tag}. {brief}"),
                anchor_name: anchor_name.clone(),
                start_gps,
                distance_from_anchor_km: dist_km,
                is_long_range,
                deadline_epoch,
                rewards,
                status: DirectiveStatus::Available,
                is_story: false,
                story_act: 0,
                transmission: String::new(),
            });
        }
        self.directives = generated;
        self.directives_week = week;
        self.weekly_refresh_epoch = next_refresh;
        self.ensure_story_directive(now_epoch);
        true
    }

    /// Inject the current 5-Act Pine Point Central Command Story Directive if missing.
    pub fn ensure_story_directive(&mut self, now_epoch: u64) -> bool {
        if self.story_act == 0 {
            self.story_act = 1;
        }
        if self.story_act > 5 {
            return false;
        }
        let Some(hb) = self.home_base else {
            return false;
        };
        let has_active_story = self
            .directives
            .iter()
            .any(|d| d.is_story && d.story_act == self.story_act && d.status == DirectiveStatus::Available);
        if has_active_story {
            return false;
        }

        let (codename, kind, dist_km, transmission) = match self.story_act {
            1 => (
                "BLACKOUT RELAY",
                MissionKind::GatherIntel,
                1.2,
                "\"Commander — Pine Point cipher key locked. Breach their relay node to map local alien transponders.\"",
            ),
            2 => (
                "GHOST FREQUENCY",
                MissionKind::ExtractVip,
                2.4,
                "\"A Pine Point signal cryptographer escaped custody nearby. Extract them alive to the sector edge.\"",
            ),
            3 => (
                "IRON CURTAIN",
                MissionKind::Sabotage,
                3.8,
                "\"Destroy the orbital jammer pylon. Clearing Act 3 unlocks 5-operative strike teams.\"",
            ),
            4 => (
                "CLEANER PROTOCOL",
                MissionKind::EliminateAgent,
                5.2,
                "\"Alien Field Officer traced Pine Point burst traffic to your sector. Eliminate the hunter.\"",
            ),
            _ => (
                "SIGNAL HORIZON",
                MissionKind::SpreadPropaganda,
                6.5,
                "\"Campaign Finale: broadcast the decrypted Pine Point uprising beacon across the district.\"",
            ),
        };
        let angle = (f64::from(self.story_act) * 68.0).to_radians();
        let dist_m = dist_km * 1000.0;
        let start_gps = offset_point(hb, dist_m * angle.cos(), dist_m * angle.sin());
        let act = self.story_act;
        let bonus = u32::from(act) * 4;
        let dir = PinePointDirective {
            id: format!("story_act_{act}_{now_epoch}"),
            codename: format!("ACT {act}: {codename}"),
            kind,
            brief: format!(
                "Pine Point Priority Story Directive ({dist_km:.1} km from HQ). {}",
                kind.instruction()
            ),
            anchor_name: format!("{} HQ", self.cell_name),
            start_gps,
            distance_from_anchor_km: dist_km,
            is_long_range: dist_km >= 5.0,
            deadline_epoch: now_epoch + (WEEK_SECS * 2),
            rewards: MissionRewards {
                salvage: 14 + bonus,
                alloys: 4 + u32::from(act),
                electronics: 4 + u32::from(act),
                intel: 12 + bonus,
                regional_spec: 2,
            },
            status: DirectiveStatus::Available,
            is_story: true,
            story_act: act,
            transmission: transmission.to_string(),
        };
        self.directives.insert(0, dir);
        true
    }

    pub fn advance_story_if_applicable(&mut self, directive_id: &str) -> Option<String> {
        let matched_act = self
            .directives
            .iter()
            .find(|d| d.id == directive_id && d.is_story)
            .map(|d| d.story_act)?;
        if matched_act != self.story_act {
            return None;
        }
        self.story_act = (self.story_act + 1).min(6);
        let note = if matched_act == 3 {
            self.max_team_size = self.max_team_size.max(5);
            "PINE POINT ACT 3 CLEARED! Squad capacity upgraded to 5 operatives!"
        } else if matched_act >= 5 {
            "PINE POINT CAMPAIGN COMPLETE! Sector beacon online!"
        } else {
            "Pine Point Story Act cleared — next encrypted act unlocked!"
        };
        let now = now_unix_secs();
        self.ensure_story_directive(now);
        Some(note.to_string())
    }

    /// Check if player is physically at a directive's start location (`<= 120m`) and before its deadline.
    pub fn can_start_directive(&self, directive_id: &str, now_epoch: u64) -> Result<f64, String> {
        let d = self
            .directives
            .iter()
            .find(|x| x.id == directive_id)
            .ok_or_else(|| "Directive not found".to_string())?;
        if d.status != DirectiveStatus::Available {
            return Err(format!("Directive already {}", d.status.label()));
        }
        if now_epoch >= d.deadline_epoch {
            return Err("Directive deadline expired".to_string());
        }
        let dist = haversine_meters(self.current_gps, d.start_gps);
        if dist > MISSION_START_RADIUS_M {
            return Err(format!(
                "Move within {:.0}m of start point ({:.0}m away)",
                MISSION_START_RADIUS_M, dist
            ));
        }
        Ok(dist)
    }

    pub fn record_current_region(&mut self) -> Option<String> {
        let r = detect_region(self.current_gps);
        if !self.discovered_regions.iter().any(|x| x == r.country) {
            self.discovered_regions.push(r.country.to_string());
            self.resources.intel += 6;
            self.resources.regional_spec += 2;
            return Some(format!(
                "New Region: {}! Discovered {} (+6 Intel).",
                r.country, r.resource_name
            ));
        }
        None
    }

    pub fn scavenge_local(&mut self) -> String {
        let r = detect_region(self.current_gps);
        let at_new_country = self
            .home_base
            .map(|hb| detect_region(hb).country != r.country)
            .unwrap_or(false);
        let spec_gain = if at_new_country { 2 } else { 1 };
        self.resources.salvage += 8;
        self.resources.alloys += 2;
        self.resources.electronics += 2;
        self.resources.regional_spec += spec_gain;
        let _ = self.record_current_region();
        format!(
            "Scavenged +8 Salvage, +2 Alloys, +2 Tech, +{} {}",
            spec_gain, r.resource_name
        )
    }

    pub fn craft_explosive(&mut self) -> Result<String, String> {
        if self.resources.salvage < 8 || self.resources.electronics < 2 {
            return Err("Need 8 Salvage + 2 Tech for Explosive".to_string());
        }
        self.resources.salvage -= 8;
        self.resources.electronics -= 2;
        self.inventory.explosives += 1;
        Ok(format!(
            "Constructed Explosive charge (total: {})",
            self.inventory.explosives
        ))
    }

    pub fn craft_medkit(&mut self) -> Result<String, String> {
        if self.resources.salvage < 6 || self.resources.alloys < 2 {
            return Err("Need 6 Salvage + 2 Alloys for Medkit".to_string());
        }
        self.resources.salvage -= 6;
        self.resources.alloys -= 2;
        self.inventory.medkits += 1;
        Ok(format!(
            "Constructed Field Medkit (total: {})",
            self.inventory.medkits
        ))
    }

    pub fn craft_signal_booster(&mut self) -> Result<String, String> {
        if self.resources.electronics < 5 || self.resources.alloys < 3 {
            return Err("Need 5 Tech + 3 Alloys for Signal Booster".to_string());
        }
        self.resources.electronics -= 5;
        self.resources.alloys -= 3;
        self.inventory.signal_boosters += 1;
        Ok(format!(
            "Constructed Signal Booster (+25m Command Range! Total: {})",
            self.inventory.signal_boosters
        ))
    }

    pub fn recruit_regional_operative(&mut self) -> Result<String, String> {
        if self.resources.intel < 10 || self.resources.regional_spec < 1 {
            return Err("Need 10 Intel + 1 Regional Resource to recruit".to_string());
        }
        if self.operatives.len() >= 8 {
            return Err("Cell roster full (max 8 operatives)".to_string());
        }
        let reg = detect_region(self.current_gps);
        self.resources.intel -= 10;
        self.resources.regional_spec -= 1;

        let classes = [
            OperativeClass::Ranger,
            OperativeClass::Sniper,
            OperativeClass::Demolitions,
            OperativeClass::Medic,
        ];
        let seq = self.next_op_seq;
        self.next_op_seq += 1;
        let cls = classes[(seq as usize) % classes.len()];
        let callsign = format!("{}-{}", reg.operative_archetype, seq);
        let op = make_operative(
            seq,
            &callsign,
            cls,
            reg.country,
            reg.bonus_aim,
            reg.bonus_mobility,
        );
        let msg = format!(
            "Recruited {} ({}, {})",
            op.name,
            op.class.label(),
            op.origin_country
        );
        self.operatives.push(op);
        Ok(msg)
    }

    pub fn heal_roster_at_base(&mut self) {
        for op in &mut self.operatives {
            op.hp = op.max_hp;
        }
    }
}

pub fn get_data_dir() -> PathBuf {
    if let Ok(over) = env::var("PINEPOINT_DATA_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    if let Ok(xdg) = env::var("XDG_DATA_HOME") {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("pinepoint");
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join(".local").join("share").join("pinepoint")
}

pub fn save_file_path() -> PathBuf {
    get_data_dir().join("save.json")
}

/// Load the single Ironman save file if a cell has already been initialized.
pub fn load_existing_cell() -> Option<CellState> {
    let p = save_file_path();
    let s = fs::read_to_string(&p).ok()?;
    let mut cell: CellState = serde_json::from_str(&s).ok()?;
    if !cell.initialized && cell.home_base.is_none() {
        return None;
    }
    cell.initialized = true;
    cell.max_team_size = cell.max_team_size.max(INITIAL_TEAM_SIZE);
    Some(cell)
}

#[allow(dead_code)]
pub fn load_state() -> CellState {
    load_existing_cell().unwrap_or_default()
}

pub fn save_state(state: &CellState) -> std::io::Result<()> {
    let dir = get_data_dir();
    fs::create_dir_all(&dir)?;
    let path = dir.join("save.json");
    let tmp = dir.join(format!(".save.{}.tmp", std::process::id()));
    let json = serde_json::to_string_pretty(state)?;
    fs::write(&tmp, json)?;
    let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    fs::rename(&tmp, &path)?;
    Ok(())
}

/// Permanently erase the active Ironman cell save.
pub fn delete_save() -> std::io::Result<()> {
    match fs::remove_file(save_file_path()) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cell_creation_outposts_and_ironman_roundtrip() {
        let hb = GeoPoint {
            lat: 51.5074,
            lon: -0.1278,
        };
        let pool = generate_initial_recruit_pool(hb, 7);
        assert_eq!(pool.len(), 6);
        let recruits: Vec<Operative> = pool.into_iter().take(4).collect();
        let now = 1_760_000_000;

        let mut cell = CellState::create_new_cell("Alpha-Cell".to_string(), hb, recruits, now);
        assert!(cell.initialized);
        assert_eq!(cell.operatives.len(), 4);
        assert_eq!(cell.max_team_size, 4);
        assert_eq!(cell.directives.len(), 6);
        assert!(cell.directives[0].is_story);

        // Outpost too close (< 500m) must fail
        cell.current_gps = offset_point(hb, 150.0, 0.0);
        assert!(cell.establish_outpost("TooClose", now).is_err());

        // Outpost >= 500m away succeeds and deducts 12 salvage + 4 tech
        cell.current_gps = offset_point(hb, 0.0, 900.0);
        assert!(cell.establish_outpost("NorthRelay", now).is_ok());
        assert_eq!(cell.outposts.len(), 1);

        // Weekly normal directives <= 10km; long-range > 10km (plus Story Act)
        let normal_ok = cell
            .directives
            .iter()
            .filter(|d| !d.is_story && !d.is_long_range && d.distance_from_anchor_km <= 10.0)
            .count();
        let long_ok = cell
            .directives
            .iter()
            .filter(|d| d.is_long_range && d.distance_from_anchor_km > 10.0)
            .count();
        assert_eq!(normal_ok, 4);
        assert_eq!(long_ok, 1);

        // Distance gate blocks starting until within 120m
        let first_id = cell.directives[0].id.clone();
        let first_start = cell.directives[0].start_gps;
        cell.current_gps = hb;
        assert!(cell.can_start_directive(&first_id, now).is_err());
        cell.current_gps = offset_point(first_start, 30.0, 0.0);
        assert!(cell.can_start_directive(&first_id, now).is_ok());

        // Weekly rollover refreshes directives and expires past-deadline items
        let next_week = now + WEEK_SECS + 10;
        assert!(cell.refresh_weekly_directives(next_week));
        assert_eq!(cell.directives_week, next_week / WEEK_SECS);
    }
}
