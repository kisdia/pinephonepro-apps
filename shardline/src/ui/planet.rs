//! Single-screen responsive Planet 8x6 tile grid, Automaton Outposts, and Terraforming.

use eframe::egui::{self, Align2, Color32, FontId, Pos2, Rect, Sense, Stroke, Vec2};

use crate::audio::{AudioEngine, SfxKind};
use crate::identity::PlayerIdentity;
use crate::procgen::{Biome, Planet, GRID_H, GRID_W};
use crate::sim::WorldState;
use crate::tcg::{BattleState, EncounterKind};
use crate::ui::fx::paint_target_reticle;
use crate::ui::glyphs::rgb;

#[derive(Default)]
pub struct PlanetUiState {
    pub terraform_target_idx: usize,
}

#[allow(clippy::too_many_arguments)]
pub fn render(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    identity: &PlayerIdentity,
    ui_state: &mut PlanetUiState,
    banner: &mut String,
    active_battle: &mut Option<BattleState>,
    switch_to_battle: &mut bool,
    audio: &AudioEngine,
    dirty: &mut bool,
) {
    let sys = match world.current_system() {
        Some(s) => s.clone(),
        None => {
            ui.label("No active system.");
            return;
        }
    };

    let avail = ui.available_size();
    let is_landscape = avail.x > avail.y * 1.35_f32;
    let time = ui.ctx().input(|i| i.time);

    // Compact 1-row orbit selector pills
    ui.horizontal_wrapped(|ui| {
        ui.label(egui::RichText::new(format!("{}:", sys.name)).strong().size(12.5));
        for (idx, p) in sys.planets.iter().enumerate() {
            let selected = idx == world.selected_planet_idx;
            if ui
                .selectable_label(selected, format!("{} ({})", p.name, p.biome.label()))
                .clicked()
            {
                world.selected_planet_idx = idx;
                world.selected_tile = (2, 2);
                audio.play(SfxKind::TabClick);
            }
        }
    });

    let planet = match world.current_planet() {
        Some(p) => p.clone(),
        None => return,
    };

    if !is_landscape {
        if let Some(orig) = planet.terraformed_from {
            ui.colored_label(
                Color32::from_rgb(134, 239, 172),
                egui::RichText::new(format!("Terraformed from {} -> {}", orig.label(), planet.biome.label())).small(),
            );
        } else {
            ui.add(
                egui::Label::new(
                    egui::RichText::new(&planet.lore)
                        .small()
                        .color(Color32::from_rgb(165, 178, 198)),
                )
                .truncate(),
            );
        }
    }

    if is_landscape {
        let grid_max_h = (ui.available_height() - 6.0_f32).clamp(102.0_f32, 200.0_f32);
        let grid_max_w = (avail.x * 0.42_f32).max(130.0_f32);
        let cell = (grid_max_h / (GRID_H as f32))
            .min(grid_max_w / (GRID_W as f32))
            .floor()
            .clamp(16.0_f32, 34.0_f32);
        ui.horizontal_top(|ui| {
            render_planet_grid(ui, world, &planet, cell, time, audio);
            ui.vertical(|ui| {
                render_inspector_and_terraform(
                    ui,
                    world,
                    identity,
                    &planet,
                    ui_state,
                    banner,
                    active_battle,
                    switch_to_battle,
                    audio,
                    dirty,
                );
            });
        });
    } else {
        let rem_h = ui.available_height();
        let max_grid_h = (rem_h * 0.46_f32).clamp(112.0_f32, 228.0_f32);
        let cell = (max_grid_h / (GRID_H as f32))
            .min((avail.x - 4.0_f32) / (GRID_W as f32))
            .floor()
            .clamp(16.0_f32, 38.0_f32);
        ui.vertical_centered(|ui| {
            render_planet_grid(ui, world, &planet, cell, time, audio);
        });
        render_inspector_and_terraform(
            ui,
            world,
            identity,
            &planet,
            ui_state,
            banner,
            active_battle,
            switch_to_battle,
            audio,
            dirty,
        );
    }
}

fn render_planet_grid(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    planet: &Planet,
    cell: f32,
    time: f64,
    audio: &AudioEngine,
) {
    let canvas_w = cell * (GRID_W as f32);
    let canvas_h = cell * (GRID_H as f32);
    let (resp, painter) = ui.allocate_painter(Vec2::new(canvas_w, canvas_h), Sense::click());
    let rect = resp.rect;
    let clipped = painter.with_clip_rect(rect);

    if resp.clicked() {
        if let Some(pos) = resp.interact_pointer_pos() {
            let tx = ((pos.x - rect.left()) / cell).floor().clamp(0.0, (GRID_W - 1) as f32) as u8;
            let ty = ((pos.y - rect.top()) / cell).floor().clamp(0.0, (GRID_H - 1) as f32) as u8;
            if world.selected_tile != (tx, ty) {
                audio.play(SfxKind::TabClick);
            }
            world.selected_tile = (tx, ty);
        }
    }

    for ty in 0..GRID_H {
        for tx in 0..GRID_W {
            let tile = match planet.tile(tx, ty) {
                Some(t) => t,
                None => continue,
            };
            let tile_rect = Rect::from_min_size(
                Pos2::new(rect.left() + (tx as f32) * cell, rect.top() + (ty as f32) * cell),
                Vec2::splat(cell),
            )
            .shrink(1.5_f32);
            let base = rgb(tile.biome.rgb());
            let fill = Color32::from_rgb(base.r() / 3 + 12, base.g() / 3 + 12, base.b() / 3 + 14);
            clipped.rect_filled(tile_rect, 3.0_f32, fill);
            clipped.rect_stroke(
                tile_rect,
                3.0_f32,
                Stroke::new(0.8_f32, Color32::from_rgba_unmultiplied(base.r(), base.g(), base.b(), 65)),
            );

            // Crisp biome micro-terrain texture motifs
            let motif_col = Color32::from_rgba_unmultiplied(base.r(), base.g(), base.b(), 90);
            let c = tile_rect.center();
            match tile.biome {
                Biome::Cryo => {
                    clipped.line_segment(
                        [tile_rect.left_top() + Vec2::splat(3.0_f32), tile_rect.right_bottom() - Vec2::splat(3.0_f32)],
                        Stroke::new(1.0_f32, motif_col),
                    );
                }
                Biome::Volcanic => {
                    clipped.circle_filled(c + Vec2::new(-cell * 0.2_f32, cell * 0.16_f32), 1.8_f32, motif_col);
                    clipped.circle_filled(c + Vec2::new(cell * 0.18_f32, -cell * 0.18_f32), 1.4_f32, motif_col);
                }
                Biome::Void => {
                    clipped.circle_stroke(c, cell * 0.24_f32, Stroke::new(1.0_f32, motif_col));
                }
                Biome::Crystal => {
                    let r = cell * 0.18_f32;
                    let pts = vec![
                        Pos2::new(c.x, c.y - r),
                        Pos2::new(c.x + r, c.y),
                        Pos2::new(c.x, c.y + r),
                        Pos2::new(c.x - r, c.y),
                    ];
                    clipped.add(egui::Shape::convex_polygon(pts, Color32::TRANSPARENT, Stroke::new(1.0_f32, motif_col)));
                }
                Biome::Verdant | Biome::Toxic => {
                    clipped.circle_filled(c + Vec2::new(-cell * 0.22_f32, -cell * 0.18_f32), 1.4_f32, motif_col);
                    clipped.circle_filled(c + Vec2::new(cell * 0.18_f32, cell * 0.16_f32), 1.2_f32, motif_col);
                }
            }

            if tile.resource.is_some() {
                clipped.circle_filled(c, cell * 0.19_f32, Color32::from_rgba_unmultiplied(base.r(), base.g(), base.b(), 70));
                clipped.circle_filled(c, cell * 0.11_f32, base);
            }
            if tile.has_ruin {
                let rcol = if tile.ruin_cleared {
                    Color32::from_rgb(110, 115, 130)
                } else {
                    let pulse = 0.7_f32 + 0.3_f32 * ((time as f32 * 4.0_f32 + tx as f32).sin());
                    Color32::from_rgba_unmultiplied(250, 204, 21, (pulse * 255.0_f32) as u8)
                };
                if !tile.ruin_cleared {
                    clipped.circle_stroke(
                        Pos2::new(tile_rect.right() - 5.5_f32, tile_rect.top() + 5.5_f32),
                        4.2_f32,
                        Stroke::new(1.0_f32, rcol),
                    );
                }
                clipped.text(
                    Pos2::new(tile_rect.right() - 3.0_f32, tile_rect.top() + 1.0_f32),
                    Align2::RIGHT_TOP,
                    "R",
                    FontId::proportional(9.5_f32),
                    rcol,
                );
            }
            let has_outpost = world.outposts.iter().any(|o| {
                o.sector == world.sector_coords
                    && o.system_idx == world.current_system_idx
                    && o.planet_idx == world.selected_planet_idx
                    && o.tile_x == tx
                    && o.tile_y == ty
            });
            if has_outpost {
                let beacon_a = (140.0_f32 + 115.0_f32 * ((time as f32 * 3.8_f32).sin())) as u8;
                clipped.rect_stroke(
                    tile_rect.shrink(2.2_f32),
                    2.0_f32,
                    Stroke::new(1.8_f32, Color32::from_rgb(72, 210, 255)),
                );
                clipped.circle_filled(
                    Pos2::new(tile_rect.left() + 5.0_f32, tile_rect.bottom() - 5.0_f32),
                    2.2_f32,
                    Color32::from_rgba_unmultiplied(96, 235, 255, beacon_a),
                );
                clipped.text(
                    tile_rect.center(),
                    Align2::CENTER_CENTER,
                    "OP",
                    FontId::proportional(9.5_f32),
                    Color32::WHITE,
                );
            }
            if (tx, ty) == world.selected_tile {
                paint_target_reticle(&clipped, tile_rect.shrink(1.0_f32), Color32::from_rgb(110, 235, 255), time);
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn render_inspector_and_terraform(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    identity: &PlayerIdentity,
    planet: &Planet,
    ui_state: &mut PlanetUiState,
    banner: &mut String,
    active_battle: &mut Option<BattleState>,
    switch_to_battle: &mut bool,
    audio: &AudioEngine,
    dirty: &mut bool,
) {
    // Selected Tile Inspector & Automaton Outpost Actions
    let (sx, sy) = world.selected_tile;
    if let Some(tile) = planet.tile(sx, sy).cloned() {
        egui::Frame::group(ui.style())
            .inner_margin(4.0)
            .show(ui, |ui| {
                let res_txt = tile
                    .resource
                    .map(|r| format!("{} R{}", r.short(), tile.richness))
                    .unwrap_or_else(|| "Barren".to_string());
                ui.horizontal_wrapped(|ui| {
                    ui.label(
                        egui::RichText::new(format!("({sx},{sy}) {} · {res_txt}", tile.biome.label()))
                            .strong()
                            .size(12.0),
                    );
                    if tile.has_ruin {
                        let st = if tile.ruin_cleared { "Cleared" } else { "Relic!" };
                        ui.colored_label(
                            Color32::from_rgb(250, 204, 21),
                            egui::RichText::new(format!("{} ({st})", tile.ruin_name.as_deref().unwrap_or("Ruin"))).small(),
                        );
                    }
                });

                let existing_op_idx = world.outposts.iter().position(|o| {
                    o.sector == world.sector_coords
                        && o.system_idx == world.current_system_idx
                        && o.planet_idx == world.selected_planet_idx
                        && o.tile_x == sx
                        && o.tile_y == sy
                });

                ui.horizontal_wrapped(|ui| {
                    if let Some(op_idx) = existing_op_idx {
                        let op = &world.outposts[op_idx];
                        ui.label(
                            egui::RichText::new(format!(
                                "{} automatons · {}% · Lab T{}",
                                op.automatons, op.morale, op.lab_level
                            ))
                            .small(),
                        );
                        if ui.small_button("Upgrade Lab (75cr+2CR)").clicked() {
                            match world.upgrade_outpost_lab(Some(identity), op_idx) {
                                Ok(m) => {
                                    *banner = m;
                                    audio.play(SfxKind::BuildOutpost);
                                    *dirty = true;
                                }
                                Err(e) => {
                                    audio.play(SfxKind::ErrorBuzz);
                                    *banner = e;
                                }
                            }
                        }
                    } else if ui.small_button("Build Outpost (80cr+2FE)").clicked() {
                        match world.build_outpost(Some(identity), sx, sy) {
                            Ok(m) => {
                                *banner = m;
                                audio.play(SfxKind::BuildOutpost);
                                *dirty = true;
                            }
                            Err(e) => {
                                audio.play(SfxKind::ErrorBuzz);
                                *banner = e;
                            }
                        }
                    }

                    if ui.small_button("Hunt Wild").clicked() {
                        let enc = world.sample_wild_encounter();
                        let seed = world.next_seed();
                        let deck = world.active_deck();
                        let bonuses = world.ship_combat_bonuses();
                        *active_battle = Some(BattleState::new_with_bonuses(
                            deck,
                            enc,
                            seed,
                            world.next_uid,
                            bonuses,
                        ));
                        audio.play(SfxKind::Overcharge);
                        *switch_to_battle = true;
                    }
                    if tile.has_ruin && !tile.ruin_cleared && ui.small_button("Delve Ruin").clicked() {
                        let enc = EncounterKind::RuinDelve {
                            biome: tile.biome,
                            planet_name: planet.name.clone(),
                            tile_x: sx,
                            tile_y: sy,
                        };
                        let seed = world.next_seed();
                        let deck = world.active_deck();
                        let bonuses = world.ship_combat_bonuses();
                        *active_battle = Some(BattleState::new_with_bonuses(
                            deck,
                            enc,
                            seed,
                            world.next_uid,
                            bonuses,
                        ));
                        audio.play(SfxKind::ScanPing);
                        *switch_to_battle = true;
                    }
                });
            });
    }

    // Compact 1-box Terraforming Control
    egui::Frame::group(ui.style())
        .inner_margin(4.0)
        .show(ui, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.label(egui::RichText::new("Terraform:").strong().small());
                for (idx, b) in Biome::ALL.iter().enumerate() {
                    if ui
                        .selectable_label(ui_state.terraform_target_idx == idx, egui::RichText::new(b.label()).small())
                        .clicked()
                    {
                        ui_state.terraform_target_idx = idx;
                    }
                }
                let target_b = Biome::ALL[ui_state.terraform_target_idx % Biome::ALL.len()];
                if ui
                    .small_button(format!("-> {} (120cr+2AE+2BI)", target_b.label()))
                    .clicked()
                {
                    match world.terraform_current_planet(Some(identity), target_b) {
                        Ok(m) => {
                            *banner = m;
                            audio.play(SfxKind::Evolve);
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
