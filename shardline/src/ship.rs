//! Customizable mobile Spaceship base: Hull types, Accommodation Bays, and Equipment Hardpoints.

use serde::{Deserialize, Serialize};

use crate::creatures::Rarity;
use crate::procgen::ResourceKind;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum ShipHull {
    ProspectorSkiff,
    AutomatonBarge,
    ValkyrieCorvette,
    NomadArk,
}

impl ShipHull {
    pub const ALL: [ShipHull; 4] = [
        ShipHull::ProspectorSkiff,
        ShipHull::AutomatonBarge,
        ShipHull::ValkyrieCorvette,
        ShipHull::NomadArk,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Self::ProspectorSkiff => "Prospector Skiff",
            Self::AutomatonBarge => "Automaton Barge",
            Self::ValkyrieCorvette => "Valkyrie Corvette",
            Self::NomadArk => "Nomad Ark",
        }
    }

    pub fn base_hp(self) -> i32 {
        match self {
            Self::ProspectorSkiff => 20,
            Self::AutomatonBarge => 26,
            Self::ValkyrieCorvette => 28,
            Self::NomadArk => 36,
        }
    }

    pub fn bay_slots(self) -> usize {
        match self {
            Self::ProspectorSkiff => 3,
            Self::AutomatonBarge => 5,
            Self::ValkyrieCorvette => 3,
            Self::NomadArk => 6,
        }
    }

    pub fn hardpoint_slots(self) -> usize {
        match self {
            Self::ProspectorSkiff => 2,
            Self::AutomatonBarge => 2,
            Self::ValkyrieCorvette => 4,
            Self::NomadArk => 4,
        }
    }

    pub fn base_cargo(self) -> u32 {
        match self {
            Self::ProspectorSkiff => 45,
            Self::AutomatonBarge => 100,
            Self::ValkyrieCorvette => 60,
            Self::NomadArk => 160,
        }
    }

    pub fn upgrade_cost(self) -> (i64, u32, u32) {
        // (credits, Ferrite, VoidShard)
        match self {
            Self::ProspectorSkiff => (0, 0, 0),
            Self::AutomatonBarge => (220, 6, 0),
            Self::ValkyrieCorvette => (260, 6, 1),
            Self::NomadArk => (520, 12, 2),
        }
    }

    pub fn summary(self) -> &'static str {
        match self {
            Self::ProspectorSkiff => "Nimble starter rig · 3 bays · 2 hardpoints · 45 cargo",
            Self::AutomatonBarge => "Heavy industrial hauler · 5 bays · 2 hardpoints · 100 cargo",
            Self::ValkyrieCorvette => "Tactical gunship · 3 bays · 4 hardpoints · 60 cargo",
            Self::NomadArk => "Mobile flagship base · 6 bays · 4 hardpoints · 160 cargo",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum AccommodationKind {
    AutomatonBerth,
    MutagenLab,
    HabitatDome,
    CargoHold,
    OreRefinery,
    SubspaceRelay,
}

impl AccommodationKind {
    pub const ALL: [AccommodationKind; 6] = [
        AccommodationKind::AutomatonBerth,
        AccommodationKind::MutagenLab,
        AccommodationKind::HabitatDome,
        AccommodationKind::CargoHold,
        AccommodationKind::OreRefinery,
        AccommodationKind::SubspaceRelay,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Self::AutomatonBerth => "Automaton Berth",
            Self::MutagenLab => "Mutagen Lab",
            Self::HabitatDome => "Habitat Dome",
            Self::CargoHold => "Cargo Hold",
            Self::OreRefinery => "Ore Refinery",
            Self::SubspaceRelay => "Subspace Relay",
        }
    }

    pub fn short(self) -> &'static str {
        match self {
            Self::AutomatonBerth => "AUTO",
            Self::MutagenLab => "MLAB",
            Self::HabitatDome => "DOME",
            Self::CargoHold => "HOLD",
            Self::OreRefinery => "REFN",
            Self::SubspaceRelay => "RLAY",
        }
    }

    pub fn effect_desc(self) -> &'static str {
        match self {
            Self::AutomatonBerth => "+2 Automatons & +Ferrite/Bio ticks per tier",
            Self::MutagenLab => "+3 passive XP/tick to active deck + ship evolutions",
            Self::HabitatDome => "+3 Commander Max HP & +3% route tolls per tier",
            Self::CargoHold => "+25 Cargo Capacity & +15% route toll payout/tier",
            Self::OreRefinery => "+1 Cryo-Salt/Aether Gas per tick at higher tiers",
            Self::SubspaceRelay => "+1 sector sync fanout & P2P order discovery",
        }
    }

    pub fn install_cost(self) -> (i64, ResourceKind, u32) {
        match self {
            Self::AutomatonBerth => (70, ResourceKind::Ferrite, 2),
            Self::MutagenLab => (95, ResourceKind::CryoSalt, 2),
            Self::HabitatDome => (85, ResourceKind::BioSpore, 2),
            Self::CargoHold => (65, ResourceKind::Ferrite, 2),
            Self::OreRefinery => (90, ResourceKind::AetherGas, 2),
            Self::SubspaceRelay => (110, ResourceKind::VoidShard, 1),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct AccommodationBay {
    pub kind: AccommodationKind,
    pub tier: u8,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum EquipmentKind {
    PulseLaser,
    AegisDeflector,
    WarpCoil,
    CaptureBeam,
    RailTurret,
    MiningLance,
}

impl EquipmentKind {
    pub const ALL: [EquipmentKind; 6] = [
        EquipmentKind::PulseLaser,
        EquipmentKind::AegisDeflector,
        EquipmentKind::WarpCoil,
        EquipmentKind::CaptureBeam,
        EquipmentKind::RailTurret,
        EquipmentKind::MiningLance,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Self::PulseLaser => "Pulse Laser",
            Self::AegisDeflector => "Aegis Deflector",
            Self::WarpCoil => "Warp Coil",
            Self::CaptureBeam => "Capture Beam",
            Self::RailTurret => "Rail Turret",
            Self::MiningLance => "Mining Lance",
        }
    }

    pub fn short(self) -> &'static str {
        match self {
            Self::PulseLaser => "LSR",
            Self::AegisDeflector => "SHD",
            Self::WarpCoil => "WRP",
            Self::CaptureBeam => "CAP",
            Self::RailTurret => "TRR",
            Self::MiningLance => "MNG",
        }
    }

    pub fn effect_desc(self) -> &'static str {
        match self {
            Self::PulseLaser => "+1/+1 to Overcharge hero power per power",
            Self::AegisDeflector => "+4 Commander Max HP per power",
            Self::WarpCoil => "+1 star-system jump range beyond lanes",
            Self::CaptureBeam => "+15% Rare/Epic wild capture upgrade chance",
            Self::RailTurret => "+1 ATK to your first unit summoned each battle",
            Self::MiningLance => "+1 extra native ore/resource per tick",
        }
    }

    pub fn craft_cost(self) -> (i64, ResourceKind, u32) {
        match self {
            Self::PulseLaser => (75, ResourceKind::AetherGas, 2),
            Self::AegisDeflector => (80, ResourceKind::CryoSalt, 2),
            Self::WarpCoil => (110, ResourceKind::VoidShard, 1),
            Self::CaptureBeam => (90, ResourceKind::BioSpore, 2),
            Self::RailTurret => (85, ResourceKind::Ferrite, 3),
            Self::MiningLance => (70, ResourceKind::Ferrite, 2),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EquipmentItem {
    pub uid: u64,
    pub name: String,
    pub kind: EquipmentKind,
    pub rarity: Rarity,
    pub power: i32,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Spaceship {
    pub name: String,
    pub hull: ShipHull,
    pub bays: Vec<Option<AccommodationBay>>,
    pub hardpoints: Vec<Option<EquipmentItem>>,
}

impl Default for Spaceship {
    fn default() -> Self {
        Self::new_starter()
    }
}

impl Spaceship {
    pub fn new_starter() -> Self {
        let mut bays = vec![None; ShipHull::ProspectorSkiff.bay_slots()];
        bays[0] = Some(AccommodationBay {
            kind: AccommodationKind::AutomatonBerth,
            tier: 1,
        });
        bays[1] = Some(AccommodationBay {
            kind: AccommodationKind::CargoHold,
            tier: 1,
        });

        let mut hardpoints = vec![None; ShipHull::ProspectorSkiff.hardpoint_slots()];
        hardpoints[0] = Some(EquipmentItem {
            uid: 10,
            name: "Mk-I Pulse Laser".to_string(),
            kind: EquipmentKind::PulseLaser,
            rarity: Rarity::Common,
            power: 1,
        });

        Self {
            name: "ISS Pioneer".to_string(),
            hull: ShipHull::ProspectorSkiff,
            bays,
            hardpoints,
        }
    }

    pub fn bay_tier_sum(&self, kind: AccommodationKind) -> u32 {
        self.bays
            .iter()
            .flatten()
            .filter(|b| b.kind == kind)
            .map(|b| b.tier as u32)
            .sum()
    }

    pub fn equip_power_sum(&self, kind: EquipmentKind) -> i32 {
        self.hardpoints
            .iter()
            .flatten()
            .filter(|e| e.kind == kind)
            .map(|e| e.power)
            .sum()
    }

    pub fn commander_max_hp(&self) -> i32 {
        let dome = (self.bay_tier_sum(AccommodationKind::HabitatDome) as i32) * 3;
        let shield = self.equip_power_sum(EquipmentKind::AegisDeflector) * 4;
        self.hull.base_hp() + dome + shield
    }

    pub fn cargo_capacity(&self) -> u32 {
        self.hull.base_cargo() + self.bay_tier_sum(AccommodationKind::CargoHold) * 25
    }

    pub fn hero_power_bonus(&self) -> i32 {
        self.equip_power_sum(EquipmentKind::PulseLaser)
    }

    pub fn first_summon_buff(&self) -> i32 {
        self.equip_power_sum(EquipmentKind::RailTurret)
    }

    pub fn capture_rarity_bonus(&self) -> u32 {
        self.equip_power_sum(EquipmentKind::CaptureBeam).max(0) as u32
    }

    pub fn warp_range(&self) -> usize {
        1 + (self.equip_power_sum(EquipmentKind::WarpCoil).max(0) as usize)
    }

    pub fn mining_lance_bonus(&self) -> u32 {
        self.equip_power_sum(EquipmentKind::MiningLance).max(0) as u32
    }

    pub fn route_toll_multiplier_pct(&self) -> i64 {
        100 + (self.bay_tier_sum(AccommodationKind::CargoHold) as i64) * 15
            + (self.bay_tier_sum(AccommodationKind::HabitatDome) as i64) * 5
    }

    pub fn automaton_count(&self) -> u32 {
        2 + self.bay_tier_sum(AccommodationKind::AutomatonBerth) * 2
    }

    pub fn passive_xp_per_tick(&self) -> u32 {
        self.bay_tier_sum(AccommodationKind::MutagenLab) * 3
    }

    pub fn has_mutagen_lab(&self) -> bool {
        self.bay_tier_sum(AccommodationKind::MutagenLab) > 0
    }

    pub fn resize_for_hull(&mut self, new_hull: ShipHull) {
        self.hull = new_hull;
        self.bays.resize(new_hull.bay_slots(), None);
        self.hardpoints.resize(new_hull.hardpoint_slots(), None);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ship_bays_and_hardpoints_compute_bonuses() {
        let mut s = Spaceship::new_starter();
        assert_eq!(s.commander_max_hp(), 20);
        assert_eq!(s.cargo_capacity(), 70); // 45 + 25
        assert_eq!(s.hero_power_bonus(), 1);

        s.resize_for_hull(ShipHull::AutomatonBarge);
        assert_eq!(s.bays.len(), 5);
        s.bays[2] = Some(AccommodationBay {
            kind: AccommodationKind::HabitatDome,
            tier: 2,
        });
        s.hardpoints[1] = Some(EquipmentItem {
            uid: 11,
            name: "Cryo Deflector".to_string(),
            kind: EquipmentKind::AegisDeflector,
            rarity: Rarity::Rare,
            power: 2,
        });
        // 26 hull + 6 dome + 8 deflector = 40
        assert_eq!(s.commander_max_hp(), 40);
    }
}
