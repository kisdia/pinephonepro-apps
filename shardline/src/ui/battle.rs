//! Single-screen responsive Hearthstone-like creature TCG battle arena (zero vertical overflow).

use eframe::egui::{self, Color32, Pos2, Sense, Stroke, Vec2};

use crate::audio::{AudioEngine, SfxKind};
use crate::creatures::{Keyword, Rarity};
use crate::identity::PlayerIdentity;
use crate::sim::WorldState;
use crate::tcg::{BattleOutcome, BattleState, EncounterKind};
use crate::ui::fx::{
    FxQueue, paint_energy_crystals, paint_hp_bar, paint_target_reticle,
};
use crate::ui::glyphs::{paint_creature_glyph_animated, rgb};

#[allow(clippy::too_many_arguments)]
pub fn render(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    identity: &PlayerIdentity,
    active_battle: &mut Option<BattleState>,
    banner: &mut String,
    fx: &mut FxQueue,
    audio: &AudioEngine,
    dirty: &mut bool,
) {
    if active_battle.is_none() {
        render_lobby(ui, world, active_battle, audio);
        return;
    }

    let time = ui.ctx().input(|i| i.time);
    let mut claim_and_close = false;
    let avail = ui.available_size();
    let b = active_battle.as_mut().unwrap();
    let prev_outcome_none = b.outcome.is_none();

    // Dynamic heights ensure entire arena + hand always stay within one single screen
    let avail_h = avail.y.max(180.0_f32);
    let avail_w = avail.x.max(180.0_f32);
    let compact_landscape = avail_h < 280.0_f32;
    let frame_margin = if compact_landscape { 2.5_f32 } else { 4.0_f32 };
    let budget_cards = (avail_h - 108.0_f32).max(90.0_f32);
    let slot_h = (budget_cards * 0.30_f32).clamp(32.0_f32, 72.0_f32);
    let hand_h = (budget_cards * 0.38_f32).clamp(36.0_f32, 82.0_f32);
    let slot_w = ((avail_w - 16.0_f32) / 4.0_f32).floor().clamp(42.0_f32, 112.0_f32);
    let hp_w = (avail_w * 0.26_f32).clamp(66.0_f32, 104.0_f32);

    // 1. Enemy Commander Strip
    let mut enemy_strip_rect = egui::Rect::NOTHING;
    egui::Frame::group(ui.style())
        .inner_margin(frame_margin)
        .show(ui, |ui| {
            ui.horizontal(|ui| {
                let short_name: String = b.enemy.name.chars().take(14).collect();
                ui.label(egui::RichText::new(short_name).strong().size(12.0));
                paint_hp_bar(
                    ui,
                    "enemy_hp",
                    b.enemy.hp,
                    b.enemy.max_hp,
                    hp_w,
                    13.0_f32,
                    Color32::from_rgb(220, 68, 78),
                );
                ui.label(egui::RichText::new(format!("H:{} D:{}", b.enemy.hand.len(), b.enemy.deck.len())).small());
            });
            enemy_strip_rect = ui.min_rect();
        });

    // 2. Enemy Board (max 4 slots)
    let enemy_has_guard = b.has_enemy_guard();
    let has_selected_atk = b.selected_attacker_idx.is_some();
    let mut attack_target_unit: Option<(usize, egui::Rect)> = None;
    ui.horizontal(|ui| {
        if b.enemy.board.is_empty() {
            ui.add_sized([avail_w, slot_h * 0.58], egui::Label::new(egui::RichText::new("— Empty enemy frontline —").small()));
        } else {
            for (idx, u) in b.enemy.board.iter().enumerate() {
                let valid_target = has_selected_atk && (!enemy_has_guard || u.has_kw(Keyword::Guard));
                let border = if valid_target {
                    Color32::from_rgb(248, 113, 113)
                } else if u.has_kw(Keyword::Guard) {
                    Color32::from_rgb(250, 204, 21)
                } else {
                    Color32::from_rgb(65, 72, 92)
                };
                let (clicked, u_rect) = render_board_unit(ui, u, slot_w, slot_h, border, false, false, valid_target, time);
                if clicked && valid_target {
                    attack_target_unit = Some((idx, u_rect));
                }
            }
        }
    });

    if let (Some(a_idx), Some((t_idx, t_rect))) = (b.selected_attacker_idx, attack_target_unit) {
        let atk_dmg = b.player.board.get(a_idx).map(|u| u.attack).unwrap_or(0);
        match b.attack_unit(a_idx, t_idx) {
            Ok(()) => {
                audio.play(SfxKind::AttackHit);
                fx.push(
                    t_rect.center(),
                    format!("-{atk_dmg}"),
                    Color32::from_rgb(248, 113, 113),
                    0.75_f32,
                );
            }
            Err(err) => {
                audio.play(SfxKind::ErrorBuzz);
                *banner = err;
            }
        }
    }

    // Center Arena Divider Seam (zero vertical layout cost)
    let seam_y = ui.cursor().top() + 1.0_f32;
    let seam_left = ui.max_rect().left();
    ui.painter().line_segment(
        [Pos2::new(seam_left, seam_y), Pos2::new(seam_left + avail_w, seam_y)],
        Stroke::new(1.0_f32, Color32::from_rgba_unmultiplied(72, 185, 245, 95)),
    );

    // 3. Tactical Action Strip
    let mut tactical_center = enemy_strip_rect.center();
    egui::Frame::group(ui.style())
        .inner_margin(frame_margin)
        .show(ui, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.label(
                    egui::RichText::new(format!("T{}", b.turn))
                        .strong()
                        .size(12.0)
                        .color(Color32::from_rgb(96, 215, 255)),
                );
                paint_energy_crystals(ui, b.player.energy.into(), b.player.max_energy.into(), time);
                if ui
                    .add_enabled(
                        b.outcome.is_none() && b.player_turn && !b.player.hero_power_used && b.player.energy >= 2,
                        egui::Button::new("Overcharge(2)"),
                    )
                    .clicked()
                {
                    match b.use_hero_power() {
                        Ok(()) => {
                            audio.play(SfxKind::Overcharge);
                            fx.push(
                                ui.min_rect().center(),
                                "OVERCHARGE!",
                                Color32::from_rgb(96, 225, 255),
                                0.75_f32,
                            );
                        }
                        Err(e) => {
                            audio.play(SfxKind::ErrorBuzz);
                            *banner = e;
                        }
                    }
                }
                if let Some(a_idx) = b.selected_attacker_idx {
                    if ui
                        .add_enabled(b.outcome.is_none() && !enemy_has_guard, egui::Button::new("Hit Face"))
                        .clicked()
                    {
                        let atk_dmg = b.player.board.get(a_idx).map(|u| u.attack).unwrap_or(0);
                        match b.attack_commander(a_idx) {
                            Ok(()) => {
                                audio.play(SfxKind::AttackHit);
                                fx.push(
                                    enemy_strip_rect.center(),
                                    format!("-{atk_dmg} FACE!"),
                                    Color32::from_rgb(250, 204, 21),
                                    0.8_f32,
                                );
                            }
                            Err(e) => {
                                audio.play(SfxKind::ErrorBuzz);
                                *banner = e;
                            }
                        }
                    }
                }
                if ui
                    .add_enabled(b.outcome.is_none() && b.player_turn, egui::Button::new("End Turn"))
                    .clicked()
                {
                    audio.play(SfxKind::TabClick);
                    b.end_turn();
                }
            });
            tactical_center = ui.min_rect().center();
        });

    // 4. Player Board (max 4 slots)
    let mut toggle_attacker: Option<usize> = None;
    ui.horizontal(|ui| {
        if b.player.board.is_empty() {
            ui.add_sized([avail_w, slot_h * 0.58], egui::Label::new(egui::RichText::new("— Tap a hand card below to deploy —").small()));
        } else {
            for (idx, u) in b.player.board.iter().enumerate() {
                let selected = b.selected_attacker_idx == Some(idx);
                let border = if selected {
                    Color32::from_rgb(56, 189, 248)
                } else if u.can_attack {
                    Color32::from_rgb(74, 222, 128)
                } else {
                    Color32::from_rgb(65, 72, 92)
                };
                let (clicked, _) = render_board_unit(ui, u, slot_w, slot_h, border, selected, u.can_attack, false, time);
                if clicked && u.can_attack {
                    toggle_attacker = Some(idx);
                }
            }
        }
    });
    if let Some(idx) = toggle_attacker {
        audio.play(SfxKind::TabClick);
        b.selected_attacker_idx = if b.selected_attacker_idx == Some(idx) { None } else { Some(idx) };
    }

    // 5. Player Commander Strip
    egui::Frame::group(ui.style())
        .inner_margin(frame_margin)
        .show(ui, |ui| {
            ui.horizontal(|ui| {
                let short_ship: String = world.ship.name.chars().take(14).collect();
                ui.label(egui::RichText::new(format!("{short_ship} (You)")).strong().size(12.0));
                paint_hp_bar(
                    ui,
                    "player_hp",
                    b.player.hp,
                    b.player.max_hp,
                    hp_w,
                    13.0_f32,
                    Color32::from_rgb(46, 196, 112),
                );
                ui.label(egui::RichText::new(format!("Deck:{}", b.player.deck.len())).small());
            });
        });

    // 6. Outcome Banner OR Hand Cards sized cleanly to screen width (zero horizontal scroll)
    if let Some(outcome) = b.outcome.clone() {
        egui::Frame::group(ui.style())
            .inner_margin(5.0)
            .show(ui, |ui| {
                let (title, col) = match outcome {
                    BattleOutcome::Victory => ("VICTORY!", Color32::from_rgb(74, 222, 128)),
                    BattleOutcome::Defeat => ("DEFEAT", Color32::from_rgb(248, 113, 113)),
                };
                ui.colored_label(col, egui::RichText::new(title).strong().size(14.5));
                if let Some(rew) = &b.reward {
                    ui.label(egui::RichText::new(&rew.summary).small());
                }
                if ui.button("Claim & Return").clicked() {
                    audio.play(SfxKind::TradeChime);
                    claim_and_close = true;
                }
            });
    } else {
        let mut play_idx: Option<(usize, egui::Pos2)> = None;
        let hand_n = b.player.hand.len().max(1);
        let gap = 4.0_f32;
        let cols = hand_n.min(6) as f32;
        let card_w = ((avail_w - gap * (cols - 1.0_f32)) / cols)
            .floor()
            .clamp(42.0_f32, 74.0_f32);
        let compact_card = hand_h < 54.0_f32;
        let glyph_sz = if compact_card {
            (hand_h - 8.0_f32).clamp(18.0_f32, 28.0_f32)
        } else {
            (hand_h * 0.42_f32).clamp(24.0_f32, 34.0_f32)
        };
        ui.horizontal_wrapped(|ui| {
            ui.spacing_mut().item_spacing = Vec2::new(gap, 3.0_f32);
            for (idx, card) in b.player.hand.iter().enumerate() {
                let affordable = card.cost <= b.player.energy && b.player.board.len() < crate::tcg::MAX_BOARD;
                let rarity_col = rgb(card.rarity.rgb());
                let border = if affordable {
                    rarity_col
                } else {
                    Color32::from_rgb(55, 60, 74)
                };
                let (rect, resp) = ui.allocate_exact_size(Vec2::new(card_w, hand_h), Sense::click());
                let p = ui.painter();
                p.rect_filled(rect, 5.0_f32, Color32::from_rgb(16, 22, 36));
                if affordable {
                    p.rect_stroke(
                        rect.expand(1.0_f32),
                        6.0_f32,
                        Stroke::new(1.0_f32, Color32::from_rgba_unmultiplied(72, 200, 255, 65)),
                    );
                }
                p.rect_stroke(rect, 5.0_f32, Stroke::new(if affordable { 1.8_f32 } else { 1.0_f32 }, border));

                let shimmer = matches!(card.rarity, Rarity::Mythic | Rarity::Genesis);
                if compact_card {
                    let g_rect = egui::Rect::from_min_size(rect.min + Vec2::new(4.0_f32, 4.0_f32), Vec2::splat(glyph_sz));
                    paint_creature_glyph_animated(p, g_rect, card.glyph_seed, rgb(card.biome.rgb()), border, time, shimmer);
                    p.circle_filled(rect.min + Vec2::new(8.0_f32, 8.0_f32), 6.0_f32, Color32::from_rgb(37, 99, 235));
                    p.text(
                        rect.min + Vec2::new(8.0_f32, 8.0_f32),
                        egui::Align2::CENTER_CENTER,
                        format!("{}", card.cost),
                        egui::FontId::proportional(8.5_f32),
                        Color32::WHITE,
                    );
                    p.text(
                        egui::Pos2::new(rect.right() - 4.0_f32, rect.top() + 3.0_f32),
                        egui::Align2::RIGHT_TOP,
                        card.name.split_whitespace().last().unwrap_or(&card.name).chars().take(6).collect::<String>(),
                        egui::FontId::proportional(8.5_f32),
                        Color32::WHITE,
                    );
                    p.text(
                        egui::Pos2::new(rect.right() - 4.0_f32, rect.bottom() - 3.0_f32),
                        egui::Align2::RIGHT_BOTTOM,
                        format!("{}/{}", card.attack, card.health),
                        egui::FontId::proportional(9.5_f32),
                        Color32::from_rgb(250, 204, 21),
                    );
                } else {
                    let gx = rect.min.x + (card_w - glyph_sz) * 0.5_f32;
                    let g_rect = egui::Rect::from_min_size(egui::Pos2::new(gx, rect.min.y + 4.0_f32), Vec2::splat(glyph_sz));
                    paint_creature_glyph_animated(p, g_rect, card.glyph_seed, rgb(card.biome.rgb()), border, time, shimmer);

                    p.circle_filled(rect.min + Vec2::new(10.0_f32, 10.0_f32), 7.5_f32, Color32::from_rgb(37, 99, 235));
                    p.text(
                        rect.min + Vec2::new(10.0_f32, 10.0_f32),
                        egui::Align2::CENTER_CENTER,
                        format!("{}", card.cost),
                        egui::FontId::proportional(9.5_f32),
                        Color32::WHITE,
                    );
                    p.text(
                        egui::Pos2::new(rect.center().x, g_rect.bottom() + 2.0_f32),
                        egui::Align2::CENTER_TOP,
                        card.name.split_whitespace().last().unwrap_or(&card.name).chars().take(7).collect::<String>(),
                        egui::FontId::proportional(8.5_f32),
                        Color32::WHITE,
                    );
                    let kw_txt = card.keywords.first().map(|k| k.short()).unwrap_or("-");
                    p.text(
                        egui::Pos2::new(rect.center().x, rect.bottom() - 12.0_f32),
                        egui::Align2::CENTER_BOTTOM,
                        kw_txt,
                        egui::FontId::proportional(8.0_f32),
                        Color32::from_rgb(175, 195, 225),
                    );
                    p.text(
                        egui::Pos2::new(rect.left() + 5.0_f32, rect.bottom() - 3.0_f32),
                        egui::Align2::LEFT_BOTTOM,
                        format!("{}", card.attack),
                        egui::FontId::proportional(10.0_f32),
                        Color32::from_rgb(250, 204, 21),
                    );
                    p.text(
                        egui::Pos2::new(rect.right() - 5.0_f32, rect.bottom() - 3.0_f32),
                        egui::Align2::RIGHT_BOTTOM,
                        format!("{}", card.health),
                        egui::FontId::proportional(10.0_f32),
                        Color32::from_rgb(74, 222, 128),
                    );
                }

                if resp.clicked() && affordable {
                    play_idx = Some((idx, rect.center()));
                }
            }
        });
        if let Some((idx, pos)) = play_idx {
            match b.play_card(idx) {
                Ok(()) => {
                    audio.play(SfxKind::CardDeploy);
                    fx.push(tactical_center.lerp(pos, 0.35_f32), "DEPLOYED!", Color32::from_rgb(120, 235, 180), 0.7_f32);
                }
                Err(err) => {
                    audio.play(SfxKind::ErrorBuzz);
                    *banner = err;
                }
            }
        }
    }

    // 7. Single-Line Latest Log Ticker
    if let Some(last) = b.log.last() {
        ui.add(
            egui::Label::new(
                egui::RichText::new(last)
                    .small()
                    .color(Color32::from_rgb(165, 178, 198)),
            )
            .truncate(),
        );
    }

    if prev_outcome_none {
        match b.outcome {
            Some(BattleOutcome::Victory) => audio.play(SfxKind::VictoryFanfare),
            Some(BattleOutcome::Defeat) => audio.play(SfxKind::DefeatTone),
            None => {}
        }
    }

    // Floating combat popups (zero layout cost)
    fx.paint(ui.painter());

    if claim_and_close {
        if let Some(finished) = active_battle.take() {
            if let Some(out) = finished.outcome {
                world.apply_battle_outcome(Some(identity), &finished.encounter, &out, finished.reward.as_ref());
                if let Some(r) = &finished.reward {
                    *banner = r.summary.clone();
                }
                *dirty = true;
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn render_board_unit(
    ui: &mut egui::Ui,
    u: &crate::tcg::UnitOnBoard,
    w: f32,
    h: f32,
    border: Color32,
    highlighted: bool,
    ready_glow: bool,
    target_reticle: bool,
    time: f64,
) -> (bool, egui::Rect) {
    let (rect, resp) = ui.allocate_exact_size(Vec2::new(w, h), Sense::click());
    let p = ui.painter();
    let bg = if highlighted {
        Color32::from_rgb(24, 44, 72)
    } else {
        Color32::from_rgb(16, 21, 34)
    };
    if ready_glow {
        let a = (45.0_f32 + 35.0_f32 * ((time as f32 * 4.5_f32).sin())) as u8;
        p.rect_stroke(
            rect.expand(1.5_f32),
            6.0_f32,
            Stroke::new(1.5_f32, Color32::from_rgba_unmultiplied(74, 222, 128, a)),
        );
    }
    p.rect_filled(rect, 5.0_f32, bg);
    p.rect_stroke(rect, 5.0_f32, Stroke::new(1.8_f32, border));

    let shimmer = matches!(u.card.rarity, Rarity::Mythic | Rarity::Genesis);
    let mut badges: Vec<&str> = u.keywords.iter().map(|k| k.short()).collect();
    if u.has_shield && !badges.contains(&"SHD") {
        badges.push("SHD");
    }
    if h < 50.0_f32 {
        let gsz = (h - 6.0_f32).clamp(18.0_f32, 26.0_f32);
        let g_rect = egui::Rect::from_min_size(rect.min + Vec2::new(3.0_f32, 3.0_f32), Vec2::splat(gsz));
        paint_creature_glyph_animated(p, g_rect, u.card.glyph_seed, rgb(u.card.biome.rgb()), border, time, shimmer);
        p.text(
            egui::Pos2::new(rect.right() - 4.0_f32, rect.top() + 3.0_f32),
            egui::Align2::RIGHT_TOP,
            u.card.name.split_whitespace().last().unwrap_or(&u.card.name).chars().take(6).collect::<String>(),
            egui::FontId::proportional(8.5_f32),
            Color32::WHITE,
        );
        p.text(
            egui::Pos2::new(rect.right() - 4.0_f32, rect.bottom() - 3.0_f32),
            egui::Align2::RIGHT_BOTTOM,
            format!("{}/{}", u.attack, u.health),
            egui::FontId::proportional(9.5_f32),
            Color32::from_rgb(74, 222, 128),
        );
    } else {
        let gsz = (h * 0.42_f32).clamp(20.0_f32, 32.0_f32);
        let g_rect = egui::Rect::from_min_size(rect.min + Vec2::new((w - gsz) * 0.5_f32, 3.0_f32), Vec2::splat(gsz));
        paint_creature_glyph_animated(p, g_rect, u.card.glyph_seed, rgb(u.card.biome.rgb()), border, time, shimmer);

        p.text(
            egui::Pos2::new(rect.center().x, g_rect.bottom() + 2.0_f32),
            egui::Align2::CENTER_TOP,
            u.card.name.split_whitespace().last().unwrap_or(&u.card.name),
            egui::FontId::proportional(9.0_f32),
            Color32::WHITE,
        );
        p.text(
            egui::Pos2::new(rect.center().x, rect.bottom() - 13.0_f32),
            egui::Align2::CENTER_BOTTOM,
            if badges.is_empty() { "-".to_string() } else { badges.join(" ") },
            egui::FontId::proportional(8.0_f32),
            Color32::from_rgb(165, 200, 255),
        );
        p.text(
            rect.min + Vec2::new(5.0_f32, h - 4.0_f32),
            egui::Align2::LEFT_BOTTOM,
            format!("{}", u.attack),
            egui::FontId::proportional(10.5_f32),
            Color32::from_rgb(250, 204, 21),
        );
        p.text(
            rect.min + Vec2::new(w - 5.0_f32, h - 4.0_f32),
            egui::Align2::RIGHT_BOTTOM,
            format!("{}", u.health),
            egui::FontId::proportional(10.5_f32),
            Color32::from_rgb(74, 222, 128),
        );
    }
    if target_reticle {
        paint_target_reticle(p, rect.shrink(1.0_f32), Color32::from_rgb(248, 113, 113), time);
    }
    (resp.clicked(), rect)
}

fn render_lobby(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    active_battle: &mut Option<BattleState>,
    audio: &AudioEngine,
) {
    ui.label(egui::RichText::new("Tactical Encounter Deck Ready").strong().size(15.0));
    let bonuses = world.ship_combat_bonuses();
    ui.label(
        egui::RichText::new(format!(
            "Ship: {} · Max HP {} · Overcharge +{} · First Summon +{} ATK",
            world.ship.name, bonuses.max_hp, bonuses.hero_power_bonus, bonuses.first_summon_buff
        ))
        .small()
        .color(Color32::from_rgb(165, 195, 225)),
    );
    ui.add_space(6.0);

    ui.horizontal_wrapped(|ui| {
        if ui.button("Wild Creature Hunt (Current Planet)").clicked() {
            let enc = world.sample_wild_encounter();
            let seed = world.next_seed();
            let deck = world.active_deck();
            *active_battle = Some(BattleState::new_with_bonuses(deck, enc, seed, world.next_uid, bonuses));
            audio.play(SfxKind::Overcharge);
        }
        if ui.button("Orbital Arena Skirmish").clicked() {
            let seed = world.next_seed();
            let deck = world.active_deck();
            *active_battle = Some(BattleState::new_with_bonuses(deck, EncounterKind::ArenaSkirmish, seed, world.next_uid, bonuses));
            audio.play(SfxKind::Overcharge);
        }
        if ui.button("Null-Sec Corsair Intercept").clicked() {
            let sys_name = world
                .current_system()
                .map(|s| s.name.clone())
                .unwrap_or_else(|| "Frontier".to_string());
            let seed = world.next_seed();
            let deck = world.active_deck();
            *active_battle = Some(BattleState::new_with_bonuses(
                deck,
                EncounterKind::NullSecIntercept { system_name: sys_name },
                seed,
                world.next_uid,
                bonuses,
            ));
            audio.play(SfxKind::Overcharge);
        }
    });
}
