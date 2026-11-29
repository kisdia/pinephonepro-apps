//! Persistent simulation: Automaton colonies, customizable Spaceship base,
//! Transport Tycoon routes, EVE regional order book, permanent planet edits,
//! and Ed25519 + SHA-256 hash-chained P2P sync state.

use std::collections::{BTreeMap, HashSet, VecDeque};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::creatures::{CreatureCard, Rarity, evolve_creature, spawn_wild_creature, starter_collection};
use crate::identity::{PlayerIdentity, verify_signature};
use crate::procgen::{Biome, GENESIS_SEED, ResourceKind, SecurityZone, StarSystem, generate_sector, sector_key};
use crate::rng::SplitMix64;
use crate::ship::{AccommodationBay, AccommodationKind, EquipmentItem, EquipmentKind, ShipHull, Spaceship};
use crate::tcg::{BattleOutcome, BattleReward, EncounterKind, ShipCombatBonuses};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum RouteKind {
    RailLine,
    SkyLift,
    JumpGate,
}

impl RouteKind {
    pub fn label(self) -> &'static str {
        match self {
            Self::RailLine => "Maglev Rail",
            Self::SkyLift => "Orbital Sky-Lift",
            Self::JumpGate => "Player Jump-Gate",
        }
    }

    pub fn build_cost(self) -> (i64, u32) {
        match self {
            Self::RailLine => (90, 3),
            Self::SkyLift => (160, 5),
            Self::JumpGate => (320, 8),
        }
    }

    pub fn payout_per_delivery(self) -> i64 {
        match self {
            Self::RailLine => 26,
            Self::SkyLift => 44,
            Self::JumpGate => 85,
        }
    }

    pub fn speed_per_tick(self) -> u8 {
        match self {
            Self::RailLine => 25,
            Self::SkyLift => 34,
            Self::JumpGate => 50,
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Outpost {
    pub id: u64,
    pub name: String,
    pub sector: (i32, i32),
    pub system_idx: usize,
    pub planet_idx: usize,
    pub tile_x: u8,
    pub tile_y: u8,
    pub resource: ResourceKind,
    pub richness: u8,
    pub lab_level: u8,
    #[serde(alias = "colonists")]
    pub automatons: u8,
    pub morale: i32,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct TransportRoute {
    pub id: u64,
    pub kind: RouteKind,
    pub sector: (i32, i32),
    pub from_sys_idx: usize,
    pub to_sys_idx: usize,
    pub from_name: String,
    pub to_name: String,
    pub cargo: ResourceKind,
    pub progress: u8,
    pub total_deliveries: u32,
    pub total_tolls_earned: i64,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MarketOrder {
    pub id: String,
    pub seller_id: String,
    #[serde(default)]
    pub seller_pubkey: String,
    #[serde(default)]
    pub signature: String,
    pub sector: (i32, i32),
    pub system_name: String,
    pub resource: ResourceKind,
    pub is_buy: bool,
    pub qty: u32,
    pub unit_price: i64,
    #[serde(default)]
    pub filled: bool,
}

impl MarketOrder {
    pub fn signable_bytes(&self) -> String {
        format!(
            "order:{}:{}:{}:{}:{}:{}:{}:{}:{}",
            self.id,
            self.seller_id,
            self.sector.0,
            self.sector.1,
            self.system_name,
            self.resource.short(),
            self.is_buy,
            self.qty,
            self.unit_price
        )
    }

    pub fn verify_sig(&self) -> bool {
        if self.seller_pubkey.is_empty() {
            return false;
        }
        verify_signature(&self.seller_pubkey, self.signable_bytes().as_bytes(), &self.signature)
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub enum WorldEvent {
    SectorScanned { sector: (i32, i32), player: String },
    SystemJumped { sector: (i32, i32), system_name: String },
    OutpostFounded {
        outpost_id: u64,
        name: String,
        sector: (i32, i32),
        system_idx: usize,
        planet_idx: usize,
        tile_x: u8,
        tile_y: u8,
        resource: ResourceKind,
        system_name: String,
    },
    LabUpgraded { outpost_id: u64, new_level: u8 },
    RouteBuilt { route_id: u64, kind: RouteKind, from: String, to: String },
    PlanetTerraformed {
        #[serde(default)]
        sector: (i32, i32),
        #[serde(default)]
        system_idx: usize,
        #[serde(default)]
        planet_idx: usize,
        planet_name: String,
        from: Biome,
        to: Biome,
    },
    CreatureEvolved { uid: u64, summary: String },
    ShipUpgraded { hull: ShipHull, detail: String },
    EquipmentCrafted { uid: u64, name: String },
    MarketTraded { kind: ResourceKind, bought: bool, qty: u32, total_credits: i64 },
    OrderPosted { order_id: String, summary: String },
    OrderFilled { order_id: String, summary: String },
    BattleResolved { encounter: String, victory: bool, summary: String },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct EventEnvelope {
    pub seq: u64,
    pub tick: u64,
    pub prev_hash: String,
    pub event_hash: String,
    #[serde(default)]
    pub author_pubkey: String,
    #[serde(default)]
    pub signature: String,
    #[serde(default)]
    pub sector: (i32, i32),
    pub payload: WorldEvent,
}

impl EventEnvelope {
    pub fn compute_hash(seq: u64, tick: u64, prev_hash: &str, payload: &WorldEvent) -> String {
        let json = serde_json::to_string(payload).unwrap_or_default();
        let mut hasher = Sha256::new();
        hasher.update(seq.to_le_bytes());
        hasher.update(tick.to_le_bytes());
        hasher.update(prev_hash.as_bytes());
        hasher.update(json.as_bytes());
        let digest = hasher.finalize();
        let mut hex = String::with_capacity(32);
        for b in &digest[..16] {
            hex.push_str(&format!("{b:02x}"));
        }
        hex
    }

    pub fn signature_message(seq: u64, tick: u64, prev_hash: &str, event_hash: &str) -> String {
        format!("shardline:v2:{seq}:{tick}:{prev_hash}:{event_hash}")
    }
}

pub fn verify_envelope_signature(env: &EventEnvelope) -> bool {
    let expected_hash = EventEnvelope::compute_hash(env.seq, env.tick, &env.prev_hash, &env.payload);
    if env.event_hash != expected_hash {
        return false;
    }
    if env.author_pubkey.is_empty() {
        return false;
    }
    let msg = EventEnvelope::signature_message(env.seq, env.tick, &env.prev_hash, &env.event_hash);
    verify_signature(&env.author_pubkey, msg.as_bytes(), &env.signature)
}

pub fn verify_event_chain(chain: &[EventEnvelope]) -> bool {
    let mut expected_prev = "GENESIS".to_string();
    for (idx, env) in chain.iter().enumerate() {
        if env.seq != (idx as u64) + 1 {
            return false;
        }
        if env.prev_hash != expected_prev {
            return false;
        }
        let expected_hash =
            EventEnvelope::compute_hash(env.seq, env.tick, &env.prev_hash, &env.payload);
        if env.event_hash != expected_hash {
            return false;
        }
        if !env.author_pubkey.is_empty() && !verify_envelope_signature(env) {
            return false;
        }
        expected_prev = env.event_hash.clone();
    }
    true
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SyncPayload {
    pub player_id: String,
    pub pubkey_hex: String,
    pub sector: (i32, i32),
    pub events: Vec<EventEnvelope>,
    pub orders: Vec<MarketOrder>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct SyncMergeStats {
    pub accepted_events: usize,
    pub rejected_events: usize,
    pub accepted_orders: usize,
}

pub fn current_unix_secs() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct WorldState {
    pub player_id: String,
    #[serde(default)]
    pub pubkey_hex: String,
    pub credits: i64,
    pub inventory: BTreeMap<ResourceKind, u32>,
    #[serde(default)]
    pub ship: Spaceship,
    #[serde(default)]
    pub equipment_stash: Vec<EquipmentItem>,
    pub collection: Vec<CreatureCard>,
    pub active_deck_uids: Vec<u64>,
    pub sector_coords: (i32, i32),
    pub sectors: BTreeMap<String, Vec<StarSystem>>,
    pub current_system_idx: usize,
    pub selected_planet_idx: usize,
    pub selected_tile: (u8, u8),
    pub outposts: Vec<Outpost>,
    pub routes: Vec<TransportRoute>,
    #[serde(default)]
    pub market_orders: Vec<MarketOrder>,
    #[serde(default)]
    pub remote_peers_seen: Vec<String>,
    #[serde(default)]
    pub synced_event_hashes: Vec<String>,
    #[serde(default)]
    pub last_tick_unix: u64,
    #[serde(default)]
    pub relay_url: String,
    pub tick: u64,
    pub chronicle: Vec<String>,
    pub event_chain: Vec<EventEnvelope>,
    pub next_uid: u64,
}

impl WorldState {
    pub fn new_genesis() -> Self {
        let collection = starter_collection();
        let active_deck_uids: Vec<u64> = collection.iter().map(|c| c.uid).collect();
        let mut inventory = BTreeMap::new();
        inventory.insert(ResourceKind::Ferrite, 8);
        inventory.insert(ResourceKind::CryoSalt, 3);
        inventory.insert(ResourceKind::AetherGas, 2);
        inventory.insert(ResourceKind::BioSpore, 2);
        inventory.insert(ResourceKind::VoidShard, 1);

        let mut sectors = BTreeMap::new();
        let sec0 = generate_sector(0, 0);
        let default_orders = Self::initial_orders();
        sectors.insert(sector_key(0, 0), sec0);

        let equipment_stash = vec![EquipmentItem {
            uid: 50,
            name: "Surplus Aegis Deflector".to_string(),
            kind: EquipmentKind::AegisDeflector,
            rarity: Rarity::Uncommon,
            power: 1,
        }];

        Self {
            player_id: "did:shard:local".to_string(),
            pubkey_hex: String::new(),
            credits: 280,
            inventory,
            ship: Spaceship::new_starter(),
            equipment_stash,
            collection,
            active_deck_uids,
            sector_coords: (0, 0),
            sectors,
            current_system_idx: 0,
            selected_planet_idx: 0,
            selected_tile: (2, 2),
            outposts: Vec::new(),
            routes: Vec::new(),
            market_orders: default_orders,
            remote_peers_seen: Vec::new(),
            synced_event_hashes: Vec::new(),
            last_tick_unix: current_unix_secs(),
            relay_url: "127.0.0.1:41733".to_string(),
            tick: 1,
            chronicle: vec![
                "Tick 1: Pioneer arrived in Sector (0,0) aboard ISS Pioneer with 10 starter creatures.".to_string(),
            ],
            event_chain: Vec::new(),
            next_uid: 1000,
        }
    }

    fn initial_orders() -> Vec<MarketOrder> {
        vec![
            MarketOrder {
                id: "npc-ord-1".to_string(),
                seller_id: "did:shard:guild-exchange".to_string(),
                seller_pubkey: String::new(),
                signature: String::new(),
                sector: (0, 0),
                system_name: "Aegis Prime".to_string(),
                resource: ResourceKind::Ferrite,
                is_buy: false,
                qty: 5,
                unit_price: 12,
                filled: false,
            },
            MarketOrder {
                id: "npc-ord-2".to_string(),
                seller_id: "did:shard:outer-cartel".to_string(),
                seller_pubkey: String::new(),
                signature: String::new(),
                sector: (0, 0),
                system_name: "Aegis Prime".to_string(),
                resource: ResourceKind::VoidShard,
                is_buy: true,
                qty: 2,
                unit_price: 68,
                filled: false,
            },
        ]
    }

    pub fn bind_identity(&mut self, identity: &PlayerIdentity) {
        self.player_id = identity.player_id.clone();
        self.pubkey_hex = identity.pubkey_hex.clone();
        if self.market_orders.is_empty() {
            self.market_orders = Self::initial_orders();
        }
        if self.relay_url.is_empty() {
            self.relay_url = "127.0.0.1:41733".to_string();
        }
    }

    pub fn build_sync_payload(&self) -> SyncPayload {
        SyncPayload {
            player_id: self.player_id.clone(),
            pubkey_hex: self.pubkey_hex.clone(),
            sector: self.sector_coords,
            events: self.event_chain.clone(),
            orders: self.market_orders.clone(),
        }
    }

    pub fn ensure_sector(&mut self, sx: i32, sy: i32) {
        let key = sector_key(sx, sy);
        if !self.sectors.contains_key(&key) {
            self.sectors.insert(key, generate_sector(sx, sy));
        }
    }

    pub fn current_sector(&self) -> &[StarSystem] {
        let key = sector_key(self.sector_coords.0, self.sector_coords.1);
        self.sectors.get(&key).map(|v| v.as_slice()).unwrap_or(&[])
    }

    pub fn current_system(&self) -> Option<&StarSystem> {
        self.current_sector().get(self.current_system_idx)
    }

    pub fn current_planet(&self) -> Option<&crate::procgen::Planet> {
        self.current_system()?.planets.get(self.selected_planet_idx)
    }

    pub fn resource_qty(&self, kind: ResourceKind) -> u32 {
        *self.inventory.get(&kind).unwrap_or(&0)
    }

    pub fn used_cargo(&self) -> u32 {
        self.inventory.values().sum()
    }

    fn add_resource(&mut self, kind: ResourceKind, delta: u32) {
        let cur = self.resource_qty(kind);
        self.inventory.insert(kind, cur.saturating_add(delta));
    }

    fn add_resource_capped(&mut self, kind: ResourceKind, delta: u32) -> u32 {
        let cap = self.ship.cargo_capacity();
        let used = self.used_cargo();
        let room = cap.saturating_sub(used);
        let actual = delta.min(room);
        if actual > 0 {
            self.add_resource(kind, actual);
        }
        actual
    }

    fn consume_resource(&mut self, kind: ResourceKind, qty: u32) -> Result<(), String> {
        let cur = self.resource_qty(kind);
        if cur < qty {
            return Err(format!("Need {qty} {}, have {cur}.", kind.label()));
        }
        self.inventory.insert(kind, cur - qty);
        Ok(())
    }

    pub fn ship_combat_bonuses(&self) -> ShipCombatBonuses {
        ShipCombatBonuses {
            max_hp: self.ship.commander_max_hp(),
            hero_power_bonus: self.ship.hero_power_bonus(),
            first_summon_buff: self.ship.first_summon_buff(),
            capture_rarity_bonus: self.ship.capture_rarity_bonus(),
        }
    }

    pub fn record_event(
        &mut self,
        identity: Option<&PlayerIdentity>,
        payload: WorldEvent,
        chronicle_line: String,
    ) {
        let seq = (self.event_chain.len() as u64) + 1;
        let prev_hash = self
            .event_chain
            .last()
            .map(|e| e.event_hash.clone())
            .unwrap_or_else(|| "GENESIS".to_string());
        let event_hash = EventEnvelope::compute_hash(seq, self.tick, &prev_hash, &payload);
        let (author_pubkey, signature) = if let Some(id) = identity {
            let msg = EventEnvelope::signature_message(seq, self.tick, &prev_hash, &event_hash);
            (id.pubkey_hex.clone(), id.sign_text(&msg))
        } else {
            (String::new(), String::new())
        };
        self.event_chain.push(EventEnvelope {
            seq,
            tick: self.tick,
            prev_hash,
            event_hash,
            author_pubkey,
            signature,
            sector: self.sector_coords,
            payload,
        });
        self.chronicle.push(format!("Tick {}: {chronicle_line}", self.tick));
        if self.chronicle.len() > 80 {
            let excess = self.chronicle.len() - 80;
            self.chronicle.drain(0..excess);
        }
    }

    pub fn active_deck(&self) -> Vec<CreatureCard> {
        let mut out: Vec<CreatureCard> = self
            .collection
            .iter()
            .filter(|c| self.active_deck_uids.contains(&c.uid))
            .cloned()
            .collect();
        if out.is_empty() && !self.collection.is_empty() {
            out.extend(self.collection.iter().take(8).cloned());
        }
        out
    }

    pub fn toggle_deck_card(&mut self, uid: u64) -> Result<bool, String> {
        if let Some(pos) = self.active_deck_uids.iter().position(|id| *id == uid) {
            if self.active_deck_uids.len() <= 4 {
                return Err("Keep at least 4 cards in your active deck.".to_string());
            }
            self.active_deck_uids.remove(pos);
            Ok(false)
        } else {
            if self.active_deck_uids.len() >= 12 {
                return Err("Deck max is 12 cards.".to_string());
            }
            self.active_deck_uids.push(uid);
            Ok(true)
        }
    }

    pub fn pan_sector(&mut self, dx: i32, dy: i32) {
        let nx = self.sector_coords.0 + dx;
        let ny = self.sector_coords.1 + dy;
        self.ensure_sector(nx, ny);
        self.sector_coords = (nx, ny);
        self.current_system_idx = 0;
        self.selected_planet_idx = 0;
        self.selected_tile = (2, 2);
    }

    pub fn scan_current_sector(&mut self, identity: Option<&PlayerIdentity>) -> String {
        let key = sector_key(self.sector_coords.0, self.sector_coords.1);
        self.ensure_sector(self.sector_coords.0, self.sector_coords.1);
        let mut newly_discovered = 0usize;
        if let Some(systems) = self.sectors.get_mut(&key) {
            for sys in systems.iter_mut() {
                if !sys.discovered {
                    sys.discovered = true;
                    newly_discovered += 1;
                }
                for p in &mut sys.planets {
                    if p.discoverer.is_none() {
                        p.discoverer = Some(self.player_id.clone());
                    }
                }
            }
        }
        let bonus = (newly_discovered as i64) * 15;
        self.credits += bonus;
        let msg = if newly_discovered > 0 {
            format!(
                "Scanned Sector ({},{}) — mapped {newly_discovered} systems (+{bonus}cr).",
                self.sector_coords.0, self.sector_coords.1
            )
        } else {
            format!(
                "Sector ({},{}) already mapped.",
                self.sector_coords.0, self.sector_coords.1
            )
        };
        if newly_discovered > 0 {
            self.record_event(
                identity,
                WorldEvent::SectorScanned {
                    sector: self.sector_coords,
                    player: self.player_id.clone(),
                },
                msg.clone(),
            );
        }
        msg
    }

    pub fn can_jump_to(&self, target_idx: usize) -> bool {
        if target_idx == self.current_system_idx {
            return true;
        }
        let sector = self.current_sector();
        if target_idx >= sector.len() {
            return false;
        }
        // Check player Jump-Gate direct bridge
        if self.routes.iter().any(|r| {
            r.kind == RouteKind::JumpGate
                && r.sector == self.sector_coords
                && ((r.from_sys_idx == self.current_system_idx && r.to_sys_idx == target_idx)
                    || (r.to_sys_idx == self.current_system_idx && r.from_sys_idx == target_idx))
        }) {
            return true;
        }
        // BFS hop distance within ship warp_range()
        let max_hops = self.ship.warp_range();
        let mut visited = HashSet::new();
        let mut q = VecDeque::new();
        visited.insert(self.current_system_idx);
        q.push_back((self.current_system_idx, 0usize));
        while let Some((node, dist)) = q.pop_front() {
            if dist >= max_hops {
                continue;
            }
            for &nb in &sector[node].neighbors {
                if nb == target_idx {
                    return true;
                }
                if visited.insert(nb) {
                    q.push_back((nb, dist + 1));
                }
            }
        }
        false
    }

    pub fn jump_to_system(
        &mut self,
        identity: Option<&PlayerIdentity>,
        target_idx: usize,
    ) -> Result<String, String> {
        if target_idx >= self.current_sector().len() {
            return Err("Unknown star system.".to_string());
        }
        if !self.can_jump_to(target_idx) {
            return Err("Out of warp range (equip Warp Coil or build Jump-Gate).".to_string());
        }
        self.current_system_idx = target_idx;
        self.selected_planet_idx = 0;
        self.selected_tile = (2, 2);
        let key = sector_key(self.sector_coords.0, self.sector_coords.1);
        let name = if let Some(systems) = self.sectors.get_mut(&key) {
            systems[target_idx].discovered = true;
            systems[target_idx].name.clone()
        } else {
            "Unknown".to_string()
        };
        self.record_event(
            identity,
            WorldEvent::SystemJumped {
                sector: self.sector_coords,
                system_name: name.clone(),
            },
            format!("Jumped to {name}."),
        );
        Ok(format!("Arrived at {name}."))
    }

    pub fn market_price(&self, kind: ResourceKind) -> (i64, i64) {
        let base = kind.base_price();
        let zone_mod = match self.current_system().map(|s| s.zone).unwrap_or(SecurityZone::HighSec) {
            SecurityZone::HighSec => 0,
            SecurityZone::LowSec => 4,
            SecurityZone::NullSec => 10,
        };
        let native_discount = match self.current_planet().map(|p| p.biome.native_resource()) {
            Some(nat) if nat == kind => -4,
            _ => 2,
        };
        let buy = (base + zone_mod + native_discount + 3).max(6);
        let sell = (buy - 4).max(4);
        (buy, sell)
    }

    pub fn market_trade(
        &mut self,
        identity: Option<&PlayerIdentity>,
        kind: ResourceKind,
        buy: bool,
        qty: u32,
    ) -> Result<String, String> {
        if qty == 0 {
            return Err("Quantity must be > 0.".to_string());
        }
        let (buy_p, sell_p) = self.market_price(kind);
        let total = if buy {
            let cost = buy_p * (qty as i64);
            if self.credits < cost {
                return Err(format!("Need {cost}cr to buy {qty} {}.", kind.label()));
            }
            if self.used_cargo() + qty > self.ship.cargo_capacity() {
                return Err("Ship Cargo Hold is full (install/upgrade Cargo Hold).".to_string());
            }
            self.credits -= cost;
            self.add_resource(kind, qty);
            cost
        } else {
            self.consume_resource(kind, qty)?;
            let earn = sell_p * (qty as i64);
            self.credits += earn;
            earn
        };
        let verb = if buy { "Bought" } else { "Sold" };
        let msg = format!("{verb} {qty}x {} for {total}cr.", kind.label());
        self.record_event(
            identity,
            WorldEvent::MarketTraded {
                kind,
                bought: buy,
                qty,
                total_credits: total,
            },
            msg.clone(),
        );
        Ok(msg)
    }

    pub fn post_market_order(
        &mut self,
        identity: Option<&PlayerIdentity>,
        is_buy: bool,
        resource: ResourceKind,
        qty: u32,
        unit_price: i64,
    ) -> Result<String, String> {
        if qty == 0 || unit_price <= 0 {
            return Err("Qty and unit price must be > 0.".to_string());
        }
        let total = unit_price * (qty as i64);
        if is_buy {
            if self.credits < total {
                return Err(format!("Escrow needs {total}cr."));
            }
            self.credits -= total;
        } else {
            self.consume_resource(resource, qty)?;
        }
        let sys_name = self
            .current_system()
            .map(|s| s.name.clone())
            .unwrap_or_else(|| "Aegis Prime".to_string());
        let id_num = self.next_uid;
        self.next_uid += 1;
        let ord_id = format!("{}-{id_num}", self.player_id);
        let mut ord = MarketOrder {
            id: ord_id.clone(),
            seller_id: self.player_id.clone(),
            seller_pubkey: identity.map(|i| i.pubkey_hex.clone()).unwrap_or_default(),
            signature: String::new(),
            sector: self.sector_coords,
            system_name: sys_name.clone(),
            resource,
            is_buy,
            qty,
            unit_price,
            filled: false,
        };
        if let Some(id) = identity {
            ord.signature = id.sign_text(&ord.signable_bytes());
        }
        let side_str = if is_buy { "BUY" } else { "SELL" };
        let summary = format!(
            "{side_str} {qty}x {} @ {unit_price}cr in {sys_name}",
            resource.short()
        );
        self.market_orders.push(ord);
        self.record_event(
            identity,
            WorldEvent::OrderPosted {
                order_id: ord_id,
                summary: summary.clone(),
            },
            format!("Posted order: {summary}"),
        );
        Ok(format!("Order live: {summary}"))
    }

    pub fn fill_market_order(
        &mut self,
        identity: Option<&PlayerIdentity>,
        order_id: &str,
    ) -> Result<String, String> {
        let idx = self
            .market_orders
            .iter()
            .position(|o| o.id == order_id)
            .ok_or("Order not found.")?;
        if self.market_orders[idx].filled {
            return Err("Order already filled.".to_string());
        }
        let ord = self.market_orders[idx].clone();
        let total = ord.unit_price * (ord.qty as i64);

        if ord.is_buy {
            // Maker wants to buy `resource` -> filler delivers `resource` and earns credits
            self.consume_resource(ord.resource, ord.qty)?;
            self.credits += total;
        } else {
            // Maker is selling `resource` -> filler pays credits and receives `resource`
            if self.credits < total {
                return Err(format!("Need {total}cr to fill order."));
            }
            if self.used_cargo() + ord.qty > self.ship.cargo_capacity() {
                return Err("Ship Cargo Hold full.".to_string());
            }
            self.credits -= total;
            self.add_resource(ord.resource, ord.qty);
        }

        self.market_orders[idx].filled = true;
        let summary = format!(
            "Filled {}x {} @ {}cr ({}cr)",
            ord.qty,
            ord.resource.short(),
            ord.unit_price,
            total
        );
        self.record_event(
            identity,
            WorldEvent::OrderFilled {
                order_id: ord.id,
                summary: summary.clone(),
            },
            summary.clone(),
        );
        Ok(summary)
    }

    pub fn build_outpost(
        &mut self,
        identity: Option<&PlayerIdentity>,
        tile_x: u8,
        tile_y: u8,
    ) -> Result<String, String> {
        if self.outposts.iter().any(|o| {
            o.sector == self.sector_coords
                && o.system_idx == self.current_system_idx
                && o.planet_idx == self.selected_planet_idx
                && o.tile_x == tile_x
                && o.tile_y == tile_y
        }) {
            return Err("Outpost already built on this tile.".to_string());
        }
        let sys_name = self.current_system().ok_or("No system")?.name.clone();
        let planet = self.current_planet().ok_or("No planet")?;
        let tile = planet.tile(tile_x, tile_y).ok_or("Invalid tile")?;
        let resource = tile.resource.unwrap_or_else(|| tile.biome.native_resource());
        let richness = tile.richness.max(1);
        let planet_name = planet.name.clone();

        if self.credits < 80 {
            return Err("Outpost requires 80cr and 2 Ferrite Ore.".to_string());
        }
        self.consume_resource(ResourceKind::Ferrite, 2)?;
        self.credits -= 80;

        let id = self.next_uid;
        self.next_uid += 1;
        let name = format!("{} Rig ({},{})", planet_name, tile_x, tile_y);
        self.outposts.push(Outpost {
            id,
            name: name.clone(),
            sector: self.sector_coords,
            system_idx: self.current_system_idx,
            planet_idx: self.selected_planet_idx,
            tile_x,
            tile_y,
            resource,
            richness,
            lab_level: 1,
            automatons: 4,
            morale: 75,
        });

        self.record_event(
            identity,
            WorldEvent::OutpostFounded {
                outpost_id: id,
                name: name.clone(),
                sector: self.sector_coords,
                system_idx: self.current_system_idx,
                planet_idx: self.selected_planet_idx,
                tile_x,
                tile_y,
                resource,
                system_name: sys_name,
            },
            format!("Founded Automaton Outpost '{name}' mining {}.", resource.label()),
        );
        Ok(format!("Automaton Outpost {name} online!"))
    }

    pub fn upgrade_outpost_lab(
        &mut self,
        identity: Option<&PlayerIdentity>,
        outpost_idx: usize,
    ) -> Result<String, String> {
        if outpost_idx >= self.outposts.len() {
            return Err("Outpost not found.".to_string());
        }
        if self.credits < 75 {
            return Err("Lab upgrade needs 75cr + 2 Cryo-Salt.".to_string());
        }
        self.consume_resource(ResourceKind::CryoSalt, 2)?;
        self.credits -= 75;
        let outpost = &mut self.outposts[outpost_idx];
        outpost.lab_level += 1;
        outpost.automatons += 2;
        outpost.morale = (outpost.morale + 10).min(100);
        let id = outpost.id;
        let lvl = outpost.lab_level;
        let oname = outpost.name.clone();
        self.record_event(
            identity,
            WorldEvent::LabUpgraded { outpost_id: id, new_level: lvl },
            format!("Upgraded Automaton Lab at {oname} to Tier {lvl}."),
        );
        Ok(format!("{oname} Lab upgraded to Tier {lvl}."))
    }

    pub fn create_route(
        &mut self,
        identity: Option<&PlayerIdentity>,
        kind: RouteKind,
        to_sys_idx: usize,
    ) -> Result<String, String> {
        let (from_name, to_name) = {
            let sector = self.current_sector();
            if to_sys_idx >= sector.len() || to_sys_idx == self.current_system_idx {
                return Err("Pick a different destination system.".to_string());
            }
            (
                sector[self.current_system_idx].name.clone(),
                sector[to_sys_idx].name.clone(),
            )
        };
        if kind != RouteKind::JumpGate && !self.can_jump_to(to_sys_idx) {
            return Err("Rail & Sky-Lift require reachable warp link; use Jump-Gate for long bridges.".to_string());
        }
        let (cr_cost, fe_cost) = kind.build_cost();
        if self.credits < cr_cost {
            return Err(format!("Need {cr_cost}cr and {fe_cost} Ferrite Ore."));
        }
        self.consume_resource(ResourceKind::Ferrite, fe_cost)?;
        self.credits -= cr_cost;

        let cargo = self
            .current_planet()
            .map(|p| p.biome.native_resource())
            .unwrap_or(ResourceKind::Ferrite);
        let id = self.next_uid;
        self.next_uid += 1;
        self.routes.push(TransportRoute {
            id,
            kind,
            sector: self.sector_coords,
            from_sys_idx: self.current_system_idx,
            to_sys_idx,
            from_name: from_name.clone(),
            to_name: to_name.clone(),
            cargo,
            progress: 0,
            total_deliveries: 0,
            total_tolls_earned: 0,
        });
        let msg = format!("Opened {}: {from_name} <-> {to_name}.", kind.label());
        self.record_event(
            identity,
            WorldEvent::RouteBuilt {
                route_id: id,
                kind,
                from: from_name,
                to: to_name,
            },
            msg.clone(),
        );
        Ok(msg)
    }

    pub fn terraform_current_planet(
        &mut self,
        identity: Option<&PlayerIdentity>,
        target: Biome,
    ) -> Result<String, String> {
        let key = sector_key(self.sector_coords.0, self.sector_coords.1);
        let cur_biome = self.current_planet().ok_or("No planet")?.biome;
        if cur_biome == target {
            return Err(format!("Planet is already {}.", target.label()));
        }
        if self.credits < 120 {
            return Err("Terraforming requires 120cr + 2 Aether Gas + 2 Bio-Spore.".to_string());
        }
        self.consume_resource(ResourceKind::AetherGas, 2)?;
        self.consume_resource(ResourceKind::BioSpore, 2)?;
        self.credits -= 120;

        let pname = self.apply_terraform_coords(
            self.sector_coords,
            self.current_system_idx,
            self.selected_planet_idx,
            target,
            &self.player_id.clone(),
        )?;

        let msg = format!("Permanently terraformed {pname}: {} -> {}!", cur_biome.label(), target.label());
        self.record_event(
            identity,
            WorldEvent::PlanetTerraformed {
                sector: self.sector_coords,
                system_idx: self.current_system_idx,
                planet_idx: self.selected_planet_idx,
                planet_name: pname,
                from: cur_biome,
                to: target,
            },
            msg.clone(),
        );
        let _ = key;
        Ok(msg)
    }

    fn apply_terraform_coords(
        &mut self,
        sector: (i32, i32),
        sys_idx: usize,
        planet_idx: usize,
        target: Biome,
        by_player: &str,
    ) -> Result<String, String> {
        self.ensure_sector(sector.0, sector.1);
        let key = sector_key(sector.0, sector.1);
        let systems = self.sectors.get_mut(&key).ok_or("Sector missing")?;
        let sys = systems.get_mut(sys_idx).ok_or("System missing")?;
        let planet = sys.planets.get_mut(planet_idx).ok_or("Planet missing")?;
        let prev = planet.biome;
        if planet.terraformed_from.is_none() {
            planet.terraformed_from = Some(prev);
        }
        planet.biome = target;
        for tile in &mut planet.tiles {
            tile.biome = target;
            if tile.resource.is_some() {
                tile.resource = Some(target.native_resource());
            }
        }
        planet.lore = format!(
            "{} was permanently terraformed from {} to {} by {}.",
            planet.name,
            prev.label(),
            target.label(),
            by_player
        );
        Ok(planet.name.clone())
    }

    // ── Spaceship Base & Equipment Actions ────────────────────────────────

    pub fn upgrade_ship_hull(
        &mut self,
        identity: Option<&PlayerIdentity>,
        target_hull: ShipHull,
    ) -> Result<String, String> {
        if self.ship.hull == target_hull {
            return Err(format!("Already flying {}.", target_hull.label()));
        }
        let (cr, fe, vs) = target_hull.upgrade_cost();
        if self.credits < cr {
            return Err(format!("Hull upgrade requires {cr}cr, {fe} FE, {vs} VS."));
        }
        if self.resource_qty(ResourceKind::Ferrite) < fe {
            return Err(format!("Need {fe} Ferrite Ore."));
        }
        if self.resource_qty(ResourceKind::VoidShard) < vs {
            return Err(format!("Need {vs} Void Shard."));
        }
        self.consume_resource(ResourceKind::Ferrite, fe)?;
        self.consume_resource(ResourceKind::VoidShard, vs)?;
        self.credits -= cr;

        // Move overflowing hardpoint items to stash before shrinking if switching down
        while self.ship.hardpoints.len() > target_hull.hardpoint_slots() {
            if let Some(Some(eq)) = self.ship.hardpoints.pop() {
                self.equipment_stash.push(eq);
            }
        }
        self.ship.resize_for_hull(target_hull);
        let msg = format!("Refitted Spaceship hull to {}!", target_hull.label());
        self.record_event(
            identity,
            WorldEvent::ShipUpgraded {
                hull: target_hull,
                detail: msg.clone(),
            },
            msg.clone(),
        );
        Ok(msg)
    }

    pub fn install_ship_bay(
        &mut self,
        identity: Option<&PlayerIdentity>,
        bay_idx: usize,
        kind: AccommodationKind,
    ) -> Result<String, String> {
        if bay_idx >= self.ship.bays.len() {
            return Err("Invalid bay slot.".to_string());
        }
        if self.ship.bays[bay_idx].is_some() {
            return Err("Bay slot already occupied (upgrade or remove first).".to_string());
        }
        let (cr, rk, qty) = kind.install_cost();
        if self.credits < cr {
            return Err(format!("Need {cr}cr + {qty} {}.", rk.label()));
        }
        self.consume_resource(rk, qty)?;
        self.credits -= cr;
        self.ship.bays[bay_idx] = Some(AccommodationBay { kind, tier: 1 });
        let msg = format!("Installed {} (T1) in Bay #{}.", kind.label(), bay_idx + 1);
        self.record_event(
            identity,
            WorldEvent::ShipUpgraded {
                hull: self.ship.hull,
                detail: msg.clone(),
            },
            msg.clone(),
        );
        Ok(msg)
    }

    pub fn upgrade_ship_bay(
        &mut self,
        identity: Option<&PlayerIdentity>,
        bay_idx: usize,
    ) -> Result<String, String> {
        let Some(Some(bay)) = self.ship.bays.get(bay_idx).copied() else {
            return Err("Empty bay slot.".to_string());
        };
        if bay.tier >= 3 {
            return Err("Accommodation bay already Tier 3 max.".to_string());
        }
        let (base_cr, rk, base_qty) = bay.kind.install_cost();
        let cr = base_cr + 40;
        let qty = base_qty;
        if self.credits < cr {
            return Err(format!("Upgrade needs {cr}cr + {qty} {}.", rk.label()));
        }
        self.consume_resource(rk, qty)?;
        self.credits -= cr;
        let next_tier = bay.tier + 1;
        self.ship.bays[bay_idx] = Some(AccommodationBay {
            kind: bay.kind,
            tier: next_tier,
        });
        let msg = format!("Upgraded {} in Bay #{} to Tier {next_tier}.", bay.kind.label(), bay_idx + 1);
        self.record_event(
            identity,
            WorldEvent::ShipUpgraded {
                hull: self.ship.hull,
                detail: msg.clone(),
            },
            msg.clone(),
        );
        Ok(msg)
    }

    pub fn remove_ship_bay(&mut self, bay_idx: usize) -> Result<String, String> {
        if bay_idx >= self.ship.bays.len() || self.ship.bays[bay_idx].is_none() {
            return Err("Bay already empty.".to_string());
        }
        let removed = self.ship.bays[bay_idx].take().unwrap();
        self.credits += 30;
        Ok(format!("Salvaged {} from Bay #{} (+30cr).", removed.kind.label(), bay_idx + 1))
    }

    pub fn craft_equipment(
        &mut self,
        identity: Option<&PlayerIdentity>,
        kind: EquipmentKind,
    ) -> Result<String, String> {
        let (cr, rk, qty) = kind.craft_cost();
        if self.credits < cr {
            return Err(format!("Craft needs {cr}cr + {qty} {}.", rk.label()));
        }
        self.consume_resource(rk, qty)?;
        self.credits -= cr;
        let uid = self.next_uid;
        self.next_uid += 1;
        let mut rng = SplitMix64::new(GENESIS_SEED ^ uid ^ self.tick);
        let rare_roll = rng.gen_range(0, 100);
        let (rarity, power, prefix) = if rare_roll < 60 {
            (Rarity::Uncommon, 1, "Tuned")
        } else if rare_roll < 90 {
            (Rarity::Rare, 2, "Overclocked")
        } else {
            (Rarity::Epic, 3, "Relic")
        };
        let item = EquipmentItem {
            uid,
            name: format!("{prefix} {}", kind.label()),
            kind,
            rarity,
            power,
        };
        let iname = item.name.clone();
        self.equipment_stash.push(item);
        self.record_event(
            identity,
            WorldEvent::EquipmentCrafted { uid, name: iname.clone() },
            format!("Fabricated {iname} (Power {power})."),
        );
        Ok(format!("Crafted {iname}!"))
    }

    pub fn equip_hardpoint(&mut self, hp_idx: usize, item_uid: u64) -> Result<String, String> {
        if hp_idx >= self.ship.hardpoints.len() {
            return Err("Invalid hardpoint slot.".to_string());
        }
        let pos = self
            .equipment_stash
            .iter()
            .position(|e| e.uid == item_uid)
            .ok_or("Equipment not in inventory.")?;
        let item = self.equipment_stash.remove(pos);
        let name = item.name.clone();
        if let Some(old) = self.ship.hardpoints[hp_idx].replace(item) {
            self.equipment_stash.push(old);
        }
        Ok(format!("Mounted {name} on Hardpoint #{}.", hp_idx + 1))
    }

    pub fn unequip_hardpoint(&mut self, hp_idx: usize) -> Result<String, String> {
        if hp_idx >= self.ship.hardpoints.len() {
            return Err("Invalid hardpoint slot.".to_string());
        }
        let Some(old) = self.ship.hardpoints[hp_idx].take() else {
            return Err("Hardpoint already empty.".to_string());
        };
        let name = old.name.clone();
        self.equipment_stash.push(old);
        Ok(format!("Stowed {name} in Cargo Inventory."))
    }

    pub fn evolve_collection_card(
        &mut self,
        identity: Option<&PlayerIdentity>,
        uid: u64,
        catalyst: ResourceKind,
    ) -> Result<String, String> {
        let loc = if self.ship.has_mutagen_lab() {
            format!("{} Mutagen Lab", self.ship.name)
        } else {
            self.current_planet()
                .map(|p| p.name.clone())
                .unwrap_or_else(|| "Orbital Lab".to_string())
        };
        self.consume_resource(catalyst, 1)?;
        let res = {
            let card = self
                .collection
                .iter_mut()
                .find(|c| c.uid == uid)
                .ok_or("Creature not found")?;
            evolve_creature(card, catalyst, &loc)
        };
        match res {
            Ok(note) => {
                self.record_event(
                    identity,
                    WorldEvent::CreatureEvolved {
                        uid,
                        summary: note.clone(),
                    },
                    note.clone(),
                );
                Ok(note)
            }
            Err(err) => {
                self.add_resource(catalyst, 1);
                Err(err)
            }
        }
    }

    pub fn advance_tick(&mut self) {
        self.tick += 1;
        self.last_tick_unix = current_unix_secs();
        let mut rng = SplitMix64::new(GENESIS_SEED ^ self.tick.wrapping_mul(0x9E37_79B9));
        let lance_bonus = self.ship.mining_lance_bonus();

        // 1. Automaton Outpost extraction & colony micro-events
        for i in 0..self.outposts.len() {
            let (res, amt, lab) = {
                let o = &mut self.outposts[i];
                let amt = (o.richness.max(1) as u32)
                    + ((o.lab_level.saturating_sub(1)) as u32)
                    + lance_bonus;
                if rng.chance(1, 14) {
                    if rng.chance(2, 3) {
                        o.morale = (o.morale + 5).min(100);
                        self.chronicle.push(format!(
                            "Tick {}: Maintenance harmony at '{}' lifted efficiency to {}%.",
                            self.tick, o.name, o.morale
                        ));
                    } else {
                        o.morale = (o.morale - 6).max(25);
                        self.chronicle.push(format!(
                            "Tick {}: Seismic tremor shook '{}' (efficiency {}%).",
                            self.tick, o.name, o.morale
                        ));
                    }
                }
                (o.resource, amt, o.lab_level)
            };
            self.add_resource_capped(res, amt);
            if lab >= 2 && rng.chance(1, 4) {
                self.add_resource_capped(ResourceKind::VoidShard, 1);
            }
        }

        // 2. Spaceship Mobile Base Accommodation Bays
        let auto_tiers = self.ship.bay_tier_sum(AccommodationKind::AutomatonBerth);
        if auto_tiers > 0 && rng.chance(1, 2) {
            self.add_resource_capped(ResourceKind::Ferrite, auto_tiers + lance_bonus);
        }
        let refinery_tiers = self.ship.bay_tier_sum(AccommodationKind::OreRefinery);
        if refinery_tiers > 0 && rng.chance(1, 2) {
            let rk = if rng.chance(1, 2) {
                ResourceKind::CryoSalt
            } else {
                ResourceKind::AetherGas
            };
            self.add_resource_capped(rk, refinery_tiers);
        }
        let passive_xp = self.ship.passive_xp_per_tick();
        if passive_xp > 0 {
            let deck_ids = self.active_deck_uids.clone();
            for c in &mut self.collection {
                if deck_ids.contains(&c.uid) {
                    c.xp = c.xp.saturating_add(passive_xp);
                }
            }
        }

        // 3. Transport Tycoon convoy progression & toll payouts
        let toll_mult = self.ship.route_toll_multiplier_pct();
        let mut total_payout = 0i64;
        for r in &mut self.routes {
            let next_prog = r.progress.saturating_add(r.kind.speed_per_tick());
            if next_prog >= 100 {
                r.progress = next_prog - 100;
                r.total_deliveries += 1;
                let payout = (r.kind.payout_per_delivery() * toll_mult) / 100;
                r.total_tolls_earned += payout;
                total_payout += payout;
            } else {
                r.progress = next_prog;
            }
        }
        if total_payout > 0 {
            self.credits += total_payout;
        }
        if self.chronicle.len() > 80 {
            let excess = self.chronicle.len() - 80;
            self.chronicle.drain(0..excess);
        }
    }

    /// Deterministic offline catch-up: simulate up to 120 elapsed 30s world ticks on resume.
    pub fn apply_offline_catchup(&mut self, now_unix: u64) -> u64 {
        if self.last_tick_unix == 0 || now_unix <= self.last_tick_unix + 30 {
            self.last_tick_unix = now_unix;
            return 0;
        }
        let elapsed_ticks = ((now_unix - self.last_tick_unix) / 30).min(120);
        if elapsed_ticks == 0 {
            return 0;
        }
        let before_cr = self.credits;
        for _ in 0..elapsed_ticks {
            self.advance_tick();
        }
        self.last_tick_unix = now_unix;
        let gained_cr = self.credits - before_cr;
        self.chronicle.push(format!(
            "Tick {}: Offline catch-up simulated {elapsed_ticks} ticks (+{gained_cr}cr).",
            self.tick
        ));
        elapsed_ticks
    }

    pub fn apply_battle_outcome(
        &mut self,
        identity: Option<&PlayerIdentity>,
        encounter: &EncounterKind,
        outcome: &BattleOutcome,
        reward: Option<&BattleReward>,
    ) {
        let victory = *outcome == BattleOutcome::Victory;
        if let Some(rew) = reward.filter(|_| victory) {
            self.credits += rew.credits;
            let deck_ids = self.active_deck_uids.clone();
            for card in &mut self.collection {
                if deck_ids.contains(&card.uid) {
                    card.xp += rew.xp_awarded;
                    card.battles_won += 1;
                }
            }
            if let Some((rk, qty)) = rew.bonus_resource {
                self.add_resource(rk, qty);
            }
            if let Some(mut captured) = rew.captured_card.clone() {
                captured.uid = self.next_uid;
                self.next_uid += 1;
                self.collection.push(captured);
            }
            if let EncounterKind::RuinDelve { tile_x, tile_y, .. } = encounter {
                let key = sector_key(self.sector_coords.0, self.sector_coords.1);
                if let Some(systems) = self.sectors.get_mut(&key) {
                    if let Some(planet) = systems
                        .get_mut(self.current_system_idx)
                        .and_then(|s| s.planets.get_mut(self.selected_planet_idx))
                    {
                        if let Some(tile) = planet.tile_mut(*tile_x, *tile_y) {
                            tile.ruin_cleared = true;
                        }
                    }
                }
            }
            self.record_event(
                identity,
                WorldEvent::BattleResolved {
                    encounter: encounter.title(),
                    victory: true,
                    summary: rew.summary.clone(),
                },
                format!("Won {} — {}", encounter.title(), rew.summary),
            );
        } else {
            self.record_event(
                identity,
                WorldEvent::BattleResolved {
                    encounter: encounter.title(),
                    victory: false,
                    summary: "Retreated cleanly".to_string(),
                },
                format!("Retreated from {}", encounter.title()),
            );
        }
    }

    /// CRDT merge of remote signed events and P2P regional market orders.
    pub fn merge_remote_sync(&mut self, payload: &SyncPayload) -> SyncMergeStats {
        let mut stats = SyncMergeStats::default();
        if payload.player_id == self.player_id {
            return stats;
        }
        if !payload.player_id.is_empty()
            && payload.player_id != "relay"
            && !self.remote_peers_seen.contains(&payload.player_id)
        {
            self.remote_peers_seen.push(payload.player_id.clone());
        }

        let mut known_local: HashSet<String> = self
            .event_chain
            .iter()
            .map(|e| e.event_hash.clone())
            .collect();
        for h in &self.synced_event_hashes {
            known_local.insert(h.clone());
        }

        for env in &payload.events {
            if !verify_envelope_signature(env) {
                stats.rejected_events += 1;
                continue;
            }
            if env.author_pubkey == self.pubkey_hex && !self.pubkey_hex.is_empty() {
                continue;
            }
            if !known_local.insert(env.event_hash.clone()) {
                continue;
            }
            self.synced_event_hashes.push(env.event_hash.clone());
            if self.synced_event_hashes.len() > 1000 {
                let drop_n = self.synced_event_hashes.len() - 1000;
                self.synced_event_hashes.drain(0..drop_n);
            }

            match &env.payload {
                WorldEvent::SectorScanned { sector, player } => {
                    self.ensure_sector(sector.0, sector.1);
                    let key = sector_key(sector.0, sector.1);
                    if let Some(systems) = self.sectors.get_mut(&key) {
                        for sys in systems {
                            sys.discovered = true;
                            for p in &mut sys.planets {
                                if p.discoverer.is_none() {
                                    p.discoverer = Some(player.clone());
                                }
                            }
                        }
                    }
                    self.chronicle.push(format!(
                        "P2P: {player} mapped Sector ({},{}).",
                        sector.0, sector.1
                    ));
                }
                WorldEvent::PlanetTerraformed {
                    sector,
                    system_idx,
                    planet_idx,
                    planet_name,
                    from,
                    to,
                } => {
                    let _ = self.apply_terraform_coords(
                        *sector,
                        *system_idx,
                        *planet_idx,
                        *to,
                        &env.author_pubkey[..8.min(env.author_pubkey.len())],
                    );
                    self.chronicle.push(format!(
                        "P2P: {planet_name} permanently terraformed {} -> {}.",
                        from.label(),
                        to.label()
                    ));
                }
                WorldEvent::OutpostFounded { name, system_name, .. } => {
                    self.chronicle.push(format!(
                        "P2P: Peer founded Automaton Outpost '{name}' in {system_name}."
                    ));
                }
                WorldEvent::RouteBuilt { kind, from, to, .. } => {
                    self.chronicle.push(format!(
                        "P2P: Peer opened {} between {from} and {to}.",
                        kind.label()
                    ));
                }
                WorldEvent::OrderFilled { order_id, .. } => {
                    if let Some(ord) = self.market_orders.iter_mut().find(|o| o.id == *order_id) {
                        ord.filled = true;
                    }
                }
                _ => {}
            }
            stats.accepted_events += 1;
        }

        for ord in &payload.orders {
            if !ord.seller_pubkey.is_empty() && !ord.verify_sig() {
                continue;
            }
            if let Some(existing) = self.market_orders.iter_mut().find(|o| o.id == ord.id) {
                if ord.filled && !existing.filled {
                    existing.filled = true;
                    stats.accepted_orders += 1;
                }
            } else {
                self.market_orders.push(ord.clone());
                stats.accepted_orders += 1;
            }
        }

        stats
    }

    pub fn sample_wild_encounter(&mut self) -> EncounterKind {
        let sys = self.current_system();
        let planet = self.current_planet();
        let biome = planet.map(|p| p.biome).unwrap_or(Biome::Crystal);
        let zone = sys.map(|s| s.zone).unwrap_or(SecurityZone::HighSec);
        let system_name = sys.map(|s| s.name.clone()).unwrap_or_else(|| "Aegis Prime".to_string());
        let pname = planet.map(|p| p.name.clone()).unwrap_or_else(|| "Aegis I".to_string());
        let coords = format!("{}:{}/{}", self.sector_coords.0, self.sector_coords.1, pname);
        EncounterKind::WildCapture {
            biome,
            zone,
            system_name,
            coords,
        }
    }

    pub fn next_seed(&mut self) -> u64 {
        self.next_uid += 1;
        GENESIS_SEED ^ self.tick.wrapping_mul(0x517C_C1B7) ^ self.next_uid
    }

    pub fn preview_wild_species(&self, biome: Biome, zone: SecurityZone) -> CreatureCard {
        spawn_wild_creature(
            GENESIS_SEED ^ (self.tick + 7),
            biome,
            zone,
            "Preview",
            99999,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::net::{P2pNode, sync_with_tcp_peer};

    #[test]
    fn automaton_outposts_spaceship_and_chain_tamper_check() {
        let id = PlayerIdentity::from_seed_label("peer-one");
        let mut w = WorldState::new_genesis();
        w.bind_identity(&id);

        w.build_outpost(Some(&id), 1, 1).unwrap();
        assert_eq!(w.outposts.len(), 1);
        assert_eq!(w.outposts[0].automatons, 4);

        w.credits += 600;
        w.add_resource(ResourceKind::Ferrite, 20);
        w.add_resource(ResourceKind::VoidShard, 4);

        // Upgrade hull + install MutagenLab bay + craft & equip PulseLaser
        w.upgrade_ship_hull(Some(&id), ShipHull::NomadArk).unwrap();
        w.install_ship_bay(Some(&id), 2, AccommodationKind::MutagenLab).unwrap();
        w.craft_equipment(Some(&id), EquipmentKind::RailTurret).unwrap();
        let stashed_uid = w.equipment_stash.last().unwrap().uid;
        w.equip_hardpoint(1, stashed_uid).unwrap();
        assert!(w.ship.has_mutagen_lab());
        assert_eq!(w.ship_combat_bonuses().first_summon_buff, w.ship.first_summon_buff());

        // Offline catchup advances ticks deterministically
        let prev_tick = w.tick;
        let now = w.last_tick_unix + 150;
        let simmed = w.apply_offline_catchup(now);
        assert_eq!(simmed, 5);
        assert_eq!(w.tick, prev_tick + 5);

        assert!(verify_event_chain(&w.event_chain));

        // Tampering an event payload breaks verification
        let mut bad_chain = w.event_chain.clone();
        bad_chain[0].tick += 99;
        assert!(!verify_event_chain(&bad_chain));
    }

    #[test]
    fn live_loopback_p2p_sync_and_market_order_fill() {
        let id_a = PlayerIdentity::from_seed_label("p2p-peer-a");
        let mut peer_a = WorldState::new_genesis();
        peer_a.bind_identity(&id_a);
        peer_a.credits += 500;
        peer_a.terraform_current_planet(Some(&id_a), Biome::Volcanic).unwrap();
        peer_a.post_market_order(Some(&id_a), false, ResourceKind::Ferrite, 3, 15).unwrap();
        let posted_id = peer_a.market_orders.last().unwrap().id.clone();

        let id_b = PlayerIdentity::from_seed_label("p2p-peer-b");
        let mut peer_b = WorldState::new_genesis();
        peer_b.bind_identity(&id_b);

        let node_a = P2pNode::start_on_port(0, peer_a.build_sync_payload(), false);
        let addr_a = format!("127.0.0.1:{}", node_a.tcp_port());
        let remote_payload = sync_with_tcp_peer(&addr_a, &peer_b.build_sync_payload()).unwrap();
        let stats = peer_b.merge_remote_sync(&remote_payload);
        node_a.stop();

        assert!(stats.accepted_events >= 2);
        assert!(stats.accepted_orders >= 1);
        assert_eq!(peer_b.current_planet().unwrap().biome, Biome::Volcanic);

        // Peer B fills Peer A's signed market order
        let before_fe = peer_b.resource_qty(ResourceKind::Ferrite);
        peer_b.fill_market_order(Some(&id_b), &posted_id).unwrap();
        assert_eq!(peer_b.resource_qty(ResourceKind::Ferrite), before_fe + 3);
    }

    #[test]
    fn legacy_outpost_colonists_deserializes_as_automatons() {
        let json = r#"{
            "id": 9,
            "name": "Camp-1",
            "sector": [0, 0],
            "system_idx": 0,
            "planet_idx": 0,
            "tile_x": 1,
            "tile_y": 2,
            "resource": "Ferrite",
            "richness": 2,
            "lab_level": 1,
            "colonists": 6,
            "morale": 80
        }"#;
        let op: Outpost = serde_json::from_str(json).unwrap();
        assert_eq!(op.automatons, 6);
    }
}
