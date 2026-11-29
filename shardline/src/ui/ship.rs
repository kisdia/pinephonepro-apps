//! Customizable Spaceship mobile base: schematic view, Accommodation Bays, Hardpoints, and Hull Refit.

use eframe::egui::{self, Align2, Color32, FontId, Pos2, Rect, Sense, Stroke, Vec2};

use crate::audio::{AudioEngine, SfxKind};
use crate::identity::PlayerIdentity;
use crate::ship::{AccommodationKind, EquipmentKind, ShipHull};
use crate::sim::WorldState;
use crate::ui::fx::{paint_starfield, paint_target_reticle};
use crate::ui::glyphs::{paint_ship_hull, rgb};

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum ShipSlotSel {
    Bay(usize),
    Hardpoint(usize),
}

pub struct ShipUiState {
    pub selected: ShipSlotSel,
}

impl Default for ShipUiState {
    fn default() -> Self {
        Self {
            selected: ShipSlotSel::Bay(0),
        }
    }
}

pub fn render(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    identity: &PlayerIdentity,
    ui_state: &mut ShipUiState,
    banner: &mut String,
    audio: &AudioEngine,
    dirty: &mut bool,
) {
    // Ship Overview Header
    egui::Frame::group(ui.style())
        .inner_margin(6.0)
        .show(ui, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.label(egui::RichText::new(format!("{} · {}", world.ship.name, world.ship.hull.label())).strong().size(14.5));
                ui.colored_label(Color32::from_rgb(74, 222, 128), format!("HP {}", world.ship.commander_max_hp()));
                ui.label(format!("Cargo {}/{}", world.used_cargo(), world.ship.cargo_capacity()));
                ui.label(format!("Automatons {}", world.ship.automaton_count()));
            });
            ui.label(
                egui::RichText::new(format!(
                    "Warp {}h · Overcharge +{} · First Unit +{} ATK · Tolls {}% · Deck +{} XP/t",
                    world.ship.warp_range(),
                    world.ship.hero_power_bonus(),
                    world.ship.first_summon_buff(),
                    world.ship.route_toll_multiplier_pct(),
                    world.ship.passive_xp_per_tick(),
                ))
                .small()
                .color(Color32::from_rgb(165, 185, 210)),
            );
        });

    ui.add_space(4.0);

    // Interactive Spaceship Schematic
    let time = ui.ctx().input(|i| i.time);
    let w = (ui.available_width() - 2.0_f32).max(160.0_f32);
    let h = 162.0_f32;
    let (resp, painter) = ui.allocate_painter(Vec2::new(w, h), Sense::click());
    let rect = resp.rect;
    let clipped = painter.with_clip_rect(rect);
    paint_starfield(&clipped, rect, time, 0x777);
    clipped.rect_stroke(rect, 8.0_f32, Stroke::new(1.2_f32, Color32::from_rgb(52, 82, 130)));

    // Dedicated central hull band so the ship silhouette stays unobstructed
    let hull_rect = Rect::from_min_max(
        Pos2::new(rect.left() + 18.0_f32, rect.top() + 34.0_f32),
        Pos2::new(rect.right() - 14.0_f32, rect.bottom() - 34.0_f32),
    );
    let has_shield = world.ship.equip_power_sum(EquipmentKind::AegisDeflector) > 0;
    paint_ship_hull(&clipped, hull_rect, world.ship.hull, has_shield, time);

    let mut hit_boxes: Vec<(ShipSlotSel, Rect)> = Vec::new();

    // Accommodation Bays (top strip centered cleanly inside schematic width)
    let bays_n = world.ship.bays.len().max(1);
    let bay_gap = 4.0_f32;
    let bw = ((rect.width() - 12.0_f32 - bay_gap * (bays_n - 1) as f32) / (bays_n as f32))
        .floor()
        .clamp(28.0_f32, 68.0_f32);
    let bays_total_w = bw * (bays_n as f32) + bay_gap * ((bays_n - 1) as f32);
    let bay_start_x = rect.center().x - bays_total_w * 0.5_f32;
    for (idx, bay_opt) in world.ship.bays.iter().enumerate() {
        let bx = bay_start_x + (idx as f32) * (bw + bay_gap);
        let r = Rect::from_min_size(Pos2::new(bx, rect.top() + 5.0_f32), Vec2::new(bw, 25.0_f32));
        let sel = ui_state.selected == ShipSlotSel::Bay(idx);
        let border = if sel {
            Color32::from_rgb(130, 238, 255)
        } else if bay_opt.is_some() {
            Color32::from_rgb(56, 189, 248)
        } else {
            Color32::from_rgb(65, 76, 98)
        };
        clipped.rect_filled(r, 4.0_f32, Color32::from_rgba_unmultiplied(12, 20, 36, 220));
        clipped.rect_stroke(r, 4.0_f32, Stroke::new(if sel { 1.8_f32 } else { 1.1_f32 }, border));
        if bay_opt.is_some() {
            clipped.circle_filled(
                Pos2::new(r.right() - 4.0_f32, r.top() + 4.0_f32),
                2.0_f32,
                Color32::from_rgb(74, 222, 128),
            );
        }
        let txt = match bay_opt {
            Some(b) => format!("{} T{}", b.kind.short(), b.tier),
            None => format!("Bay {}", idx + 1),
        };
        clipped.text(r.center(), Align2::CENTER_CENTER, txt, FontId::proportional(9.5_f32), Color32::WHITE);
        if sel {
            paint_target_reticle(&clipped, r.shrink(1.5_f32), Color32::from_rgb(130, 238, 255), time);
        }
        hit_boxes.push((ShipSlotSel::Bay(idx), r));
    }

    // Hardpoint Slots (bottom strip centered cleanly inside schematic width)
    let hps_n = world.ship.hardpoints.len().max(1);
    let hp_gap = 5.0_f32;
    let hw = ((rect.width() - 12.0_f32 - hp_gap * (hps_n - 1) as f32) / (hps_n as f32))
        .floor()
        .clamp(36.0_f32, 96.0_f32);
    let hps_total_w = hw * (hps_n as f32) + hp_gap * ((hps_n - 1) as f32);
    let hp_start_x = rect.center().x - hps_total_w * 0.5_f32;
    for (idx, hp_opt) in world.ship.hardpoints.iter().enumerate() {
        let hx = hp_start_x + (idx as f32) * (hw + hp_gap);
        let r = Rect::from_min_size(Pos2::new(hx, rect.bottom() - 30.0_f32), Vec2::new(hw, 25.0_f32));
        let sel = ui_state.selected == ShipSlotSel::Hardpoint(idx);
        let border = if sel {
            Color32::from_rgb(130, 238, 255)
        } else if let Some(eq) = hp_opt {
            rgb(eq.rarity.rgb())
        } else {
            Color32::from_rgb(80, 70, 60)
        };
        clipped.rect_filled(r, 4.0_f32, Color32::from_rgba_unmultiplied(20, 18, 34, 220));
        clipped.rect_stroke(r, 4.0_f32, Stroke::new(if sel { 1.8_f32 } else { 1.1_f32 }, border));
        if let Some(eq) = hp_opt {
            clipped.circle_filled(
                Pos2::new(r.right() - 4.0_f32, r.top() + 4.0_f32),
                2.0_f32,
                rgb(eq.rarity.rgb()),
            );
        }
        let txt = match hp_opt {
            Some(eq) => format!("{} +{}", eq.kind.short(), eq.power),
            None => format!("HP {}", idx + 1),
        };
        clipped.text(r.center(), Align2::CENTER_CENTER, txt, FontId::proportional(9.5_f32), Color32::WHITE);
        if sel {
            paint_target_reticle(&clipped, r.shrink(1.5_f32), Color32::from_rgb(130, 238, 255), time);
        }
        hit_boxes.push((ShipSlotSel::Hardpoint(idx), r));
    }

    if resp.clicked() {
        if let Some(pos) = resp.interact_pointer_pos() {
            for (slot, r) in &hit_boxes {
                if r.contains(pos) {
                    ui_state.selected = *slot;
                    audio.play(SfxKind::TabClick);
                    break;
                }
            }
        }
    }

    ui.add_space(6.0);

    // Selected Slot Inspector
    match ui_state.selected {
        ShipSlotSel::Bay(bay_idx) => {
            egui::Frame::group(ui.style()).inner_margin(8.0).show(ui, |ui| {
                let bay_opt = world.ship.bays.get(bay_idx).copied().flatten();
                if let Some(bay) = bay_opt {
                    ui.label(egui::RichText::new(format!("Accommodation Bay #{} · {} (Tier {}/3)", bay_idx + 1, bay.kind.label(), bay.tier)).strong());
                    ui.label(egui::RichText::new(bay.kind.effect_desc()).small());
                    ui.horizontal_wrapped(|ui| {
                        let (base_cr, rk, qty) = bay.kind.install_cost();
                        if bay.tier < 3 && ui.button(format!("Upgrade T{} ({}cr+{qty}{})", bay.tier + 1, base_cr + 40, rk.short())).clicked() {
                            match world.upgrade_ship_bay(Some(identity), bay_idx) {
                                Ok(m) => { *banner = m; audio.play(SfxKind::BuildOutpost); *dirty = true; }
                                Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                            }
                        }
                        if ui.button("Remove (+30cr)").clicked() {
                            match world.remove_ship_bay(bay_idx) {
                                Ok(m) => { *banner = m; audio.play(SfxKind::TradeChime); *dirty = true; }
                                Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                            }
                        }
                    });
                } else {
                    ui.label(egui::RichText::new(format!("Install Module in Bay #{}", bay_idx + 1)).strong());
                    for kind in AccommodationKind::ALL {
                        let (cr, rk, qty) = kind.install_cost();
                        ui.horizontal_wrapped(|ui| {
                            if ui.small_button(format!("Install {} ({cr}cr+{qty}{})", kind.label(), rk.short())).clicked() {
                                match world.install_ship_bay(Some(identity), bay_idx, kind) {
                                    Ok(m) => { *banner = m; audio.play(SfxKind::BuildOutpost); *dirty = true; }
                                    Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                                }
                            }
                            ui.label(egui::RichText::new(kind.effect_desc()).small().color(Color32::GRAY));
                        });
                    }
                }
            });
        }
        ShipSlotSel::Hardpoint(hp_idx) => {
            egui::Frame::group(ui.style()).inner_margin(8.0).show(ui, |ui| {
                if let Some(eq) = world.ship.hardpoints.get(hp_idx).and_then(|o| o.clone()) {
                    ui.label(egui::RichText::new(format!("Hardpoint #{} · {} (+{})", hp_idx + 1, eq.name, eq.power)).strong());
                    ui.label(egui::RichText::new(eq.kind.effect_desc()).small());
                    if ui.button("Unequip -> Cargo Stash").clicked() {
                        match world.unequip_hardpoint(hp_idx) {
                            Ok(m) => { *banner = m; audio.play(SfxKind::TradeChime); *dirty = true; }
                            Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                        }
                    }
                } else {
                    ui.label(egui::RichText::new(format!("Hardpoint #{} Empty — Mount From Stash:", hp_idx + 1)).strong());
                    if world.equipment_stash.is_empty() {
                        ui.label(egui::RichText::new("No stashed gear. Craft equipment in Cargo -> Equipment.").small());
                    } else {
                        let stash = world.equipment_stash.clone();
                        for eq in stash {
                            if ui.small_button(format!("Mount {} ({} +{})", eq.name, eq.rarity.label(), eq.power)).clicked() {
                                match world.equip_hardpoint(hp_idx, eq.uid) {
                                    Ok(m) => { *banner = m; audio.play(SfxKind::BuildOutpost); *dirty = true; }
                                    Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                                }
                            }
                        }
                    }
                }
            });
        }
    }

    ui.add_space(6.0);

    // Shipyard Hull Upgrades
    egui::Frame::group(ui.style()).inner_margin(8.0).show(ui, |ui| {
        ui.label(egui::RichText::new("Shipyard Hull Refit").strong());
        for hull in ShipHull::ALL {
            let (cr, fe, vs) = hull.upgrade_cost();
            let is_cur = world.ship.hull == hull;
            ui.horizontal_wrapped(|ui| {
                let label = if is_cur {
                    format!("{} [ACTIVE]", hull.label())
                } else {
                    format!("Refit -> {} ({cr}cr,{fe}FE,{vs}VS)", hull.label())
                };
                if ui.add_enabled(!is_cur, egui::Button::new(label)).clicked() {
                    match world.upgrade_ship_hull(Some(identity), hull) {
                        Ok(m) => { *banner = m; audio.play(SfxKind::Evolve); *dirty = true; }
                        Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                    }
                }
                ui.label(egui::RichText::new(hull.summary()).small().color(Color32::GRAY));
            });
        }
    });
}
