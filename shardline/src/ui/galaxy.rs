//! Sector Star Map (No Man's Sky), Warp Coil range, Transport Routes, and Exchange.

use eframe::egui::{self, Align2, Color32, FontId, Pos2, Sense, Stroke, Vec2};

use crate::audio::{AudioEngine, SfxKind};
use crate::identity::PlayerIdentity;
use crate::procgen::{ResourceKind, SecurityZone};
use crate::sim::{RouteKind, WorldState};
use crate::tcg::{BattleState, EncounterKind};
use crate::ui::fx::paint_starfield;
use crate::ui::glyphs::rgb;

#[derive(Default)]
pub struct GalaxyUiState {
    pub route_kind: usize,
    pub route_target_idx: usize,
}

pub fn render(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    identity: &PlayerIdentity,
    ui_state: &mut GalaxyUiState,
    banner: &mut String,
    active_battle: &mut Option<BattleState>,
    switch_to_battle: &mut bool,
    switch_to_planet: &mut bool,
    audio: &AudioEngine,
    dirty: &mut bool,
) {
    // Sector Header + Pan Controls
    ui.horizontal_wrapped(|ui| {
        ui.label(
            egui::RichText::new(format!("Sector ({}, {})", world.sector_coords.0, world.sector_coords.1))
                .strong()
                .size(15.0),
        );
        if ui.button("< W").clicked() {
            world.pan_sector(-1, 0);
            audio.play(SfxKind::TabClick);
            *dirty = true;
        }
        if ui.button("N ^").clicked() {
            world.pan_sector(0, -1);
            audio.play(SfxKind::TabClick);
            *dirty = true;
        }
        if ui.button("S v").clicked() {
            world.pan_sector(0, 1);
            audio.play(SfxKind::TabClick);
            *dirty = true;
        }
        if ui.button("E >").clicked() {
            world.pan_sector(1, 0);
            audio.play(SfxKind::TabClick);
            *dirty = true;
        }
        if ui.button("Scan Sector").clicked() {
            *banner = world.scan_current_sector(Some(identity));
            audio.play(SfxKind::ScanPing);
            *dirty = true;
        }
    });

    ui.add_space(4.0);

    // Interactive Sector Star Map
    let time = ui.ctx().input(|i| i.time);
    let map_w = (ui.available_width() - 2.0_f32).max(160.0_f32);
    let map_h = (ui.ctx().screen_rect().height() * 0.30_f32).clamp(150.0_f32, 210.0_f32);
    let (resp, painter) = ui.allocate_painter(Vec2::new(map_w, map_h), Sense::click());
    let rect = resp.rect;
    let clipped = painter.with_clip_rect(rect);
    let sec_seed = ((world.sector_coords.0 as u64).wrapping_mul(73856093))
        ^ ((world.sector_coords.1 as u64).wrapping_mul(19349663));
    paint_starfield(&clipped, rect, time, sec_seed);
    clipped.rect_stroke(rect, 8.0_f32, Stroke::new(1.2_f32, Color32::from_rgb(52, 82, 130)));

    let systems = world.current_sector().to_vec();
    let pad_x = 28.0_f32;
    let pad_top = 18.0_f32;
    let pad_bot = 26.0_f32;
    let inner_w = (rect.width() - pad_x * 2.0_f32).max(40.0_f32);
    let inner_h = (rect.height() - pad_top - pad_bot).max(40.0_f32);
    let to_screen = |sx: f32, sy: f32| -> Pos2 {
        Pos2::new(rect.left() + pad_x + sx * inner_w, rect.top() + pad_top + sy * inner_h)
    };

    // Draw jump lanes with subtle energy aura
    for (i, sys) in systems.iter().enumerate() {
        let p1 = to_screen(sys.x, sys.y);
        for &nb in &sys.neighbors {
            if nb > i && nb < systems.len() {
                let p2 = to_screen(systems[nb].x, systems[nb].y);
                clipped.line_segment([p1, p2], Stroke::new(3.0_f32, Color32::from_rgba_unmultiplied(45, 80, 130, 48)));
                clipped.line_segment([p1, p2], Stroke::new(1.0_f32, Color32::from_rgb(52, 76, 118)));
            }
        }
    }

    // Draw animated Transport Tycoon routes
    for route in &world.routes {
        if route.sector != world.sector_coords
            || route.from_sys_idx >= systems.len()
            || route.to_sys_idx >= systems.len()
        {
            continue;
        }
        let p1 = to_screen(systems[route.from_sys_idx].x, systems[route.from_sys_idx].y);
        let p2 = to_screen(systems[route.to_sys_idx].x, systems[route.to_sys_idx].y);
        let rcol = match route.kind {
            RouteKind::RailLine => Color32::from_rgb(56, 189, 248),
            RouteKind::SkyLift => Color32::from_rgb(250, 204, 21),
            RouteKind::JumpGate => Color32::from_rgb(192, 132, 252),
        };
        clipped.line_segment(
            [p1, p2],
            Stroke::new(4.5_f32, Color32::from_rgba_unmultiplied(rcol.r(), rcol.g(), rcol.b(), 48)),
        );
        clipped.line_segment([p1, p2], Stroke::new(2.0_f32, rcol));
        let t = ((route.progress as f32) / 100.0 + (time as f32 * 0.18_f32)).fract();
        let dot = Pos2::new(p1.x + (p2.x - p1.x) * t, p1.y + (p2.y - p1.y) * t);
        clipped.circle_filled(dot, 6.0_f32, Color32::from_rgba_unmultiplied(rcol.r(), rcol.g(), rcol.b(), 80));
        clipped.circle_filled(dot, 3.2_f32, Color32::WHITE);
    }

    // Handle map click
    if resp.clicked() {
        if let Some(pointer) = resp.interact_pointer_pos() {
            let mut best: Option<(usize, f32)> = None;
            for (i, sys) in systems.iter().enumerate() {
                let sp = to_screen(sys.x, sys.y);
                let d = sp.distance(pointer);
                if d < 28.0 && best.map(|(_, bd)| d < bd).unwrap_or(true) {
                    best = Some((i, d));
                }
            }
            if let Some((idx, _)) = best {
                if idx == world.current_system_idx {
                    audio.play(SfxKind::TabClick);
                    *switch_to_planet = true;
                } else {
                    match world.jump_to_system(Some(identity), idx) {
                        Ok(msg) => {
                            *banner = msg;
                            audio.play(SfxKind::WarpJump);
                            *dirty = true;
                        }
                        Err(err) => {
                            audio.play(SfxKind::ErrorBuzz);
                            *banner = err;
                        }
                    }
                }
            }
        }
    }

    // Draw stars & labels cleanly clipped/clamped inside map bounds
    for (i, sys) in systems.iter().enumerate() {
        let p = to_screen(sys.x, sys.y);
        let is_cur = i == world.current_system_idx;
        let can_jump = world.can_jump_to(i);
        let col = if sys.discovered || is_cur {
            rgb(sys.star_color)
        } else {
            Color32::from_rgb(110, 118, 138)
        };
        let r = if is_cur { 7.5_f32 } else { 5.2_f32 };
        let zone_col = rgb(sys.zone.rgb());
        if sys.discovered || is_cur {
            clipped.circle_filled(
                p,
                r + 6.0_f32,
                Color32::from_rgba_unmultiplied(zone_col.r(), zone_col.g(), zone_col.b(), 26),
            );
        }
        if is_cur {
            let sonar = ((time as f32 * 0.9_f32).fract()).clamp(0.0_f32, 1.0_f32);
            let sr = 9.5_f32 + sonar * 12.0_f32;
            let sa = ((1.0_f32 - sonar) * 190.0_f32) as u8;
            clipped.circle_stroke(p, sr, Stroke::new(1.4_f32, Color32::from_rgba_unmultiplied(80, 215, 255, sa)));
            clipped.circle_stroke(p, 11.5_f32, Stroke::new(1.8_f32, Color32::from_rgb(56, 189, 248)));
        } else if can_jump {
            let halo_a = (130.0_f32 + 60.0_f32 * ((time as f32 * 2.5_f32 + i as f32).sin())) as u8;
            clipped.circle_stroke(p, 9.0_f32, Stroke::new(1.1_f32, Color32::from_rgba_unmultiplied(110, 175, 235, halo_a)));
        }
        clipped.circle_filled(p, r + 2.8_f32, Color32::from_rgba_unmultiplied(col.r(), col.g(), col.b(), 55));
        clipped.circle_filled(p, r, col);
        clipped.circle_filled(p, r * 0.42_f32, Color32::from_rgba_unmultiplied(255, 255, 255, 190));
        let label = if sys.discovered || is_cur {
            sys.name.as_str()
        } else {
            "?"
        };
        let label_x = p.x.clamp(rect.left() + 26.0_f32, rect.right() - 26.0_f32);
        clipped.text(
            Pos2::new(label_x, p.y + 11.5_f32),
            Align2::CENTER_TOP,
            label,
            FontId::proportional(9.5_f32),
            if is_cur { Color32::WHITE } else { Color32::from_rgb(175, 185, 205) },
        );
    }

    ui.add_space(6.0);

    // Current System Details & Actions
    if let Some(sys) = world.current_system().cloned() {
        egui::Frame::group(ui.style())
            .inner_margin(8.0)
            .show(ui, |ui| {
                ui.horizontal_wrapped(|ui| {
                    ui.label(egui::RichText::new(&sys.name).strong().size(15.0));
                    ui.colored_label(rgb(sys.zone.rgb()), format!("[{}]", sys.zone.label()));
                    ui.label(format!("Warp {}h · {} planets", world.ship.warp_range(), sys.planets.len()));
                });
                ui.label(
                    egui::RichText::new(&sys.ancient_lore)
                        .size(11.5)
                        .color(Color32::from_rgb(170, 180, 198)),
                );
                ui.horizontal_wrapped(|ui| {
                    if ui.button("Land on Planet").clicked() {
                        audio.play(SfxKind::TabClick);
                        *switch_to_planet = true;
                    }
                    if sys.zone != SecurityZone::HighSec
                        && ui.button("Engage Raiders (Null-Sec)").clicked()
                    {
                        let seed = world.next_seed();
                        let deck = world.active_deck();
                        let bonuses = world.ship_combat_bonuses();
                        *active_battle = Some(BattleState::new_with_bonuses(
                            deck,
                            EncounterKind::NullSecIntercept {
                                system_name: sys.name.clone(),
                            },
                            seed,
                            world.next_uid,
                            bonuses,
                        ));
                        audio.play(SfxKind::Overcharge);
                        *switch_to_battle = true;
                    }
                });

                ui.horizontal_wrapped(|ui| {
                    ui.label(egui::RichText::new("Jump:").small());
                    for (idx, target) in systems.iter().enumerate() {
                        if idx != world.current_system_idx && world.can_jump_to(idx) {
                            if ui.small_button(format!("-> {}", target.name)).clicked() {
                                match world.jump_to_system(Some(identity), idx) {
                                    Ok(msg) => {
                                        *banner = msg;
                                        audio.play(SfxKind::WarpJump);
                                        *dirty = true;
                                    }
                                    Err(err) => {
                                        audio.play(SfxKind::ErrorBuzz);
                                        *banner = err;
                                    }
                                }
                            }
                        }
                    }
                });
            });
    }

    ui.add_space(6.0);

    // Transport Tycoon Quick Route Builder
    egui::Frame::group(ui.style())
        .inner_margin(8.0)
        .show(ui, |ui| {
            ui.label(egui::RichText::new("Logistics Network Builder").strong());
            let kinds = [RouteKind::RailLine, RouteKind::SkyLift, RouteKind::JumpGate];
            ui.horizontal_wrapped(|ui| {
                for (idx, k) in kinds.iter().enumerate() {
                    let (cr, fe) = k.build_cost();
                    let label = format!("{} ({cr}cr,{fe}FE)", k.label());
                    if ui.selectable_label(ui_state.route_kind == idx, label).clicked() {
                        ui_state.route_target_idx = 0;
                        ui_state.route_kind = idx;
                    }
                }
            });

            let valid_targets: Vec<usize> = (0..systems.len())
                .filter(|&i| {
                    i != world.current_system_idx
                        && (kinds[ui_state.route_kind] == RouteKind::JumpGate || world.can_jump_to(i))
                })
                .collect();
            if !valid_targets.contains(&ui_state.route_target_idx) {
                if let Some(&first) = valid_targets.first() {
                    ui_state.route_target_idx = first;
                }
            }
            ui.horizontal_wrapped(|ui| {
                ui.label("Dest:");
                for &ti in valid_targets.iter().take(5) {
                    if ui.selectable_label(ui_state.route_target_idx == ti, &systems[ti].name).clicked() {
                        ui_state.route_target_idx = ti;
                    }
                }
                if ui.button("Build Route").clicked() {
                    match world.create_route(Some(identity), kinds[ui_state.route_kind], ui_state.route_target_idx) {
                        Ok(msg) => {
                            *banner = msg;
                            audio.play(SfxKind::BuildOutpost);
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

    ui.add_space(6.0);

    // EVE Online Regional Commodity Exchange
    egui::Frame::group(ui.style())
        .inner_margin(8.0)
        .show(ui, |ui| {
            ui.label(egui::RichText::new(format!(
                "Regional Commodity Exchange (Cargo {}/{})",
                world.used_cargo(),
                world.ship.cargo_capacity()
            )).strong());
            for kind in ResourceKind::ALL {
                let (buy_p, sell_p) = world.market_price(kind);
                let qty = world.resource_qty(kind);
                ui.horizontal_wrapped(|ui| {
                    ui.label(format!("{:<11} [{qty}]", kind.label()));
                    if ui.small_button(format!("Buy 1 ({buy_p}cr)")).clicked() {
                        match world.market_trade(Some(identity), kind, true, 1) {
                            Ok(m) => {
                                *banner = m;
                                audio.play(SfxKind::TradeChime);
                                *dirty = true;
                            }
                            Err(e) => {
                                audio.play(SfxKind::ErrorBuzz);
                                *banner = e;
                            }
                        }
                    }
                    if ui.small_button(format!("Sell 1 ({sell_p}cr)")).clicked() {
                        match world.market_trade(Some(identity), kind, false, 1) {
                            Ok(m) => {
                                *banner = m;
                                audio.play(SfxKind::TradeChime);
                                *dirty = true;
                            }
                            Err(e) => {
                                audio.play(SfxKind::ErrorBuzz);
                                *banner = e;
                            }
                        }
                    }
                });
            }
        });
}
