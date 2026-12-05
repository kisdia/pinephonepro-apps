//! Turn-based X-COM tactical engine anchored to a 240m x 240m real-world GPS sector.

use crate::geo::{local_offset_meters, GeoPoint};
use crate::state::{
    CellState, DirectiveStatus, MissionRewards, Operative, OperativeClass, PinePointDirective,
    MISSION_START_RADIUS_M,
};
use serde::{Deserialize, Serialize};
use std::time::{SystemTime, UNIX_EPOCH};

pub const GRID_SIZE: usize = 12;
pub const TILE_METERS: f64 = 20.0;
pub const ENGAGEMENT_HALF_M: f64 = (GRID_SIZE as f64 * TILE_METERS) * 0.5; // 120.0 m

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CoverSource {
    #[default]
    Procedural,
    OsmBuildings,
}

impl CoverSource {
    pub fn label(self) -> &'static str {
        match self {
            Self::Procedural => "GRID COVER",
            Self::OsmBuildings => "OSM COVER",
        }
    }
}

#[derive(Debug, Clone)]
pub enum CombatFxKind {
    Tracer {
        from: (f64, f64),
        to: (f64, f64),
        hit: bool,
        is_enemy: bool,
    },
    Blast {
        gx: usize,
        gy: usize,
    },
    Heal {
        gx: usize,
        gy: usize,
    },
    FloatingText {
        gx: usize,
        gy: usize,
        text: String,
        is_good: bool,
    },
}

#[derive(Debug, Clone)]
pub struct CombatFxEvent {
    pub kind: CombatFxKind,
    pub age_ms: u32,
    pub max_ms: u32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MissionKind {
    Sabotage,
    GatherIntel,
    ExtractVip,
    EliminateAgent,
    CollectSupply,
    SpreadPropaganda,
}

impl MissionKind {
    pub const ALL: [Self; 6] = [
        Self::Sabotage,
        Self::GatherIntel,
        Self::ExtractVip,
        Self::EliminateAgent,
        Self::CollectSupply,
        Self::SpreadPropaganda,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Self::Sabotage => "Sabotage",
            Self::GatherIntel => "Gather Intel",
            Self::ExtractVip => "Extract VIP",
            Self::EliminateAgent => "Eliminate Agent",
            Self::CollectSupply => "Collect Supply",
            Self::SpreadPropaganda => "Propaganda",
        }
    }

    pub fn instruction(self) -> &'static str {
        match self {
            Self::Sabotage => "Throw Explosive (Blast) at the Relay Node",
            Self::GatherIntel => "Move beside Terminal & tap Obj",
            Self::ExtractVip => "Tap Obj beside VIP, then escort to map edge",
            Self::EliminateAgent => "Eliminate the Alien Agent commander",
            Self::CollectSupply => "Move beside Supply Pod & tap Obj",
            Self::SpreadPropaganda => "Move to Square Beacon & tap Obj",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CoverKind {
    None,
    Half,
    Full,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MissionOutcome {
    Active,
    Victory,
    CommanderHitFailed,
    SquadWipedFailed,
    Escaped,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FieldUnit {
    pub id: String,
    pub name: String,
    pub class: OperativeClass,
    pub is_agent_target: bool,
    pub x: usize,
    pub y: usize,
    pub hp: i32,
    pub max_hp: i32,
    pub ap: u8,
    pub aim: i32,
    pub mobility: i32,
    pub weapon_dmg: i32,
    pub range_tiles: i32,
    pub overwatch: bool,
    pub alive: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct TacticalMission {
    pub directive_id: Option<String>,
    pub codename: String,
    pub kind: MissionKind,
    pub origin: GeoPoint,
    pub commander_pos_m: (f64, f64),
    pub command_range_m: f64,
    pub turn: u32,
    pub outcome: MissionOutcome,
    pub cover: [[CoverKind; GRID_SIZE]; GRID_SIZE],
    pub operatives: Vec<FieldUnit>,
    pub enemies: Vec<FieldUnit>,
    pub selected_op: usize,
    pub objective_pos: (usize, usize),
    pub vip_escorted: bool,
    pub objective_done: bool,
    pub explosives_left: u32,
    pub medkits_left: u32,
    pub loot_salvage: u32,
    pub loot_alloys: u32,
    pub loot_tech: u32,
    pub loot_intel: u32,
    pub loot_regional_spec: u32,
    pub outcome_recorded: bool,
    pub rng_state: u64,
    pub last_log: String,
    #[serde(default)]
    pub cover_source: CoverSource,
    #[serde(skip)]
    pub pending_fx: Vec<CombatFxEvent>,
}

impl Default for TacticalMission {
    fn default() -> Self {
        Self::new(MissionKind::Sabotage, &CellState::default())
    }
}

impl TacticalMission {
    pub fn new(kind: MissionKind, cell: &CellState) -> Self {
        let rewards = MissionRewards {
            salvage: 10,
            alloys: 3,
            electronics: 3,
            intel: 8,
            regional_spec: 1,
        };
        let mut mission = Self::build_internal(
            None,
            kind.label().to_string(),
            kind,
            cell.current_gps,
            &cell.operatives,
            cell.max_team_size.max(1),
            cell,
            &rewards,
            format!("Pine Point Directive — {}: {}", kind.label(), kind.instruction()),
        );
        mission.commander_pos_m = (0.0, 0.0);
        mission.refresh_squad_ap();
        mission
    }

    pub fn from_directive(
        directive: &PinePointDirective,
        selected_op_ids: &[String],
        cell: &CellState,
    ) -> Self {
        let team_cap = cell.max_team_size.max(1);
        let mut chosen: Vec<Operative> = if !selected_op_ids.is_empty() {
            cell.operatives
                .iter()
                .filter(|o| selected_op_ids.iter().any(|id| id == &o.id))
                .take(team_cap)
                .cloned()
                .collect()
        } else {
            Vec::new()
        };
        if chosen.is_empty() {
            chosen = cell.operatives.iter().take(team_cap).cloned().collect();
        }
        let log = format!(
            "Pine Point Directive {} ({}) — {}",
            directive.codename,
            directive.kind.label(),
            directive.kind.instruction()
        );
        let mut mission = Self::build_internal(
            Some(directive.id.clone()),
            directive.codename.clone(),
            directive.kind,
            directive.start_gps,
            &chosen,
            team_cap,
            cell,
            &directive.rewards,
            log,
        );
        let (dx, dy) = local_offset_meters(directive.start_gps, cell.current_gps);
        let dist = (dx * dx + dy * dy).sqrt();
        mission.commander_pos_m = if dist <= MISSION_START_RADIUS_M {
            (dx.clamp(-110.0, 110.0), dy.clamp(-110.0, 110.0))
        } else {
            (0.0, 0.0)
        };
        mission.refresh_squad_ap();
        mission
    }

    #[allow(clippy::too_many_arguments)]
    fn build_internal(
        directive_id: Option<String>,
        codename: String,
        kind: MissionKind,
        origin: GeoPoint,
        squad: &[Operative],
        team_cap: usize,
        cell: &CellState,
        rewards: &MissionRewards,
        last_log: String,
    ) -> Self {
        let cmd_range = 90.0 + (cell.inventory.signal_boosters as f64) * 25.0;

        let mut cover = [[CoverKind::None; GRID_SIZE]; GRID_SIZE];
        let seed_base = ((origin.lat.to_bits() ^ origin.lon.to_bits()) as u64)
            ^ SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_secs())
                .unwrap_or(42);
        let mut rng = seed_base | 1;

        for gy in 1..GRID_SIZE - 1 {
            for gx in 1..GRID_SIZE - 1 {
                // Keep player spawn corridor (south center) and objective lane passable
                if gy >= 8 && (4..=7).contains(&gx) {
                    continue;
                }
                let r = next_rand(&mut rng) % 100;
                if r < 14 {
                    cover[gy][gx] = CoverKind::Full;
                } else if r < 30 {
                    cover[gy][gx] = CoverKind::Half;
                }
            }
        }
        cover[9][5] = CoverKind::Half;
        cover[8][6] = CoverKind::Half;

        let obj_pos = (6usize, 2usize);
        cover[obj_pos.1][obj_pos.0] = CoverKind::None;

        let mut ops = Vec::new();
        for (i, op) in squad.iter().take(team_cap).enumerate() {
            let (sx, sy) = match i {
                0 => (5usize, 9usize),
                1 => (6usize, 9usize),
                2 => (4usize, 10usize),
                3 => (7usize, 10usize),
                4 => (5usize, 10usize),
                _ => (6usize, 10usize),
            };
            let (_, _, dmg, rng_t) = op.class.base_stats();
            ops.push(FieldUnit {
                id: op.id.clone(),
                name: op.name.clone(),
                class: op.class,
                is_agent_target: false,
                x: sx,
                y: sy,
                hp: op.hp.max(1),
                max_hp: op.max_hp,
                ap: 2,
                aim: op.aim,
                mobility: op.mobility.max(3),
                weapon_dmg: dmg,
                range_tiles: rng_t,
                overwatch: false,
                alive: true,
            });
        }

        let mut enemies = vec![
            FieldUnit {
                id: "en_1".to_string(),
                name: "Advent Trooper".to_string(),
                class: OperativeClass::Ranger,
                is_agent_target: false,
                x: 4,
                y: 3,
                hp: 5,
                max_hp: 5,
                ap: 2,
                aim: 62,
                mobility: 3,
                weapon_dmg: 3,
                range_tiles: 5,
                overwatch: false,
                alive: true,
            },
            FieldUnit {
                id: "en_2".to_string(),
                name: "Alien Enforcer".to_string(),
                class: OperativeClass::Demolitions,
                is_agent_target: false,
                x: 8,
                y: 4,
                hp: 6,
                max_hp: 6,
                ap: 2,
                aim: 65,
                mobility: 3,
                weapon_dmg: 3,
                range_tiles: 5,
                overwatch: false,
                alive: true,
            },
        ];
        if kind == MissionKind::EliminateAgent {
            enemies.push(FieldUnit {
                id: "en_agent".to_string(),
                name: "Alien Field Agent".to_string(),
                class: OperativeClass::Sniper,
                is_agent_target: true,
                x: obj_pos.0,
                y: obj_pos.1,
                hp: 8,
                max_hp: 8,
                ap: 2,
                aim: 70,
                mobility: 3,
                weapon_dmg: 4,
                range_tiles: 6,
                overwatch: false,
                alive: true,
            });
        } else {
            enemies.push(FieldUnit {
                id: "en_3".to_string(),
                name: "Sector Sentry".to_string(),
                class: OperativeClass::Ranger,
                is_agent_target: false,
                x: 5,
                y: 2,
                hp: 4,
                max_hp: 4,
                ap: 2,
                aim: 58,
                mobility: 3,
                weapon_dmg: 2,
                range_tiles: 5,
                overwatch: false,
                alive: true,
            });
        }

        let mut mission = Self {
            directive_id,
            codename,
            kind,
            origin,
            commander_pos_m: (0.0, 0.0),
            command_range_m: cmd_range,
            turn: 1,
            outcome: MissionOutcome::Active,
            cover,
            operatives: ops,
            enemies,
            selected_op: 0,
            objective_pos: obj_pos,
            vip_escorted: false,
            objective_done: false,
            explosives_left: cell.inventory.explosives,
            medkits_left: cell.inventory.medkits,
            loot_salvage: rewards.salvage,
            loot_alloys: rewards.alloys,
            loot_tech: rewards.electronics,
            loot_intel: rewards.intel,
            loot_regional_spec: rewards.regional_spec,
            outcome_recorded: false,
            rng_state: rng,
            last_log,
            cover_source: CoverSource::Procedural,
            pending_fx: Vec::new(),
        };
        mission.refresh_squad_ap();
        mission
    }

    pub fn take_pending_fx(&mut self) -> Vec<CombatFxEvent> {
        std::mem::take(&mut self.pending_fx)
    }

    fn push_fx(&mut self, kind: CombatFxKind, max_ms: u32) {
        self.pending_fx.push(CombatFxEvent {
            kind,
            age_ms: 0,
            max_ms,
        });
    }

    pub fn apply_osm_cover(&mut self, mut osm_cover: [[CoverKind; GRID_SIZE]; GRID_SIZE]) -> bool {
        if self.turn > 1 || self.outcome != MissionOutcome::Active {
            return false;
        }
        osm_cover[self.objective_pos.1][self.objective_pos.0] = CoverKind::None;
        for u in self.operatives.iter().chain(self.enemies.iter()) {
            if u.alive && u.x < GRID_SIZE && u.y < GRID_SIZE {
                osm_cover[u.y][u.x] = CoverKind::None;
            }
        }
        self.cover = osm_cover;
        self.cover_source = CoverSource::OsmBuildings;
        true
    }

    pub fn reachable_tiles_for_selected(&self) -> Vec<(usize, usize)> {
        let mut out = Vec::new();
        if self.outcome != MissionOutcome::Active {
            return out;
        }
        let Some(op) = self.operatives.get(self.selected_op) else {
            return out;
        };
        if !op.alive || op.ap == 0 {
            return out;
        }
        for gy in 0..GRID_SIZE {
            for gx in 0..GRID_SIZE {
                let d = (op.x as i32 - gx as i32).abs() + (op.y as i32 - gy as i32).abs();
                if d > 0 && d <= op.mobility && self.cover[gy][gx] != CoverKind::Full && !self.tile_occupied(gx, gy) {
                    out.push((gx, gy));
                }
            }
        }
        out
    }

    pub fn commander_threat_enemies(&self) -> Vec<usize> {
        self.enemies
            .iter()
            .enumerate()
            .filter(|(_, e)| e.alive && self.commander_distance_to_tile(e.x, e.y) <= 100.0)
            .map(|(i, _)| i)
            .collect()
    }

    pub fn is_flanked(&self, tx: usize, ty: usize) -> bool {
        self.best_adjacent_cover_penalty(tx, ty) == 0
    }

    pub fn tile_center_meters(gx: usize, gy: usize) -> (f64, f64) {
        let dx = (gx as f64 + 0.5) * TILE_METERS - ENGAGEMENT_HALF_M;
        let dy = ENGAGEMENT_HALF_M - (gy as f64 + 0.5) * TILE_METERS;
        (dx, dy)
    }

    pub fn commander_distance_to_tile(&self, gx: usize, gy: usize) -> f64 {
        let (tx, ty) = Self::tile_center_meters(gx, gy);
        let dx = self.commander_pos_m.0 - tx;
        let dy = self.commander_pos_m.1 - ty;
        (dx * dx + dy * dy).sqrt()
    }

    pub fn unit_in_command_range(&self, unit: &FieldUnit) -> bool {
        self.commander_distance_to_tile(unit.x, unit.y) <= self.command_range_m
    }

    /// Update live Commander GPS position; walking outside the 240m x 240m engagement map escapes immediately!
    pub fn update_commander_gps(&mut self, gps: GeoPoint) -> bool {
        if self.outcome != MissionOutcome::Active {
            return false;
        }
        let (dx, dy) = local_offset_meters(self.origin, gps);
        self.commander_pos_m = (dx, dy);
        if dx.abs() > ENGAGEMENT_HALF_M || dy.abs() > ENGAGEMENT_HALF_M {
            self.outcome = MissionOutcome::Escaped;
            self.last_log =
                "RETREAT: Moved outside engagement perimeter. Squad broke contact!".to_string();
            return true;
        }
        false
    }

    pub fn refresh_squad_ap(&mut self) {
        let range = self.command_range_m;
        let cpos = self.commander_pos_m;
        for op in &mut self.operatives {
            if !op.alive {
                op.ap = 0;
                continue;
            }
            op.overwatch = false;
            let (tx, ty) = Self::tile_center_meters(op.x, op.y);
            let dist = ((cpos.0 - tx).powi(2) + (cpos.1 - ty).powi(2)).sqrt();
            op.ap = if dist <= range { 2 } else { 1 };
        }
    }

    pub fn select_tile_or_act(&mut self, gx: usize, gy: usize) -> Option<String> {
        if self.outcome != MissionOutcome::Active || gx >= GRID_SIZE || gy >= GRID_SIZE {
            return None;
        }
        if let Some(op_idx) = self.operatives.iter().position(|o| o.alive && o.x == gx && o.y == gy) {
            self.selected_op = op_idx;
            let name = self.operatives[op_idx].name.clone();
            let cls = self.operatives[op_idx].class.label();
            let ap = self.operatives[op_idx].ap;
            self.last_log = format!("Selected {name} ({cls}, {ap} AP)");
            return Some(self.last_log.clone());
        }
        if let Some(en_idx) = self.enemies.iter().position(|e| e.alive && e.x == gx && e.y == gy) {
            return Some(self.shoot_enemy(en_idx));
        }
        Some(self.move_selected(gx, gy))
    }

    pub fn tile_occupied(&self, gx: usize, gy: usize) -> bool {
        self.operatives.iter().any(|u| u.alive && u.x == gx && u.y == gy)
            || self.enemies.iter().any(|u| u.alive && u.x == gx && u.y == gy)
    }

    pub fn move_selected(&mut self, tx: usize, ty: usize) -> String {
        if self.outcome != MissionOutcome::Active {
            return "Engagement already ended.".to_string();
        }
        let Some(op) = self.operatives.get(self.selected_op) else {
            return "No operative selected.".to_string();
        };
        if !op.alive || op.ap == 0 {
            return "Operative has 0 AP left.".to_string();
        }
        if self.cover[ty][tx] == CoverKind::Full || self.tile_occupied(tx, ty) {
            self.last_log = "Tile blocked by Full Cover or unit.".to_string();
            return self.last_log.clone();
        }
        let dist_tiles = ((op.x as i32 - tx as i32).abs() + (op.y as i32 - ty as i32).abs()) as i32;
        if dist_tiles == 0 || dist_tiles > op.mobility {
            self.last_log = format!("Out of move range (max {} tiles).", op.mobility);
            return self.last_log.clone();
        }

        let op_name = self.operatives[self.selected_op].name.clone();
        {
            let op_m = &mut self.operatives[self.selected_op];
            op_m.x = tx;
            op_m.y = ty;
            op_m.ap -= 1;
        }

        // Check enemy overwatch reaction!
        let mut ow_msg = String::new();
        for ei in 0..self.enemies.len() {
            if self.enemies[ei].alive && self.enemies[ei].overwatch {
                let edx = (self.enemies[ei].x as i32 - tx as i32).abs();
                let edy = (self.enemies[ei].y as i32 - ty as i32).abs();
                if edx + edy <= self.enemies[ei].range_tiles {
                    self.enemies[ei].overwatch = false;
                    let hit_pct = (self.enemies[ei].aim - 15).clamp(15, 90);
                    let roll = (next_rand(&mut self.rng_state) % 100) as i32;
                    if roll < hit_pct {
                        let dmg = self.enemies[ei].weapon_dmg;
                        self.operatives[self.selected_op].hp -= dmg;
                        if self.operatives[self.selected_op].hp <= 0 {
                            self.operatives[self.selected_op].alive = false;
                            self.operatives[self.selected_op].hp = 0;
                        }
                        ow_msg = format!(" · Overwatch HIT {op_name} (-{dmg} HP)!");
                    } else {
                        ow_msg = " · Dodged Overwatch!".to_string();
                    }
                    break;
                }
            }
        }

        self.check_vip_extraction();
        if self.outcome == MissionOutcome::Active {
            self.last_log = format!("{op_name} moved to ({tx},{ty}){ow_msg}");
        }
        self.check_squad_wiped();
        self.last_log.clone()
    }

    pub fn compute_hit_chance(&self, attacker: &FieldUnit, tx: usize, ty: usize) -> i32 {
        let dist = ((attacker.x as i32 - tx as i32).abs() + (attacker.y as i32 - ty as i32).abs())
            .max(1);
        let range_pen = if dist > attacker.range_tiles {
            (dist - attacker.range_tiles) * 14
        } else {
            0
        };
        let cov_pen = self.best_adjacent_cover_penalty(tx, ty);
        let perk_bonus = if attacker.id.starts_with("op_") {
            match attacker.class {
                OperativeClass::Sniper => 10,
                OperativeClass::Ranger if cov_pen == 0 => 10,
                _ => 0,
            }
        } else {
            0
        };
        (attacker.aim + perk_bonus - range_pen - cov_pen).clamp(12, 95)
    }

    fn best_adjacent_cover_penalty(&self, x: usize, y: usize) -> i32 {
        let dirs = [(-1isize, 0isize), (1, 0), (0, -1), (0, 1)];
        let mut best = 0;
        for (dx, dy) in dirs {
            let nx = x as isize + dx;
            let ny = y as isize + dy;
            if (0..GRID_SIZE as isize).contains(&nx) && (0..GRID_SIZE as isize).contains(&ny) {
                match self.cover[ny as usize][nx as usize] {
                    CoverKind::Full => best = best.max(40),
                    CoverKind::Half => best = best.max(20),
                    CoverKind::None => {}
                }
            }
        }
        best
    }

    pub fn shoot_enemy(&mut self, enemy_idx: usize) -> String {
        if self.outcome != MissionOutcome::Active {
            return "Engagement ended.".to_string();
        }
        let Some(op) = self.operatives.get(self.selected_op) else {
            return "No operative.".to_string();
        };
        if !op.alive || op.ap == 0 {
            return "No AP left on operative.".to_string();
        }
        let Some(en) = self.enemies.get(enemy_idx) else {
            return "Invalid target.".to_string();
        };
        if !en.alive {
            return "Target already down.".to_string();
        }
        let pct = self.compute_hit_chance(op, en.x, en.y);
        let mut dmg = op.weapon_dmg;
        let op_x = op.x;
        let op_y = op.y;
        let op_class = op.class;
        let ex = en.x;
        let ey = en.y;
        let op_name = op.name.clone();
        let en_name = en.name.clone();
        self.operatives[self.selected_op].ap = 0; // firing ends operative's turn

        let roll = (next_rand(&mut self.rng_state) % 100) as i32;
        let hit = roll < pct;
        let is_crit = hit && op_class == OperativeClass::Sniper && roll < 18;
        if is_crit {
            dmg += 2;
        }
        self.push_fx(
            CombatFxKind::Tracer {
                from: (op_x as f64 + 0.5, op_y as f64 + 0.5),
                to: (ex as f64 + 0.5, ey as f64 + 0.5),
                hit,
                is_enemy: false,
            },
            360,
        );
        if hit {
            self.push_fx(
                CombatFxKind::FloatingText {
                    gx: ex,
                    gy: ey,
                    text: if is_crit { format!("CRIT -{dmg}") } else { format!("-{dmg}") },
                    is_good: true,
                },
                750,
            );
            self.enemies[enemy_idx].hp -= dmg;
            if self.enemies[enemy_idx].hp <= 0 {
                self.enemies[enemy_idx].hp = 0;
                self.enemies[enemy_idx].alive = false;
                self.last_log = format!("{op_name} eliminated {en_name} ({pct}% hit)!");
                if self.kind == MissionKind::EliminateAgent && self.enemies[enemy_idx].is_agent_target
                {
                    self.objective_done = true;
                    self.outcome = MissionOutcome::Victory;
                    self.last_log = format!(
                        "VICTORY! {op_name} eliminated Alien Field Agent! Area secured."
                    );
                } else if self.kind == MissionKind::EliminateAgent
                    && self.enemies.iter().all(|e| !e.alive)
                {
                    self.objective_done = true;
                    self.outcome = MissionOutcome::Victory;
                }
            } else {
                self.last_log = if is_crit {
                    format!("{op_name} CRIT {en_name} for {dmg} DMG!")
                } else {
                    format!("{op_name} hit {en_name} for {dmg} DMG ({pct}% hit)!")
                };
            }
        } else {
            self.push_fx(
                CombatFxKind::FloatingText {
                    gx: ex,
                    gy: ey,
                    text: "MISS".to_string(),
                    is_good: false,
                },
                650,
            );
            self.last_log = format!("{op_name} missed {en_name} ({pct}% chance).");
        }
        self.last_log.clone()
    }

    /// Throw a crafted Explosive charge on the nearest enemy or Sabotage objective within range 4.
    pub fn throw_explosive(&mut self, tx: usize, ty: usize) -> String {
        if self.outcome != MissionOutcome::Active {
            return "Engagement ended.".to_string();
        }
        if self.explosives_left == 0 {
            self.last_log = "No Explosives! Craft one at Home Base Workshop.".to_string();
            return self.last_log.clone();
        }
        let Some(op) = self.operatives.get(self.selected_op) else {
            return "No operative.".to_string();
        };
        if !op.alive || op.ap == 0 {
            return "No AP left on operative.".to_string();
        }
        let dist = (op.x as i32 - tx as i32).abs() + (op.y as i32 - ty as i32).abs();
        if dist > 4 {
            self.last_log = "Target too far to throw Explosive (max 4 tiles).".to_string();
            return self.last_log.clone();
        }

        let blast_dmg = if op.class == OperativeClass::Demolitions {
            7
        } else {
            5
        };
        self.explosives_left -= 1;
        self.operatives[self.selected_op].ap = 0;
        self.push_fx(CombatFxKind::Blast { gx: tx, gy: ty }, 520);

        // Destroy cover in 3x3 blast
        for dy in -1isize..=1 {
            for dx in -1isize..=1 {
                let nx = tx as isize + dx;
                let ny = ty as isize + dy;
                if (0..GRID_SIZE as isize).contains(&nx) && (0..GRID_SIZE as isize).contains(&ny) {
                    self.cover[ny as usize][nx as usize] = CoverKind::None;
                }
            }
        }

        let mut hits = 0usize;
        for en in &mut self.enemies {
            if en.alive
                && (en.x as i32 - tx as i32).abs() <= 1
                && (en.y as i32 - ty as i32).abs() <= 1
            {
                en.hp -= blast_dmg;
                if en.hp <= 0 {
                    en.hp = 0;
                    en.alive = false;
                }
                hits += 1;
            }
        }
        self.push_fx(
            CombatFxKind::FloatingText {
                gx: tx,
                gy: ty,
                text: format!("BOOM -{blast_dmg}"),
                is_good: true,
            },
            750,
        );

        let sabotaged = self.kind == MissionKind::Sabotage
            && (self.objective_pos.0 as i32 - tx as i32).abs() <= 1
            && (self.objective_pos.1 as i32 - ty as i32).abs() <= 1;

        if sabotaged {
            self.objective_done = true;
            self.outcome = MissionOutcome::Victory;
            self.last_log = format!("VICTORY! Sabotage relay destroyed with explosive ({hits} hostiles hit)!");
        } else if self.kind == MissionKind::EliminateAgent
            && self.enemies.iter().any(|e| e.is_agent_target && !e.alive)
        {
            self.objective_done = true;
            self.outcome = MissionOutcome::Victory;
            self.last_log = "VICTORY! Alien Field Agent eliminated in blast!".to_string();
        } else {
            self.last_log = format!("BOOM! Explosive hit {hits} enemy(s) & shredded cover.");
        }
        self.last_log.clone()
    }

    pub fn interact_objective(&mut self) -> String {
        if self.outcome != MissionOutcome::Active {
            return "Engagement ended.".to_string();
        }
        let Some(op) = self.operatives.get(self.selected_op) else {
            return "No operative.".to_string();
        };
        if !op.alive || op.ap == 0 {
            return "No AP left.".to_string();
        }
        let dist = (op.x as i32 - self.objective_pos.0 as i32).abs()
            + (op.y as i32 - self.objective_pos.1 as i32).abs();
        if dist > 1 {
            self.last_log = "Move adjacent to the amber Objective marker first!".to_string();
            return self.last_log.clone();
        }

        self.operatives[self.selected_op].ap -= 1;
        match self.kind {
            MissionKind::Sabotage => {
                self.last_log = "At Relay Node — use Blast (Explosive) to sabotage!".to_string();
            }
            MissionKind::EliminateAgent => {
                self.last_log = "Target must be neutralized via weapon or Blast!".to_string();
            }
            MissionKind::ExtractVip => {
                if !self.vip_escorted {
                    self.vip_escorted = true;
                    self.last_log =
                        "VIP secured! Move operative carrying VIP to any edge tile to extract!"
                            .to_string();
                } else {
                    self.last_log = "Escort VIP to a map edge tile (row/col 0 or 11).".to_string();
                }
            }
            MissionKind::GatherIntel => {
                self.objective_done = true;
                self.outcome = MissionOutcome::Victory;
                self.loot_intel += 12;
                self.last_log = "VICTORY! Intel uplink complete (+20 Intel)!".to_string();
            }
            MissionKind::CollectSupply => {
                self.objective_done = true;
                self.outcome = MissionOutcome::Victory;
                self.loot_salvage += 12;
                self.loot_alloys += 4;
                self.loot_tech += 4;
                self.last_log = "VICTORY! Resistance supply drop secured!".to_string();
            }
            MissionKind::SpreadPropaganda => {
                self.objective_done = true;
                self.outcome = MissionOutcome::Victory;
                self.loot_intel += 10;
                self.last_log = "VICTORY! Resistance broadcast transmitting across sector!".to_string();
            }
        }
        self.last_log.clone()
    }

    fn check_vip_extraction(&mut self) {
        if self.kind == MissionKind::ExtractVip && self.vip_escorted {
            if let Some(op) = self.operatives.get(self.selected_op) {
                if op.alive && (op.x == 0 || op.y == 0 || op.x == GRID_SIZE - 1 || op.y == GRID_SIZE - 1)
                {
                    self.objective_done = true;
                    self.outcome = MissionOutcome::Victory;
                    self.last_log = "VICTORY! VIP safely extracted past perimeter!".to_string();
                }
            }
        }
    }

    pub fn use_medkit(&mut self) -> String {
        if self.medkits_left == 0 {
            self.last_log = "No Medkits remaining!".to_string();
            return self.last_log.clone();
        }
        let Some(op) = self.operatives.get_mut(self.selected_op) else {
            return "No operative.".to_string();
        };
        if !op.alive || op.ap == 0 {
            return "Operative cannot heal now.".to_string();
        }
        if op.hp >= op.max_hp {
            return format!("{} is already at full HP.", op.name);
        }
        let heal_amt = if op.class == OperativeClass::Medic { 6 } else { 4 };
        let hx = op.x;
        let hy = op.y;
        self.medkits_left -= 1;
        op.ap -= 1;
        op.hp = (op.hp + heal_amt).min(op.max_hp);
        let op_name = op.name.clone();
        let op_hp = op.hp;
        let op_max = op.max_hp;
        self.push_fx(CombatFxKind::Heal { gx: hx, gy: hy }, 550);
        self.push_fx(
            CombatFxKind::FloatingText {
                gx: hx,
                gy: hy,
                text: format!("+{heal_amt} HP"),
                is_good: true,
            },
            700,
        );
        self.last_log = format!("Healed {op_name} to {op_hp}/{op_max} HP.");
        self.last_log.clone()
    }

    pub fn toggle_overwatch(&mut self) -> String {
        let Some(op) = self.operatives.get_mut(self.selected_op) else {
            return "No operative.".to_string();
        };
        if !op.alive || op.ap == 0 {
            return "No AP left.".to_string();
        }
        op.ap = 0;
        op.overwatch = true;
        self.last_log = format!("{} entered Overwatch.", op.name);
        self.last_log.clone()
    }

    /// Execute Enemy AI Turn: aliens advance toward threats or exposed Commander, and shoot!
    pub fn end_player_turn(&mut self) -> String {
        if self.outcome != MissionOutcome::Active {
            return self.last_log.clone();
        }

        let mut events = Vec::new();
        for ei in 0..self.enemies.len() {
            if !self.enemies[ei].alive {
                continue;
            }

            // Determine Commander tile equivalent for LOS / proximity targeting
            let cmd_gx = ((self.commander_pos_m.0 + ENGAGEMENT_HALF_M) / TILE_METERS)
                .floor()
                .clamp(0.0, (GRID_SIZE - 1) as f64) as usize;
            let cmd_gy = ((ENGAGEMENT_HALF_M - self.commander_pos_m.1) / TILE_METERS)
                .floor()
                .clamp(0.0, (GRID_SIZE - 1) as f64) as usize;

            let cmd_dist_m =
                self.commander_distance_to_tile(self.enemies[ei].x, self.enemies[ei].y);

            // Step 1: Move closer to nearest living operative (up to 2 tiles) if far
            if let Some((op_idx, _)) = self
                .operatives
                .iter()
                .enumerate()
                .filter(|(_, o)| o.alive)
                .min_by_key(|(_, o)| {
                    (o.x as i32 - self.enemies[ei].x as i32).abs()
                        + (o.y as i32 - self.enemies[ei].y as i32).abs()
                })
            {
                let target_x = self.operatives[op_idx].x as isize;
                let target_y = self.operatives[op_idx].y as isize;
                let mut ex = self.enemies[ei].x as isize;
                let mut ey = self.enemies[ei].y as isize;
                let dist_now = (ex - target_x).abs() + (ey - target_y).abs();
                if dist_now > 3 {
                    for _ in 0..2 {
                        let nx = (ex + (target_x - ex).signum()).clamp(0, (GRID_SIZE - 1) as isize);
                        let ny = (ey + (target_y - ey).signum()).clamp(0, (GRID_SIZE - 1) as isize);
                        if self.cover[ny as usize][nx as usize] != CoverKind::Full
                            && !self.tile_occupied(nx as usize, ny as usize)
                        {
                            ex = nx;
                            ey = ny;
                        }
                    }
                    self.enemies[ei].x = ex as usize;
                    self.enemies[ei].y = ey as usize;
                }
            }

            // Step 2: Shoot exposed Commander if within 100m & closer than nearest operative (or high risk)
            let cmd_dist_after_m =
                self.commander_distance_to_tile(self.enemies[ei].x, self.enemies[ei].y);
            let nearest_op = self
                .operatives
                .iter()
                .enumerate()
                .filter(|(_, o)| o.alive)
                .min_by_key(|(_, o)| {
                    (o.x as i32 - self.enemies[ei].x as i32).abs()
                        + (o.y as i32 - self.enemies[ei].y as i32).abs()
                })
                .map(|(i, _)| i);

            let nearest_op_dist_m = nearest_op
                .map(|idx| {
                    let o = &self.operatives[idx];
                    (((o.x as i32 - self.enemies[ei].x as i32).abs()
                        + (o.y as i32 - self.enemies[ei].y as i32).abs())
                        as f64)
                        * TILE_METERS
                })
                .unwrap_or(999.0);

            // If Commander rushed ahead of the squad within 100m, alien prioritizes shooting the Commander!
            if cmd_dist_after_m.min(cmd_dist_m) <= 100.0 && cmd_dist_after_m < nearest_op_dist_m {
                let cmd_cov = self.best_adjacent_cover_penalty(cmd_gx, cmd_gy);
                let hit_pct = (self.enemies[ei].aim - cmd_cov).clamp(25, 92);
                let roll = (next_rand(&mut self.rng_state) % 100) as i32;
                if roll < hit_pct {
                    self.outcome = MissionOutcome::CommanderHitFailed;
                    self.last_log = format!(
                        "MISSION FAILED: {} shot the Commander! Operatives popped smoke & extracted you.",
                        self.enemies[ei].name
                    );
                    return self.last_log.clone();
                } else {
                    events.push(format!("{} missed Commander ({hit_pct}%)", self.enemies[ei].name));
                    continue;
                }
            }

            // Otherwise shoot nearest operative in range
            if let Some(op_idx) = nearest_op {
                let ox = self.operatives[op_idx].x;
                let oy = self.operatives[op_idx].y;
                let d_tiles = (ox as i32 - self.enemies[ei].x as i32).abs()
                    + (oy as i32 - self.enemies[ei].y as i32).abs();
                if d_tiles <= self.enemies[ei].range_tiles {
                    let hit_pct = self.compute_hit_chance(&self.enemies[ei], ox, oy);
                    let roll = (next_rand(&mut self.rng_state) % 100) as i32;
                    let dmg = self.enemies[ei].weapon_dmg;
                    let ex = self.enemies[ei].x;
                    let ey = self.enemies[ei].y;
                    let hit = roll < hit_pct;
                    self.push_fx(
                        CombatFxKind::Tracer {
                            from: (ex as f64 + 0.5, ey as f64 + 0.5),
                            to: (ox as f64 + 0.5, oy as f64 + 0.5),
                            hit,
                            is_enemy: true,
                        },
                        360,
                    );
                    if hit {
                        self.push_fx(
                            CombatFxKind::FloatingText {
                                gx: ox,
                                gy: oy,
                                text: format!("-{dmg}"),
                                is_good: false,
                            },
                            700,
                        );
                        self.operatives[op_idx].hp -= dmg;
                        if self.operatives[op_idx].hp <= 0 {
                            self.operatives[op_idx].hp = 0;
                            self.operatives[op_idx].alive = false;
                            events.push(format!("{} downed {}!", self.enemies[ei].name, self.operatives[op_idx].name));
                        } else {
                            events.push(format!("{} hit {} (-{dmg} HP)", self.enemies[ei].name, self.operatives[op_idx].name));
                        }
                    } else {
                        events.push(format!("{} missed {}", self.enemies[ei].name, self.operatives[op_idx].name));
                    }
                }
            }
        }

        self.check_squad_wiped();
        if self.outcome == MissionOutcome::Active {
            self.turn += 1;
            self.refresh_squad_ap();
            self.last_log = if events.is_empty() {
                format!("Turn {}: Aliens repositioned.", self.turn)
            } else {
                format!("Turn {}: {}", self.turn, events.join("; "))
            };
        }
        self.last_log.clone()
    }

    /// Directly trigger an alien Commander shot test helper / high-exposure check.
    pub fn check_squad_wiped(&mut self) {
        if self.operatives.iter().all(|o| !o.alive) {
            self.outcome = MissionOutcome::SquadWipedFailed;
            self.last_log = "MISSION FAILED: All field operatives incapacitated.".to_string();
        }
    }

    pub fn apply_mission_outcome(&mut self, cell: &mut CellState) -> String {
        if self.outcome == MissionOutcome::Active || self.outcome_recorded {
            return String::new();
        }
        self.outcome_recorded = true;
        cell.inventory.explosives = self.explosives_left;
        cell.inventory.medkits = self.medkits_left;

        // Sync surviving operative HP (injured ops recover back at Home Base later)
        for fop in &self.operatives {
            if let Some(op) = cell.operatives.iter_mut().find(|o| o.id == fop.id) {
                op.hp = if fop.alive { fop.hp.max(1) } else { 1 };
                if self.outcome == MissionOutcome::Victory {
                    op.xp += 15;
                    if op.xp >= u32::from(op.rank) * 30 {
                        op.rank += 1;
                        op.max_hp += 1;
                        op.hp = op.max_hp;
                        op.aim = (op.aim + 3).min(95);
                    }
                }
            }
        }

        if let Some(ref did) = self.directive_id {
            if let Some(dir) = cell.directives.iter_mut().find(|d| &d.id == did) {
                match self.outcome {
                    MissionOutcome::Victory => dir.status = DirectiveStatus::Completed,
                    MissionOutcome::CommanderHitFailed | MissionOutcome::SquadWipedFailed => {
                        dir.status = DirectiveStatus::Failed;
                    }
                    MissionOutcome::Escaped => dir.status = DirectiveStatus::Escaped,
                    MissionOutcome::Active => {}
                }
            }
        }

        match self.outcome {
            MissionOutcome::Victory => {
                cell.missions_won += 1;
                cell.resources.salvage += self.loot_salvage;
                cell.resources.alloys += self.loot_alloys;
                cell.resources.electronics += self.loot_tech;
                cell.resources.intel += self.loot_intel;
                cell.resources.regional_spec += self.loot_regional_spec;
                cell.heal_roster_at_base();
                let story_note = self
                    .directive_id
                    .as_deref()
                    .and_then(|did| cell.advance_story_if_applicable(did));
                let mut msg = format!(
                    "Mission Complete! +{} Salvage, +{} Alloys, +{} Tech, +{} Intel",
                    self.loot_salvage, self.loot_alloys, self.loot_tech, self.loot_intel
                );
                if let Some(sn) = story_note {
                    msg = format!("{msg} · {sn}");
                }
                msg
            }
            MissionOutcome::CommanderHitFailed => {
                cell.missions_failed += 1;
                "Commander shot — squad extracted you back to Home Base.".to_string()
            }
            MissionOutcome::SquadWipedFailed => {
                cell.missions_failed += 1;
                "Squad overwhelmed — Emergency evaced to Home Base.".to_string()
            }
            MissionOutcome::Escaped => {
                cell.missions_escaped += 1;
                let partial_salvage = self.loot_salvage / 3;
                cell.resources.salvage += partial_salvage;
                format!("Escaped perimeter safely (+{partial_salvage} Salvage recovered).")
            }
            MissionOutcome::Active => String::new(),
        }
    }
}

fn next_rand(state: &mut u64) -> u64 {
    let mut x = *state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    *state = x;
    x
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geo::offset_point;

    #[test]
    fn command_range_controls_ap_and_perimeter_escape_works() {
        let cell = CellState::default();
        let mut mission = TacticalMission::new(MissionKind::GatherIntel, &cell);
        // Move operative far beyond 90m command range -> should get 1 AP next refresh
        mission.operatives[0].x = 0;
        mission.operatives[0].y = 0;
        mission.refresh_squad_ap();
        assert_eq!(mission.operatives[0].ap, 1, "Outside 90m command range must drop to 1 AP");

        // Moving physically outside 120m half-extent triggers Escaped
        let outside = offset_point(mission.origin, 135.0, 0.0);
        let escaped = mission.update_commander_gps(outside);
        assert!(escaped);
        assert_eq!(mission.outcome, MissionOutcome::Escaped);
    }

    #[test]
    fn sabotage_victory_with_crafted_explosive_works() {
        let mut cell = CellState::default();
        cell.inventory.explosives = 2;
        let mut mission = TacticalMission::new(MissionKind::Sabotage, &cell);
        mission.operatives[0].x = mission.objective_pos.0;
        mission.operatives[0].y = mission.objective_pos.1 + 1;
        mission.operatives[0].ap = 2;

        let msg = mission.throw_explosive(mission.objective_pos.0, mission.objective_pos.1);
        assert!(msg.contains("VICTORY"));
        assert_eq!(mission.outcome, MissionOutcome::Victory);
    }

    #[test]
    fn commander_shot_ends_mission_in_immediate_failure() {
        let cell = CellState::default();
        let mut mission = TacticalMission::new(MissionKind::GatherIntel, &cell);
        // Place Commander right next to an alien with 100% exposure while operatives are far away
        mission.operatives.iter_mut().for_each(|o| {
            o.x = 0;
            o.y = 11;
        });
        mission.enemies[0].x = 6;
        mission.enemies[0].y = 6;
        mission.enemies[0].aim = 100;
        mission.cover[6][6] = CoverKind::None;
        // Put Commander 10m away from enemy[0]
        let near_en = offset_point(mission.origin, 0.0, 0.0);
        mission.update_commander_gps(near_en);
        mission.commander_pos_m = TacticalMission::tile_center_meters(6, 5);
        // Ensure zero cover around commander tile (6,5)
        for dy in -1isize..=1 {
            for dx in -1isize..=1 {
                mission.cover[(5 + dy) as usize][(6 + dx) as usize] = CoverKind::None;
            }
        }
        // Try enemy turns until alien shot rolls (< 92% hits almost always on first roll)
        for _ in 0..5 {
            if mission.outcome == MissionOutcome::CommanderHitFailed {
                break;
            }
            mission.end_player_turn();
        }
        assert_eq!(mission.outcome, MissionOutcome::CommanderHitFailed);
    }

    #[test]
    fn directive_mission_staging_and_ironman_serialization_work() {
        let hb = GeoPoint {
            lat: 51.5074,
            lon: -0.1278,
        };
        let pool = crate::state::generate_initial_recruit_pool(hb, 3);
        let recruits = pool.into_iter().take(4).collect();
        let now = 1_760_000_000;
        let mut cell = CellState::create_new_cell("Ironman-01".to_string(), hb, recruits, now);
        let dir = cell.directives[0].clone();
        cell.current_gps = dir.start_gps;
        let ids: Vec<String> = cell.operatives.iter().map(|o| o.id.clone()).collect();

        let mission = TacticalMission::from_directive(&dir, &ids, &cell);
        assert_eq!(mission.origin, dir.start_gps);
        assert_eq!(mission.operatives.len(), 4);
        assert_eq!(mission.directive_id.as_deref(), Some(dir.id.as_str()));

        cell.active_mission = Some(mission);
        let json = serde_json::to_string(&cell).expect("serialize");
        let restored: CellState = serde_json::from_str(&json).expect("deserialize");
        assert!(restored.active_mission.is_some());
        assert_eq!(restored.active_mission.unwrap().codename, dir.codename);
    }

    #[test]
    fn v02_class_perks_fx_and_story_campaign_progression_work() {
        let hb = GeoPoint {
            lat: 51.5074,
            lon: -0.1278,
        };
        let pool = crate::state::generate_initial_recruit_pool(hb, 1);
        let recruits = pool.into_iter().take(4).collect();
        let now = 1_760_000_000;
        let mut cell = CellState::create_new_cell("StoryCell".to_string(), hb, recruits, now);
        assert_eq!(cell.story_act, 1);
        assert!(cell.directives[0].is_story);
        assert_eq!(cell.directives[0].story_act, 1);

        // Act 1 -> Act 2 -> Act 3 unlocks max_team_size == 5
        for expected_act in 1..=3u8 {
            let story_dir = cell.directives.iter().find(|d| d.is_story && d.story_act == expected_act).unwrap().clone();
            let ids: Vec<String> = cell.operatives.iter().map(|o| o.id.clone()).collect();
            let mut m = TacticalMission::from_directive(&story_dir, &ids, &cell);
            m.outcome = MissionOutcome::Victory;
            let _ = m.apply_mission_outcome(&mut cell);
        }
        assert_eq!(cell.story_act, 4);
        assert_eq!(cell.max_team_size, 5, "Act 3 clear must upgrade max team size to 5");

        // Demolitions blast deals 7 DMG and emits Blast + FloatingText FX
        cell.inventory.explosives = 1;
        cell.inventory.medkits = 1;
        let mut t = TacticalMission::new(MissionKind::GatherIntel, &cell);
        t.operatives[0].class = OperativeClass::Demolitions;
        t.operatives[0].x = 4;
        t.operatives[0].y = 4;
        t.enemies[0].x = 5;
        t.enemies[0].y = 4;
        t.enemies[0].hp = 7;
        t.throw_explosive(5, 4);
        assert!(!t.enemies[0].alive, "Demolitions Heavy Ordnance should deal 7 blast DMG");
        let fx = t.take_pending_fx();
        assert!(fx.len() >= 2);
        assert!(!t.reachable_tiles_for_selected().is_empty() || t.operatives[0].ap == 0);
    }
}
