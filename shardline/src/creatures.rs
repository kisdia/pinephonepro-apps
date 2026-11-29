//! Collectible, procedural, and contextually evolving creatures with rarity tiers.

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::procgen::{Biome, GENESIS_SEED, ResourceKind, SecurityZone};
use crate::rng::SplitMix64;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub enum Rarity {
    Common,
    Uncommon,
    Rare,
    Epic,
    Mythic,
    Genesis,
}

impl Rarity {
    pub fn label(self) -> &'static str {
        match self {
            Self::Common => "Common",
            Self::Uncommon => "Uncommon",
            Self::Rare => "Rare",
            Self::Epic => "Epic",
            Self::Mythic => "Mythic",
            Self::Genesis => "Genesis 1/1",
        }
    }

    pub fn rgb(self) -> [u8; 3] {
        match self {
            Self::Common => [156, 163, 175],
            Self::Uncommon => [74, 222, 128],
            Self::Rare => [96, 165, 250],
            Self::Epic => [192, 132, 252],
            Self::Mythic => [251, 146, 60],
            Self::Genesis => [250, 204, 21],
        }
    }

    pub fn next(self) -> Self {
        match self {
            Self::Common => Self::Uncommon,
            Self::Uncommon => Self::Rare,
            Self::Rare => Self::Epic,
            Self::Epic => Self::Mythic,
            Self::Mythic => Self::Genesis,
            Self::Genesis => Self::Genesis,
        }
    }

    pub fn stat_bonus(self) -> i32 {
        match self {
            Self::Common => 0,
            Self::Uncommon => 1,
            Self::Rare => 1,
            Self::Epic => 2,
            Self::Mythic => 3,
            Self::Genesis => 4,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum Keyword {
    Guard,  // Enemies must hit Guard creatures first
    Swift,  // Attacks immediately on summon
    Shield, // Absorbs first instance of damage
    Drain,  // Heals commander for damage dealt
    Venom,  // Destroys any undamaged/shieldless target touched
    Rally,  // Gives friendly board units +1 ATK on summon
}

impl Keyword {
    pub fn short(self) -> &'static str {
        match self {
            Self::Guard => "GRD",
            Self::Swift => "SWF",
            Self::Shield => "SHD",
            Self::Drain => "DRN",
            Self::Venom => "VNM",
            Self::Rally => "RLY",
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::Guard => "Guard",
            Self::Swift => "Swift",
            Self::Shield => "Shield",
            Self::Drain => "Drain",
            Self::Venom => "Venom",
            Self::Rally => "Rally",
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Archetype {
    pub name: &'static str,
    pub biome: Biome,
    pub cost: u8,
    pub attack: i32,
    pub health: i32,
    pub keyword: Option<Keyword>,
}

/// 30 procedural creature templates (5 per biome, balanced along a 1..6 energy curve).
pub const ARCHETYPES: &[Archetype] = &[
    // Crystal (5)
    Archetype { name: "Prism Mite", biome: Biome::Crystal, cost: 1, attack: 1, health: 3, keyword: Some(Keyword::Shield) },
    Archetype { name: "Quartz Bastion", biome: Biome::Crystal, cost: 2, attack: 2, health: 4, keyword: Some(Keyword::Guard) },
    Archetype { name: "Facet Lancer", biome: Biome::Crystal, cost: 3, attack: 4, health: 2, keyword: Some(Keyword::Swift) },
    Archetype { name: "Refract Hound", biome: Biome::Crystal, cost: 4, attack: 4, health: 4, keyword: Some(Keyword::Shield) },
    Archetype { name: "Aegis Colossus", biome: Biome::Crystal, cost: 6, attack: 5, health: 8, keyword: Some(Keyword::Guard) },
    // Volcanic (5)
    Archetype { name: "Slag Imp", biome: Biome::Volcanic, cost: 1, attack: 2, health: 1, keyword: Some(Keyword::Swift) },
    Archetype { name: "Cinder Beetle", biome: Biome::Volcanic, cost: 2, attack: 3, health: 2, keyword: Some(Keyword::Rally) },
    Archetype { name: "Pyre Drake", biome: Biome::Volcanic, cost: 3, attack: 4, health: 3, keyword: None },
    Archetype { name: "Basalt Golem", biome: Biome::Volcanic, cost: 5, attack: 4, health: 6, keyword: Some(Keyword::Guard) },
    Archetype { name: "Caldera Wyrm", biome: Biome::Volcanic, cost: 6, attack: 7, health: 5, keyword: Some(Keyword::Swift) },
    // Cryo (5)
    Archetype { name: "Rime Hare", biome: Biome::Cryo, cost: 1, attack: 1, health: 2, keyword: Some(Keyword::Swift) },
    Archetype { name: "Glacier Crab", biome: Biome::Cryo, cost: 2, attack: 1, health: 5, keyword: Some(Keyword::Guard) },
    Archetype { name: "Frostcap", biome: Biome::Cryo, cost: 3, attack: 3, health: 4, keyword: Some(Keyword::Shield) },
    Archetype { name: "Permafrost Stalker", biome: Biome::Cryo, cost: 4, attack: 4, health: 5, keyword: None },
    Archetype { name: "Boreal Titan", biome: Biome::Cryo, cost: 6, attack: 5, health: 7, keyword: Some(Keyword::Shield) },
    // Verdant (5)
    Archetype { name: "Sporeling", biome: Biome::Verdant, cost: 1, attack: 1, health: 2, keyword: Some(Keyword::Rally) },
    Archetype { name: "Thorn Lynx", biome: Biome::Verdant, cost: 2, attack: 3, health: 2, keyword: Some(Keyword::Swift) },
    Archetype { name: "Canopy Leech", biome: Biome::Verdant, cost: 3, attack: 2, health: 4, keyword: Some(Keyword::Drain) },
    Archetype { name: "Moss Hydra", biome: Biome::Verdant, cost: 4, attack: 4, health: 5, keyword: Some(Keyword::Drain) },
    Archetype { name: "Elder Treant", biome: Biome::Verdant, cost: 5, attack: 3, health: 8, keyword: Some(Keyword::Guard) },
    // Void (5)
    Archetype { name: "Null Wisp", biome: Biome::Void, cost: 1, attack: 2, health: 1, keyword: Some(Keyword::Drain) },
    Archetype { name: "Rift Viper", biome: Biome::Void, cost: 2, attack: 1, health: 2, keyword: Some(Keyword::Venom) },
    Archetype { name: "Phase Mantis", biome: Biome::Void, cost: 3, attack: 3, health: 3, keyword: Some(Keyword::Swift) },
    Archetype { name: "Umbral Leech", biome: Biome::Void, cost: 4, attack: 4, health: 4, keyword: Some(Keyword::Drain) },
    Archetype { name: "Singularity Archon", biome: Biome::Void, cost: 6, attack: 6, health: 6, keyword: Some(Keyword::Shield) },
    // Toxic (5)
    Archetype { name: "Acid Tick", biome: Biome::Toxic, cost: 1, attack: 1, health: 1, keyword: Some(Keyword::Venom) },
    Archetype { name: "Blight Toad", biome: Biome::Toxic, cost: 2, attack: 2, health: 3, keyword: Some(Keyword::Venom) },
    Archetype { name: "Fume Herald", biome: Biome::Toxic, cost: 3, attack: 2, health: 4, keyword: Some(Keyword::Rally) },
    Archetype { name: "Sludge Horror", biome: Biome::Toxic, cost: 4, attack: 3, health: 6, keyword: Some(Keyword::Guard) },
    Archetype { name: "Plague Leviathan", biome: Biome::Toxic, cost: 5, attack: 5, health: 5, keyword: Some(Keyword::Drain) },
];

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct CreatureCard {
    pub uid: u64,
    pub lineage_id: String,
    pub name: String,
    pub archetype_idx: usize,
    pub biome: Biome,
    pub rarity: Rarity,
    pub cost: u8,
    pub attack: i32,
    pub health: i32,
    pub keywords: Vec<Keyword>,
    pub xp: u32,
    pub stage: u8,
    pub glyph_seed: u64,
    pub birth_coords: String,
    pub battles_won: u32,
    pub scars: Vec<String>,
}

impl CreatureCard {
    pub fn xp_to_evolve(&self) -> u32 {
        30 * (self.stage as u32)
    }

    pub fn can_evolve(&self) -> bool {
        self.stage < 4 && self.xp >= self.xp_to_evolve()
    }
}

pub fn compute_lineage_id(seed: u64, archetype_idx: usize, coords: &str, uid: u64) -> String {
    let mut hasher = Sha256::new();
    hasher.update(GENESIS_SEED.to_le_bytes());
    hasher.update(seed.to_le_bytes());
    hasher.update((archetype_idx as u64).to_le_bytes());
    hasher.update(coords.as_bytes());
    hasher.update(uid.to_le_bytes());
    let digest = hasher.finalize();
    let mut hex = String::with_capacity(16);
    for b in &digest[..8] {
        hex.push_str(&format!("{b:02x}"));
    }
    hex
}

fn archetype_indices_for_biome(biome: Biome) -> Vec<usize> {
    ARCHETYPES
        .iter()
        .enumerate()
        .filter(|(_, a)| a.biome == biome)
        .map(|(i, _)| i)
        .collect()
}

pub fn make_card_from_archetype(
    archetype_idx: usize,
    rarity: Rarity,
    coords: &str,
    uid: u64,
    seed: u64,
) -> CreatureCard {
    let arch = ARCHETYPES[archetype_idx % ARCHETYPES.len()];
    let bonus = rarity.stat_bonus();
    let mut keywords = Vec::new();
    if let Some(kw) = arch.keyword {
        keywords.push(kw);
    }
    CreatureCard {
        uid,
        lineage_id: compute_lineage_id(seed, archetype_idx, coords, uid),
        name: arch.name.to_string(),
        archetype_idx,
        biome: arch.biome,
        rarity,
        cost: arch.cost,
        attack: arch.attack + (bonus / 2),
        health: arch.health + bonus,
        keywords,
        xp: 0,
        stage: 1,
        glyph_seed: seed ^ ((archetype_idx as u64).wrapping_mul(0x9E37_79B9)),
        birth_coords: coords.to_string(),
        battles_won: 0,
        scars: Vec::new(),
    }
}

pub fn spawn_wild_creature(
    seed: u64,
    biome: Biome,
    zone: SecurityZone,
    coords: &str,
    uid: u64,
) -> CreatureCard {
    let mut rng = SplitMix64::new(seed ^ uid);
    let pool = archetype_indices_for_biome(biome);
    let arch_idx = pool[rng.gen_range(0, pool.len() as u64) as usize];
    let roll = rng.gen_range(0, 100);
    let rarity = match zone {
        SecurityZone::HighSec => {
            if roll < 70 { Rarity::Common } else if roll < 95 { Rarity::Uncommon } else { Rarity::Rare }
        }
        SecurityZone::LowSec => {
            if roll < 45 { Rarity::Common } else if roll < 80 { Rarity::Uncommon } else if roll < 96 { Rarity::Rare } else { Rarity::Epic }
        }
        SecurityZone::NullSec => {
            if roll < 20 { Rarity::Uncommon } else if roll < 60 { Rarity::Rare } else if roll < 88 { Rarity::Epic } else if roll < 98 { Rarity::Mythic } else { Rarity::Genesis }
        }
    };
    make_card_from_archetype(arch_idx, rarity, coords, uid, seed)
}

pub fn starter_collection() -> Vec<CreatureCard> {
    let picks: &[(usize, Rarity)] = &[
        (0, Rarity::Common),   // Prism Mite (1, Shield)
        (5, Rarity::Common),   // Slag Imp (1, Swift)
        (15, Rarity::Uncommon),// Sporeling (1, Rally)
        (1, Rarity::Common),   // Quartz Bastion (2, Guard)
        (6, Rarity::Common),   // Cinder Beetle (2, Rally)
        (21, Rarity::Uncommon),// Rift Viper (2, Venom)
        (12, Rarity::Rare),    // Frostcap (3, Shield)
        (17, Rarity::Common),  // Canopy Leech (3, Drain)
        (3, Rarity::Uncommon), // Refract Hound (4, Shield)
        (19, Rarity::Rare),    // Elder Treant (5, Guard)
    ];
    picks
        .iter()
        .enumerate()
        .map(|(i, (idx, rar))| {
            let uid = 100 + (i as u64);
            make_card_from_archetype(*idx, *rar, "0:0/Aegis Prime", uid, GENESIS_SEED ^ uid)
        })
        .collect()
}

pub fn evolve_creature(
    card: &mut CreatureCard,
    catalyst: ResourceKind,
    location_name: &str,
) -> Result<String, String> {
    if !card.can_evolve() {
        return Err(format!(
            "{} needs {}/{} XP to evolve (stage {}).",
            card.name,
            card.xp,
            card.xp_to_evolve(),
            card.stage
        ));
    }

    let req = card.xp_to_evolve();
    card.xp = card.xp.saturating_sub(req);
    card.stage += 1;
    let prev_name = card.name.clone();

    let (prefix, d_atk, d_hp, kw_gain, cost_delta, extra_rar) = match catalyst {
        ResourceKind::Ferrite => ("Ironclad", 2, 3, Keyword::Guard, 0i8, false),
        ResourceKind::CryoSalt => ("Glacial", 1, 3, Keyword::Shield, 0, false),
        ResourceKind::AetherGas => ("Tempest", 2, 1, Keyword::Swift, -1, false),
        ResourceKind::BioSpore => ("Siphoning", 1, 3, Keyword::Drain, 0, false),
        ResourceKind::VoidShard => ("Voidforged", 3, 2, Keyword::Venom, 0, true),
    };

    card.attack += d_atk;
    card.health += d_hp;
    if cost_delta < 0 && card.cost > 1 {
        card.cost -= 1;
    }
    if !card.keywords.contains(&kw_gain) {
        card.keywords.push(kw_gain);
    } else if catalyst == ResourceKind::BioSpore && !card.keywords.contains(&Keyword::Rally) {
        card.keywords.push(Keyword::Rally);
    }

    card.rarity = card.rarity.next();
    if extra_rar && card.rarity < Rarity::Mythic {
        card.rarity = card.rarity.next();
    }

    let base_arch = ARCHETYPES[card.archetype_idx % ARCHETYPES.len()].name;
    card.name = format!("{prefix} {base_arch}");
    card.glyph_seed = card.glyph_seed.rotate_left(7) ^ ((catalyst as u64 + 1) * 0x517C_C1B7);

    let note = format!(
        "Stage {}: evolved from {} using {} at {}",
        card.stage,
        prev_name,
        catalyst.label(),
        location_name
    );
    card.scars.push(note.clone());
    Ok(note)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn contextual_evolution_branches_cleanly() {
        let mut a = starter_collection()[0].clone(); // Common Prism Mite
        let mut b = a.clone();
        a.xp = 30;
        b.xp = 30;

        evolve_creature(&mut a, ResourceKind::VoidShard, "Aegis I").unwrap();
        evolve_creature(&mut b, ResourceKind::Ferrite, "Aegis I").unwrap();

        assert_ne!(a.name, b.name);
        assert!(a.keywords.contains(&Keyword::Venom));
        assert!(b.keywords.contains(&Keyword::Guard));
        assert_eq!(a.rarity, Rarity::Rare); // VoidShard jumps two tiers
        assert_eq!(b.rarity, Rarity::Uncommon);
        assert_eq!(a.stage, 2);
        assert_eq!(a.scars.len(), 1);
    }
}
