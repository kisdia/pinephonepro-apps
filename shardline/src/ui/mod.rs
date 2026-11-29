//! Top-level responsive eframe shell for PinePhone Pro: Galaxy, Planet, Ship, Battle, Cargo, Net.

pub mod battle;
pub mod fx;
pub mod galaxy;
pub mod glyphs;
pub mod inventory;
pub mod net;
pub mod planet;
pub mod ship;

use std::path::PathBuf;
use std::time::Instant;

use eframe::egui::{self, Align2, Color32, FontId, Pos2, Rect, Rounding, Stroke, Vec2};

use crate::audio::{AudioEngine, MusicMood, SfxKind};
use crate::identity::PlayerIdentity;
use crate::net::P2pNode;
use crate::sim::{WorldState, current_unix_secs};
use crate::storage::{default_data_dir, load_world_with_identity, save_world};
use crate::tcg::{BattleState, EncounterKind};
use crate::ui::fx::{
    FxQueue, TabTransition, apply_sci_fi_theme, lerp, paint_nav_icon,
};
use crate::ui::galaxy::GalaxyUiState;
use crate::ui::inventory::InventoryUiState;
use crate::ui::net::NetUiState;
use crate::ui::planet::PlanetUiState;
use crate::ui::ship::ShipUiState;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NavTab {
    Galaxy,
    Planet,
    Ship,
    Battle,
    Cargo,
    Net,
}

impl NavTab {
    pub const ALL: [NavTab; 6] = [
        NavTab::Galaxy,
        NavTab::Planet,
        NavTab::Ship,
        NavTab::Battle,
        NavTab::Cargo,
        NavTab::Net,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Self::Galaxy => "Galaxy",
            Self::Planet => "Planet",
            Self::Ship => "Ship",
            Self::Battle => "Battle",
            Self::Cargo => "Cargo",
            Self::Net => "Net",
        }
    }
}

pub struct ShardlineApp {
    pub world: WorldState,
    pub identity: PlayerIdentity,
    pub data_dir: PathBuf,
    pub p2p: P2pNode,
    pub audio: AudioEngine,
    last_music: (MusicMood, u64),
    pub tab: NavTab,
    pub active_battle: Option<BattleState>,
    pub galaxy_ui: GalaxyUiState,
    pub planet_ui: PlanetUiState,
    pub ship_ui: ShipUiState,
    pub inv_ui: InventoryUiState,
    pub net_ui: NetUiState,
    pub banner: String,
    prev_banner: String,
    banner_pulse: f32,
    pub tab_anim: TabTransition,
    pub fx: FxQueue,
    pub dirty: bool,
    pub smoke_test: bool,
    pub frame_count: u64,
    start_time: Instant,
    last_tick: Instant,
    last_save: Instant,
    style_configured: bool,
    smoke_bounds: Vec<(NavTab, f32, f32, f32, f32, f32)>,
    smoke_closer_spawned: bool,
}

impl ShardlineApp {
    pub fn new(smoke_test: bool) -> Self {
        let data_dir = default_data_dir();
        let (mut world, identity) = load_world_with_identity(&data_dir);
        let offline_ticks = if smoke_test {
            0
        } else {
            world.apply_offline_catchup(current_unix_secs())
        };
        let p2p = P2pNode::start_on_port(
            if smoke_test { 0 } else { crate::net::DEFAULT_TCP_PORT },
            world.build_sync_payload(),
            !smoke_test,
        );
        let now = Instant::now();
        let banner = if offline_ticks > 0 {
            format!("Resumed! Simulated {offline_ticks} offline ticks while away.")
        } else {
            format!("SHARDLINE Phase 2 · {} ({})", world.ship.name, identity.player_id)
        };
        Self {
            world,
            identity,
            data_dir,
            p2p,
            audio: AudioEngine::new(!smoke_test),
            last_music: (MusicMood::Explore, 0),
            tab: NavTab::Galaxy,
            active_battle: None,
            galaxy_ui: GalaxyUiState::default(),
            planet_ui: PlanetUiState::default(),
            ship_ui: ShipUiState::default(),
            inv_ui: InventoryUiState::default(),
            net_ui: NetUiState::default(),
            prev_banner: banner.clone(),
            banner,
            banner_pulse: 0.0,
            tab_anim: TabTransition::new(NavTab::Galaxy),
            fx: FxQueue::default(),
            dirty: offline_ticks > 0,
            smoke_test,
            frame_count: 0,
            start_time: now,
            last_tick: now,
            last_save: now,
            style_configured: false,
            smoke_bounds: Vec::new(),
            smoke_closer_spawned: false,
        }
    }

    pub fn verify_layout_bounds() -> Vec<(NavTab, f32, f32, f32, f32, f32)> {
        let mut results = Vec::new();
        let ctx = egui::Context::default();
        let mut app = Self::new(true);
        let bonuses = app.world.ship_combat_bonuses();
        let deck = app.world.active_deck();
        let enc = app.world.sample_wild_encounter();
        app.active_battle = Some(BattleState::new_with_bonuses(deck, enc, 77, app.world.next_uid, bonuses));

        for (w, h) in [(360.0_f32, 640.0_f32), (720.0_f32, 304.0_f32)] {
            for tab in NavTab::ALL {
                app.tab = tab;
                let mut bounds = None;
                for _ in 0..2 {
                    let raw = egui::RawInput {
                        screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, egui::Vec2::new(w, h))),
                        ..Default::default()
                    };
                    let _ = ctx.run(raw, |c| {
                        bounds = app.render_ui_frame(c);
                    });
                }
                let (left_off, right_off, top_off, used_b, panel_b) = bounds.expect("bounds recorded");
                assert!(
                    left_off >= -1.5 && right_off <= 2.5,
                    "Viewport {w}x{h} Tab {:?} overflowed horizontally: left_off={left_off} right_off={right_off}",
                    tab
                );
                if matches!(tab, NavTab::Planet | NavTab::Battle) {
                    assert!(
                        top_off >= -1.0 && used_b <= panel_b + 1.5,
                        "Viewport {w}x{h} Tab {:?} overflowed vertically: top_off={top_off} used_bottom={used_b} panel_bottom={panel_b}",
                        tab
                    );
                    results.push((tab, left_off, right_off, top_off, used_b, panel_b));
                }
            }
        }
        app.p2p.stop();
        app.audio.shutdown();
        results
    }

    fn render_ui_frame(&mut self, ctx: &egui::Context) -> Option<(f32, f32, f32, f32, f32)> {
        if !self.style_configured {
            apply_sci_fi_theme(ctx);
            self.style_configured = true;
        }

        let (time, dt) = ctx.input(|i| (i.time, i.stable_dt.clamp(0.0, 0.1)));
        self.tab_anim.switch_to(self.tab);
        self.tab_anim.step(dt);
        self.fx.step(dt);
        if self.banner != self.prev_banner {
            self.banner_pulse = 1.0;
            self.prev_banner = self.banner.clone();
        } else if self.banner_pulse > 0.0 {
            self.banner_pulse = (self.banner_pulse - dt * 1.4_f32).max(0.0_f32);
        }

        self.frame_count += 1;

        // Smoke test steps through all 6 tabs to verify zero clipping on Planet & Battle
        if self.smoke_test {
            let step = ((self.frame_count - 1) / 2) as usize;
            if step < NavTab::ALL.len() {
                self.tab = NavTab::ALL[step];
                if self.tab == NavTab::Battle && self.active_battle.is_none() {
                    let bonuses = self.world.ship_combat_bonuses();
                    let enc = EncounterKind::ArenaSkirmish;
                    let deck = self.world.active_deck();
                    self.active_battle = Some(BattleState::new_with_bonuses(deck, enc, 77, self.world.next_uid, bonuses));
                }
            }
        }

        // Merge any P2P gossip payloads received by background listener
        for remote in self.p2p.take_incoming() {
            let stats = self.world.merge_remote_sync(&remote);
            if stats.accepted_events > 0 || stats.accepted_orders > 0 {
                self.banner = format!(
                    "P2P push from {}: +{} events, +{} orders",
                    remote.player_id, stats.accepted_events, stats.accepted_orders
                );
                self.audio.play(SfxKind::ScanPing);
                self.dirty = true;
            }
        }

        // Update adaptive procedural music mood & seed when context shifts
        let sector_hash = ((self.world.sector_coords.0 as i64 as u64).wrapping_mul(73856093))
            ^ ((self.world.sector_coords.1 as i64 as u64).wrapping_mul(19349663));
        let desired_music = if let Some(b) = &self.active_battle {
            if matches!(b.outcome, Some(crate::tcg::BattleOutcome::Victory)) {
                (MusicMood::Victory, sector_hash ^ 0xbeef)
            } else {
                (MusicMood::Battle, sector_hash ^ (self.world.current_system_idx as u64 + 1))
            }
        } else {
            match self.tab {
                NavTab::Planet => (
                    MusicMood::Planet,
                    sector_hash
                        ^ ((self.world.current_system_idx as u64) << 8)
                        ^ (self.world.selected_planet_idx as u64 + 1),
                ),
                NavTab::Ship | NavTab::Cargo => (
                    MusicMood::Ship,
                    sector_hash ^ ((self.world.ship.hull as u64 + 1) << 12),
                ),
                NavTab::Galaxy | NavTab::Battle | NavTab::Net => (MusicMood::Explore, sector_hash ^ 1),
            }
        };
        if desired_music != self.last_music {
            self.last_music = desired_music;
            self.audio.set_mood(desired_music.0, desired_music.1);
        }

        // Advance simulation tick every 5 seconds while running
        if !self.smoke_test && self.last_tick.elapsed().as_secs_f32() >= 5.0 {
            self.world.advance_tick();
            self.last_tick = Instant::now();
            self.dirty = true;
        }

        if self.dirty {
            self.p2p.update_outbound(self.world.build_sync_payload());
            if !self.smoke_test && self.last_save.elapsed().as_secs_f32() >= 2.0 {
                let _ = save_world(&self.world, &self.data_dir);
                self.dirty = false;
                self.last_save = Instant::now();
            }
        }

        // Compact Top HUD Bar + Quit Button (CSD off -> zero top clip!)
        egui::TopBottomPanel::top("shardline_hud").show(ctx, |ui| {
            ui.horizontal(|ui| {
                let (dot_r, _) = ui.allocate_exact_size(Vec2::splat(10.0_f32), egui::Sense::hover());
                let pulse = 0.65_f32 + 0.35_f32 * ((time as f32 * 3.5_f32).sin());
                ui.painter().circle_filled(
                    dot_r.center(),
                    3.2_f32,
                    Color32::from_rgba_unmultiplied(72, 224, 255, (pulse * 255.0_f32) as u8),
                );
                ui.label(
                    egui::RichText::new("SHARDLINE")
                        .strong()
                        .size(13.0)
                        .color(Color32::from_rgb(96, 215, 255)),
                );
                ui.colored_label(
                    Color32::from_rgb(250, 204, 21),
                    egui::RichText::new(format!("{}cr", self.world.credits)).strong().size(12.0),
                );
                ui.label(egui::RichText::new(format!("T{}", self.world.tick)).small());
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if ui.small_button("×").clicked() {
                        ctx.send_viewport_cmd(egui::ViewportCommand::Close);
                    }
                    // Compact vector Sound Mute toggle (20x18)
                    let (snd_r, snd_resp) = ui.allocate_exact_size(Vec2::new(20.0_f32, 18.0_f32), egui::Sense::click());
                    let muted = self.audio.is_muted();
                    let snd_col = if muted {
                        Color32::from_rgb(130, 140, 160)
                    } else {
                        Color32::from_rgb(96, 220, 255)
                    };
                    let p = ui.painter();
                    p.rect_filled(snd_r, Rounding::same(4.0_f32), Color32::from_rgb(18, 28, 48));
                    p.rect_stroke(snd_r, Rounding::same(4.0_f32), Stroke::new(1.0_f32, snd_col));
                    let c = snd_r.center();
                    let cone = vec![
                        Pos2::new(c.x - 6.0_f32, c.y - 2.0_f32),
                        Pos2::new(c.x - 3.0_f32, c.y - 2.0_f32),
                        Pos2::new(c.x, c.y - 4.5_f32),
                        Pos2::new(c.x, c.y + 4.5_f32),
                        Pos2::new(c.x - 3.0_f32, c.y + 2.0_f32),
                        Pos2::new(c.x - 6.0_f32, c.y + 2.0_f32),
                    ];
                    p.add(egui::Shape::convex_polygon(cone, snd_col, Stroke::NONE));
                    if muted {
                        p.line_segment(
                            [Pos2::new(c.x + 2.0_f32, c.y - 3.5_f32), Pos2::new(c.x + 6.5_f32, c.y + 3.5_f32)],
                            Stroke::new(1.4_f32, Color32::from_rgb(248, 113, 113)),
                        );
                    } else {
                        p.line_segment(
                            [Pos2::new(c.x + 2.5_f32, c.y - 2.5_f32), Pos2::new(c.x + 3.5_f32, c.y + 2.5_f32)],
                            Stroke::new(1.2_f32, snd_col),
                        );
                        p.line_segment(
                            [Pos2::new(c.x + 5.0_f32, c.y - 4.0_f32), Pos2::new(c.x + 6.2_f32, c.y + 4.0_f32)],
                            Stroke::new(1.2_f32, snd_col),
                        );
                    }
                    if snd_resp.clicked() {
                        let now_muted = self.audio.toggle_mute();
                        if !now_muted {
                            self.audio.play(SfxKind::TabClick);
                        }
                    }

                    // Compact vector Music toggle (20x18)
                    let (mus_r, mus_resp) = ui.allocate_exact_size(Vec2::new(20.0_f32, 18.0_f32), egui::Sense::click());
                    let mus_on = self.audio.is_music_enabled() && !muted;
                    let mus_col = if mus_on {
                        Color32::from_rgb(74, 222, 128)
                    } else {
                        Color32::from_rgb(110, 122, 142)
                    };
                    let mp = ui.painter();
                    mp.rect_filled(mus_r, Rounding::same(4.0_f32), Color32::from_rgb(18, 28, 48));
                    mp.rect_stroke(mus_r, Rounding::same(4.0_f32), Stroke::new(1.0_f32, mus_col));
                    let mc = mus_r.center();
                    for (bi, h) in [(mc.x - 4.0_f32, 5.0_f32), (mc.x, 8.5_f32), (mc.x + 4.0_f32, 6.5_f32)] {
                        mp.line_segment(
                            [Pos2::new(bi, mc.y + 4.5_f32), Pos2::new(bi, mc.y + 4.5_f32 - h)],
                            Stroke::new(1.8_f32, mus_col),
                        );
                    }
                    if mus_resp.clicked() {
                        self.audio.toggle_music();
                        if !muted {
                            self.audio.play(SfxKind::TabClick);
                        }
                    }
                });
            });
            let glow = self.banner_pulse;
            let b_col = Color32::from_rgb(
                lerp(155.0_f32, 125.0_f32, glow) as u8,
                lerp(185.0_f32, 240.0_f32, glow) as u8,
                lerp(220.0_f32, 255.0_f32, glow) as u8,
            );
            let sys_prefix = self
                .world
                .current_system()
                .map(|sys| format!("{} [{}] · ", sys.name, sys.zone.short()))
                .unwrap_or_default();
            let status_line = format!("{sys_prefix}{}", self.banner);
            ui.add(
                egui::Label::new(egui::RichText::new(status_line).small().color(b_col))
                    .truncate(),
            );
        });

        // Animated Bottom 6-Tab Bar with sliding cyan indicator & vector icons
        egui::TopBottomPanel::bottom("shardline_nav").show(ctx, |ui| {
            let count = NavTab::ALL.len() as f32;
            let spacing = 3.0_f32;
            let avail_w = ui.available_width().max(180.0_f32);
            let btn_w = ((avail_w - spacing * (count - 1.0_f32)) / count)
                .floor()
                .max(28.0_f32);
            let total_w = btn_w * count + spacing * (count - 1.0_f32);
            let (bar_rect, _) = ui.allocate_exact_size(Vec2::new(total_w, 34.0_f32), egui::Sense::hover());

            let p = ui.painter();
            let pill_x = bar_rect.left() + self.tab_anim.pill_pos * (btn_w + spacing);
            let pill_rect = Rect::from_min_size(Pos2::new(pill_x, bar_rect.top()), Vec2::new(btn_w, 32.0_f32));
            p.rect_filled(pill_rect, Rounding::same(6.0_f32), Color32::from_rgb(24, 52, 88));
            p.rect_stroke(pill_rect, Rounding::same(6.0_f32), Stroke::new(1.2_f32, Color32::from_rgb(80, 200, 255)));
            p.rect_filled(
                Rect::from_min_size(Pos2::new(pill_x + 6.0_f32, bar_rect.bottom() - 2.0_f32), Vec2::new((btn_w - 12.0_f32).max(8.0_f32), 2.5_f32)),
                Rounding::same(1.5_f32),
                Color32::from_rgb(100, 230, 255),
            );

            for (idx, tab) in NavTab::ALL.iter().copied().enumerate() {
                let bx = bar_rect.left() + idx as f32 * (btn_w + spacing);
                let btn_rect = Rect::from_min_size(Pos2::new(bx, bar_rect.top()), Vec2::new(btn_w, 32.0_f32));
                let resp = ui.interact(btn_rect, ui.make_persistent_id(("nav_tab", idx)), egui::Sense::click());
                let active = self.tab == tab;
                let col = if active {
                    Color32::from_rgb(225, 248, 255)
                } else {
                    Color32::from_rgb(140, 162, 195)
                };
                paint_nav_icon(ui.painter(), Pos2::new(btn_rect.center().x, btn_rect.top() + 10.5_f32), tab, col);
                let label = if tab == NavTab::Battle && self.active_battle.is_some() {
                    "Batl*"
                } else {
                    tab.label()
                };
                ui.painter().text(
                    Pos2::new(btn_rect.center().x, btn_rect.bottom() - 3.5_f32),
                    Align2::CENTER_BOTTOM,
                    label,
                    FontId::proportional(9.5_f32),
                    col,
                );
                if tab == NavTab::Battle && self.active_battle.is_some() {
                    let dot_a = ((0.5_f32 + 0.5_f32 * (time as f32 * 5.0_f32).sin()) * 255.0_f32) as u8;
                    ui.painter().circle_filled(
                        Pos2::new(btn_rect.right() - 7.0_f32, btn_rect.top() + 7.0_f32),
                        3.0_f32,
                        Color32::from_rgba_unmultiplied(74, 222, 128, dot_a),
                    );
                }
                if resp.clicked() {
                    if self.tab != tab {
                        self.audio.play(SfxKind::TabClick);
                    }
                    self.tab = tab;
                    self.tab_anim.switch_to(tab);
                }
            }
        });

        // Main Central Panel: Planet & Battle render single-screen without outer vertical scroll!
        let mut recorded_bounds: Option<(f32, f32, f32, f32, f32)> = None;
        egui::CentralPanel::default().show(ctx, |ui| {
            let panel_rect = ui.max_rect();
            let mut switch_to_battle = false;
            let mut switch_to_planet = false;

            match self.tab {
                NavTab::Planet => {
                    planet::render(
                        ui,
                        &mut self.world,
                        &self.identity,
                        &mut self.planet_ui,
                        &mut self.banner,
                        &mut self.active_battle,
                        &mut switch_to_battle,
                        &self.audio,
                        &mut self.dirty,
                    );
                    let used = ui.min_rect();
                    recorded_bounds = Some((
                        used.left() - panel_rect.left(),
                        used.right() - panel_rect.right(),
                        used.top() - panel_rect.top(),
                        used.bottom(),
                        panel_rect.bottom(),
                    ));
                }
                NavTab::Battle => {
                    battle::render(
                        ui,
                        &mut self.world,
                        &self.identity,
                        &mut self.active_battle,
                        &mut self.banner,
                        &mut self.fx,
                        &self.audio,
                        &mut self.dirty,
                    );
                    let used = ui.min_rect();
                    recorded_bounds = Some((
                        used.left() - panel_rect.left(),
                        used.right() - panel_rect.right(),
                        used.top() - panel_rect.top(),
                        used.bottom(),
                        panel_rect.bottom(),
                    ));
                }
                NavTab::Galaxy | NavTab::Ship | NavTab::Cargo | NavTab::Net => {
                    let mut inner_rect = panel_rect;
                    let scroll_out = egui::ScrollArea::vertical()
                        .auto_shrink([false, false])
                        .show(ui, |ui| {
                            match self.tab {
                                NavTab::Galaxy => galaxy::render(
                                    ui,
                                    &mut self.world,
                                    &self.identity,
                                    &mut self.galaxy_ui,
                                    &mut self.banner,
                                    &mut self.active_battle,
                                    &mut switch_to_battle,
                                    &mut switch_to_planet,
                                    &self.audio,
                                    &mut self.dirty,
                                ),
                                NavTab::Ship => ship::render(
                                    ui,
                                    &mut self.world,
                                    &self.identity,
                                    &mut self.ship_ui,
                                    &mut self.banner,
                                    &self.audio,
                                    &mut self.dirty,
                                ),
                                NavTab::Cargo => inventory::render(
                                    ui,
                                    &mut self.world,
                                    &self.identity,
                                    &mut self.inv_ui,
                                    &mut self.banner,
                                    &self.audio,
                                    &mut self.dirty,
                                ),
                                NavTab::Net => net::render(
                                    ui,
                                    &mut self.world,
                                    &self.identity,
                                    &self.p2p,
                                    &mut self.net_ui,
                                    &mut self.banner,
                                    &self.audio,
                                    &mut self.dirty,
                                ),
                                _ => {}
                            }
                            inner_rect = ui.min_rect();
                        });
                    let content_right_off = (scroll_out.content_size.x - panel_rect.width())
                        .max(inner_rect.right() - panel_rect.right());
                    recorded_bounds = Some((
                        inner_rect.left() - panel_rect.left(),
                        content_right_off,
                        inner_rect.top() - panel_rect.top(),
                        inner_rect.bottom(),
                        panel_rect.bottom(),
                    ));
                }
            }

            if self.tab_anim.entrance < 1.0 {
                let fade = self.tab_anim.entrance_eased();
                let a = ((1.0_f32 - fade) * 180.0_f32) as u8;
                let y = panel_rect.top() + fade * 12.0_f32;
                ui.painter().line_segment(
                    [Pos2::new(panel_rect.left(), y), Pos2::new(panel_rect.right(), y)],
                    Stroke::new(1.5_f32, Color32::from_rgba_unmultiplied(96, 225, 255, a)),
                );
            }

            if switch_to_battle {
                self.tab = NavTab::Battle;
                self.tab_anim.switch_to(NavTab::Battle);
            } else if switch_to_planet {
                self.tab = NavTab::Planet;
                self.tab_anim.switch_to(NavTab::Planet);
            }
        });

        recorded_bounds
    }
}

impl eframe::App for ShardlineApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        let recorded_bounds = self.render_ui_frame(ctx);

        if self.smoke_test {
            if let Some((l, r, top_off, used_b, panel_b)) = recorded_bounds {
                self.smoke_bounds.retain(|(t, _, _, _, _, _)| *t != self.tab);
                self.smoke_bounds.push((self.tab, l, r, top_off, used_b, panel_b));
            }
            if !self.smoke_closer_spawned {
                self.smoke_closer_spawned = true;
                let ctx_c = ctx.clone();
                std::thread::spawn(move || {
                    std::thread::sleep(std::time::Duration::from_millis(900));
                    ctx_c.send_viewport_cmd(egui::ViewportCommand::Close);
                    ctx_c.request_repaint();
                });
            }
            ctx.request_repaint();
            if self.frame_count >= 13 || self.start_time.elapsed().as_secs_f32() >= 0.85 {
                let rss_mb = read_rss_mb();
                let scr = ctx.screen_rect();
                let ppp = ctx.pixels_per_point();
                println!(
                    "SHARDLINE_SMOKE_OK screen={}x{} ppp={ppp:.2} frames={} rss_mb={rss_mb:.1} bounds={:?}",
                    scr.width(), scr.height(), self.frame_count, self.smoke_bounds
                );
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
            }
        } else if self.tab_anim.is_active() || !self.fx.is_empty() || self.banner_pulse > 0.0 {
            ctx.request_repaint();
        } else {
            ctx.request_repaint_after(std::time::Duration::from_millis(33));
        }
    }

    fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {
        self.p2p.stop();
        self.audio.shutdown();
        if !self.smoke_test && self.dirty {
            let _ = save_world(&self.world, &self.data_dir);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn planet_and_battle_fit_single_screen_portrait_and_landscape() {
        let bounds = ShardlineApp::verify_layout_bounds();
        assert_eq!(bounds.len(), 4);
    }
}

fn read_rss_mb() -> f64 {
    if let Ok(raw) = std::fs::read_to_string("/proc/self/statm") {
        let mut parts = raw.split_whitespace();
        let _total = parts.next();
        if let Some(res_pages) = parts.next().and_then(|s| s.parse::<u64>().ok()) {
            return (res_pages as f64) * 4096.0 / (1024.0 * 1024.0);
        }
    }
    0.0
}
