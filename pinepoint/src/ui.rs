//! Fast native Rust GTK4 + Libadwaita + Cairo 2D tactical UI for PinePoint.

use adw::prelude::*;
use gtk4::{cairo, gdk, gio, glib, pango};
use libadwaita as adw;
use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::{Arc, Mutex};

use crate::geo::{detect_region, offset_point, poll_modem_gps, GeoPoint};
use crate::osm::{fetch_tile_async, load_stylized_tile_surface, tile_cache_path};
use crate::state::{load_state, save_state, CellState};
use crate::sync::{
    apply_sync_outcome, connect_sync_peer, host_sync_once, SyncPayload, DEFAULT_SYNC_PORT,
};
use crate::tactical::{
    CoverKind, MissionKind, MissionOutcome, TacticalMission, ENGAGEMENT_HALF_M, GRID_SIZE,
};

thread_local! {
    static TILE_CANVAS_CB: RefCell<Option<gtk4::DrawingArea>> = const { RefCell::new(None) };
}

fn schedule_canvas_redraw() {
    glib::MainContext::default().invoke(|| {
        TILE_CANVAS_CB.with(|slot| {
            if let Some(ref da) = *slot.borrow() {
                da.queue_draw();
            }
        });
    });
}

pub const APP_ID: &str = "org.pinephone.PinePoint";
const STYLE_CSS: &str = include_str!("../style.css");
const OSM_ZOOM: u32 = 17;

struct PinePointInner {
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    view_stack: adw::ViewStack,

    // Mission tab
    mission_banner_lbl: gtk4::Label,
    cmd_pill: gtk4::Label,
    canvas: gtk4::DrawingArea,
    log_lbl: gtk4::Label,
    gps_lbl: gtk4::Label,
    blast_btn: gtk4::Button,
    heal_btn: gtk4::Button,

    // Base tab
    region_lbl: gtk4::Label,
    home_lbl: gtk4::Label,
    res_lbl: gtk4::Label,
    inv_lbl: gtk4::Label,
    mission_dropdown: gtk4::DropDown,

    // Squad tab
    squad_listbox: gtk4::ListBox,

    // Sync tab
    sync_gps_lbl: gtk4::Label,
    peer_entry: gtk4::Entry,
    sync_status_lbl: gtk4::Label,

    // Campaign & Tactical state
    cell: CellState,
    mission: TacticalMission,
    tile_surfaces: HashMap<(u32, u32, u32), Option<cairo::ImageSurface>>,
    inflight_tiles: Arc<Mutex<HashSet<(u32, u32, u32)>>>,
    cleaned_up: bool,
}

#[derive(Clone)]
pub struct PinePointState {
    inner: Rc<RefCell<PinePointInner>>,
}

impl PinePointState {
    pub fn new(app: &adw::Application) -> Self {
        let cell = load_state();
        let mission = TacticalMission::new(MissionKind::Sabotage, &cell);

        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PinePoint")
            .default_width(360)
            .default_height(680)
            .build();
        window.add_css_class("pinepoint-window");

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let toolbar = adw::ToolbarView::new();
        toast_overlay.set_child(Some(&toolbar));

        let header = adw::HeaderBar::new();
        let title_w = adw::WindowTitle::new("PinePoint", "Central Command Uplink");
        header.set_title_widget(Some(&title_w));
        toolbar.add_top_bar(&header);

        let view_stack = adw::ViewStack::new();
        view_stack.set_hhomogeneous(false);
        view_stack.set_vexpand(true);
        toolbar.set_content(Some(&view_stack));

        let switcher = adw::ViewSwitcherBar::new();
        switcher.set_stack(Some(&view_stack));
        switcher.set_reveal(true);
        toolbar.add_bottom_bar(&switcher);

        // ================= TAB 1: MISSION =================
        let m_scroll = gtk4::ScrolledWindow::new();
        m_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let m_box = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
        m_box.set_margin_top(6);
        m_box.set_margin_bottom(10);
        m_box.set_margin_start(8);
        m_box.set_margin_end(8);

        let top_bar = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        top_bar.add_css_class("tc-banner");
        let mission_banner_lbl = gtk4::Label::new(Some("Turn 1 · Sabotage"));
        mission_banner_lbl.set_hexpand(true);
        mission_banner_lbl.set_xalign(0.0);
        mission_banner_lbl.set_ellipsize(pango::EllipsizeMode::End);
        top_bar.append(&mission_banner_lbl);

        let cmd_pill = gtk4::Label::new(Some("CMD OK"));
        cmd_pill.add_css_class("tc-pill");
        cmd_pill.add_css_class("tc-pill-ok");
        top_bar.append(&cmd_pill);
        m_box.append(&top_bar);

        let canvas = gtk4::DrawingArea::new();
        canvas.set_content_height(296);
        canvas.set_hexpand(true);
        canvas.add_css_class("tc-canvas");
        m_box.append(&canvas);

        // Tactical action row (5 compact buttons <= 360px)
        let act_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
        act_row.set_homogeneous(true);
        let shoot_btn = gtk4::Button::with_label("Shoot");
        shoot_btn.add_css_class("tc-btn");
        shoot_btn.add_css_class("destructive-action");
        let blast_btn = gtk4::Button::with_label("Blast");
        blast_btn.add_css_class("tc-btn");
        let obj_btn = gtk4::Button::with_label("Obj");
        obj_btn.add_css_class("tc-btn");
        let heal_btn = gtk4::Button::with_label("Heal");
        heal_btn.add_css_class("tc-btn");
        let ow_btn = gtk4::Button::with_label("Watch");
        ow_btn.add_css_class("tc-btn");
        let end_btn = gtk4::Button::with_label("End");
        end_btn.add_css_class("tc-btn");
        end_btn.add_css_class("suggested-action");
        for b in [&shoot_btn, &blast_btn, &obj_btn, &heal_btn, &ow_btn, &end_btn] {
            act_row.append(b);
        }
        m_box.append(&act_row);

        // GPS & Walk-Sim bar
        let gps_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
        let gps_fix_btn = gtk4::Button::with_label("GPS");
        gps_fix_btn.add_css_class("tc-btn");
        let step_n = gtk4::Button::with_label("N");
        step_n.add_css_class("tc-btn");
        let step_s = gtk4::Button::with_label("S");
        step_s.add_css_class("tc-btn");
        let step_w = gtk4::Button::with_label("W");
        step_w.add_css_class("tc-btn");
        let step_e = gtk4::Button::with_label("E");
        step_e.add_css_class("tc-btn");
        let gps_lbl = gtk4::Label::new(Some("0m, 0m"));
        gps_lbl.set_hexpand(true);
        gps_lbl.set_xalign(1.0);
        gps_lbl.set_ellipsize(pango::EllipsizeMode::End);
        gps_lbl.add_css_class("tc-log");
        for b in [&gps_fix_btn, &step_n, &step_s, &step_w, &step_e] {
            gps_row.append(b);
        }
        gps_row.append(&gps_lbl);
        m_box.append(&gps_row);

        let log_lbl = gtk4::Label::new(Some("Tap a tile to move/select, or tap an alien to shoot."));
        log_lbl.set_xalign(0.0);
        log_lbl.set_wrap(true);
        log_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        log_lbl.add_css_class("tc-log");
        m_box.append(&log_lbl);

        m_scroll.set_child(Some(&m_box));
        view_stack.add_titled_with_icon(
            &m_scroll,
            Some("mission"),
            "Mission",
            "find-location-symbolic",
        );

        // ================= TAB 2: HOME BASE & LAUNCH =================
        let b_scroll = gtk4::ScrolledWindow::new();
        b_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let b_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        b_box.set_margin_top(10);
        b_box.set_margin_bottom(14);
        b_box.set_margin_start(10);
        b_box.set_margin_end(10);

        let region_lbl = gtk4::Label::new(Some("Region: Unknown"));
        region_lbl.set_xalign(0.0);
        region_lbl.set_wrap(true);
        region_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        region_lbl.add_css_class("tc-card");
        b_box.append(&region_lbl);

        let home_lbl = gtk4::Label::new(Some("Home Base: Not set yet"));
        home_lbl.set_xalign(0.0);
        home_lbl.set_wrap(true);
        home_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        home_lbl.add_css_class("tc-card");
        b_box.append(&home_lbl);

        let base_btns = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        base_btns.set_homogeneous(true);
        let set_home_btn = gtk4::Button::with_label("Set Home Base");
        set_home_btn.add_css_class("suggested-action");
        let scavenge_btn = gtk4::Button::with_label("Scavenge Area");
        base_btns.append(&set_home_btn);
        base_btns.append(&scavenge_btn);
        b_box.append(&base_btns);

        let res_lbl = gtk4::Label::new(Some("Resources"));
        res_lbl.set_xalign(0.0);
        res_lbl.set_wrap(true);
        res_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        res_lbl.add_css_class("tc-card");
        b_box.append(&res_lbl);

        let inv_lbl = gtk4::Label::new(Some("Gear"));
        inv_lbl.set_xalign(0.0);
        inv_lbl.set_wrap(true);
        inv_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        inv_lbl.add_css_class("tc-card");
        b_box.append(&inv_lbl);

        let craft_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
        craft_row.set_homogeneous(true);
        let craft_exp_btn = gtk4::Button::with_label("+Explosive");
        craft_exp_btn.add_css_class("tc-btn");
        let craft_med_btn = gtk4::Button::with_label("+Medkit");
        craft_med_btn.add_css_class("tc-btn");
        let craft_sig_btn = gtk4::Button::with_label("+Booster");
        craft_sig_btn.add_css_class("tc-btn");
        craft_row.append(&craft_exp_btn);
        craft_row.append(&craft_med_btn);
        craft_row.append(&craft_sig_btn);
        b_box.append(&craft_row);

        let launch_hdr = gtk4::Label::new(Some("Pine Point Directives"));
        launch_hdr.set_xalign(0.0);
        launch_hdr.add_css_class("heading");
        b_box.append(&launch_hdr);

        let lore_lbl = gtk4::Label::new(Some(
            "Encrypted missions broadcast by Pine Point, the secret central command.",
        ));
        lore_lbl.set_xalign(0.0);
        lore_lbl.set_wrap(true);
        lore_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        lore_lbl.add_css_class("dim-label");
        b_box.append(&lore_lbl);

        let launch_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let mission_names: Vec<&str> = MissionKind::ALL.iter().map(|k| k.label()).collect();
        let mission_model = gtk4::StringList::new(&mission_names);
        let mission_dropdown = gtk4::DropDown::new(Some(mission_model), gtk4::Expression::NONE);
        mission_dropdown.set_hexpand(true);
        let deploy_btn = gtk4::Button::with_label("Deploy");
        deploy_btn.add_css_class("suggested-action");
        launch_row.append(&mission_dropdown);
        launch_row.append(&deploy_btn);
        b_box.append(&launch_row);

        b_scroll.set_child(Some(&b_box));
        view_stack.add_titled_with_icon(&b_scroll, Some("base"), "Base", "go-home-symbolic");

        // ================= TAB 3: SQUAD =================
        let s_scroll = gtk4::ScrolledWindow::new();
        s_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let s_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        s_box.set_margin_top(10);
        s_box.set_margin_bottom(14);
        s_box.set_margin_start(10);
        s_box.set_margin_end(10);

        let recruit_btn = gtk4::Button::with_label("Recruit Local Operative (10 Intel + 1 Reg)");
        recruit_btn.add_css_class("suggested-action");
        s_box.append(&recruit_btn);

        let squad_listbox = gtk4::ListBox::new();
        squad_listbox.set_selection_mode(gtk4::SelectionMode::None);
        squad_listbox.add_css_class("boxed-list");
        s_box.append(&squad_listbox);

        s_scroll.set_child(Some(&s_box));
        view_stack.add_titled_with_icon(
            &s_scroll,
            Some("squad"),
            "Squad",
            "system-users-symbolic",
        );

        // ================= TAB 4: PROXIMITY SYNC =================
        let y_scroll = gtk4::ScrolledWindow::new();
        y_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let y_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        y_box.set_margin_top(10);
        y_box.set_margin_bottom(14);
        y_box.set_margin_start(10);
        y_box.set_margin_end(10);

        let sync_gps_lbl = gtk4::Label::new(Some("GPS proximity required: <= 150m"));
        sync_gps_lbl.set_xalign(0.0);
        sync_gps_lbl.set_wrap(true);
        sync_gps_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        sync_gps_lbl.add_css_class("tc-card");
        y_box.append(&sync_gps_lbl);

        let host_sync_btn = gtk4::Button::with_label("Host Cell Sync (:47719)");
        host_sync_btn.add_css_class("suggested-action");
        y_box.append(&host_sync_btn);

        let peer_entry = gtk4::Entry::new();
        peer_entry.set_placeholder_text(Some("Ally Cell IP (e.g. 192.168.42.10)"));
        y_box.append(&peer_entry);

        let conn_sync_btn = gtk4::Button::with_label("Connect & Sync (+5 Salvage, World Intel)");
        y_box.append(&conn_sync_btn);

        let sync_status_lbl = gtk4::Label::new(Some(
            "Meet an allied cell in person (<=150m on local Wi-Fi/Hotspot) to exchange regions, resources & recruits.",
        ));
        sync_status_lbl.set_xalign(0.0);
        sync_status_lbl.set_wrap(true);
        sync_status_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        sync_status_lbl.add_css_class("dim-label");
        y_box.append(&sync_status_lbl);

        y_scroll.set_child(Some(&y_box));
        view_stack.add_titled_with_icon(
            &y_scroll,
            Some("sync"),
            "Sync",
            "network-wireless-symbolic",
        );

        let state = Self {
            inner: Rc::new(RefCell::new(PinePointInner {
                window,
                toast_overlay,
                view_stack,
                mission_banner_lbl,
                cmd_pill,
                canvas,
                log_lbl,
                gps_lbl,
                blast_btn,
                heal_btn,
                region_lbl,
                home_lbl,
                res_lbl,
                inv_lbl,
                mission_dropdown,
                squad_listbox,
                sync_gps_lbl,
                peer_entry,
                sync_status_lbl,
                cell,
                mission,
                tile_surfaces: HashMap::new(),
                inflight_tiles: Arc::new(Mutex::new(HashSet::new())),
                cleaned_up: false,
            })),
        };

        state.setup_signals(
            shoot_btn,
            blast_btn_handle(&state),
            obj_btn,
            heal_btn_handle(&state),
            ow_btn,
            end_btn,
            gps_fix_btn,
            step_n,
            step_s,
            step_w,
            step_e,
            set_home_btn,
            scavenge_btn,
            craft_exp_btn,
            craft_med_btn,
            craft_sig_btn,
            deploy_btn,
            recruit_btn,
            host_sync_btn,
            conn_sync_btn,
        );
        state.refresh_all_ui();
        state
    }

    pub fn present(&self) {
        self.inner.borrow().window.present();
    }

    fn setup_signals(
        &self,
        shoot_btn: gtk4::Button,
        blast_btn: gtk4::Button,
        obj_btn: gtk4::Button,
        heal_btn: gtk4::Button,
        ow_btn: gtk4::Button,
        end_btn: gtk4::Button,
        gps_fix_btn: gtk4::Button,
        step_n: gtk4::Button,
        step_s: gtk4::Button,
        step_w: gtk4::Button,
        step_e: gtk4::Button,
        set_home_btn: gtk4::Button,
        scavenge_btn: gtk4::Button,
        craft_exp_btn: gtk4::Button,
        craft_med_btn: gtk4::Button,
        craft_sig_btn: gtk4::Button,
        deploy_btn: gtk4::Button,
        recruit_btn: gtk4::Button,
        host_sync_btn: gtk4::Button,
        conn_sync_btn: gtk4::Button,
    ) {
        let (window, canvas) = {
            let inner = self.inner.borrow();
            (inner.window.clone(), inner.canvas.clone())
        };
        let canvas_tl = canvas.clone();
        TILE_CANVAS_CB.with(|slot| *slot.borrow_mut() = Some(canvas_tl));

        // Cairo tactical map + stylized OSM tile rendering
        let s_draw = self.clone();
        canvas.set_draw_func(move |_da, cr, w, h| {
            s_draw.draw_tactical_map(cr, f64::from(w), f64::from(h));
        });

        // Direct tap on tactical grid
        let click = gtk4::GestureClick::new();
        let s_tap = self.clone();
        let canvas_c = canvas.clone();
        click.connect_released(move |_, _, x, y| {
            let w = f64::from(canvas_c.width()).max(1.0);
            let h = f64::from(canvas_c.height()).max(1.0);
            let gx = ((x / w) * GRID_SIZE as f64).floor() as usize;
            let gy = ((y / h) * GRID_SIZE as f64).floor() as usize;
            {
                let mut inner = s_tap.inner.borrow_mut();
                inner.mission.select_tile_or_act(gx, gy);
            }
            s_tap.after_mission_action();
        });
        canvas.add_controller(click);

        let s = self.clone();
        shoot_btn.connect_clicked(move |_| {
            {
                let mut inner = s.inner.borrow_mut();
                let (ox, oy) = {
                    let op = &inner.mission.operatives[inner.mission.selected_op];
                    (op.x as i32, op.y as i32)
                };
                let nearest = inner
                    .mission
                    .enemies
                    .iter()
                    .enumerate()
                    .filter(|(_, e)| e.alive)
                    .min_by_key(|(_, e)| (e.x as i32 - ox).abs() + (e.y as i32 - oy).abs())
                    .map(|(i, _)| i);
                if let Some(idx) = nearest {
                    inner.mission.shoot_enemy(idx);
                } else {
                    inner.mission.last_log = "No living hostiles left!".to_string();
                }
            }
            s.after_mission_action();
        });

        let s = self.clone();
        blast_btn.connect_clicked(move |_| {
            {
                let mut inner = s.inner.borrow_mut();
                let (tx, ty) = if inner.mission.kind == MissionKind::Sabotage {
                    inner.mission.objective_pos
                } else if let Some(en) = inner.mission.enemies.iter().find(|e| e.alive) {
                    (en.x, en.y)
                } else {
                    inner.mission.objective_pos
                };
                inner.mission.throw_explosive(tx, ty);
            }
            s.after_mission_action();
        });

        let s = self.clone();
        obj_btn.connect_clicked(move |_| {
            s.inner.borrow_mut().mission.interact_objective();
            s.after_mission_action();
        });

        let s = self.clone();
        heal_btn.connect_clicked(move |_| {
            s.inner.borrow_mut().mission.use_medkit();
            s.after_mission_action();
        });

        let s = self.clone();
        ow_btn.connect_clicked(move |_| {
            s.inner.borrow_mut().mission.toggle_overwatch();
            s.after_mission_action();
        });

        let s = self.clone();
        end_btn.connect_clicked(move |_| {
            s.inner.borrow_mut().mission.end_player_turn();
            s.after_mission_action();
        });

        // Live hardware GPS poll
        let s = self.clone();
        gps_fix_btn.connect_clicked(move |_| {
            s.show_toast("Polling ModemManager GPS…");
            let s_done = s.clone();
            glib::spawn_future_local(async move {
                let pt_opt = gio::spawn_blocking(poll_modem_gps).await.ok().flatten();
                if s_done.inner.borrow().cleaned_up {
                    return;
                }
                if let Some(pt) = pt_opt {
                    s_done.apply_new_gps(pt);
                    s_done.show_toast("GPS fix updated");
                } else {
                    s_done.show_toast("No satellite fix indoors — use N/S/E/W walk controls");
                }
            });
        });

        let bind_step = |btn: &gtk4::Button, dx: f64, dy: f64| {
            let st = self.clone();
            btn.connect_clicked(move |_| {
                let next = {
                    let inner = st.inner.borrow();
                    offset_point(inner.cell.current_gps, dx, dy)
                };
                st.apply_new_gps(next);
            });
        };
        bind_step(&step_n, 0.0, 20.0);
        bind_step(&step_s, 0.0, -20.0);
        bind_step(&step_w, -20.0, 0.0);
        bind_step(&step_e, 20.0, 0.0);

        let s = self.clone();
        set_home_btn.connect_clicked(move |_| {
            {
                let mut inner = s.inner.borrow_mut();
                inner.cell.set_home_base();
                let _ = save_state(&inner.cell);
            }
            s.refresh_all_ui();
            s.show_toast("Home Base anchored to current GPS!");
        });

        let s = self.clone();
        scavenge_btn.connect_clicked(move |_| {
            let msg = {
                let mut inner = s.inner.borrow_mut();
                let m = inner.cell.scavenge_local();
                let _ = save_state(&inner.cell);
                m
            };
            s.refresh_all_ui();
            s.show_toast(&msg);
        });

        let bind_craft = |btn: &gtk4::Button, kind: u8| {
            let st = self.clone();
            btn.connect_clicked(move |_| {
                let res = {
                    let mut inner = st.inner.borrow_mut();
                    let r = match kind {
                        0 => inner.cell.craft_explosive(),
                        1 => inner.cell.craft_medkit(),
                        _ => inner.cell.craft_signal_booster(),
                    };
                    if r.is_ok() {
                        inner.mission.explosives_left = inner.cell.inventory.explosives;
                        inner.mission.medkits_left = inner.cell.inventory.medkits;
                        inner.mission.command_range_m =
                            90.0 + (inner.cell.inventory.signal_boosters as f64) * 25.0;
                        let _ = save_state(&inner.cell);
                    }
                    r
                };
                st.refresh_all_ui();
                match res {
                    Ok(m) | Err(m) => st.show_toast(&m),
                }
            });
        };
        bind_craft(&craft_exp_btn, 0);
        bind_craft(&craft_med_btn, 1);
        bind_craft(&craft_sig_btn, 2);

        let s = self.clone();
        deploy_btn.connect_clicked(move |_| {
            let stack = {
                let mut inner = s.inner.borrow_mut();
                let kind = MissionKind::from_index(inner.mission_dropdown.selected());
                inner.mission = TacticalMission::new(kind, &inner.cell);
                inner.view_stack.clone()
            };
            s.refresh_all_ui();
            stack.set_visible_child_name("mission");
        });

        let s = self.clone();
        recruit_btn.connect_clicked(move |_| {
            let res = {
                let mut inner = s.inner.borrow_mut();
                let r = inner.cell.recruit_regional_operative();
                if r.is_ok() {
                    let _ = save_state(&inner.cell);
                }
                r
            };
            s.refresh_all_ui();
            match res {
                Ok(m) | Err(m) => s.show_toast(&m),
            }
        });

        let s = self.clone();
        host_sync_btn.connect_clicked(move |_| {
            let (pay, st_lbl) = {
                let inner = s.inner.borrow();
                (
                    SyncPayload::from_cell(&inner.cell, 5, 1, None),
                    inner.sync_status_lbl.clone(),
                )
            };
            st_lbl.set_label(&format!("Listening on 0.0.0.0:{DEFAULT_SYNC_PORT}…"));
            let s_done = s.clone();
            glib::spawn_future_local(async move {
                let res = gio::spawn_blocking(move || {
                    host_sync_once(&format!("0.0.0.0:{DEFAULT_SYNC_PORT}"), pay)
                })
                .await
                .unwrap_or_else(|_| Err("Sync host failed".to_string()));
                if s_done.inner.borrow().cleaned_up {
                    return;
                }
                match res {
                    Ok(outcome) => {
                        let msg = {
                            let mut inner = s_done.inner.borrow_mut();
                            let m = apply_sync_outcome(&mut inner.cell, &outcome, 5, 1, None);
                            let _ = save_state(&inner.cell);
                            inner.sync_status_lbl.set_label(&m);
                            m
                        };
                        s_done.refresh_all_ui();
                        s_done.show_toast(&msg);
                    }
                    Err(e) => {
                        s_done.inner.borrow().sync_status_lbl.set_label(&e);
                        s_done.show_toast(&e);
                    }
                }
            });
        });

        let s = self.clone();
        conn_sync_btn.connect_clicked(move |_| {
            let (peer_txt, pay, st_lbl) = {
                let inner = s.inner.borrow();
                (
                    inner.peer_entry.text().trim().to_string(),
                    SyncPayload::from_cell(&inner.cell, 5, 1, None),
                    inner.sync_status_lbl.clone(),
                )
            };
            if peer_txt.is_empty() {
                s.show_toast("Enter allied cell IP first");
                return;
            }
            let addr = if peer_txt.contains(':') {
                peer_txt
            } else {
                format!("{peer_txt}:{DEFAULT_SYNC_PORT}")
            };
            st_lbl.set_label(&format!("Connecting to {addr}…"));
            let s_done = s.clone();
            glib::spawn_future_local(async move {
                let res = gio::spawn_blocking(move || connect_sync_peer(&addr, pay))
                    .await
                    .unwrap_or_else(|_| Err("Sync client failed".to_string()));
                if s_done.inner.borrow().cleaned_up {
                    return;
                }
                match res {
                    Ok(outcome) => {
                        let msg = {
                            let mut inner = s_done.inner.borrow_mut();
                            let m = apply_sync_outcome(&mut inner.cell, &outcome, 5, 1, None);
                            let _ = save_state(&inner.cell);
                            inner.sync_status_lbl.set_label(&m);
                            m
                        };
                        s_done.refresh_all_ui();
                        s_done.show_toast(&msg);
                    }
                    Err(e) => {
                        s_done.inner.borrow().sync_status_lbl.set_label(&e);
                        s_done.show_toast(&e);
                    }
                }
            });
        });

        let s_close = self.clone();
        window.connect_close_request(move |_| {
            TILE_CANVAS_CB.with(|slot| *slot.borrow_mut() = None);
            let mut inner = s_close.inner.borrow_mut();
            inner.cleaned_up = true;
            let _ = save_state(&inner.cell);
            glib::Propagation::Proceed
        });
    }

    pub fn apply_new_gps(&self, pt: GeoPoint) {
        let mut toast_msg = None;
        {
            let mut inner = self.inner.borrow_mut();
            inner.cell.current_gps = pt;
            if let Some(reg_msg) = inner.cell.record_current_region() {
                toast_msg = Some(reg_msg);
            }
            inner.mission.update_commander_gps(pt);
            let _ = save_state(&inner.cell);
        }
        self.after_mission_action();
        if let Some(m) = toast_msg {
            self.show_toast(&m);
        }
    }

    fn after_mission_action(&self) {
        let outcome = self.inner.borrow().mission.outcome;
        if outcome != MissionOutcome::Active {
            let summary = {
                let mut inner = self.inner.borrow_mut();
                let m_copy = inner.mission.clone();
                let msg = m_copy.apply_mission_outcome(&mut inner.cell);
                let _ = save_state(&inner.cell);
                msg
            };
            if !summary.is_empty() {
                self.show_toast(&summary);
            }
        }
        self.refresh_all_ui();
    }

    fn refresh_all_ui(&self) {
        let (
            canvas,
            banner_lbl,
            cmd_pill,
            log_lbl,
            gps_lbl,
            blast_btn,
            heal_btn,
            region_lbl,
            home_lbl,
            res_lbl,
            inv_lbl,
            squad_lb,
            sync_gps_lbl,
        ) = {
            let inner = self.inner.borrow();
            (
                inner.canvas.clone(),
                inner.mission_banner_lbl.clone(),
                inner.cmd_pill.clone(),
                inner.log_lbl.clone(),
                inner.gps_lbl.clone(),
                inner.blast_btn.clone(),
                inner.heal_btn.clone(),
                inner.region_lbl.clone(),
                inner.home_lbl.clone(),
                inner.res_lbl.clone(),
                inner.inv_lbl.clone(),
                inner.squad_listbox.clone(),
                inner.sync_gps_lbl.clone(),
            )
        };

        let (
            turn,
            kind_lbl,
            outcome,
            in_range_cnt,
            alive_ops,
            cpos,
            log_txt,
            exp_left,
            med_left,
            cur_gps,
            hb,
            res,
            inv,
            regions_cnt,
            won,
            failed,
            escaped,
            ops,
        ) = {
            let inner = self.inner.borrow();
            let in_r = inner
                .mission
                .operatives
                .iter()
                .filter(|o| o.alive && inner.mission.unit_in_command_range(o))
                .count();
            let alive_o = inner.mission.operatives.iter().filter(|o| o.alive).count();
            (
                inner.mission.turn,
                inner.mission.kind.label(),
                inner.mission.outcome,
                in_r,
                alive_o,
                inner.mission.commander_pos_m,
                inner.mission.last_log.clone(),
                inner.mission.explosives_left,
                inner.mission.medkits_left,
                inner.cell.current_gps,
                inner.cell.home_base,
                inner.cell.resources.clone(),
                inner.cell.inventory.clone(),
                inner.cell.discovered_regions.len(),
                inner.cell.missions_won,
                inner.cell.missions_failed,
                inner.cell.missions_escaped,
                inner.cell.operatives.clone(),
            )
        };

        banner_lbl.set_label(&format!(
            "T{turn} · {kind_lbl} · {in_range_cnt}/{alive_ops} in Radio"
        ));
        log_lbl.set_label(&log_txt);
        gps_lbl.set_label(&format!("{:.0}mE, {:.0}mN", cpos.0, cpos.1));
        blast_btn.set_label(&format!("Blast({exp_left})"));
        heal_btn.set_label(&format!("Heal({med_left})"));

        cmd_pill.remove_css_class("tc-pill-ok");
        cmd_pill.remove_css_class("tc-pill-warn");
        cmd_pill.remove_css_class("tc-pill-danger");
        match outcome {
            MissionOutcome::Active => {
                if in_range_cnt < alive_ops {
                    cmd_pill.set_label("WEAK SIG");
                    cmd_pill.add_css_class("tc-pill-warn");
                } else {
                    cmd_pill.set_label("CMD OK");
                    cmd_pill.add_css_class("tc-pill-ok");
                }
            }
            MissionOutcome::Victory => {
                cmd_pill.set_label("VICTORY");
                cmd_pill.add_css_class("tc-pill-ok");
            }
            MissionOutcome::Escaped => {
                cmd_pill.set_label("ESCAPED");
                cmd_pill.add_css_class("tc-pill-warn");
            }
            MissionOutcome::CommanderHitFailed | MissionOutcome::SquadWipedFailed => {
                cmd_pill.set_label("FAILED");
                cmd_pill.add_css_class("tc-pill-danger");
            }
        }

        let reg = detect_region(cur_gps);
        region_lbl.set_label(&format!(
            "Sector: {} ({:.4}, {:.4})\nLocal Drop: {} · Recruit: {}",
            reg.country, cur_gps.lat, cur_gps.lon, reg.resource_name, reg.operative_archetype
        ));
        if let Some(h) = hb {
            home_lbl.set_label(&format!(
                "Home Base: {:.4}, {:.4}\nWon {won} · Escaped {escaped} · Failed {failed} · Regions {regions_cnt}",
                h.lat, h.lon
            ));
        } else {
            home_lbl.set_label("Home Base: Not anchored yet — tap Set Home Base");
        }
        res_lbl.set_label(&format!(
            "Salvage: {} · Alloys: {} · Tech: {} · Intel: {} · RegSpec: {}",
            res.salvage, res.alloys, res.electronics, res.intel, res.regional_spec
        ));
        inv_lbl.set_label(&format!(
            "Gear: {} Explosives · {} Medkits · {} Signal Boosters ({}m Radio)",
            inv.explosives,
            inv.medkits,
            inv.signal_boosters,
            90 + inv.signal_boosters * 25
        ));
        sync_gps_lbl.set_label(&format!(
            "Current GPS: {:.5}, {:.5}\nProximity Rule: Allies must be <= 150m",
            cur_gps.lat, cur_gps.lon
        ));

        while let Some(c) = squad_lb.first_child() {
            squad_lb.remove(&c);
        }
        for op in ops {
            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title(glib::markup_escape_text(&format!(
                    "{} ({} · Rk {})",
                    op.name,
                    op.class.label(),
                    op.rank
                )))
                .subtitle(glib::markup_escape_text(&format!(
                    "HP {}/{} · Aim {}% · Origin: {}",
                    op.hp, op.max_hp, op.aim, op.origin_country
                )))
                .build();
            squad_lb.append(&row);
        }

        canvas.queue_draw();
    }

    fn draw_tactical_map(&self, cr: &cairo::Context, width: f64, height: f64) {
        // 1. Background fill
        cr.set_source_rgb(0.043, 0.075, 0.133);
        let _ = cr.paint();

        let (origin, cpos_m, cmd_range_m, cover, ops, enemies, obj_pos, sel_op, vip_escorted) = {
            let inner = self.inner.borrow();
            (
                inner.mission.origin,
                inner.mission.commander_pos_m,
                inner.mission.command_range_m,
                inner.mission.cover,
                inner.mission.operatives.clone(),
                inner.mission.enemies.clone(),
                inner.mission.objective_pos,
                inner.mission.selected_op,
                inner.mission.vip_escorted,
            )
        };

        // 2. Render cached & stylized OpenStreetMap tiles behind the 240m x 240m zone
        let (ctx_x, ctx_y, px_in, py_in) =
            crate::geo::lat_lon_to_osm_tile(origin.lat, origin.lon, OSM_ZOOM);
        let m_per_px = (156_543.03392 * origin.lat.to_radians().cos()) / f64::from(1u32 << OSM_ZOOM);
        let zone_px = (ENGAGEMENT_HALF_M * 2.0) / m_per_px.max(0.1);
        let scale_x = width / zone_px.max(1.0);
        let scale_y = height / zone_px.max(1.0);
        let center_world_x = f64::from(ctx_x) * 256.0 + px_in;
        let center_world_y = f64::from(ctx_y) * 256.0 + py_in;

        for dy in -1i32..=1 {
            for dx in -1i32..=1 {
                let tx = (ctx_x as i32 + dx).max(0) as u32;
                let ty = (ctx_y as i32 + dy).max(0) as u32;
                self.ensure_tile_cached(OSM_ZOOM, tx, ty);
                let surf_opt = self
                    .inner
                    .borrow()
                    .tile_surfaces
                    .get(&(OSM_ZOOM, tx, ty))
                    .cloned()
                    .flatten();
                if let Some(surf) = surf_opt {
                    let tile_world_x = f64::from(tx) * 256.0;
                    let tile_world_y = f64::from(ty) * 256.0;
                    let screen_x = (width * 0.5) + (tile_world_x - center_world_x) * scale_x;
                    let screen_y = (height * 0.5) + (tile_world_y - center_world_y) * scale_y;
                    let _ = cr.save();
                    cr.translate(screen_x, screen_y);
                    cr.scale(scale_x, scale_y);
                    let _ = cr.set_source_surface(&surf, 0.0, 0.0);
                    let _ = cr.paint_with_alpha(0.78);
                    let _ = cr.restore();
                }
            }
        }

        let cell_w = width / GRID_SIZE as f64;
        let cell_h = height / GRID_SIZE as f64;

        // 3. Tactical 12x12 grid + cover blocks
        cr.set_line_width(0.8);
        cr.set_source_rgba(0.22, 0.74, 0.97, 0.16);
        for i in 1..GRID_SIZE {
            let gx = i as f64 * cell_w;
            let gy = i as f64 * cell_h;
            cr.move_to(gx, 0.0);
            cr.line_to(gx, height);
            cr.move_to(0.0, gy);
            cr.line_to(width, gy);
        }
        let _ = cr.stroke();

        // Red dashed engagement perimeter
        cr.set_source_rgba(0.94, 0.27, 0.27, 0.70);
        cr.set_line_width(2.0);
        cr.set_dash(&[6.0, 4.0], 0.0);
        cr.rectangle(2.0, 2.0, width - 4.0, height - 4.0);
        let _ = cr.stroke();
        cr.set_dash(&[], 0.0);

        for (gy, row) in cover.iter().enumerate() {
            for (gx, cov) in row.iter().enumerate() {
                let x = gx as f64 * cell_w;
                let y = gy as f64 * cell_h;
                match cov {
                    CoverKind::Full => {
                        cr.set_source_rgba(0.28, 0.34, 0.45, 0.85);
                        cr.rectangle(x + 2.0, y + 2.0, cell_w - 4.0, cell_h - 4.0);
                        let _ = cr.fill();
                    }
                    CoverKind::Half => {
                        cr.set_source_rgba(0.22, 0.74, 0.97, 0.42);
                        cr.rectangle(x + 4.0, y + cell_h * 0.55, cell_w - 8.0, cell_h * 0.35);
                        let _ = cr.fill();
                    }
                    CoverKind::None => {}
                }
            }
        }

        // 4. Objective diamond
        if !vip_escorted {
            let ox = (obj_pos.0 as f64 + 0.5) * cell_w;
            let oy = (obj_pos.1 as f64 + 0.5) * cell_h;
            cr.set_source_rgba(0.98, 0.80, 0.08, 0.95);
            cr.move_to(ox, oy - cell_h * 0.36);
            cr.line_to(ox + cell_w * 0.36, oy);
            cr.line_to(ox, oy + cell_h * 0.36);
            cr.line_to(ox - cell_w * 0.36, oy);
            cr.close_path();
            let _ = cr.fill();
        }

        // 5. Enemies
        for en in &enemies {
            if !en.alive {
                continue;
            }
            let cx = (en.x as f64 + 0.5) * cell_w;
            let cy = (en.y as f64 + 0.5) * cell_h;
            if en.is_agent_target {
                cr.set_source_rgba(0.96, 0.25, 0.52, 0.96);
            } else {
                cr.set_source_rgba(0.94, 0.27, 0.27, 0.95);
            }
            cr.arc(cx, cy, cell_w.min(cell_h) * 0.32, 0.0, std::f64::consts::TAU);
            let _ = cr.fill();
        }

        // 6. Squad operatives
        for (i, op) in ops.iter().enumerate() {
            if !op.alive {
                continue;
            }
            let cx = (op.x as f64 + 0.5) * cell_w;
            let cy = (op.y as f64 + 0.5) * cell_h;
            if i == sel_op {
                cr.set_source_rgba(0.98, 0.85, 0.20, 0.95);
                cr.set_line_width(2.2);
                cr.arc(cx, cy, cell_w.min(cell_h) * 0.42, 0.0, std::f64::consts::TAU);
                let _ = cr.stroke();
            }
            cr.set_source_rgba(0.06, 0.72, 0.51, 0.96);
            cr.arc(cx, cy, cell_w.min(cell_h) * 0.30, 0.0, std::f64::consts::TAU);
            let _ = cr.fill();
        }

        // 7. Commander GPS pin + Command Radio Radius
        let cmd_sx = ((cpos_m.0 + ENGAGEMENT_HALF_M) / (ENGAGEMENT_HALF_M * 2.0)) * width;
        let cmd_sy = ((ENGAGEMENT_HALF_M - cpos_m.1) / (ENGAGEMENT_HALF_M * 2.0)) * height;
        let rad_px = (cmd_range_m / (ENGAGEMENT_HALF_M * 2.0)) * width.min(height);

        cr.set_source_rgba(0.22, 0.74, 0.97, 0.65);
        cr.set_line_width(1.6);
        cr.set_dash(&[5.0, 5.0], 0.0);
        cr.arc(cmd_sx, cmd_sy, rad_px, 0.0, std::f64::consts::TAU);
        let _ = cr.stroke();
        cr.set_dash(&[], 0.0);

        cr.set_source_rgba(0.98, 0.80, 0.08, 1.0);
        cr.arc(cmd_sx, cmd_sy, 6.0, 0.0, std::f64::consts::TAU);
        let _ = cr.fill();
    }

    fn ensure_tile_cached(&self, z: u32, x: u32, y: u32) {
        let already = self.inner.borrow().tile_surfaces.contains_key(&(z, x, y));
        if already {
            return;
        }
        let path = tile_cache_path(z, x, y);
        if path.is_file() {
            let surf = load_stylized_tile_surface(&path);
            self.inner.borrow_mut().tile_surfaces.insert((z, x, y), surf);
            return;
        }
        let inflight = self.inner.borrow().inflight_tiles.clone();
        fetch_tile_async(z, x, y, inflight, schedule_canvas_redraw);
    }

    pub fn show_toast(&self, msg: &str) {
        let toast = adw::Toast::new(msg);
        self.inner.borrow().toast_overlay.add_toast(toast);
    }

    /// Headless Phoc smoke test verifying Home Base setup, workshop crafting, tactical turn,
    /// perimeter escape via GPS, <= 360px layout across all 4 tabs & clean exit.
    pub fn start_smoke_test(&self, app: &adw::Application) {
        {
            let mut inner = self.inner.borrow_mut();
            inner.cell.set_home_base();
            inner.cell.scavenge_local();
            inner.cell.craft_explosive().expect("craft explosive");
            inner.mission = TacticalMission::new(MissionKind::Sabotage, &inner.cell);
            // Move operative 0 within throw range of Sabotage node, throw explosive -> Victory!
            inner.mission.operatives[0].x = inner.mission.objective_pos.0;
            inner.mission.operatives[0].y = inner.mission.objective_pos.1 + 1;
            inner.mission.operatives[0].ap = 2;
            let obj_pos = inner.mission.objective_pos;
            inner.mission.throw_explosive(obj_pos.0, obj_pos.1);
            assert_eq!(inner.mission.outcome, MissionOutcome::Victory);
            let m_c = inner.mission.clone();
            m_c.apply_mission_outcome(&mut inner.cell);

            // Second mission: test walking off engagement map -> Escaped
            inner.mission = TacticalMission::new(MissionKind::GatherIntel, &inner.cell);
            let far_gps = offset_point(inner.mission.origin, 140.0, 0.0);
            inner.mission.update_commander_gps(far_gps);
            assert_eq!(inner.mission.outcome, MissionOutcome::Escaped);
            let _ = save_state(&inner.cell);
        }
        self.refresh_all_ui();

        let (win, stack) = {
            let inner = self.inner.borrow();
            (inner.window.clone(), inner.view_stack.clone())
        };
        let mut max_w = 0;
        for tab in ["mission", "base", "squad", "sync"] {
            stack.set_visible_child_name(tab);
            let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
            max_w = max_w.max(mw);
            assert!(mw <= 360, "Tab '{tab}' min width {mw}px exceeds 360px");
        }
        stack.set_visible_child_name("mission");

        println!("PINEPOINT_RUST_SMOKE_OK sabotage=victory escape=true max_min_w={max_w}");
        TILE_CANVAS_CB.with(|slot| *slot.borrow_mut() = None);
        self.inner.borrow_mut().cleaned_up = true;
        win.close();
        app.quit();
    }
}

fn blast_btn_handle(state: &PinePointState) -> gtk4::Button {
    state.inner.borrow().blast_btn.clone()
}

fn heal_btn_handle(state: &PinePointState) -> gtk4::Button {
    state.inner.borrow().heal_btn.clone()
}

pub fn load_css() {
    let css = gtk4::CssProvider::new();
    css.load_from_string(STYLE_CSS);
    if let Some(display) = gdk::Display::default() {
        gtk4::style_context_add_provider_for_display(
            &display,
            &css,
            gtk4::STYLE_PROVIDER_PRIORITY_APPLICATION,
        );
    }
}
