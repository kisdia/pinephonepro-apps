//! Deterministic galaxy sector, planet, and 8x6 tilemap generation + DF-style lore.

use serde::{Deserialize, Serialize};

use crate::rng::SplitMix64;

pub const GENESIS_SEED: u64 = 0x5348_4152_444C_494E; // "SHARDLIN"
pub const GRID_W: u8 = 8;
pub const GRID_H: u8 = 6;

const PREFIXES: &[&str] = &[
    "Kael", "Vex", "Nyr", "Orr", "Tal", "Syr", "Dra", "Zyn", "Cor", "Bel", "Vor", "Hel",
    "Arx", "Mor", "Kry", "Thal",
];
const SUFFIXES: &[&str] = &[
    "ion", "ara", "os", "um", "is", "en", "or", "ax", "heim", "vault", "spire", "drift",
    "reach", "holm", "gate", "mark",
];
const FALLEN_FACTIONS: &[&str] = &[
    "Glass Guild of Oren",
    "Cinder Architects",
    "Sunken Choir",
    "Iron Lattice Cartel",
    "Cryo-Sovereigns",
    "Gilded Carapace",
];
const RUIN_RELICS: &[&str] = &[
    "Dormant Monolith",
    "Shattered Vault",
    "Sub-Crust Foundry",
    "Clockwork Obelisk",
    "Muted Beacon",
    "Basalt Archive",
];

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub enum SecurityZone {
    HighSec,
    LowSec,
    NullSec,
}

impl SecurityZone {
    pub fn label(self) -> &'static str {
        match self {
            Self::HighSec => "HIGH-SEC",
            Self::LowSec => "LOW-SEC",
            Self::NullSec => "NULL-SEC",
        }
    }

    pub fn short(self) -> &'static str {
        match self {
            Self::HighSec => "HI",
            Self::LowSec => "LO",
            Self::NullSec => "NULL",
        }
    }

    pub fn rgb(self) -> [u8; 3] {
        match self {
            Self::HighSec => [74, 222, 128],
            Self::LowSec => [250, 204, 21],
            Self::NullSec => [248, 113, 113],
        }
    }

    pub fn reward_mult(self) -> i64 {
        match self {
            Self::HighSec => 1,
            Self::LowSec => 2,
            Self::NullSec => 3,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub enum Biome {
    Crystal,
    Volcanic,
    Cryo,
    Verdant,
    Void,
    Toxic,
}

impl Biome {
    pub const ALL: [Biome; 6] = [
        Biome::Crystal,
        Biome::Volcanic,
        Biome::Cryo,
        Biome::Verdant,
        Biome::Void,
        Biome::Toxic,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Self::Crystal => "Crystal",
            Self::Volcanic => "Volcanic",
            Self::Cryo => "Cryo",
            Self::Verdant => "Verdant",
            Self::Void => "Void",
            Self::Toxic => "Toxic",
        }
    }

    pub fn rgb(self) -> [u8; 3] {
        match self {
            Self::Crystal => [56, 189, 248],
            Self::Volcanic => [239, 108, 66],
            Self::Cryo => [147, 197, 253],
            Self::Verdant => [74, 200, 120],
            Self::Void => [167, 139, 250],
            Self::Toxic => [163, 230, 53],
        }
    }

    pub fn native_resource(self) -> ResourceKind {
        match self {
            Self::Crystal => ResourceKind::Ferrite,
            Self::Volcanic => ResourceKind::Ferrite,
            Self::Cryo => ResourceKind::CryoSalt,
            Self::Verdant => ResourceKind::BioSpore,
            Self::Void => ResourceKind::VoidShard,
            Self::Toxic => ResourceKind::AetherGas,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub enum ResourceKind {
    Ferrite,
    CryoSalt,
    AetherGas,
    BioSpore,
    VoidShard,
}

impl ResourceKind {
    pub const ALL: [ResourceKind; 5] = [
        ResourceKind::Ferrite,
        ResourceKind::CryoSalt,
        ResourceKind::AetherGas,
        ResourceKind::BioSpore,
        ResourceKind::VoidShard,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Self::Ferrite => "Ferrite Ore",
            Self::CryoSalt => "Cryo-Salt",
            Self::AetherGas => "Aether Gas",
            Self::BioSpore => "Bio-Spore",
            Self::VoidShard => "Void Shard",
        }
    }

    pub fn short(self) -> &'static str {
        match self {
            Self::Ferrite => "FE",
            Self::CryoSalt => "CR",
            Self::AetherGas => "AE",
            Self::BioSpore => "BI",
            Self::VoidShard => "VS",
        }
    }

    pub fn base_price(self) -> i64 {
        match self {
            Self::Ferrite => 14,
            Self::CryoSalt => 22,
            Self::AetherGas => 28,
            Self::BioSpore => 24,
            Self::VoidShard => 55,
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct PlanetTile {
    pub x: u8,
    pub y: u8,
    pub biome: Biome,
    pub resource: Option<ResourceKind>,
    pub richness: u8,
    pub has_ruin: bool,
    pub ruin_cleared: bool,
    pub ruin_name: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Planet {
    pub id: u64,
    pub name: String,
    pub biome: Biome,
    pub orbit_index: u8,
    pub tiles: Vec<PlanetTile>,
    pub lore: String,
    pub discoverer: Option<String>,
    pub terraformed_from: Option<Biome>,
}

impl Planet {
    pub fn tile(&self, x: u8, y: u8) -> Option<&PlanetTile> {
        if x >= GRID_W || y >= GRID_H {
            return None;
        }
        self.tiles.get((y as usize) * (GRID_W as usize) + (x as usize))
    }

    pub fn tile_mut(&mut self, x: u8, y: u8) -> Option<&mut PlanetTile> {
        if x >= GRID_W || y >= GRID_H {
            return None;
        }
        self.tiles
            .get_mut((y as usize) * (GRID_W as usize) + (x as usize))
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct StarSystem {
    pub id: u64,
    pub sector: (i32, i32),
    pub x: f32,
    pub y: f32,
    pub name: String,
    pub zone: SecurityZone,
    pub star_color: [u8; 3],
    pub neighbors: Vec<usize>,
    pub planets: Vec<Planet>,
    pub ancient_lore: String,
    pub discovered: bool,
}

fn gen_name(rng: &mut SplitMix64, numeral: bool) -> String {
    let p = PREFIXES[rng.gen_range(0, PREFIXES.len() as u64) as usize];
    let s = SUFFIXES[rng.gen_range(0, SUFFIXES.len() as u64) as usize];
    if numeral {
        let code = rng.gen_range(1, 99);
        format!("{p}{s}-{code}")
    } else {
        format!("{p}{s}")
    }
}

pub fn sector_key(sx: i32, sy: i32) -> String {
    format!("{sx}:{sy}")
}

pub fn generate_sector(sx: i32, sy: i32) -> Vec<StarSystem> {
    let mut rng = SplitMix64::from_coords(GENESIS_SEED, sx as i64, sy as i64, 0x51C7_0001);
    let count = 12usize;
    let is_origin_sector = sx == 0 && sy == 0;

    let mut positions: Vec<(f32, f32)> = Vec::with_capacity(count);
    for i in 0..count {
        // Place systems in well-separated grid cells with jitter so taps stay easy on 360px
        let col = (i % 4) as f32;
        let row = (i / 4) as f32;
        let jx = (rng.gen_range(15, 85) as f32) / 100.0;
        let jy = (rng.gen_range(15, 85) as f32) / 100.0;
        let x = 0.08 + ((col + jx) / 4.0) * 0.84;
        let y = 0.10 + ((row + jy) / 3.0) * 0.80;
        positions.push((x, y));
    }

    let mut systems = Vec::with_capacity(count);
    for i in 0..count {
        let id = rng.next_u64();
        let name = if is_origin_sector && i == 0 {
            "Aegis Prime".to_string()
        } else {
            gen_name(&mut rng, i % 3 == 0)
        };

        let zone = if is_origin_sector {
            match i {
                0 | 1 | 4 | 5 => SecurityZone::HighSec,
                2 | 6 | 8 | 9 => SecurityZone::LowSec,
                _ => SecurityZone::NullSec,
            }
        } else {
            let roll = rng.gen_range(0, 100);
            if roll < 25 {
                SecurityZone::HighSec
            } else if roll < 65 {
                SecurityZone::LowSec
            } else {
                SecurityZone::NullSec
            }
        };

        let star_color = match zone {
            SecurityZone::HighSec => [125, 211, 252],
            SecurityZone::LowSec => [253, 224, 71],
            SecurityZone::NullSec => [252, 165, 165],
        };

        let faction = FALLEN_FACTIONS[rng.gen_range(0, FALLEN_FACTIONS.len() as u64) as usize];
        let year = rng.gen_range(180, 940);
        let ancient_lore = format!(
            "Year {year}: The {faction} raised an orbital relay above {name} before an anomalous Shardstorm fractured the outer ring."
        );

        let planet_count = rng.gen_range(2, 4) as usize;
        let mut planets = Vec::with_capacity(planet_count);
        for p_idx in 0..planet_count {
            let mut prng = rng.fork((p_idx as u64) ^ 0xA11C_E000);
            let biome = if is_origin_sector && i == 0 && p_idx == 0 {
                Biome::Crystal
            } else {
                Biome::ALL[prng.gen_range(0, Biome::ALL.len() as u64) as usize]
            };
            let roman = match p_idx {
                0 => "I",
                1 => "II",
                2 => "III",
                _ => "IV",
            };
            let pname = format!("{name} {roman}");
            let mut tiles = Vec::with_capacity((GRID_W as usize) * (GRID_H as usize));
            let mut ruin_placed = false;
            for ty in 0..GRID_H {
                for tx in 0..GRID_W {
                    let tile_biome = if prng.chance(4, 5) {
                        biome
                    } else {
                        Biome::ALL[prng.gen_range(0, Biome::ALL.len() as u64) as usize]
                    };
                    let resource = if prng.chance(2, 5) {
                        if prng.chance(3, 5) {
                            Some(tile_biome.native_resource())
                        } else {
                            Some(ResourceKind::ALL[prng.gen_range(0, ResourceKind::ALL.len() as u64) as usize])
                        }
                    } else {
                        None
                    };
                    let richness = if resource.is_some() {
                        prng.gen_range(1, 5) as u8
                    } else {
                        0
                    };
                    let has_ruin = (!ruin_placed && tx == 5 && ty == 3)
                        || (prng.chance(1, 22) && resource.is_none());
                    let ruin_name = if has_ruin {
                        ruin_placed = true;
                        Some(RUIN_RELICS[prng.gen_range(0, RUIN_RELICS.len() as u64) as usize].to_string())
                    } else {
                        None
                    };
                    tiles.push(PlanetTile {
                        x: tx,
                        y: ty,
                        biome: tile_biome,
                        resource,
                        richness,
                        has_ruin,
                        ruin_cleared: false,
                        ruin_name,
                    });
                }
            }
            let relic = RUIN_RELICS[prng.gen_range(0, RUIN_RELICS.len() as u64) as usize];
            let plore = format!(
                "{pname} preserves a {relic} from the {faction} era under {} strata.",
                biome.label()
            );
            planets.push(Planet {
                id: prng.next_u64(),
                name: pname,
                biome,
                orbit_index: p_idx as u8,
                tiles,
                lore: plore,
                discoverer: if is_origin_sector && i == 0 && p_idx == 0 {
                    Some("Pioneer-0".to_string())
                } else {
                    None
                },
                terraformed_from: None,
            });
        }

        systems.push(StarSystem {
            id,
            sector: (sx, sy),
            x: positions[i].0,
            y: positions[i].1,
            name,
            zone,
            star_color,
            neighbors: Vec::new(),
            planets,
            ancient_lore,
            discovered: is_origin_sector && i == 0,
        });
    }

    // Build deterministic connected jump-lane graph (4x3 grid links + 2 cross-links)
    for i in 0..count {
        let mut links = Vec::new();
        let col = i % 4;
        let row = i / 4;
        if col + 1 < 4 {
            links.push(i + 1);
        }
        if col > 0 {
            links.push(i - 1);
        }
        if row + 1 < 3 {
            links.push(i + 4);
        }
        if row > 0 {
            links.push(i - 4);
        }
        // Deterministic diagonal jump bridge
        if i == 0 && !links.contains(&5) {
            links.push(5);
        } else if i == 5 && !links.contains(&0) {
            links.push(0);
        } else if i == 6 && !links.contains(&9) {
            links.push(9);
        } else if i == 9 && !links.contains(&6) {
            links.push(6);
        }
        systems[i].neighbors = links;
    }

    systems
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sector_generation_is_deterministic_and_connected() {
        let s1 = generate_sector(0, 0);
        let s2 = generate_sector(0, 0);
        assert_eq!(s1.len(), 12);
        assert_eq!(s1[0].name, "Aegis Prime");
        assert_eq!(s1[0].id, s2[0].id);
        assert_eq!(s1[0].planets.len(), s2[0].planets.len());
        assert!(!s1[0].neighbors.is_empty());
        assert_eq!(s1[0].planets[0].tiles.len(), (GRID_W as usize) * (GRID_H as usize));

        let outer = generate_sector(2, -1);
        assert_ne!(outer[0].id, s1[0].id);
    }
}
