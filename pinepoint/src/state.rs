//! Persistent Resistance Cell campaign state: Home Base, resources, workshop crafting, and regional operatives.

use crate::geo::{detect_region, GeoPoint};
use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;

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
#[serde(default)]
pub struct CellState {
    pub cell_name: String,
    pub home_base: Option<GeoPoint>,
    pub current_gps: GeoPoint,
    pub resources: Resources,
    pub inventory: Inventory,
    pub operatives: Vec<Operative>,
    pub discovered_regions: Vec<String>,
    pub missions_won: u32,
    pub missions_failed: u32,
    pub missions_escaped: u32,
    pub next_op_seq: u32,
}

impl Default for CellState {
    fn default() -> Self {
        let gps = GeoPoint::default();
        let region = detect_region(gps);
        Self {
            cell_name: "Vanguard-01".to_string(),
            home_base: None,
            current_gps: gps,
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
            ],
            discovered_regions: vec![region.country.to_string()],
            missions_won: 0,
            missions_failed: 0,
            missions_escaped: 0,
            next_op_seq: 4,
        }
    }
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
    Operative {
        id: format!("op_{seq}"),
        name: name.to_string(),
        class,
        origin_country: country.to_string(),
        hp: max_hp,
        max_hp,
        aim: (aim + bonus_aim).clamp(55, 95),
        mobility: 3 + bonus_mob.clamp(0, 2),
        xp: 0,
        rank: 1,
    }
}

impl CellState {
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

    pub fn set_home_base(&mut self) {
        self.home_base = Some(self.current_gps);
        self.record_current_region();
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

pub fn load_state() -> CellState {
    let p = get_data_dir().join("save.json");
    fs::read_to_string(&p)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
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
