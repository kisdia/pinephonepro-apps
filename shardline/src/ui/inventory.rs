//! Unified Inventory tab: Creatures (+ Evolution Lab), Equipment Fabricator, and Resources/Orders.

use eframe::egui::{self, Color32, Vec2};

use crate::audio::{AudioEngine, SfxKind};
use crate::creatures::Rarity;
use crate::identity::PlayerIdentity;
use crate::procgen::ResourceKind;
use crate::ship::EquipmentKind;
use crate::sim::WorldState;
use crate::ui::glyphs::{paint_creature_glyph_animated, rgb};

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum InventorySubTab {
    Creatures,
    Equipment,
    Resources,
}

pub struct InventoryUiState {
    pub sub_tab: InventorySubTab,
    pub selected_uid: Option<u64>,
    pub catalyst_idx: usize,
    pub equip_target_hp: usize,
    pub order_resource_idx: usize,
    pub order_is_buy: bool,
    pub order_qty: u32,
    pub order_price: i64,
}

impl Default for InventoryUiState {
    fn default() -> Self {
        Self {
            sub_tab: InventorySubTab::Creatures,
            selected_uid: None,
            catalyst_idx: 0,
            equip_target_hp: 0,
            order_resource_idx: 0,
            order_is_buy: false,
            order_qty: 2,
            order_price: 16,
        }
    }
}

pub fn render(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    identity: &PlayerIdentity,
    ui_state: &mut InventoryUiState,
    banner: &mut String,
    audio: &AudioEngine,
    dirty: &mut bool,
) {
    ui.horizontal_wrapped(|ui| {
        if ui
            .selectable_label(ui_state.sub_tab == InventorySubTab::Creatures, format!("Creatures ({})", world.collection.len()))
            .clicked()
        {
            ui_state.sub_tab = InventorySubTab::Creatures;
            audio.play(SfxKind::TabClick);
        }
        if ui
            .selectable_label(ui_state.sub_tab == InventorySubTab::Equipment, format!("Equipment ({})", world.equipment_stash.len()))
            .clicked()
        {
            ui_state.sub_tab = InventorySubTab::Equipment;
            audio.play(SfxKind::TabClick);
        }
        if ui
            .selectable_label(
                ui_state.sub_tab == InventorySubTab::Resources,
                format!("Resources ({}/{})", world.used_cargo(), world.ship.cargo_capacity()),
            )
            .clicked()
        {
            ui_state.sub_tab = InventorySubTab::Resources;
            audio.play(SfxKind::TabClick);
        }
    });

    ui.add_space(4.0);

    match ui_state.sub_tab {
        InventorySubTab::Creatures => render_creatures(ui, world, identity, ui_state, banner, audio, dirty),
        InventorySubTab::Equipment => render_equipment(ui, world, identity, ui_state, banner, audio, dirty),
        InventorySubTab::Resources => render_resources(ui, world, identity, ui_state, banner, audio, dirty),
    }
}

fn render_creatures(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    identity: &PlayerIdentity,
    ui_state: &mut InventoryUiState,
    banner: &mut String,
    audio: &AudioEngine,
    dirty: &mut bool,
) {
    let time = ui.ctx().input(|i| i.time);
    if ui_state.selected_uid.is_none() {
        ui_state.selected_uid = world.collection.first().map(|c| c.uid);
    }

    if let Some(sel_uid) = ui_state.selected_uid {
        if let Some(card) = world.collection.iter().find(|c| c.uid == sel_uid).cloned() {
            egui::Frame::group(ui.style())
                .inner_margin(8.0)
                .show(ui, |ui| {
                    ui.horizontal(|ui| {
                        let (g_rect, _) = ui.allocate_exact_size(Vec2::splat(50.0), egui::Sense::hover());
                        let shimmer = matches!(card.rarity, Rarity::Mythic | Rarity::Genesis);
                        paint_creature_glyph_animated(
                            ui.painter(),
                            g_rect,
                            card.glyph_seed,
                            rgb(card.biome.rgb()),
                            rgb(card.rarity.rgb()),
                            time,
                            shimmer,
                        );
                        ui.vertical(|ui| {
                            ui.horizontal_wrapped(|ui| {
                                ui.label(egui::RichText::new(&card.name).strong().size(14.5));
                                ui.colored_label(rgb(card.rarity.rgb()), format!("[{}]", card.rarity.label()));
                            });
                            let kws: Vec<&str> = card.keywords.iter().map(|k| k.name()).collect();
                            ui.label(format!(
                                "⚡{} · ATK {} / HP {} · Stage {}/4 · {}",
                                card.cost,
                                card.attack,
                                card.health,
                                card.stage,
                                if kws.is_empty() { "None".to_string() } else { kws.join(", ") }
                            ));
                            ui.label(
                                egui::RichText::new(format!(
                                    "XP {}/{} · Wins {} · Lineage {} · Birth {}",
                                    card.xp,
                                    card.xp_to_evolve(),
                                    card.battles_won,
                                    card.lineage_id,
                                    card.birth_coords
                                ))
                                .small()
                                .color(Color32::from_rgb(165, 178, 198)),
                            );
                        });
                    });

                    for scar in &card.scars {
                        ui.label(
                            egui::RichText::new(format!("• {scar}"))
                                .small()
                                .color(Color32::from_rgb(134, 239, 172)),
                        );
                    }

                    ui.separator();
                    ui.horizontal_wrapped(|ui| {
                        ui.label(egui::RichText::new("Catalyst:").strong());
                        for (idx, rk) in ResourceKind::ALL.iter().enumerate() {
                            let qty = world.resource_qty(*rk);
                            if ui
                                .selectable_label(ui_state.catalyst_idx == idx, format!("{} ({qty})", rk.short()))
                                .clicked()
                            {
                                ui_state.catalyst_idx = idx;
                            }
                        }
                    });
                    let cat = ResourceKind::ALL[ui_state.catalyst_idx % ResourceKind::ALL.len()];
                    let branch_desc = match cat {
                        ResourceKind::Ferrite => "+2/+3 Guard",
                        ResourceKind::CryoSalt => "+1/+3 Shield",
                        ResourceKind::AetherGas => "+2/+1 -1Cost Swift",
                        ResourceKind::BioSpore => "+1/+3 Drain/Rally",
                        ResourceKind::VoidShard => "+3/+2 Venom +2 Rarity",
                    };
                    ui.horizontal_wrapped(|ui| {
                        ui.label(egui::RichText::new(format!("Branch: {branch_desc}")).small());
                        if ui
                            .add_enabled(card.can_evolve(), egui::Button::new("Evolve Creature"))
                            .clicked()
                        {
                            match world.evolve_collection_card(Some(identity), card.uid, cat) {
                                Ok(msg) => {
                                    *banner = msg;
                                    audio.play(SfxKind::Evolve);
                                    *dirty = true;
                                }
                                Err(err) => {
                                    audio.play(SfxKind::ErrorBuzz);
                                    *banner = err;
                                }
                            }
                        }
                    });
                });
        }
    }

    ui.add_space(4.0);
    ui.label(
        egui::RichText::new(format!("Active Deck ({}/12)", world.active_deck_uids.len())).strong(),
    );

    let cards = world.collection.clone();
    for card in cards {
        let in_deck = world.active_deck_uids.contains(&card.uid);
        let selected = ui_state.selected_uid == Some(card.uid);
        egui::Frame::group(ui.style())
            .inner_margin(6.0)
            .show(ui, |ui| {
                ui.horizontal_wrapped(|ui| {
                    let (g_rect, _) = ui.allocate_exact_size(Vec2::splat(32.0), egui::Sense::hover());
                    let shimmer = matches!(card.rarity, Rarity::Mythic | Rarity::Genesis);
                    paint_creature_glyph_animated(
                        ui.painter(),
                        g_rect,
                        card.glyph_seed,
                        rgb(card.biome.rgb()),
                        rgb(card.rarity.rgb()),
                        time,
                        shimmer,
                    );
                    if ui
                        .selectable_label(selected, format!("{} (⚡{} {}/{})", card.name, card.cost, card.attack, card.health))
                        .clicked()
                    {
                        ui_state.selected_uid = Some(card.uid);
                        audio.play(SfxKind::TabClick);
                    }
                    ui.colored_label(rgb(card.rarity.rgb()), card.rarity.label());
                    if card.can_evolve() {
                        ui.colored_label(Color32::from_rgb(134, 239, 172), "EVOLVE READY!");
                    }
                    if ui
                        .button(if in_deck { "In Deck ✓" } else { "+ Add Deck" })
                        .clicked()
                    {
                        match world.toggle_deck_card(card.uid) {
                            Ok(_) => {
                                audio.play(SfxKind::TabClick);
                                *dirty = true;
                            }
                            Err(e) => {
                                audio.play(SfxKind::ErrorBuzz);
                                *banner = e;
                            }
                        }
                    }
                });
            });
    }
}

fn render_equipment(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    identity: &PlayerIdentity,
    ui_state: &mut InventoryUiState,
    banner: &mut String,
    audio: &AudioEngine,
    dirty: &mut bool,
) {
    let hp_count = world.ship.hardpoints.len().max(1);
    if ui_state.equip_target_hp >= hp_count {
        ui_state.equip_target_hp = 0;
    }

    egui::Frame::group(ui.style()).inner_margin(8.0).show(ui, |ui| {
        ui.label(egui::RichText::new("Mounted Ship Hardpoints").strong());
        for (idx, hp_opt) in world.ship.hardpoints.clone().iter().enumerate() {
            ui.horizontal_wrapped(|ui| {
                let is_t = ui_state.equip_target_hp == idx;
                if ui.selectable_label(is_t, format!("Slot #{}", idx + 1)).clicked() {
                    ui_state.equip_target_hp = idx;
                    audio.play(SfxKind::TabClick);
                }
                if let Some(eq) = hp_opt {
                    ui.colored_label(rgb(eq.rarity.rgb()), format!("{} (+{})", eq.name, eq.power));
                    if ui.small_button("Unequip").clicked() {
                        match world.unequip_hardpoint(idx) {
                            Ok(m) => { *banner = m; audio.play(SfxKind::TradeChime); *dirty = true; }
                            Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                        }
                    }
                } else {
                    ui.label(egui::RichText::new("Empty").small().color(Color32::GRAY));
                }
            });
        }
    });

    ui.add_space(6.0);

    egui::Frame::group(ui.style()).inner_margin(8.0).show(ui, |ui| {
        ui.label(egui::RichText::new(format!("Stashed Equipment ({})", world.equipment_stash.len())).strong());
        if world.equipment_stash.is_empty() {
            ui.label(egui::RichText::new("Stash empty. Craft ship modules below.").small());
        } else {
            for eq in world.equipment_stash.clone() {
                ui.horizontal_wrapped(|ui| {
                    ui.colored_label(rgb(eq.rarity.rgb()), format!("{} (+{})", eq.name, eq.power));
                    ui.label(egui::RichText::new(eq.kind.effect_desc()).small().color(Color32::GRAY));
                    if ui.small_button(format!("Mount -> #{}", ui_state.equip_target_hp + 1)).clicked() {
                        match world.equip_hardpoint(ui_state.equip_target_hp, eq.uid) {
                            Ok(m) => { *banner = m; audio.play(SfxKind::BuildOutpost); *dirty = true; }
                            Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                        }
                    }
                });
            }
        }
    });

    ui.add_space(6.0);

    egui::Frame::group(ui.style()).inner_margin(8.0).show(ui, |ui| {
        ui.label(egui::RichText::new("Equipment Fabricator").strong());
        for kind in EquipmentKind::ALL {
            let (cr, rk, qty) = kind.craft_cost();
            ui.horizontal_wrapped(|ui| {
                if ui.small_button(format!("Craft {} ({cr}cr+{qty}{})", kind.label(), rk.short())).clicked() {
                    match world.craft_equipment(Some(identity), kind) {
                        Ok(m) => { *banner = m; audio.play(SfxKind::BuildOutpost); *dirty = true; }
                        Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                    }
                }
                ui.label(egui::RichText::new(kind.effect_desc()).small().color(Color32::GRAY));
            });
        }
    });
}

fn render_resources(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    identity: &PlayerIdentity,
    ui_state: &mut InventoryUiState,
    banner: &mut String,
    audio: &AudioEngine,
    dirty: &mut bool,
) {
    let used = world.used_cargo();
    let cap = world.ship.cargo_capacity().max(1);
    egui::Frame::group(ui.style()).inner_margin(8.0).show(ui, |ui| {
        ui.label(egui::RichText::new(format!("Cargo Hold: {used} / {cap} units")).strong());
        ui.add(egui::ProgressBar::new((used as f32) / (cap as f32)).desired_height(8.0));
        ui.add_space(4.0);
        for kind in ResourceKind::ALL {
            let qty = world.resource_qty(kind);
            let (buy_p, sell_p) = world.market_price(kind);
            ui.horizontal_wrapped(|ui| {
                ui.label(format!("{:<12} [{}]", kind.label(), qty));
                if ui.small_button(format!("Buy({buy_p})")).clicked() {
                    match world.market_trade(Some(identity), kind, true, 1) {
                        Ok(m) => { *banner = m; audio.play(SfxKind::TradeChime); *dirty = true; }
                        Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                    }
                }
                if ui.small_button(format!("Sell({sell_p})")).clicked() {
                    match world.market_trade(Some(identity), kind, false, 1) {
                        Ok(m) => { *banner = m; audio.play(SfxKind::TradeChime); *dirty = true; }
                        Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                    }
                }
            });
        }
    });

    ui.add_space(6.0);

    // Post Signed Order to Regional Order Book (broadcasts via P2P!)
    egui::Frame::group(ui.style()).inner_margin(8.0).show(ui, |ui| {
        ui.label(egui::RichText::new("Post P2P Market Order").strong());
        ui.horizontal_wrapped(|ui| {
            if ui.selectable_label(!ui_state.order_is_buy, "SELL").clicked() {
                ui_state.order_is_buy = false;
            }
            if ui.selectable_label(ui_state.order_is_buy, "BUY").clicked() {
                ui_state.order_is_buy = true;
            }
            for (idx, rk) in ResourceKind::ALL.iter().enumerate() {
                if ui.selectable_label(ui_state.order_resource_idx == idx, rk.short()).clicked() {
                    ui_state.order_resource_idx = idx;
                }
            }
        });
        ui.horizontal_wrapped(|ui| {
            ui.label("Qty:");
            ui.add(egui::DragValue::new(&mut ui_state.order_qty).range(1..=50));
            ui.label("Price/u:");
            ui.add(egui::DragValue::new(&mut ui_state.order_price).range(1..=500));
            let rk = ResourceKind::ALL[ui_state.order_resource_idx % ResourceKind::ALL.len()];
            if ui.button("Post Signed Order").clicked() {
                match world.post_market_order(Some(identity), ui_state.order_is_buy, rk, ui_state.order_qty, ui_state.order_price) {
                    Ok(m) => { *banner = m; audio.play(SfxKind::TradeChime); *dirty = true; }
                    Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                }
            }
        });
    });
}
