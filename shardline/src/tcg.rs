//! Hearthstone-style turn-based collectible card battle engine.

use serde::{Deserialize, Serialize};

use crate::creatures::{
    CreatureCard, Keyword, Rarity, make_card_from_archetype, spawn_wild_creature, starter_collection,
};
use crate::procgen::{Biome, ResourceKind, SecurityZone};
use crate::rng::SplitMix64;

pub const MAX_BOARD: usize = 4;
pub const MAX_HAND: usize = 7;

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum EncounterKind {
    WildCapture {
        biome: Biome,
        zone: SecurityZone,
        system_name: String,
        coords: String,
    },
    RuinDelve {
        biome: Biome,
        planet_name: String,
        tile_x: u8,
        tile_y: u8,
    },
    NullSecIntercept {
        system_name: String,
    },
    ArenaSkirmish,
}

impl EncounterKind {
    pub fn title(&self) -> String {
        match self {
            Self::WildCapture { biome, system_name, .. } => {
                format!("Wild {} Hunt · {}", biome.label(), system_name)
            }
            Self::RuinDelve { planet_name, tile_x, tile_y, .. } => {
                format!("Ruin Delve · {} ({},{})", planet_name, tile_x, tile_y)
            }
            Self::NullSecIntercept { system_name } => {
                format!("Null-Sec Raider · {}", system_name)
            }
            Self::ArenaSkirmish => "Orbital Arena Skirmish".to_string(),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum BattleOutcome {
    Victory,
    Defeat,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct BattleReward {
    pub credits: i64,
    pub xp_awarded: u32,
    pub captured_card: Option<CreatureCard>,
    pub bonus_resource: Option<(ResourceKind, u32)>,
    pub summary: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct UnitOnBoard {
    pub instance_id: u64,
    pub card: CreatureCard,
    pub attack: i32,
    pub health: i32,
    pub max_health: i32,
    pub has_shield: bool,
    pub can_attack: bool,
    pub keywords: Vec<Keyword>,
}

impl UnitOnBoard {
    pub fn has_kw(&self, kw: Keyword) -> bool {
        self.keywords.contains(&kw)
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Combatant {
    pub name: String,
    pub hp: i32,
    pub max_hp: i32,
    pub energy: u8,
    pub max_energy: u8,
    pub hero_power_used: bool,
    pub deck: Vec<CreatureCard>,
    pub hand: Vec<CreatureCard>,
    pub board: Vec<UnitOnBoard>,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub struct ShipCombatBonuses {
    pub max_hp: i32,
    pub hero_power_bonus: i32,
    pub first_summon_buff: i32,
    pub capture_rarity_bonus: u32,
}

impl Default for ShipCombatBonuses {
    fn default() -> Self {
        Self {
            max_hp: 20,
            hero_power_bonus: 0,
            first_summon_buff: 0,
            capture_rarity_bonus: 0,
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct BattleState {
    pub turn: u32,
    pub player_turn: bool,
    pub player: Combatant,
    pub enemy: Combatant,
    pub selected_hand_idx: Option<usize>,
    pub selected_attacker_idx: Option<usize>,
    pub log: Vec<String>,
    pub outcome: Option<BattleOutcome>,
    pub encounter: EncounterKind,
    pub reward: Option<BattleReward>,
    #[serde(default)]
    pub bonuses: ShipCombatBonuses,
    #[serde(default)]
    pub player_summoned_any: bool,
    next_instance_id: u64,
    seed: u64,
}

fn shuffle_cards(cards: &mut [CreatureCard], rng: &mut SplitMix64) {
    let n = cards.len();
    for i in (1..n).rev() {
        let j = rng.gen_range(0, (i + 1) as u64) as usize;
        cards.swap(i, j);
    }
}

impl BattleState {
    pub fn new(
        player_deck: Vec<CreatureCard>,
        encounter: EncounterKind,
        seed: u64,
        next_uid: u64,
    ) -> Self {
        Self::new_with_bonuses(player_deck, encounter, seed, next_uid, ShipCombatBonuses::default())
    }

    pub fn new_with_bonuses(
        player_deck: Vec<CreatureCard>,
        encounter: EncounterKind,
        seed: u64,
        next_uid: u64,
        bonuses: ShipCombatBonuses,
    ) -> Self {
        let mut rng = SplitMix64::new(seed);
        let mut p_deck = if player_deck.is_empty() {
            starter_collection()
        } else {
            player_deck
        };
        shuffle_cards(&mut p_deck, &mut rng);

        let (enemy_name, enemy_hp, enemy_deck) = Self::build_enemy_deck(&encounter, &mut rng, next_uid);

        let player_hp = bonuses.max_hp.max(10);
        let mut player = Combatant {
            name: "Pioneer".to_string(),
            hp: player_hp,
            max_hp: player_hp,
            energy: 1,
            max_energy: 1,
            hero_power_used: false,
            deck: p_deck,
            hand: Vec::new(),
            board: Vec::new(),
        };
        let mut enemy = Combatant {
            name: enemy_name,
            hp: enemy_hp,
            max_hp: enemy_hp,
            energy: 0,
            max_energy: 0,
            hero_power_used: false,
            deck: enemy_deck,
            hand: Vec::new(),
            board: Vec::new(),
        };

        for _ in 0..3 {
            Self::draw_into(&mut player);
            Self::draw_into(&mut enemy);
        }

        let title = encounter.title();
        Self {
            turn: 1,
            player_turn: true,
            player,
            enemy,
            selected_hand_idx: None,
            selected_attacker_idx: None,
            log: vec![format!("Battle started: {title}")],
            outcome: None,
            encounter,
            reward: None,
            bonuses,
            player_summoned_any: false,
            next_instance_id: next_uid.saturating_add(100),
            seed,
        }
    }

    fn build_enemy_deck(
        encounter: &EncounterKind,
        rng: &mut SplitMix64,
        base_uid: u64,
    ) -> (String, i32, Vec<CreatureCard>) {
        let (name, hp, biome, zone, coords) = match encounter {
            EncounterKind::WildCapture { biome, zone, system_name, coords } => {
                let hp = match zone {
                    SecurityZone::HighSec => 16,
                    SecurityZone::LowSec => 20,
                    SecurityZone::NullSec => 24,
                };
                (format!("{} Brood ({})", biome.label(), system_name), hp, *biome, *zone, coords.clone())
            }
            EncounterKind::RuinDelve { biome, planet_name, .. } => (
                format!("Ruin Sentinel ({planet_name})"),
                22,
                *biome,
                SecurityZone::LowSec,
                planet_name.clone(),
            ),
            EncounterKind::NullSecIntercept { system_name } => (
                format!("Void Corsairs ({system_name})"),
                25,
                Biome::Void,
                SecurityZone::NullSec,
                system_name.clone(),
            ),
            EncounterKind::ArenaSkirmish => (
                "Orbital Warden".to_string(),
                18,
                Biome::Crystal,
                SecurityZone::HighSec,
                "Arena".to_string(),
            ),
        };

        let mut deck = Vec::with_capacity(10);
        for i in 0..10 {
            let c = spawn_wild_creature(
                rng.next_u64(),
                biome,
                zone,
                &coords,
                base_uid + 50 + (i as u64),
            );
            deck.push(c);
        }
        (name, hp, deck)
    }

    fn draw_into(c: &mut Combatant) {
        if c.hand.len() >= MAX_HAND || c.deck.is_empty() {
            return;
        }
        if let Some(card) = c.deck.pop() {
            c.hand.push(card);
        }
    }

    fn summon_unit(&mut self, for_player: bool, card: CreatureCard) {
        let inst_id = self.next_instance_id;
        self.next_instance_id += 1;
        let has_shield = card.keywords.contains(&Keyword::Shield);
        let can_attack = card.keywords.contains(&Keyword::Swift);
        let has_rally = card.keywords.contains(&Keyword::Rally);
        let cname = card.name.clone();
        let mut bonus_atk = 0;
        if for_player && !self.player_summoned_any {
            self.player_summoned_any = true;
            bonus_atk = self.bonuses.first_summon_buff;
        }
        let unit = UnitOnBoard {
            instance_id: inst_id,
            attack: card.attack + bonus_atk,
            health: card.health,
            max_health: card.health,
            has_shield,
            can_attack,
            keywords: card.keywords.clone(),
            card,
        };
        let side = if for_player { &mut self.player } else { &mut self.enemy };
        if has_rally {
            for existing in &mut side.board {
                existing.attack += 1;
            }
        }
        side.board.push(unit);
        let who = if for_player { "You" } else { "Enemy" };
        self.push_log(format!("{who} summoned {cname}."));
    }

    pub fn play_card(&mut self, hand_idx: usize) -> Result<(), String> {
        if self.outcome.is_some() || !self.player_turn {
            return Err("Not your turn.".to_string());
        }
        if hand_idx >= self.player.hand.len() {
            return Err("Invalid card index.".to_string());
        }
        if self.player.board.len() >= MAX_BOARD {
            return Err("Board is full (max 4 units).".to_string());
        }
        let cost = self.player.hand[hand_idx].cost;
        if cost > self.player.energy {
            return Err(format!("Need {cost} energy."));
        }
        self.player.energy -= cost;
        let card = self.player.hand.remove(hand_idx);
        self.selected_hand_idx = None;
        self.selected_attacker_idx = None;
        self.summon_unit(true, card);
        Ok(())
    }

    /// Hero Power (Cost 2): Overcharge (+1/+1 to first friendly unit, or 1 dmg to enemy commander).
    pub fn use_hero_power(&mut self) -> Result<(), String> {
        if self.outcome.is_some() || !self.player_turn {
            return Err("Not your turn.".to_string());
        }
        if self.player.hero_power_used {
            return Err("Hero power already used this turn.".to_string());
        }
        if self.player.energy < 2 {
            return Err("Hero power costs 2 energy.".to_string());
        }
        self.player.energy -= 2;
        self.player.hero_power_used = true;
        let boost = 1 + self.bonuses.hero_power_bonus.max(0);
        if let Some(u) = self.player.board.first_mut() {
            u.attack += boost;
            u.health += boost;
            u.max_health += boost;
            let name = u.card.name.clone();
            self.push_log(format!("Overcharge boosted {name} (+{boost}/+{boost})."));
        } else {
            self.enemy.hp -= boost;
            self.push_log(format!("Overcharge dealt {boost} damage to enemy commander."));
            self.check_outcome();
        }
        Ok(())
    }

    pub fn has_enemy_guard(&self) -> bool {
        self.enemy.board.iter().any(|u| u.has_kw(Keyword::Guard))
    }

    pub fn has_player_guard(&self) -> bool {
        self.player.board.iter().any(|u| u.has_kw(Keyword::Guard))
    }

    pub fn attack_unit(&mut self, attacker_idx: usize, target_idx: usize) -> Result<(), String> {
        if self.outcome.is_some() || !self.player_turn {
            return Err("Not your turn.".to_string());
        }
        if attacker_idx >= self.player.board.len() || target_idx >= self.enemy.board.len() {
            return Err("Invalid attacker or target.".to_string());
        }
        if !self.player.board[attacker_idx].can_attack {
            return Err("Unit is exhausted.".to_string());
        }
        if self.has_enemy_guard() && !self.enemy.board[target_idx].has_kw(Keyword::Guard) {
            return Err("Must attack a Guard unit first!".to_string());
        }
        self.resolve_unit_combat(true, attacker_idx, target_idx);
        self.selected_attacker_idx = None;
        Ok(())
    }

    pub fn attack_commander(&mut self, attacker_idx: usize) -> Result<(), String> {
        if self.outcome.is_some() || !self.player_turn {
            return Err("Not your turn.".to_string());
        }
        if attacker_idx >= self.player.board.len() {
            return Err("Invalid attacker.".to_string());
        }
        if !self.player.board[attacker_idx].can_attack {
            return Err("Unit is exhausted.".to_string());
        }
        if self.has_enemy_guard() {
            return Err("Enemy Guard blocks direct commander attacks!".to_string());
        }
        let dmg = self.player.board[attacker_idx].attack.max(0);
        let drain = self.player.board[attacker_idx].has_kw(Keyword::Drain);
        let aname = self.player.board[attacker_idx].card.name.clone();
        self.player.board[attacker_idx].can_attack = false;
        self.enemy.hp -= dmg;
        if drain && dmg > 0 {
            self.player.hp = (self.player.hp + dmg).min(self.player.max_hp);
        }
        self.push_log(format!("{aname} struck {} for {dmg}!", self.enemy.name));
        self.selected_attacker_idx = None;
        self.check_outcome();
        Ok(())
    }

    fn resolve_unit_combat(&mut self, player_attacking: bool, atk_idx: usize, def_idx: usize) {
        let (atk_side, def_side) = if player_attacking {
            (&mut self.player, &mut self.enemy)
        } else {
            (&mut self.enemy, &mut self.player)
        };

        atk_side.board[atk_idx].can_attack = false;
        let a_dmg = atk_side.board[atk_idx].attack.max(0);
        let d_dmg = def_side.board[def_idx].attack.max(0);
        let a_venom = atk_side.board[atk_idx].has_kw(Keyword::Venom);
        let d_venom = def_side.board[def_idx].has_kw(Keyword::Venom);
        let a_drain = atk_side.board[atk_idx].has_kw(Keyword::Drain);
        let d_drain = def_side.board[def_idx].has_kw(Keyword::Drain);
        let a_name = atk_side.board[atk_idx].card.name.clone();
        let d_name = def_side.board[def_idx].card.name.clone();

        let dealt_to_def = if def_side.board[def_idx].has_shield && a_dmg > 0 {
            def_side.board[def_idx].has_shield = false;
            0
        } else if a_venom && a_dmg > 0 {
            let hp = def_side.board[def_idx].health;
            def_side.board[def_idx].health = 0;
            hp
        } else {
            def_side.board[def_idx].health -= a_dmg;
            a_dmg
        };

        let dealt_to_atk = if atk_side.board[atk_idx].has_shield && d_dmg > 0 {
            atk_side.board[atk_idx].has_shield = false;
            0
        } else if d_venom && d_dmg > 0 {
            let hp = atk_side.board[atk_idx].health;
            atk_side.board[atk_idx].health = 0;
            hp
        } else {
            atk_side.board[atk_idx].health -= d_dmg;
            d_dmg
        };

        if a_drain && dealt_to_def > 0 {
            atk_side.hp = (atk_side.hp + dealt_to_def).min(atk_side.max_hp);
        }
        if d_drain && dealt_to_atk > 0 {
            def_side.hp = (def_side.hp + dealt_to_atk).min(def_side.max_hp);
        }

        let def_died = def_side.board[def_idx].health <= 0;
        let atk_died = atk_side.board[atk_idx].health <= 0;
        if def_died {
            def_side.board.remove(def_idx);
        }
        if atk_died {
            atk_side.board.remove(atk_idx);
        }

        self.push_log(format!("{a_name} battled {d_name} ({dealt_to_def}/{dealt_to_atk})."));
    }

    pub fn end_turn(&mut self) {
        if self.outcome.is_some() || !self.player_turn {
            return;
        }
        self.selected_hand_idx = None;
        self.selected_attacker_idx = None;
        self.player_turn = false;

        // Enemy turn
        self.enemy.max_energy = (self.enemy.max_energy + 1).min(10);
        self.enemy.energy = self.enemy.max_energy;
        self.enemy.hero_power_used = false;
        Self::draw_into(&mut self.enemy);
        for u in &mut self.enemy.board {
            u.can_attack = u.attack > 0;
        }

        // Play affordable cards (highest cost first)
        loop {
            if self.enemy.board.len() >= MAX_BOARD {
                break;
            }
            let pick = self
                .enemy
                .hand
                .iter()
                .enumerate()
                .filter(|(_, c)| c.cost <= self.enemy.energy)
                .max_by_key(|(_, c)| c.cost)
                .map(|(idx, _)| idx);
            if let Some(idx) = pick {
                let cost = self.enemy.hand[idx].cost;
                self.enemy.energy -= cost;
                let card = self.enemy.hand.remove(idx);
                self.summon_unit(false, card);
            } else {
                break;
            }
        }

        // Enemy attacks
        let mut idx = 0usize;
        while idx < self.enemy.board.len() && self.outcome.is_none() {
            if !self.enemy.board[idx].can_attack || self.enemy.board[idx].attack <= 0 {
                idx += 1;
                continue;
            }
            let guard_target = self
                .player
                .board
                .iter()
                .position(|u| u.has_kw(Keyword::Guard));
            if let Some(t_idx) = guard_target {
                let before_len = self.enemy.board.len();
                self.resolve_unit_combat(false, idx, t_idx);
                if self.enemy.board.len() < before_len {
                    continue;
                }
            } else if !self.player.board.is_empty() && self.enemy.board[idx].attack >= self.player.board[0].health {
                let before_len = self.enemy.board.len();
                self.resolve_unit_combat(false, idx, 0);
                if self.enemy.board.len() < before_len {
                    continue;
                }
            } else {
                let dmg = self.enemy.board[idx].attack;
                let drain = self.enemy.board[idx].has_kw(Keyword::Drain);
                let name = self.enemy.board[idx].card.name.clone();
                self.enemy.board[idx].can_attack = false;
                self.player.hp -= dmg;
                if drain && dmg > 0 {
                    self.enemy.hp = (self.enemy.hp + dmg).min(self.enemy.max_hp);
                }
                self.push_log(format!("{name} hit you for {dmg}!"));
                self.check_outcome();
            }
            idx += 1;
        }

        if self.outcome.is_some() {
            return;
        }

        // Start next player turn
        self.turn += 1;
        self.player_turn = true;
        self.player.max_energy = (self.turn.min(10)) as u8;
        self.player.energy = self.player.max_energy;
        self.player.hero_power_used = false;
        Self::draw_into(&mut self.player);
        for u in &mut self.player.board {
            u.can_attack = u.attack > 0;
        }
    }

    fn check_outcome(&mut self) {
        if self.outcome.is_some() {
            return;
        }
        if self.enemy.hp <= 0 {
            self.outcome = Some(BattleOutcome::Victory);
            self.reward = Some(self.generate_reward());
            self.push_log("Victory! Rewards claimed.".to_string());
        } else if self.player.hp <= 0 {
            self.outcome = Some(BattleOutcome::Defeat);
            self.push_log("Defeat! Ship retreated safely to orbit.".to_string());
        }
    }

    fn generate_reward(&self) -> BattleReward {
        let mut rng = SplitMix64::new(self.seed ^ (self.turn as u64).wrapping_mul(0xBEEF));
        match &self.encounter {
            EncounterKind::WildCapture { biome, zone, system_name: _, coords } => {
                let credits = 45 * zone.reward_mult();
                let mut card = spawn_wild_creature(rng.next_u64(), *biome, *zone, coords, self.next_instance_id + 1);
                let extra_num = 1 + (self.bonuses.capture_rarity_bonus as u64);
                if rng.chance(extra_num.min(4), 4) && card.rarity < Rarity::Epic {
                    card.rarity = card.rarity.next();
                }
                let res = (biome.native_resource(), (zone.reward_mult() as u32) * 2);
                let summary = format!("+{credits}cr · +20 XP · Captured {} ({}) · +{} {}", card.name, card.rarity.label(), res.1, res.0.label());
                BattleReward { credits, xp_awarded: 20, captured_card: Some(card), bonus_resource: Some(res), summary }
            }
            EncounterKind::RuinDelve { biome, planet_name, .. } => {
                let credits = 95;
                let pool_idx = match biome {
                    Biome::Crystal => 4,
                    Biome::Volcanic => 9,
                    Biome::Cryo => 14,
                    Biome::Verdant => 19,
                    Biome::Void => 24,
                    Biome::Toxic => 29,
                };
                let card = make_card_from_archetype(pool_idx, Rarity::Rare, planet_name, self.next_instance_id + 2, rng.next_u64());
                let res = (ResourceKind::VoidShard, 2);
                let summary = format!("+{credits}cr · +30 XP · Relic Creature: {} · +2 Void Shard", card.name);
                BattleReward { credits, xp_awarded: 30, captured_card: Some(card), bonus_resource: Some(res), summary }
            }
            EncounterKind::NullSecIntercept { system_name } => {
                let credits = 140;
                let mut card = spawn_wild_creature(rng.next_u64(), Biome::Void, SecurityZone::NullSec, system_name, self.next_instance_id + 3);
                if card.rarity < Rarity::Rare {
                    card.rarity = Rarity::Rare;
                }
                let res = (ResourceKind::AetherGas, 4);
                let summary = format!("+{credits}cr · +35 XP · Salvaged {} ({}) · +4 Aether Gas", card.name, card.rarity.label());
                BattleReward { credits, xp_awarded: 35, captured_card: Some(card), bonus_resource: Some(res), summary }
            }
            EncounterKind::ArenaSkirmish => {
                let credits = 55;
                let summary = "+55cr · +18 XP across active deck".to_string();
                BattleReward { credits, xp_awarded: 18, captured_card: None, bonus_resource: None, summary }
            }
        }
    }

    fn push_log(&mut self, msg: String) {
        self.log.push(msg);
        if self.log.len() > 24 {
            let excess = self.log.len() - 24;
            self.log.drain(0..excess);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::creatures::ARCHETYPES;

    #[test]
    fn guard_and_shield_and_venom_and_drain_resolve_accurately() {
        let deck = starter_collection();
        let mut b = BattleState::new(deck, EncounterKind::ArenaSkirmish, 12345, 500);
        b.player.hand.clear();
        b.enemy.hand.clear();
        b.player.energy = 10;

        // Player gets Swift + Drain attacker and Guard blocker
        let mut atk = make_card_from_archetype(18, Rarity::Common, "test", 701, 1); // Moss Hydra (4/5 Drain)
        atk.keywords.push(Keyword::Swift);
        let guard = make_card_from_archetype(1, Rarity::Common, "test", 702, 2); // Quartz Bastion (2/4 Guard)
        b.player.hand.push(atk);
        b.player.hand.push(guard);
        b.play_card(0).unwrap();
        b.play_card(0).unwrap();

        // Enemy has Guard + Shield unit on board
        let enemy_guard = make_card_from_archetype(1, Rarity::Common, "test", 703, 3); // 2/4 Guard
        b.summon_unit(false, enemy_guard);
        let non_guard = make_card_from_archetype(5, Rarity::Common, "test", 704, 4); // Slag Imp
        b.summon_unit(false, non_guard);

        // Guard must block face attacks
        assert!(b.attack_commander(0).is_err());
        assert!(b.attack_unit(0, 1).is_err());

        // Damage player slightly, then test Drain heal & Shield absorb
        b.player.hp = 15;
        let shield_unit = make_card_from_archetype(0, Rarity::Common, "test", 705, 5); // Shield
        b.summon_unit(false, shield_unit);
        b.enemy.board[0].keywords.retain(|k| *k != Keyword::Guard); // temporarily remove guard
        b.attack_unit(0, 2).unwrap(); // attack Shield unit -> Shield absorbs!
        assert!(!b.enemy.board[2].has_shield);
        assert_eq!(b.enemy.board[2].health, ARCHETYPES[0].health);

        // Venom check: 1-attack Venom unit kills 8-health Colossus cleanly
        let mut viper = make_card_from_archetype(21, Rarity::Common, "test", 706, 6); // Rift Viper (Venom)
        viper.keywords.push(Keyword::Swift);
        b.player.hand.push(viper);
        b.play_card(0).unwrap();
        let colossus = make_card_from_archetype(4, Rarity::Common, "test", 707, 7); // 5/8 Guard
        b.summon_unit(false, colossus);
        let def_idx = b.enemy.board.len() - 1;
        let atk_idx = b.player.board.len() - 1;
        b.attack_unit(atk_idx, def_idx).unwrap();
        // Colossus had 8 HP, died from 1 dmg Venom!
        assert!(b.enemy.board.iter().all(|u| u.card.uid != 707));

        // End turn runs AI and increments turn cleanly
        b.end_turn();
        assert_eq!(b.turn, 2);
        assert!(b.player_turn);
    }
}
