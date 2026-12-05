//! Fast native Rust GTK4 + Libadwaita + Cairo 2D UI for PinePoint.

use adw::prelude::*;
use gtk4::{cairo, gdk, gio, glib, pango};
use libadwaita as adw;
use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use crate::geo::{
    bearing_cardinal, detect_region, format_countdown, format_distance, haversine_meters,
    local_offset_meters, offset_point, poll_gps_snapshot, start_gps_watcher, GeoPoint,
    GpsSnapshot,
};
use crate::osm::{
    fetch_sector_cover_async, fetch_tile_async, load_stylized_tile_surface, tile_cache_path,
};
use crate::state::{
    delete_save, generate_initial_recruit_pool, load_existing_cell, now_unix_secs, save_state,
    CellState, DirectiveStatus, Operative, PinePointDirective, INITIAL_TEAM_SIZE,
    MISSION_START_RADIUS_M, OUTPOST_MIN_SPACING_M,
};
use crate::sync::{
    apply_sync_outcome, connect_sync_peer, host_sync_once, SyncPayload, DEFAULT_SYNC_PORT,
};
use crate::tactical::{
    CombatFxEvent, CombatFxKind, CoverKind, CoverSource, MissionOutcome, TacticalMission,
    ENGAGEMENT_HALF_M, GRID_SIZE,
};

type OsmCoverSlot = Mutex<Option<(GeoPoint, [[CoverKind; GRID_SIZE]; GRID_SIZE])>>;
static PENDING_OSM_COVER: OsmCoverSlot = Mutex::new(None);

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
pub const GAME_VERSION: &str = "0.2 Alpha";
const STYLE_CSS: &str = include_str!("../style.css");
const OSM_ZOOM: u32 = 17;

struct PinePointInner {
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    root_stack: gtk4::Stack,
    view_stack: adw::ViewStack,
    mission_stack: gtk4::Stack,

    // Title screen
    title_summary_lbl: gtk4::Label,
    title_primary_btn: gtk4::Button,

    // Base creation screen
    create_name_entry: gtk4::Entry,
    create_gps_lbl: gtk4::Label,
    create_recruits_hdr: gtk4::Label,
    create_listbox: gtk4::ListBox,
    create_reroll_btn: gtk4::Button,
    create_confirm_btn: gtk4::Button,
    create_gps: Option<GeoPoint>,
    recruit_pool: Vec<Operative>,
    selected_recruit_indices: Vec<usize>,
    recruit_seed: u64,

    // Directives list (Mission subpage 1)
    dir_gps_lbl: gtk4::Label,
    dir_refresh_lbl: gtk4::Label,
    radar_canvas: gtk4::DrawingArea,
    directives_box: gtk4::Box,

    // Squad staging (Mission subpage 2)
    stage_title_lbl: gtk4::Label,
    stage_brief_lbl: gtk4::Label,
    stage_team_hdr: gtk4::Label,
    stage_listbox: gtk4::ListBox,
    staging_directive_id: Option<String>,
    staging_op_ids: Vec<String>,

    // Tactical mission (Mission subpage 3)
    mission_banner_lbl: gtk4::Label,
    cmd_pill: gtk4::Label,
    canvas: gtk4::DrawingArea,
    log_lbl: gtk4::Label,
    gps_lbl: gtk4::Label,
    blast_btn: gtk4::Button,
    heal_btn: gtk4::Button,
    finish_op_btn: gtk4::Button,

    // Base & Outposts tab
    region_lbl: gtk4::Label,
    home_lbl: gtk4::Label,
    outpost_name_entry: gtk4::Entry,
    outposts_hdr: gtk4::Label,
    outposts_listbox: gtk4::ListBox,
    res_lbl: gtk4::Label,
    inv_lbl: gtk4::Label,

    // Squad tab
    squad_hdr_lbl: gtk4::Label,
    squad_listbox: gtk4::ListBox,

    // Sync & Ironman tab
    sync_gps_lbl: gtk4::Label,
    peer_entry: gtk4::Entry,
    sync_status_lbl: gtk4::Label,

    // Campaign & Ironman state
    cell: Option<CellState>,
    tile_surfaces: HashMap<(u32, u32, u32), Option<cairo::ImageSurface>>,
    inflight_tiles: Arc<Mutex<HashSet<(u32, u32, u32)>>>,
    inflight_cover: Arc<Mutex<HashSet<String>>>,
    active_fx: Vec<CombatFxEvent>,
    fx_timer_active: bool,
    gps_shared: Arc<Mutex<GpsSnapshot>>,
    gps_stop: Arc<AtomicBool>,
    gps_status: String,
    last_live_gps: Option<GeoPoint>,
    updating_ui: bool,
    cleaned_up: bool,
}

#[derive(Clone)]
pub struct PinePointState {
    inner: Rc<RefCell<PinePointInner>>,
}

struct BuildWidgets {
    title_primary_btn: gtk4::Button,
    create_back_btn: gtk4::Button,
    create_gps_btn: gtk4::Button,
    create_reroll_btn: gtk4::Button,
    create_confirm_btn: gtk4::Button,
    dir_gps_btn: gtk4::Button,
    stage_back_btn: gtk4::Button,
    stage_deploy_btn: gtk4::Button,
    shoot_btn: gtk4::Button,
    blast_btn: gtk4::Button,
    obj_btn: gtk4::Button,
    heal_btn: gtk4::Button,
    ow_btn: gtk4::Button,
    end_btn: gtk4::Button,
    finish_op_btn: gtk4::Button,
    gps_fix_btn: gtk4::Button,
    step_n: gtk4::Button,
    step_s: gtk4::Button,
    step_w: gtk4::Button,
    step_e: gtk4::Button,
    base_gps_btn: gtk4::Button,
    scavenge_btn: gtk4::Button,
    add_outpost_btn: gtk4::Button,
    craft_exp_btn: gtk4::Button,
    craft_med_btn: gtk4::Button,
    craft_sig_btn: gtk4::Button,
    recruit_btn: gtk4::Button,
    host_sync_btn: gtk4::Button,
    conn_sync_btn: gtk4::Button,
    abandon_btn: gtk4::Button,
}

impl PinePointState {
    pub fn new(app: &adw::Application) -> Self {
        let mut loaded_cell = load_existing_cell();
        if let Some(ref mut c) = loaded_cell {
            if c.refresh_weekly_directives(now_unix_secs()) {
                let _ = save_state(c);
            }
        }

        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PinePoint")
            .default_width(360)
            .default_height(680)
            .build();
        window.add_css_class("pinepoint-window");

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let root_stack = gtk4::Stack::new();
        root_stack.set_hhomogeneous(false);
        root_stack.set_vhomogeneous(false);
        toast_overlay.set_child(Some(&root_stack));

        // ================= SCREEN 1: TITLE SCREEN =================
        let title_scroll = gtk4::ScrolledWindow::new();
        title_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let title_box = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        title_box.set_margin_top(18);
        title_box.set_margin_bottom(18);
        title_box.set_margin_start(12);
        title_box.set_margin_end(12);

        let hero_box = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
        hero_box.add_css_class("pp-hero");
        let hero_title = gtk4::Label::new(Some("PINEPOINT"));
        hero_title.set_xalign(0.0);
        hero_title.add_css_class("pp-title");
        let hero_sub = gtk4::Label::new(Some(&format!(
            "v{GAME_VERSION} · GPS Resistance Command · Secret HQ Pine Point"
        )));
        hero_sub.set_xalign(0.0);
        hero_sub.set_wrap(true);
        hero_sub.set_wrap_mode(pango::WrapMode::WordChar);
        hero_sub.add_css_class("pp-subtitle");
        let ironman_pill = gtk4::Label::new(Some("MANDATORY IRONMAN · SINGLE AUTOSAVE"));
        ironman_pill.set_xalign(0.0);
        ironman_pill.add_css_class("tc-pill");
        ironman_pill.add_css_class("pp-pill-info");
        hero_box.append(&hero_title);
        hero_box.append(&hero_sub);
        hero_box.append(&ironman_pill);
        title_box.append(&hero_box);

        let title_summary_lbl = gtk4::Label::new(None);
        title_summary_lbl.set_xalign(0.0);
        title_summary_lbl.set_wrap(true);
        title_summary_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        title_summary_lbl.add_css_class("tc-card");
        title_box.append(&title_summary_lbl);

        let title_meta_lbl = gtk4::Label::new(Some(
            "Every action autosaves to one cell file with no reloading. Walk physically to mission coordinates within range of your Home Base or Outposts to deploy.",
        ));
        title_meta_lbl.set_xalign(0.0);
        title_meta_lbl.set_wrap(true);
        title_meta_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        title_meta_lbl.add_css_class("tc-log");
        title_box.append(&title_meta_lbl);

        let title_primary_btn = gtk4::Button::with_label("Start New Cell");
        title_primary_btn.add_css_class("suggested-action");
        title_primary_btn.add_css_class("pill");
        title_box.append(&title_primary_btn);

        title_scroll.set_child(Some(&title_box));
        root_stack.add_named(&title_scroll, Some("title"));

        // ================= SCREEN 2: BASE CREATION =================
        let create_scroll = gtk4::ScrolledWindow::new();
        create_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let create_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        create_box.set_margin_top(10);
        create_box.set_margin_bottom(16);
        create_box.set_margin_start(10);
        create_box.set_margin_end(10);

        let create_hdr_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        let create_back_btn = gtk4::Button::with_label("Back");
        let create_hdr_lbl = gtk4::Label::new(Some("Initialize Resistance Cell"));
        create_hdr_lbl.set_hexpand(true);
        create_hdr_lbl.set_xalign(0.0);
        create_hdr_lbl.add_css_class("heading");
        create_hdr_row.append(&create_back_btn);
        create_hdr_row.append(&create_hdr_lbl);
        create_box.append(&create_hdr_row);

        let create_name_entry = gtk4::Entry::new();
        create_name_entry.set_text("Vanguard-01");
        create_name_entry.set_placeholder_text(Some("Resistance Cell / Base Name"));
        create_box.append(&create_name_entry);

        let create_gps_lbl = gtk4::Label::new(None);
        create_gps_lbl.set_xalign(0.0);
        create_gps_lbl.set_wrap(true);
        create_gps_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        create_gps_lbl.add_css_class("tc-card");
        create_box.append(&create_gps_lbl);

        let create_gps_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        create_gps_row.set_homogeneous(true);
        let create_gps_btn = gtk4::Button::with_label("Acquire GPS Fix");
        let create_reroll_btn = gtk4::Button::with_label("Reroll Recruits");
        create_gps_row.append(&create_gps_btn);
        create_gps_row.append(&create_reroll_btn);
        create_box.append(&create_gps_row);

        let create_recruits_hdr = gtk4::Label::new(Some("Founding Operatives (4 / 4)"));
        create_recruits_hdr.set_xalign(0.0);
        create_recruits_hdr.add_css_class("heading");
        create_box.append(&create_recruits_hdr);

        let create_listbox = gtk4::ListBox::new();
        create_listbox.set_selection_mode(gtk4::SelectionMode::None);
        create_listbox.add_css_class("boxed-list");
        create_box.append(&create_listbox);

        let create_confirm_btn = gtk4::Button::with_label("Initialize Home Base Here");
        create_confirm_btn.add_css_class("suggested-action");
        create_box.append(&create_confirm_btn);

        create_scroll.set_child(Some(&create_box));
        root_stack.add_named(&create_scroll, Some("create"));

        // ================= SCREEN 3: ACTIVE GAME SHELL =================
        let toolbar = adw::ToolbarView::new();
        let header = adw::HeaderBar::new();
        let title_w =
            adw::WindowTitle::new("PinePoint", &format!("Central Command · v{GAME_VERSION}"));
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

        // --- TAB 1: MISSION (Directives / Staging / Tactical) ---
        let mission_stack = gtk4::Stack::new();
        mission_stack.set_hhomogeneous(false);
        mission_stack.set_vhomogeneous(false);

        // Subpage 1A: Pine Point Directives Board
        let dir_scroll = gtk4::ScrolledWindow::new();
        dir_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let dir_outer = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        dir_outer.set_margin_top(8);
        dir_outer.set_margin_bottom(12);
        dir_outer.set_margin_start(8);
        dir_outer.set_margin_end(8);

        let dir_top_card = gtk4::Box::new(gtk4::Orientation::Vertical, 4);
        dir_top_card.add_css_class("tc-banner");
        let dir_hdr_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let dir_title = gtk4::Label::new(Some("Pine Point Directives"));
        dir_title.set_hexpand(true);
        dir_title.set_xalign(0.0);
        dir_title.add_css_class("heading");
        let dir_gps_btn = gtk4::Button::with_label("GPS");
        dir_gps_btn.add_css_class("tc-btn");
        dir_hdr_row.append(&dir_title);
        dir_hdr_row.append(&dir_gps_btn);
        dir_top_card.append(&dir_hdr_row);

        let dir_gps_lbl = gtk4::Label::new(None);
        dir_gps_lbl.set_xalign(0.0);
        dir_gps_lbl.set_wrap(true);
        dir_gps_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        dir_gps_lbl.add_css_class("tc-log");
        dir_top_card.append(&dir_gps_lbl);

        let dir_refresh_lbl = gtk4::Label::new(None);
        dir_refresh_lbl.set_xalign(0.0);
        dir_refresh_lbl.add_css_class("tc-log");
        dir_top_card.append(&dir_refresh_lbl);
        dir_outer.append(&dir_top_card);

        let radar_canvas = gtk4::DrawingArea::new();
        radar_canvas.set_content_height(132);
        radar_canvas.set_hexpand(true);
        radar_canvas.add_css_class("tc-canvas");
        dir_outer.append(&radar_canvas);

        let directives_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        dir_outer.append(&directives_box);
        dir_scroll.set_child(Some(&dir_outer));
        mission_stack.add_named(&dir_scroll, Some("directives"));

        // Subpage 1B: Squad Selection / Staging
        let stage_scroll = gtk4::ScrolledWindow::new();
        stage_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let stage_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        stage_box.set_margin_top(8);
        stage_box.set_margin_bottom(14);
        stage_box.set_margin_start(10);
        stage_box.set_margin_end(10);

        let stage_hdr_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        let stage_back_btn = gtk4::Button::with_label("Back");
        let stage_title_lbl = gtk4::Label::new(Some("Mission Staging"));
        stage_title_lbl.set_hexpand(true);
        stage_title_lbl.set_xalign(0.0);
        stage_title_lbl.set_ellipsize(pango::EllipsizeMode::End);
        stage_title_lbl.add_css_class("heading");
        stage_hdr_row.append(&stage_back_btn);
        stage_hdr_row.append(&stage_title_lbl);
        stage_box.append(&stage_hdr_row);

        let stage_brief_lbl = gtk4::Label::new(None);
        stage_brief_lbl.set_xalign(0.0);
        stage_brief_lbl.set_wrap(true);
        stage_brief_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        stage_brief_lbl.add_css_class("tc-card");
        stage_box.append(&stage_brief_lbl);

        let stage_team_hdr = gtk4::Label::new(Some("Select Strike Team (0 / 4)"));
        stage_team_hdr.set_xalign(0.0);
        stage_team_hdr.add_css_class("heading");
        stage_box.append(&stage_team_hdr);

        let stage_listbox = gtk4::ListBox::new();
        stage_listbox.set_selection_mode(gtk4::SelectionMode::None);
        stage_listbox.add_css_class("boxed-list");
        stage_box.append(&stage_listbox);

        let stage_deploy_btn = gtk4::Button::with_label("Deploy Tactical Squad");
        stage_deploy_btn.add_css_class("suggested-action");
        stage_box.append(&stage_deploy_btn);

        stage_scroll.set_child(Some(&stage_box));
        mission_stack.add_named(&stage_scroll, Some("staging"));

        // Subpage 1C: Tactical Map
        let m_scroll = gtk4::ScrolledWindow::new();
        m_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let m_box = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
        m_box.set_margin_top(6);
        m_box.set_margin_bottom(10);
        m_box.set_margin_start(8);
        m_box.set_margin_end(8);

        let top_bar = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        top_bar.add_css_class("tc-banner");
        let mission_banner_lbl = gtk4::Label::new(Some("No Active Operation"));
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

        let finish_op_btn = gtk4::Button::with_label("Return to Pine Point Directives");
        finish_op_btn.add_css_class("suggested-action");
        finish_op_btn.set_visible(false);
        m_box.append(&finish_op_btn);

        m_scroll.set_child(Some(&m_box));
        mission_stack.add_named(&m_scroll, Some("tactical"));

        view_stack.add_titled_with_icon(
            &mission_stack,
            Some("mission"),
            "Mission",
            "find-location-symbolic",
        );

        // --- TAB 2: HOME BASE, OUTPOSTS & WORKSHOP ---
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

        let home_lbl = gtk4::Label::new(Some("Home Base"));
        home_lbl.set_xalign(0.0);
        home_lbl.set_wrap(true);
        home_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        home_lbl.add_css_class("tc-card");
        b_box.append(&home_lbl);

        let base_btns = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        base_btns.set_homogeneous(true);
        let base_gps_btn = gtk4::Button::with_label("Update GPS");
        base_gps_btn.add_css_class("suggested-action");
        let scavenge_btn = gtk4::Button::with_label("Scavenge Area");
        base_btns.append(&base_gps_btn);
        base_btns.append(&scavenge_btn);
        b_box.append(&base_btns);

        let outposts_hdr = gtk4::Label::new(Some("Outposts (0)"));
        outposts_hdr.set_xalign(0.0);
        outposts_hdr.add_css_class("heading");
        b_box.append(&outposts_hdr);

        let outpost_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let outpost_name_entry = gtk4::Entry::new();
        outpost_name_entry.set_hexpand(true);
        outpost_name_entry.set_placeholder_text(Some("Outpost Name"));
        let add_outpost_btn = gtk4::Button::with_label("Add Here");
        outpost_row.append(&outpost_name_entry);
        outpost_row.append(&add_outpost_btn);
        b_box.append(&outpost_row);

        let outpost_cost_lbl = gtk4::Label::new(Some(&format!(
            "Expands Pine Point mission range at new GPS (>= {:.0}m spacing · 12 Salv, 4 Tech).",
            OUTPOST_MIN_SPACING_M
        )));
        outpost_cost_lbl.set_xalign(0.0);
        outpost_cost_lbl.set_wrap(true);
        outpost_cost_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        outpost_cost_lbl.add_css_class("tc-log");
        b_box.append(&outpost_cost_lbl);

        let outposts_listbox = gtk4::ListBox::new();
        outposts_listbox.set_selection_mode(gtk4::SelectionMode::None);
        outposts_listbox.add_css_class("boxed-list");
        b_box.append(&outposts_listbox);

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

        b_scroll.set_child(Some(&b_box));
        view_stack.add_titled_with_icon(&b_scroll, Some("base"), "Base", "go-home-symbolic");

        // --- TAB 3: SQUAD ---
        let s_scroll = gtk4::ScrolledWindow::new();
        s_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let s_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        s_box.set_margin_top(10);
        s_box.set_margin_bottom(14);
        s_box.set_margin_start(10);
        s_box.set_margin_end(10);

        let squad_hdr_lbl = gtk4::Label::new(Some("Squad Deployment Cap: 4"));
        squad_hdr_lbl.set_xalign(0.0);
        squad_hdr_lbl.add_css_class("heading");
        s_box.append(&squad_hdr_lbl);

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

        // --- TAB 4: PROXIMITY SYNC & IRONMAN ---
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

        let danger_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        danger_box.add_css_class("pp-danger-card");
        let danger_hdr = gtk4::Label::new(Some("Ironman Cell — Danger Zone"));
        danger_hdr.set_xalign(0.0);
        danger_hdr.add_css_class("heading");
        let danger_desc = gtk4::Label::new(Some(
            "Single-cell Ironman save is locked on. Abandoning erases all bases, outposts, resources & operatives so you can initialize a new cell.",
        ));
        danger_desc.set_xalign(0.0);
        danger_desc.set_wrap(true);
        danger_desc.set_wrap_mode(pango::WrapMode::WordChar);
        danger_desc.add_css_class("tc-log");
        let abandon_btn = gtk4::Button::with_label("Abandon Cell & Start Over");
        abandon_btn.add_css_class("destructive-action");
        danger_box.append(&danger_hdr);
        danger_box.append(&danger_desc);
        danger_box.append(&abandon_btn);
        y_box.append(&danger_box);

        y_scroll.set_child(Some(&y_box));
        view_stack.add_titled_with_icon(
            &y_scroll,
            Some("sync"),
            "Sync",
            "network-wireless-symbolic",
        );

        root_stack.add_named(&toolbar, Some("game"));
        root_stack.set_visible_child_name("title");

        let state = Self {
            inner: Rc::new(RefCell::new(PinePointInner {
                window,
                toast_overlay,
                root_stack,
                view_stack,
                mission_stack,
                title_summary_lbl,
                title_primary_btn,
                create_name_entry,
                create_gps_lbl,
                create_recruits_hdr,
                create_listbox,
                create_reroll_btn: create_reroll_btn.clone(),
                create_confirm_btn: create_confirm_btn.clone(),
                create_gps: None,
                recruit_pool: Vec::new(),
                selected_recruit_indices: Vec::new(),
                recruit_seed: now_unix_secs(),
                dir_gps_lbl,
                dir_refresh_lbl,
                radar_canvas,
                directives_box,
                stage_title_lbl,
                stage_brief_lbl,
                stage_team_hdr,
                stage_listbox,
                staging_directive_id: None,
                staging_op_ids: Vec::new(),
                mission_banner_lbl,
                cmd_pill,
                canvas,
                log_lbl,
                gps_lbl,
                blast_btn,
                heal_btn,
                finish_op_btn,
                region_lbl,
                home_lbl,
                outpost_name_entry,
                outposts_hdr,
                outposts_listbox,
                res_lbl,
                inv_lbl,
                squad_hdr_lbl,
                squad_listbox,
                sync_gps_lbl,
                peer_entry,
                sync_status_lbl,
                cell: loaded_cell,
                tile_surfaces: HashMap::new(),
                inflight_tiles: Arc::new(Mutex::new(HashSet::new())),
                inflight_cover: Arc::new(Mutex::new(HashSet::new())),
                active_fx: Vec::new(),
                fx_timer_active: false,
                gps_shared: Arc::new(Mutex::new(GpsSnapshot::default())),
                gps_stop: Arc::new(AtomicBool::new(false)),
                gps_status: "GNSS Searching…".to_string(),
                last_live_gps: None,
                updating_ui: false,
                cleaned_up: false,
            })),
        };

        {
            let inner = state.inner.borrow();
            start_gps_watcher(inner.gps_shared.clone(), inner.gps_stop.clone());
        }
        state.start_gps_ui_timer();

        let widgets = BuildWidgets {
            title_primary_btn: state.inner.borrow().title_primary_btn.clone(),
            create_back_btn,
            create_gps_btn,
            create_reroll_btn,
            create_confirm_btn,
            dir_gps_btn,
            stage_back_btn,
            stage_deploy_btn,
            shoot_btn,
            blast_btn: state.inner.borrow().blast_btn.clone(),
            obj_btn,
            heal_btn: state.inner.borrow().heal_btn.clone(),
            ow_btn,
            end_btn,
            finish_op_btn: state.inner.borrow().finish_op_btn.clone(),
            gps_fix_btn,
            step_n,
            step_s,
            step_w,
            step_e,
            base_gps_btn,
            scavenge_btn,
            add_outpost_btn,
            craft_exp_btn,
            craft_med_btn,
            craft_sig_btn,
            recruit_btn,
            host_sync_btn,
            conn_sync_btn,
            abandon_btn,
        };
        state.setup_signals(widgets);
        state.refresh_all_ui();
        state
    }

    pub fn present(&self) {
        self.inner.borrow().window.present();
    }

    fn setup_signals(&self, w: BuildWidgets) {
        let (window, canvas) = {
            let inner = self.inner.borrow();
            (inner.window.clone(), inner.canvas.clone())
        };
        TILE_CANVAS_CB.with(|slot| *slot.borrow_mut() = Some(canvas.clone()));

        // Title primary action: Continue existing Ironman cell OR Start New Cell creation
        let s = self.clone();
        w.title_primary_btn.connect_clicked(move |_| {
            s.handle_title_primary();
        });

        let s = self.clone();
        w.create_back_btn.connect_clicked(move |_| {
            s.inner.borrow().root_stack.set_visible_child_name("title");
            s.refresh_all_ui();
        });

        let s = self.clone();
        w.create_gps_btn.connect_clicked(move |_| {
            s.poll_gps_into_ui(true, false);
        });

        let s = self.clone();
        w.create_reroll_btn.connect_clicked(move |_| {
            let locked = {
                let mut inner = s.inner.borrow_mut();
                if let Some(gps) = inner.create_gps {
                    inner.recruit_seed = inner.recruit_seed.wrapping_add(1);
                    inner.recruit_pool =
                        generate_initial_recruit_pool(gps, inner.recruit_seed);
                    inner.selected_recruit_indices = vec![0, 1, 2, 3];
                    true
                } else {
                    false
                }
            };
            if locked {
                s.refresh_create_ui();
            } else {
                s.show_toast("Acquire a real GPS lock first");
            }
        });

        let s = self.clone();
        w.create_confirm_btn.connect_clicked(move |_| {
            s.confirm_create_cell();
        });

        // Directives & Staging controls
        let s = self.clone();
        w.dir_gps_btn.connect_clicked(move |_| {
            s.poll_gps_into_ui(false, false);
        });

        let s = self.clone();
        w.stage_back_btn.connect_clicked(move |_| {
            s.inner
                .borrow()
                .mission_stack
                .set_visible_child_name("directives");
            s.refresh_directives_ui();
        });

        let s = self.clone();
        w.stage_deploy_btn.connect_clicked(move |_| {
            s.deploy_staged_mission();
        });

        // Cairo tactical map + tap
        let s_radar = self.clone();
        self.inner.borrow().radar_canvas.set_draw_func(move |_, cr, w, h| {
            s_radar.draw_sector_radar(cr, f64::from(w), f64::from(h));
        });

        let s_draw = self.clone();
        canvas.set_draw_func(move |_da, cr, width, height| {
            s_draw.draw_tactical_map(cr, f64::from(width), f64::from(height));
        });

        let click = gtk4::GestureClick::new();
        let s_tap = self.clone();
        let canvas_c = canvas.clone();
        click.connect_released(move |_, _, x, y| {
            let cw = f64::from(canvas_c.width()).max(1.0);
            let ch = f64::from(canvas_c.height()).max(1.0);
            let gx = ((x / cw) * GRID_SIZE as f64).floor() as usize;
            let gy = ((y / ch) * GRID_SIZE as f64).floor() as usize;
            {
                let mut inner = s_tap.inner.borrow_mut();
                if let Some(ref mut cell) = inner.cell {
                    if let Some(ref mut m) = cell.active_mission {
                        m.select_tile_or_act(gx, gy);
                    }
                }
            }
            s_tap.after_mission_action();
        });
        canvas.add_controller(click);

        let s = self.clone();
        w.shoot_btn.connect_clicked(move |_| {
            {
                let mut inner = s.inner.borrow_mut();
                if let Some(ref mut cell) = inner.cell {
                    if let Some(ref mut m) = cell.active_mission {
                        let (ox, oy) = {
                            let op = &m.operatives[m.selected_op];
                            (op.x as i32, op.y as i32)
                        };
                        let nearest = m
                            .enemies
                            .iter()
                            .enumerate()
                            .filter(|(_, e)| e.alive)
                            .min_by_key(|(_, e)| {
                                (e.x as i32 - ox).abs() + (e.y as i32 - oy).abs()
                            })
                            .map(|(i, _)| i);
                        if let Some(idx) = nearest {
                            m.shoot_enemy(idx);
                        } else {
                            m.last_log = "No living hostiles left!".to_string();
                        }
                    }
                }
            }
            s.after_mission_action();
        });

        let s = self.clone();
        w.blast_btn.connect_clicked(move |_| {
            {
                let mut inner = s.inner.borrow_mut();
                if let Some(ref mut cell) = inner.cell {
                    if let Some(ref mut m) = cell.active_mission {
                        let (tx, ty) = if m.kind == crate::tactical::MissionKind::Sabotage {
                            m.objective_pos
                        } else if let Some(en) = m.enemies.iter().find(|e| e.alive) {
                            (en.x, en.y)
                        } else {
                            m.objective_pos
                        };
                        m.throw_explosive(tx, ty);
                    }
                }
            }
            s.after_mission_action();
        });

        let s = self.clone();
        w.obj_btn.connect_clicked(move |_| {
            {
                let mut inner = s.inner.borrow_mut();
                if let Some(ref mut cell) = inner.cell {
                    if let Some(ref mut m) = cell.active_mission {
                        m.interact_objective();
                    }
                }
            }
            s.after_mission_action();
        });

        let s = self.clone();
        w.heal_btn.connect_clicked(move |_| {
            {
                let mut inner = s.inner.borrow_mut();
                if let Some(ref mut cell) = inner.cell {
                    if let Some(ref mut m) = cell.active_mission {
                        m.use_medkit();
                    }
                }
            }
            s.after_mission_action();
        });

        let s = self.clone();
        w.ow_btn.connect_clicked(move |_| {
            {
                let mut inner = s.inner.borrow_mut();
                if let Some(ref mut cell) = inner.cell {
                    if let Some(ref mut m) = cell.active_mission {
                        m.toggle_overwatch();
                    }
                }
            }
            s.after_mission_action();
        });

        let s = self.clone();
        w.end_btn.connect_clicked(move |_| {
            {
                let mut inner = s.inner.borrow_mut();
                if let Some(ref mut cell) = inner.cell {
                    if let Some(ref mut m) = cell.active_mission {
                        m.end_player_turn();
                    }
                }
            }
            s.after_mission_action();
        });

        let s = self.clone();
        w.finish_op_btn.connect_clicked(move |_| {
            let stack = {
                let mut inner = s.inner.borrow_mut();
                if let Some(ref mut cell) = inner.cell {
                    cell.active_mission = None;
                    let _ = save_state(cell);
                }
                inner.mission_stack.clone()
            };
            stack.set_visible_child_name("directives");
            s.refresh_all_ui();
        });

        let s = self.clone();
        w.gps_fix_btn.connect_clicked(move |_| {
            s.poll_gps_into_ui(false, false);
        });

        let bind_step = |btn: &gtk4::Button, dx: f64, dy: f64| {
            let st = self.clone();
            btn.connect_clicked(move |_| {
                let next_opt = {
                    let inner = st.inner.borrow();
                    inner.cell.as_ref().map(|c| offset_point(c.current_gps, dx, dy))
                };
                if let Some(next) = next_opt {
                    st.apply_new_gps(next);
                }
            });
        };
        bind_step(&w.step_n, 0.0, 20.0);
        bind_step(&w.step_s, 0.0, -20.0);
        bind_step(&w.step_w, -20.0, 0.0);
        bind_step(&w.step_e, 20.0, 0.0);

        // Base & Outposts
        let s = self.clone();
        w.base_gps_btn.connect_clicked(move |_| {
            s.poll_gps_into_ui(false, false);
        });

        let s = self.clone();
        w.scavenge_btn.connect_clicked(move |_| {
            let msg = {
                let mut inner = s.inner.borrow_mut();
                if let Some(ref mut cell) = inner.cell {
                    let m = cell.scavenge_local();
                    let _ = save_state(cell);
                    m
                } else {
                    String::new()
                }
            };
            s.refresh_all_ui();
            if !msg.is_empty() {
                s.show_toast(&msg);
            }
        });

        let s = self.clone();
        w.add_outpost_btn.connect_clicked(move |_| {
            let res = {
                let mut inner = s.inner.borrow_mut();
                let name = inner.outpost_name_entry.text().to_string();
                let res = if let Some(ref mut cell) = inner.cell {
                    let r = cell.establish_outpost(&name, now_unix_secs());
                    if r.is_ok() {
                        let _ = save_state(cell);
                    }
                    r
                } else {
                    Err("Initialize a cell first".to_string())
                };
                if res.is_ok() {
                    inner.outpost_name_entry.set_text("");
                }
                res
            };
            s.refresh_all_ui();
            match res {
                Ok(m) | Err(m) => s.show_toast(&m),
            }
        });

        let bind_craft = |btn: &gtk4::Button, kind: u8| {
            let st = self.clone();
            btn.connect_clicked(move |_| {
                let res = {
                    let mut inner = st.inner.borrow_mut();
                    if let Some(ref mut cell) = inner.cell {
                        let r = match kind {
                            0 => cell.craft_explosive(),
                            1 => cell.craft_medkit(),
                            _ => cell.craft_signal_booster(),
                        };
                        if r.is_ok() {
                            let exp = cell.inventory.explosives;
                            let med = cell.inventory.medkits;
                            let cmd_r = 90.0 + (cell.inventory.signal_boosters as f64) * 25.0;
                            if let Some(ref mut m) = cell.active_mission {
                                m.explosives_left = exp;
                                m.medkits_left = med;
                                m.command_range_m = cmd_r;
                            }
                            let _ = save_state(cell);
                        }
                        r
                    } else {
                        Err("No active cell".to_string())
                    }
                };
                st.refresh_all_ui();
                match res {
                    Ok(m) | Err(m) => st.show_toast(&m),
                }
            });
        };
        bind_craft(&w.craft_exp_btn, 0);
        bind_craft(&w.craft_med_btn, 1);
        bind_craft(&w.craft_sig_btn, 2);

        // Squad recruit
        let s = self.clone();
        w.recruit_btn.connect_clicked(move |_| {
            let res = {
                let mut inner = s.inner.borrow_mut();
                if let Some(ref mut cell) = inner.cell {
                    let r = cell.recruit_regional_operative();
                    if r.is_ok() {
                        let _ = save_state(cell);
                    }
                    r
                } else {
                    Err("No active cell".to_string())
                }
            };
            s.refresh_all_ui();
            match res {
                Ok(m) | Err(m) => s.show_toast(&m),
            }
        });

        // P2P Sync
        let s = self.clone();
        w.host_sync_btn.connect_clicked(move |_| {
            let (pay_opt, st_lbl) = {
                let inner = s.inner.borrow();
                (
                    inner
                        .cell
                        .as_ref()
                        .map(|c| SyncPayload::from_cell(c, 5, 1, None)),
                    inner.sync_status_lbl.clone(),
                )
            };
            let Some(pay) = pay_opt else {
                return;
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
                            let m = if let Some(ref mut cell) = inner.cell {
                                let m = apply_sync_outcome(cell, &outcome, 5, 1, None);
                                let _ = save_state(cell);
                                m
                            } else {
                                "No active cell".to_string()
                            };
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
        w.conn_sync_btn.connect_clicked(move |_| {
            let (peer_txt, pay_opt, st_lbl) = {
                let inner = s.inner.borrow();
                (
                    inner.peer_entry.text().trim().to_string(),
                    inner
                        .cell
                        .as_ref()
                        .map(|c| SyncPayload::from_cell(c, 5, 1, None)),
                    inner.sync_status_lbl.clone(),
                )
            };
            let Some(pay) = pay_opt else {
                return;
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
                            let m = if let Some(ref mut cell) = inner.cell {
                                let m = apply_sync_outcome(cell, &outcome, 5, 1, None);
                                let _ = save_state(cell);
                                m
                            } else {
                                "No active cell".to_string()
                            };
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

        // Abandon Cell (with confirmation dialog)
        let s = self.clone();
        w.abandon_btn.connect_clicked(move |_| {
            s.prompt_abandon_cell();
        });

        let s_close = self.clone();
        window.connect_close_request(move |_| {
            TILE_CANVAS_CB.with(|slot| *slot.borrow_mut() = None);
            let mut inner = s_close.inner.borrow_mut();
            inner.cleaned_up = true;
            inner.gps_stop.store(true, Ordering::Relaxed);
            if let Some(ref cell) = inner.cell {
                let _ = save_state(cell);
            }
            glib::Propagation::Proceed
        });
    }

    fn handle_title_primary(&self) {
        let (has_cell, has_active_mission, root_stack, view_stack, mission_stack) = {
            let mut inner = self.inner.borrow_mut();
            let now = now_unix_secs();
            if let Some(ref mut cell) = inner.cell {
                if cell.refresh_weekly_directives(now) {
                    let _ = save_state(cell);
                }
            }
            let has_cell = inner.cell.is_some();
            let has_m = inner
                .cell
                .as_ref()
                .and_then(|c| c.active_mission.as_ref())
                .is_some();
            if !has_cell {
                inner.create_gps = None;
                inner.last_live_gps = None;
                inner.recruit_pool.clear();
                inner.selected_recruit_indices.clear();
            }
            (
                has_cell,
                has_m,
                inner.root_stack.clone(),
                inner.view_stack.clone(),
                inner.mission_stack.clone(),
            )
        };

        if has_cell {
            root_stack.set_visible_child_name("game");
            view_stack.set_visible_child_name("mission");
            mission_stack.set_visible_child_name(if has_active_mission {
                "tactical"
            } else {
                "directives"
            });
            self.refresh_all_ui();
        } else {
            root_stack.set_visible_child_name("create");
            self.refresh_create_ui();
        }
    }

    fn confirm_create_cell(&self) {
        let res: Result<(gtk4::Stack, adw::ViewStack, gtk4::Stack), String> = {
            let mut inner = self.inner.borrow_mut();
            let Some(gps) = inner.create_gps else {
                drop(inner);
                self.show_toast("Real GPS lock required before initializing Home Base");
                return;
            };
            if inner.selected_recruit_indices.is_empty()
                || inner.selected_recruit_indices.len() > INITIAL_TEAM_SIZE
            {
                Err("Select 1 to 4 founding operatives".to_string())
            } else {
                let name = inner.create_name_entry.text().to_string();
                let recruits: Vec<Operative> = inner
                    .selected_recruit_indices
                    .iter()
                    .filter_map(|&idx| inner.recruit_pool.get(idx).cloned())
                    .collect();
                let new_cell = CellState::create_new_cell(name, gps, recruits, now_unix_secs());
                if let Err(e) = save_state(&new_cell) {
                    Err(format!("Save error: {e}"))
                } else {
                    inner.cell = Some(new_cell);
                    Ok((
                        inner.root_stack.clone(),
                        inner.view_stack.clone(),
                        inner.mission_stack.clone(),
                    ))
                }
            }
        };
        match res {
            Ok((root_stack, view_stack, mission_stack)) => {
                root_stack.set_visible_child_name("game");
                view_stack.set_visible_child_name("mission");
                mission_stack.set_visible_child_name("directives");
                self.refresh_all_ui();
                self.show_toast("Home Base initialized · Ironman cell active!");
            }
            Err(err) => self.show_toast(&err),
        }
    }

    fn start_gps_ui_timer(&self) {
        if std::env::var("PINEPOINT_OFFLINE_TEST").is_ok_and(|v| v == "1") {
            return;
        }
        let s = self.clone();
        glib::timeout_add_local(Duration::from_secs(2), move || {
            let (cleaned, snap) = {
                let inner = s.inner.borrow();
                if inner.cleaned_up {
                    return glib::ControlFlow::Break;
                }
                let snap = inner
                    .gps_shared
                    .lock()
                    .map(|g| g.clone())
                    .unwrap_or_default();
                (inner.cleaned_up, snap)
            };
            if cleaned {
                return glib::ControlFlow::Break;
            }
            s.apply_gps_snapshot(snap, true);
            glib::ControlFlow::Continue
        });
    }

    fn format_gnss_status(snap: &GpsSnapshot) -> String {
        if snap.point.is_some() {
            let acc_txt = snap
                .accuracy_m
                .map(|a| format!("±{a:.0}m"))
                .unwrap_or_else(|| "OK".to_string());
            if snap.sats_in_view > 0 {
                format!(
                    "{} ({acc_txt} · {}/{} sats)",
                    snap.source, snap.sats_tracking, snap.sats_in_view
                )
            } else {
                format!("{} ({acc_txt})", snap.source)
            }
        } else if snap.sats_in_view > 0 {
            format!(
                "GNSS Searching ({}/{} sats tracked)",
                snap.sats_tracking, snap.sats_in_view
            )
        } else {
            "GNSS Searching…".to_string()
        }
    }

    fn apply_gps_snapshot(&self, snap: GpsSnapshot, silent: bool) {
        let status_str = Self::format_gnss_status(&snap);
        let (has_cell, moved_far, rebuild_create, gps_lbl_create, gps_lbl_dir) = {
            let mut inner = self.inner.borrow_mut();
            inner.gps_status = status_str.clone();
            let has_cell = inner.cell.is_some();
            let mut moved = false;
            let mut rebuild_c = false;
            if let Some(pt) = snap.point {
                let prev = inner.last_live_gps;
                moved = prev.is_none_or(|p| haversine_meters(p, pt) >= 3.0);
                if moved {
                    inner.last_live_gps = Some(pt);
                }
                if !has_cell {
                    let first_lock = inner.create_gps.is_none();
                    let reg_chg = inner
                        .create_gps
                        .map(|old| detect_region(old).country != detect_region(pt).country)
                        .unwrap_or(true);
                    inner.create_gps = Some(pt);
                    if first_lock || reg_chg || inner.recruit_pool.is_empty() {
                        inner.recruit_pool =
                            generate_initial_recruit_pool(pt, inner.recruit_seed);
                        inner.selected_recruit_indices = vec![0, 1, 2, 3];
                        rebuild_c = true;
                    }
                }
            }
            (
                has_cell,
                moved,
                rebuild_c,
                inner.create_gps_lbl.clone(),
                inner.dir_gps_lbl.clone(),
            )
        };

        if let Some(pt) = snap.point {
            if has_cell && (moved_far || !silent) {
                self.apply_new_gps(pt);
            } else if rebuild_create {
                self.refresh_create_ui();
            } else if !has_cell {
                let reg = detect_region(pt);
                gps_lbl_create.set_label(&format!(
                    "Anchor GPS: {:.5}, {:.5} · {}\nSector: {} · Drop: {} · Archetype: {}",
                    pt.lat,
                    pt.lon,
                    status_str,
                    reg.country,
                    reg.resource_name,
                    reg.operative_archetype
                ));
            }
            if !silent {
                self.show_toast(&format!("GPS fix: {:.5}, {:.5}", pt.lat, pt.lon));
            }
        } else {
            if !has_cell {
                let c_gps_opt = self.inner.borrow().create_gps;
                if let Some(c_gps) = c_gps_opt {
                    let reg = detect_region(c_gps);
                    gps_lbl_create.set_label(&format!(
                        "Anchor GPS: {:.5}, {:.5} · {}\nSector: {} · Drop: {} · Archetype: {}",
                        c_gps.lat,
                        c_gps.lon,
                        status_str,
                        reg.country,
                        reg.resource_name,
                        reg.operative_archetype
                    ));
                } else {
                    gps_lbl_create.set_label(&format!(
                        "Anchor GPS: Waiting for real GPS lock…\nStatus: {status_str}\nMove to your chosen location (clear sky/window) and acquire a GPS fix to initialize."
                    ));
                }
            } else {
                let cur = self.inner.borrow().cell.as_ref().unwrap().current_gps;
                gps_lbl_dir.set_label(&format!(
                    "Current GPS: {:.5}, {:.5} · {} · Start <={:.0}m",
                    cur.lat, cur.lon, status_str, MISSION_START_RADIUS_M
                ));
            }
            if !silent {
                self.show_toast(&status_str);
            }
        }
    }

    fn poll_gps_into_ui(&self, _for_creation: bool, quiet: bool) {
        let cached = {
            let inner = self.inner.borrow();
            inner.gps_shared.lock().ok().map(|g| g.clone())
        };
        if let Some(ref snap) = cached {
            if snap.point.is_some() {
                self.apply_gps_snapshot(snap.clone(), quiet);
                return;
            }
        }
        if !quiet {
            self.show_toast("Checking GNSS / GeoClue2 GPS…");
        }
        let s_done = self.clone();
        glib::spawn_future_local(async move {
            let snap = gio::spawn_blocking(poll_gps_snapshot)
                .await
                .unwrap_or_default();
            if s_done.inner.borrow().cleaned_up {
                return;
            }
            if let Ok(mut g) = s_done.inner.borrow().gps_shared.lock() {
                *g = snap.clone();
            }
            s_done.apply_gps_snapshot(snap, quiet);
        });
    }

    pub fn apply_new_gps(&self, pt: GeoPoint) {
        let mut toast_msg = None;
        {
            let mut inner = self.inner.borrow_mut();
            if let Some(ref mut cell) = inner.cell {
                cell.current_gps = pt;
                if let Some(reg_msg) = cell.record_current_region() {
                    toast_msg = Some(reg_msg);
                }
                if let Some(ref mut m) = cell.active_mission {
                    m.update_commander_gps(pt);
                }
                let _ = save_state(cell);
            } else {
                inner.create_gps = Some(pt);
            }
        }
        self.after_mission_action();
        if let Some(m) = toast_msg {
            self.show_toast(&m);
        }
    }

    fn after_mission_action(&self) {
        let (summary, added_fx) = {
            let mut inner = self.inner.borrow_mut();
            let mut fx_out = Vec::new();
            let summary = if let Some(ref mut cell) = inner.cell {
                cell.refresh_weekly_directives(now_unix_secs());
                let msg = if let Some(mut m) = cell.active_mission.take() {
                    fx_out = m.take_pending_fx();
                    let s = if m.outcome != MissionOutcome::Active && !m.outcome_recorded {
                        m.apply_mission_outcome(cell)
                    } else {
                        String::new()
                    };
                    cell.active_mission = Some(m);
                    s
                } else {
                    String::new()
                };
                let _ = save_state(cell);
                msg
            } else {
                String::new()
            };
            let had = !fx_out.is_empty();
            inner.active_fx.extend(fx_out);
            (summary, had)
        };
        if added_fx {
            self.start_fx_animation_if_needed();
        }
        if !summary.is_empty() {
            self.show_toast(&summary);
        }
        self.refresh_all_ui();
    }

    fn start_fx_animation_if_needed(&self) {
        let should_start = {
            let mut inner = self.inner.borrow_mut();
            if inner.fx_timer_active || inner.active_fx.is_empty() {
                false
            } else {
                inner.fx_timer_active = true;
                true
            }
        };
        if !should_start {
            return;
        }
        let st = self.clone();
        glib::timeout_add_local(Duration::from_millis(33), move || {
            let (keep_running, canvas) = {
                let mut inner = st.inner.borrow_mut();
                if inner.cleaned_up {
                    inner.fx_timer_active = false;
                    return glib::ControlFlow::Break;
                }
                for fx in &mut inner.active_fx {
                    fx.age_ms = fx.age_ms.saturating_add(33);
                }
                inner.active_fx.retain(|fx| fx.age_ms < fx.max_ms);
                let more = !inner.active_fx.is_empty();
                if !more {
                    inner.fx_timer_active = false;
                }
                (more, inner.canvas.clone())
            };
            canvas.queue_draw();
            if keep_running {
                glib::ControlFlow::Continue
            } else {
                glib::ControlFlow::Break
            }
        });
    }

    fn open_staging_for_directive(&self, directive_id: &str) {
        let check = {
            let mut inner = self.inner.borrow_mut();
            let now = now_unix_secs();
            let Some(ref cell) = inner.cell else {
                return;
            };
            match cell.can_start_directive(directive_id, now) {
                Ok(_) => {
                    let team_cap = cell.max_team_size.max(1);
                    let default_ops: Vec<String> = cell
                        .operatives
                        .iter()
                        .take(team_cap)
                        .map(|o| o.id.clone())
                        .collect();
                    inner.staging_directive_id = Some(directive_id.to_string());
                    inner.staging_op_ids = default_ops;
                    Ok(inner.mission_stack.clone())
                }
                Err(e) => Err(e),
            }
        };
        match check {
            Ok(stack) => {
                self.refresh_staging_ui();
                stack.set_visible_child_name("staging");
            }
            Err(e) => self.show_toast(&e),
        }
    }

    fn deploy_staged_mission(&self) {
        let res: Result<gtk4::Stack, String> = {
            let mut inner = self.inner.borrow_mut();
            let did = inner.staging_directive_id.clone();
            let selected = inner.staging_op_ids.clone();
            let mstack = inner.mission_stack.clone();
            let Some(directive_id) = did else {
                drop(inner);
                self.show_toast("Select a directive first");
                return;
            };
            if selected.is_empty() {
                drop(inner);
                self.show_toast("Select at least 1 operative");
                return;
            }
            let Some(ref mut cell) = inner.cell else {
                return;
            };
            let now = now_unix_secs();
            if let Err(e) = cell.can_start_directive(&directive_id, now) {
                drop(inner);
                self.show_toast(&e);
                return;
            }
            let Some(dir) = cell.directives.iter().find(|d| d.id == directive_id).cloned() else {
                drop(inner);
                self.show_toast("Directive missing");
                return;
            };
            let mission = TacticalMission::from_directive(&dir, &selected, cell);
            cell.active_mission = Some(mission);
            let _ = save_state(cell);
            Ok(mstack)
        };
        match res {
            Ok(mstack) => {
                self.refresh_all_ui();
                mstack.set_visible_child_name("tactical");
            }
            Err(e) => self.show_toast(&e),
        }
    }

    fn prompt_abandon_cell(&self) {
        let window = self.inner.borrow().window.clone();
        let dlg = adw::AlertDialog::builder()
            .heading("Abandon Ironman Cell?")
            .body("This permanently deletes your single save file, Home Base, Outposts, and Operatives so you can start a new cell.")
            .build();
        dlg.add_response("cancel", "Cancel");
        dlg.add_response("abandon", "Abandon Cell");
        dlg.set_response_appearance("abandon", adw::ResponseAppearance::Destructive);
        dlg.set_default_response(Some("cancel"));
        dlg.set_close_response("cancel");

        let s = self.clone();
        dlg.connect_response(None, move |_, resp| {
            if resp == "abandon" {
                s.perform_abandon_cell();
            }
        });
        dlg.present(Some(&window));
    }

    fn perform_abandon_cell(&self) {
        let root_stack = {
            let mut inner = self.inner.borrow_mut();
            let _ = delete_save();
            inner.cell = None;
            inner.staging_directive_id = None;
            inner.staging_op_ids.clear();
            inner.create_gps = None;
            inner.last_live_gps = None;
            inner.recruit_seed = inner.recruit_seed.wrapping_add(1);
            inner.recruit_pool.clear();
            inner.selected_recruit_indices.clear();
            inner.root_stack.clone()
        };
        root_stack.set_visible_child_name("title");
        self.refresh_all_ui();
        self.show_toast("Cell abandoned — initialize a new cell whenever ready");
    }

    fn refresh_all_ui(&self) {
        self.refresh_title_ui();
        self.refresh_create_ui();
        self.refresh_directives_ui();
        self.refresh_staging_ui();
        self.refresh_game_tabs_ui();
    }

    fn refresh_title_ui(&self) {
        let (summary_lbl, primary_btn, cell_opt) = {
            let inner = self.inner.borrow();
            (
                inner.title_summary_lbl.clone(),
                inner.title_primary_btn.clone(),
                inner.cell.clone(),
            )
        };
        if let Some(cell) = cell_opt {
            let hb_txt = cell
                .home_base
                .map(|h| format!("{:.4}, {:.4}", h.lat, h.lon))
                .unwrap_or_else(|| "Unanchored".to_string());
            let active_txt = if let Some(ref m) = cell.active_mission {
                format!("\nACTIVE OP IN PROGRESS: {} ({})", m.codename, m.kind.label())
            } else {
                let avail = cell
                    .directives
                    .iter()
                    .filter(|d| d.status == DirectiveStatus::Available)
                    .count();
                format!("\nOpen Pine Point Directives: {avail}")
            };
            summary_lbl.set_label(&format!(
                "Cell: {}\nHome Base: {} · Outposts: {}\nOperatives: {} · Won {} · Escaped {} · Failed {}{}",
                cell.cell_name,
                hb_txt,
                cell.outposts.len(),
                cell.operatives.len(),
                cell.missions_won,
                cell.missions_escaped,
                cell.missions_failed,
                active_txt
            ));
            primary_btn.set_label("Continue Cell");
        } else {
            summary_lbl.set_label(
                "No active Resistance Cell found.\nTravel to your chosen Home Base coordinates, name your cell, and recruit 4 founding operatives to begin receiving directives from Pine Point.",
            );
            primary_btn.set_label("Start New Cell");
        }
    }

    fn refresh_create_ui(&self) {
        let (gps_opt, gps_st, pool, selected, gps_lbl, hdr, lb, reroll_btn, confirm_btn) = {
            let mut inner = self.inner.borrow_mut();
            inner.updating_ui = true;
            (
                inner.create_gps,
                inner.gps_status.clone(),
                inner.recruit_pool.clone(),
                inner.selected_recruit_indices.clone(),
                inner.create_gps_lbl.clone(),
                inner.create_recruits_hdr.clone(),
                inner.create_listbox.clone(),
                inner.create_reroll_btn.clone(),
                inner.create_confirm_btn.clone(),
            )
        };

        while let Some(c) = lb.first_child() {
            lb.remove(&c);
        }

        let Some(gps) = gps_opt else {
            gps_lbl.set_label(&format!(
                "Anchor GPS: Waiting for real GPS lock…\nStatus: {gps_st}\nMove to your chosen location (clear sky/window) and acquire a GPS fix to initialize."
            ));
            hdr.set_label("Founding Operatives (Requires GPS Lock)");
            reroll_btn.set_sensitive(false);
            confirm_btn.set_sensitive(false);
            confirm_btn.set_label("Waiting for GPS Lock…");
            let wait_row = adw::ActionRow::builder()
                .use_markup(false)
                .title("Waiting for real GPS coordinates…")
                .subtitle("Regional recruits unlock once GNSS acquires a fix.")
                .build();
            lb.append(&wait_row);
            self.inner.borrow_mut().updating_ui = false;
            return;
        };

        let reg = detect_region(gps);
        gps_lbl.set_label(&format!(
            "Anchor GPS: {:.5}, {:.5} · {}\nSector: {} · Drop: {} · Archetype: {}",
            gps.lat, gps.lon, gps_st, reg.country, reg.resource_name, reg.operative_archetype
        ));
        hdr.set_label(&format!(
            "Founding Operatives ({} / {})",
            selected.len(),
            INITIAL_TEAM_SIZE
        ));
        reroll_btn.set_sensitive(true);
        confirm_btn.set_sensitive(true);
        confirm_btn.set_label("Initialize Home Base Here");
        for (idx, op) in pool.iter().enumerate() {
            let chk = gtk4::CheckButton::new();
            chk.set_active(selected.contains(&idx));
            let s_chk = self.clone();
            chk.connect_toggled(move |btn| {
                let mut skip = false;
                {
                    let inner = s_chk.inner.borrow();
                    if inner.updating_ui {
                        skip = true;
                    }
                }
                if skip {
                    return;
                }
                let active = btn.is_active();
                let mut rejected = false;
                {
                    let mut inner = s_chk.inner.borrow_mut();
                    if active {
                        if !inner.selected_recruit_indices.contains(&idx) {
                            if inner.selected_recruit_indices.len() >= INITIAL_TEAM_SIZE {
                                rejected = true;
                            } else {
                                inner.selected_recruit_indices.push(idx);
                            }
                        }
                    } else {
                        inner.selected_recruit_indices.retain(|&x| x != idx);
                    }
                    inner.create_recruits_hdr.set_label(&format!(
                        "Founding Operatives ({} / {})",
                        inner.selected_recruit_indices.len(),
                        INITIAL_TEAM_SIZE
                    ));
                }
                if rejected {
                    {
                        let mut inner = s_chk.inner.borrow_mut();
                        inner.updating_ui = true;
                        btn.set_active(false);
                        inner.updating_ui = false;
                    }
                    s_chk.show_toast("Founding squad capped at 4 operatives");
                }
            });

            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title(glib::markup_escape_text(&format!(
                    "{} ({})",
                    op.name,
                    op.class.label()
                )))
                .subtitle(glib::markup_escape_text(&format!(
                    "HP {} · Aim {}% · Mob {} · {}",
                    op.max_hp, op.aim, op.mobility, op.origin_country
                )))
                .build();
            row.add_prefix(&chk);
            row.set_activatable_widget(Some(&chk));
            lb.append(&row);
        }

        self.inner.borrow_mut().updating_ui = false;
    }

    fn refresh_directives_ui(&self) {
        let (gps_lbl, refresh_lbl, radar_canvas, dir_box, cell_opt, gps_st) = {
            let inner = self.inner.borrow();
            (
                inner.dir_gps_lbl.clone(),
                inner.dir_refresh_lbl.clone(),
                inner.radar_canvas.clone(),
                inner.directives_box.clone(),
                inner.cell.clone(),
                inner.gps_status.clone(),
            )
        };
        while let Some(c) = dir_box.first_child() {
            dir_box.remove(&c);
        }
        let Some(mut cell) = cell_opt else {
            return;
        };
        let now = now_unix_secs();
        if cell.refresh_weekly_directives(now) {
            let mut inner = self.inner.borrow_mut();
            inner.cell = Some(cell.clone());
            let _ = save_state(&cell);
        }

        gps_lbl.set_label(&format!(
            "Current GPS: {:.5}, {:.5} · {} · Start <={:.0}m",
            cell.current_gps.lat, cell.current_gps.lon, gps_st, MISSION_START_RADIUS_M
        ));
        let rem_week = cell.weekly_refresh_epoch.saturating_sub(now);
        let story_txt = if cell.story_act <= 5 {
            format!("Story Act {}/5", cell.story_act)
        } else {
            "Campaign Complete".to_string()
        };
        refresh_lbl.set_label(&format!(
            "{} · Refresh {} · Outposts: {}",
            story_txt,
            format_countdown(rem_week),
            cell.outposts.len()
        ));

        for dir in &cell.directives {
            let card = self.build_directive_card(dir, cell.current_gps, now);
            dir_box.append(&card);
        }
        radar_canvas.queue_draw();
    }

    fn draw_sector_radar(&self, cr: &cairo::Context, width: f64, height: f64) {
        cr.set_source_rgb(0.035, 0.062, 0.115);
        let _ = cr.paint();

        let cell_opt = self.inner.borrow().cell.clone();
        let Some(cell) = cell_opt else {
            return;
        };
        let anchor = cell.home_base.unwrap_or(cell.current_gps);
        let cx = width * 0.5;
        let cy = height * 0.5;
        let radius = (width.min(height) * 0.44).max(12.0);
        let max_range_m = 11_000.0;

        // Range rings (5 km, 10 km)
        cr.set_line_width(1.0);
        cr.set_source_rgba(0.22, 0.74, 0.97, 0.22);
        cr.arc(cx, cy, radius, 0.0, std::f64::consts::TAU);
        let _ = cr.stroke();
        cr.set_source_rgba(0.22, 0.74, 0.97, 0.12);
        cr.arc(cx, cy, radius * 0.5, 0.0, std::f64::consts::TAU);
        let _ = cr.stroke();
        cr.move_to(cx - radius, cy);
        cr.line_to(cx + radius, cy);
        cr.move_to(cx, cy - radius);
        cr.line_to(cx, cy + radius);
        let _ = cr.stroke();

        let project = |pt: GeoPoint| -> (f64, f64) {
            let (dx, dy) = local_offset_meters(anchor, pt);
            let sx = cx + (dx / max_range_m).clamp(-1.08, 1.08) * radius;
            let sy = cy - (dy / max_range_m).clamp(-1.08, 1.08) * radius;
            (sx, sy)
        };

        // Home Base diamond
        if let Some(hb) = cell.home_base {
            let (hx, hy) = project(hb);
            cr.set_source_rgba(0.98, 0.80, 0.08, 0.95);
            cr.move_to(hx, hy - 5.0);
            cr.line_to(hx + 5.0, hy);
            cr.line_to(hx, hy + 5.0);
            cr.line_to(hx - 5.0, hy);
            cr.close_path();
            let _ = cr.fill();
        }

        // Outposts
        for op in &cell.outposts {
            let (ox, oy) = project(op.location);
            cr.set_source_rgba(0.22, 0.74, 0.97, 0.9);
            cr.move_to(ox, oy - 4.5);
            cr.line_to(ox + 4.0, oy + 3.5);
            cr.line_to(ox - 4.0, oy + 3.5);
            cr.close_path();
            let _ = cr.fill();
        }

        // Directives
        for d in &cell.directives {
            if d.status != DirectiveStatus::Available {
                continue;
            }
            let (px, py) = project(d.start_gps);
            if d.is_story {
                cr.set_source_rgba(0.98, 0.80, 0.08, 1.0);
                cr.arc(px, py, 4.8, 0.0, std::f64::consts::TAU);
                let _ = cr.fill();
            } else if d.is_long_range {
                cr.set_source_rgba(0.96, 0.25, 0.52, 0.92);
                cr.arc(px, py, 3.4, 0.0, std::f64::consts::TAU);
                let _ = cr.fill();
            } else {
                cr.set_source_rgba(0.35, 0.85, 0.98, 0.88);
                cr.arc(px, py, 3.2, 0.0, std::f64::consts::TAU);
                let _ = cr.fill();
            }
        }

        // Live Commander crosshair
        let (ux, uy) = project(cell.current_gps);
        cr.set_source_rgba(0.06, 0.86, 0.55, 1.0);
        cr.set_line_width(1.6);
        cr.arc(ux, uy, 4.5, 0.0, std::f64::consts::TAU);
        let _ = cr.stroke();
        cr.arc(ux, uy, 2.0, 0.0, std::f64::consts::TAU);
        let _ = cr.fill();

        cr.set_font_size(9.5);
        cr.set_source_rgba(0.75, 0.84, 0.96, 0.85);
        cr.move_to(8.0, 14.0);
        let _ = cr.show_text("SECTOR RADAR (10km)");
        cr.move_to(width - 76.0, 14.0);
        let _ = cr.show_text("★Story ●Op +You");
    }

    fn build_directive_card(
        &self,
        dir: &PinePointDirective,
        cur_gps: GeoPoint,
        now: u64,
    ) -> gtk4::Box {
        let card = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
        card.add_css_class("tc-card");

        let top = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let name_lbl = gtk4::Label::new(Some(&format!(
            "{} · {}",
            dir.codename,
            dir.kind.label()
        )));
        name_lbl.set_hexpand(true);
        name_lbl.set_xalign(0.0);
        name_lbl.set_ellipsize(pango::EllipsizeMode::End);
        name_lbl.add_css_class("heading");
        top.append(&name_lbl);

        let badge = gtk4::Label::new(Some(&if dir.status != DirectiveStatus::Available {
            dir.status.label().to_string()
        } else if dir.is_story {
            format!("STORY · ACT {}", dir.story_act)
        } else if dir.is_long_range {
            "LONG-RANGE".to_string()
        } else {
            "LOCAL".to_string()
        }));
        badge.add_css_class("tc-pill");
        match dir.status {
            DirectiveStatus::Completed => badge.add_css_class("tc-pill-ok"),
            DirectiveStatus::Failed | DirectiveStatus::Expired => {
                badge.add_css_class("tc-pill-danger")
            }
            DirectiveStatus::Escaped => badge.add_css_class("tc-pill-warn"),
            DirectiveStatus::Available => {
                if dir.is_story || dir.is_long_range {
                    badge.add_css_class("tc-pill-warn");
                } else {
                    badge.add_css_class("pp-pill-info");
                }
            }
        }
        top.append(&badge);
        card.append(&top);

        if dir.is_story && !dir.transmission.is_empty() {
            let tx_lbl = gtk4::Label::new(Some(&dir.transmission));
            tx_lbl.set_xalign(0.0);
            tx_lbl.set_wrap(true);
            tx_lbl.set_wrap_mode(pango::WrapMode::WordChar);
            tx_lbl.add_css_class("heading");
            card.append(&tx_lbl);
        }

        let dist_m = haversine_meters(cur_gps, dir.start_gps);
        let bearing = bearing_cardinal(cur_gps, dir.start_gps);
        let rem_secs = dir.deadline_epoch.saturating_sub(now);
        let loc_lbl = gtk4::Label::new(Some(&format!(
            "Start: {:.4}, {:.4} ({} {}) · Near {} ({:.1} km)\nDeadline: {}",
            dir.start_gps.lat,
            dir.start_gps.lon,
            format_distance(dist_m),
            bearing,
            dir.anchor_name,
            dir.distance_from_anchor_km,
            format_countdown(rem_secs)
        )));
        loc_lbl.set_xalign(0.0);
        loc_lbl.set_wrap(true);
        loc_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        loc_lbl.add_css_class("tc-log");
        card.append(&loc_lbl);

        let brief_lbl = gtk4::Label::new(Some(&dir.brief));
        brief_lbl.set_xalign(0.0);
        brief_lbl.set_wrap(true);
        brief_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        brief_lbl.add_css_class("dim-label");
        card.append(&brief_lbl);

        let rew_lbl = gtk4::Label::new(Some(&format!(
            "Rewards: +{} Salv · +{} Alloy · +{} Tech · +{} Intel · +{} RegSpec",
            dir.rewards.salvage,
            dir.rewards.alloys,
            dir.rewards.electronics,
            dir.rewards.intel,
            dir.rewards.regional_spec
        )));
        rew_lbl.set_xalign(0.0);
        rew_lbl.set_wrap(true);
        rew_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        rew_lbl.add_css_class("tc-log");
        card.append(&rew_lbl);

        let btn = if dir.status != DirectiveStatus::Available || rem_secs == 0 {
            let b = gtk4::Button::with_label(dir.status.label());
            b.set_sensitive(false);
            b
        } else if dist_m <= MISSION_START_RADIUS_M {
            let b = gtk4::Button::with_label("Accept & Select Squad");
            b.add_css_class("suggested-action");
            let did = dir.id.clone();
            let s = self.clone();
            b.connect_clicked(move |_| {
                s.open_staging_for_directive(&did);
            });
            b
        } else {
            let b = gtk4::Button::with_label(&format!(
                "Go to Start (<={:.0}m · {} {})",
                MISSION_START_RADIUS_M,
                format_distance(dist_m),
                bearing
            ));
            b.set_sensitive(false);
            b
        };
        card.append(&btn);
        card
    }

    fn refresh_staging_ui(&self) {
        let (title_lbl, brief_lbl, team_hdr, lb, did_opt, selected_ids, cell_opt) = {
            let mut inner = self.inner.borrow_mut();
            inner.updating_ui = true;
            (
                inner.stage_title_lbl.clone(),
                inner.stage_brief_lbl.clone(),
                inner.stage_team_hdr.clone(),
                inner.stage_listbox.clone(),
                inner.staging_directive_id.clone(),
                inner.staging_op_ids.clone(),
                inner.cell.clone(),
            )
        };
        while let Some(c) = lb.first_child() {
            lb.remove(&c);
        }
        let (Some(cell), Some(did)) = (cell_opt, did_opt) else {
            self.inner.borrow_mut().updating_ui = false;
            return;
        };
        let Some(dir) = cell.directives.iter().find(|d| d.id == did) else {
            self.inner.borrow_mut().updating_ui = false;
            return;
        };

        title_lbl.set_label(&format!("{} · {}", dir.codename, dir.kind.label()));
        brief_lbl.set_label(&format!(
            "{}\nStart: {:.5}, {:.5}\nRewards: +{} Salv · +{} Alloy · +{} Tech · +{} Intel",
            dir.brief,
            dir.start_gps.lat,
            dir.start_gps.lon,
            dir.rewards.salvage,
            dir.rewards.alloys,
            dir.rewards.electronics,
            dir.rewards.intel
        ));
        let cap = cell.max_team_size.max(1);
        team_hdr.set_label(&format!(
            "Select Strike Team ({} / {})",
            selected_ids.len(),
            cap
        ));

        for op in &cell.operatives {
            let chk = gtk4::CheckButton::new();
            chk.set_active(selected_ids.iter().any(|id| id == &op.id));
            let op_id = op.id.clone();
            let s_chk = self.clone();
            chk.connect_toggled(move |btn| {
                let skip = s_chk.inner.borrow().updating_ui;
                if skip {
                    return;
                }
                let active = btn.is_active();
                let mut rejected = false;
                {
                    let mut inner = s_chk.inner.borrow_mut();
                    let team_cap = inner
                        .cell
                        .as_ref()
                        .map(|c| c.max_team_size.max(1))
                        .unwrap_or(INITIAL_TEAM_SIZE);
                    if active {
                        if !inner.staging_op_ids.iter().any(|x| x == &op_id) {
                            if inner.staging_op_ids.len() >= team_cap {
                                rejected = true;
                            } else {
                                inner.staging_op_ids.push(op_id.clone());
                            }
                        }
                    } else {
                        inner.staging_op_ids.retain(|x| x != &op_id);
                    }
                    inner.stage_team_hdr.set_label(&format!(
                        "Select Strike Team ({} / {})",
                        inner.staging_op_ids.len(),
                        team_cap
                    ));
                }
                if rejected {
                    {
                        let mut inner = s_chk.inner.borrow_mut();
                        inner.updating_ui = true;
                        btn.set_active(false);
                        inner.updating_ui = false;
                    }
                    s_chk.show_toast("Max team size is 4 operatives");
                }
            });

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
            row.add_prefix(&chk);
            row.set_activatable_widget(Some(&chk));
            lb.append(&row);
        }

        self.inner.borrow_mut().updating_ui = false;
    }

    fn refresh_game_tabs_ui(&self) {
        let (
            canvas,
            banner_lbl,
            cmd_pill,
            log_lbl,
            gps_lbl,
            blast_btn,
            heal_btn,
            finish_op_btn,
            region_lbl,
            home_lbl,
            outposts_hdr,
            outposts_lb,
            res_lbl,
            inv_lbl,
            squad_hdr_lbl,
            squad_lb,
            sync_gps_lbl,
            cell_opt,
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
                inner.finish_op_btn.clone(),
                inner.region_lbl.clone(),
                inner.home_lbl.clone(),
                inner.outposts_hdr.clone(),
                inner.outposts_listbox.clone(),
                inner.res_lbl.clone(),
                inner.inv_lbl.clone(),
                inner.squad_hdr_lbl.clone(),
                inner.squad_listbox.clone(),
                inner.sync_gps_lbl.clone(),
                inner.cell.clone(),
            )
        };

        let Some(cell) = cell_opt else {
            return;
        };

        // Tactical HUD
        if let Some(ref m) = cell.active_mission {
            let in_r = m
                .operatives
                .iter()
                .filter(|o| o.alive && m.unit_in_command_range(o))
                .count();
            let alive_o = m.operatives.iter().filter(|o| o.alive).count();
            banner_lbl.set_label(&format!(
                "T{} · {} · {}/{} Radio · {}",
                m.turn,
                m.codename,
                in_r,
                alive_o,
                m.cover_source.label()
            ));
            log_lbl.set_label(&m.last_log);
            gps_lbl.set_label(&format!("{:.0}mE, {:.0}mN", m.commander_pos_m.0, m.commander_pos_m.1));
            blast_btn.set_label(&format!("Blast({})", m.explosives_left));
            heal_btn.set_label(&format!("Heal({})", m.medkits_left));
            finish_op_btn.set_visible(m.outcome != MissionOutcome::Active);

            cmd_pill.remove_css_class("tc-pill-ok");
            cmd_pill.remove_css_class("tc-pill-warn");
            cmd_pill.remove_css_class("tc-pill-danger");
            match m.outcome {
                MissionOutcome::Active => {
                    if in_r < alive_o {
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
        } else {
            banner_lbl.set_label("No Active Operation");
            finish_op_btn.set_visible(false);
        }

        // Base & Outposts
        let reg = detect_region(cell.current_gps);
        region_lbl.set_label(&format!(
            "Sector: {} ({:.4}, {:.4})\nLocal Drop: {} · Recruit: {}",
            reg.country,
            cell.current_gps.lat,
            cell.current_gps.lon,
            reg.resource_name,
            reg.operative_archetype
        ));
        if let Some(h) = cell.home_base {
            home_lbl.set_label(&format!(
                "{} HQ: {:.4}, {:.4}\nWon {} · Escaped {} · Failed {} · Regions {}",
                cell.cell_name,
                h.lat,
                h.lon,
                cell.missions_won,
                cell.missions_escaped,
                cell.missions_failed,
                cell.discovered_regions.len()
            ));
        }
        outposts_hdr.set_label(&format!("Outposts ({})", cell.outposts.len()));
        while let Some(c) = outposts_lb.first_child() {
            outposts_lb.remove(&c);
        }
        if cell.outposts.is_empty() {
            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title("No outposts established yet")
                .subtitle("Move >= 500m from HQ and tap Add Here")
                .build();
            outposts_lb.append(&row);
        } else {
            for op in &cell.outposts {
                let d_m = haversine_meters(cell.current_gps, op.location);
                let dir = bearing_cardinal(cell.current_gps, op.location);
                let row = adw::ActionRow::builder()
                    .use_markup(false)
                    .title(glib::markup_escape_text(&format!(
                        "{} ({})",
                        op.name, op.country
                    )))
                    .subtitle(glib::markup_escape_text(&format!(
                        "{:.4}, {:.4} · {} {}",
                        op.location.lat,
                        op.location.lon,
                        format_distance(d_m),
                        dir
                    )))
                    .build();
                outposts_lb.append(&row);
            }
        }

        res_lbl.set_label(&format!(
            "Salvage: {} · Alloys: {} · Tech: {} · Intel: {} · RegSpec: {}",
            cell.resources.salvage,
            cell.resources.alloys,
            cell.resources.electronics,
            cell.resources.intel,
            cell.resources.regional_spec
        ));
        inv_lbl.set_label(&format!(
            "Gear: {} Explosives · {} Medkits · {} Signal Boosters ({}m Radio)",
            cell.inventory.explosives,
            cell.inventory.medkits,
            cell.inventory.signal_boosters,
            90 + cell.inventory.signal_boosters * 25
        ));
        sync_gps_lbl.set_label(&format!(
            "Current GPS: {:.5}, {:.5}\nProximity Rule: Allies must be <= 150m",
            cell.current_gps.lat, cell.current_gps.lon
        ));

        // Squad tab
        squad_hdr_lbl.set_label(&format!(
            "Squad Deployment Cap: {} · Roster: {}/8",
            cell.max_team_size,
            cell.operatives.len()
        ));
        while let Some(c) = squad_lb.first_child() {
            squad_lb.remove(&c);
        }
        for op in &cell.operatives {
            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title(glib::markup_escape_text(&format!(
                    "{} ({} · {})",
                    op.name,
                    op.rank_title(),
                    op.class.label()
                )))
                .subtitle(glib::markup_escape_text(&format!(
                    "HP {}/{} · Aim {}% · {} · {}",
                    op.hp,
                    op.max_hp,
                    op.aim,
                    op.class.perk_short(),
                    op.origin_country
                )))
                .build();
            squad_lb.append(&row);
        }

        canvas.queue_draw();
    }

    fn draw_tactical_map(&self, cr: &cairo::Context, width: f64, height: f64) {
        cr.set_source_rgb(0.043, 0.075, 0.133);
        let _ = cr.paint();

        if let Some((pt, cov)) = PENDING_OSM_COVER.lock().ok().and_then(|mut g| g.take()) {
            let mut inner = self.inner.borrow_mut();
            if let Some(ref mut cell) = inner.cell {
                if let Some(ref mut m) = cell.active_mission {
                    if (m.origin.lat - pt.lat).abs() < 1e-6
                        && (m.origin.lon - pt.lon).abs() < 1e-6
                        && m.apply_osm_cover(cov)
                    {
                        let _ = save_state(cell);
                    }
                }
            }
        }

        let (snap, fx_list) = {
            let inner = self.inner.borrow();
            let s = inner.cell.as_ref().and_then(|c| {
                c.active_mission.as_ref().map(|m| {
                    let hit_badges: Vec<(usize, i32, bool)> = m
                        .operatives
                        .get(m.selected_op)
                        .filter(|op| op.alive && op.ap > 0)
                        .map(|op| {
                            m.enemies
                                .iter()
                                .enumerate()
                                .filter(|(_, e)| e.alive)
                                .map(|(idx, e)| {
                                    (idx, m.compute_hit_chance(op, e.x, e.y), m.is_flanked(e.x, e.y))
                                })
                                .collect()
                        })
                        .unwrap_or_default();
                    (
                        m.origin,
                        m.turn,
                        m.cover_source,
                        m.commander_pos_m,
                        m.command_range_m,
                        m.cover,
                        m.operatives.clone(),
                        m.enemies.clone(),
                        m.objective_pos,
                        m.selected_op,
                        m.vip_escorted,
                        m.reachable_tiles_for_selected(),
                        m.commander_threat_enemies(),
                        hit_badges,
                    )
                })
            });
            (s, inner.active_fx.clone())
        };
        let Some((
            origin,
            turn,
            cover_src,
            cpos_m,
            cmd_range_m,
            cover,
            ops,
            enemies,
            obj_pos,
            sel_op,
            vip_escorted,
            reachable,
            threats,
            hit_badges,
        )) = snap
        else {
            return;
        };
        if turn == 1 && cover_src == CoverSource::Procedural {
            let inflight = self.inner.borrow().inflight_cover.clone();
            fetch_sector_cover_async(origin, inflight, move |grid| {
                if let Ok(mut slot) = PENDING_OSM_COVER.lock() {
                    *slot = Some((origin, grid));
                }
                schedule_canvas_redraw();
            });
        }

        let (ctx_x, ctx_y, px_in, py_in) =
            crate::geo::lat_lon_to_osm_tile(origin.lat, origin.lon, OSM_ZOOM);
        let m_per_px =
            (156_543.03392 * origin.lat.to_radians().cos()) / f64::from(1u32 << OSM_ZOOM);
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

        // Reachable movement highlights for selected operative
        for &(rx, ry) in &reachable {
            cr.set_source_rgba(0.22, 0.74, 0.97, 0.12);
            cr.rectangle(rx as f64 * cell_w + 1.5, ry as f64 * cell_h + 1.5, cell_w - 3.0, cell_h - 3.0);
            let _ = cr.fill();
        }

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

        let cmd_sx = ((cpos_m.0 + ENGAGEMENT_HALF_M) / (ENGAGEMENT_HALF_M * 2.0)) * width;
        let cmd_sy = ((ENGAGEMENT_HALF_M - cpos_m.1) / (ENGAGEMENT_HALF_M * 2.0)) * height;

        // Crimson Commander threat sightlines
        for &ti in &threats {
            if let Some(en) = enemies.get(ti) {
                let ex = (en.x as f64 + 0.5) * cell_w;
                let ey = (en.y as f64 + 0.5) * cell_h;
                cr.set_source_rgba(0.96, 0.25, 0.32, 0.55);
                cr.set_line_width(1.3);
                cr.set_dash(&[4.0, 4.0], 0.0);
                cr.move_to(ex, ey);
                cr.line_to(cmd_sx, cmd_sy);
                let _ = cr.stroke();
                cr.set_dash(&[], 0.0);
            }
        }

        for (ei, en) in enemies.iter().enumerate() {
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

            // Enemy HP bar
            let frac = (f64::from(en.hp) / f64::from(en.max_hp.max(1))).clamp(0.0, 1.0);
            let bw = cell_w * 0.72;
            let bx = cx - bw * 0.5;
            let by = cy + cell_h * 0.34;
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.7);
            cr.rectangle(bx, by, bw, 3.0);
            let _ = cr.fill();
            cr.set_source_rgba(0.96, 0.28, 0.32, 0.95);
            cr.rectangle(bx, by, bw * frac, 3.0);
            let _ = cr.fill();

            // Hit-% badge when selected operative can shoot
            if let Some((_, pct, flanked)) = hit_badges.iter().find(|(id, _, _)| *id == ei) {
                let tag = if *flanked {
                    format!("FLK {pct}%")
                } else {
                    format!("{pct}%")
                };
                cr.set_font_size(8.5);
                cr.set_source_rgba(if *flanked { 0.98 } else { 0.95 }, 0.85, 0.22, 0.96);
                cr.move_to(cx - cell_w * 0.44, cy - cell_h * 0.36);
                let _ = cr.show_text(&tag);
            }
        }

        for (i, op) in ops.iter().enumerate() {
            if !op.alive {
                continue;
            }
            let cx = (op.x as f64 + 0.5) * cell_w;
            let cy = (op.y as f64 + 0.5) * cell_h;
            if op.overwatch {
                cr.set_source_rgba(0.38, 0.85, 0.98, 0.9);
                cr.set_line_width(1.6);
                cr.arc(cx, cy, cell_w.min(cell_h) * 0.38, 0.0, std::f64::consts::TAU);
                let _ = cr.stroke();
            }
            if i == sel_op {
                cr.set_source_rgba(0.98, 0.85, 0.20, 0.95);
                cr.set_line_width(2.2);
                cr.arc(cx, cy, cell_w.min(cell_h) * 0.44, 0.0, std::f64::consts::TAU);
                let _ = cr.stroke();
            }
            cr.set_source_rgba(0.06, 0.72, 0.51, 0.96);
            cr.arc(cx, cy, cell_w.min(cell_h) * 0.30, 0.0, std::f64::consts::TAU);
            let _ = cr.fill();

            // Class initial & HP pip bar
            let init = match op.class {
                crate::state::OperativeClass::Ranger => "R",
                crate::state::OperativeClass::Sniper => "S",
                crate::state::OperativeClass::Demolitions => "D",
                crate::state::OperativeClass::Medic => "M",
            };
            cr.set_font_size(8.5);
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.95);
            cr.move_to(cx - 3.0, cy + 3.0);
            let _ = cr.show_text(init);

            let frac = (f64::from(op.hp) / f64::from(op.max_hp.max(1))).clamp(0.0, 1.0);
            let bw = cell_w * 0.72;
            let bx = cx - bw * 0.5;
            let by = cy + cell_h * 0.34;
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.7);
            cr.rectangle(bx, by, bw, 3.0);
            let _ = cr.fill();
            cr.set_source_rgba(0.18, 0.86, 0.55, 0.95);
            cr.rectangle(bx, by, bw * frac, 3.0);
            let _ = cr.fill();
        }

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

        // Combat VFX overlay pass
        for fx in &fx_list {
            let p = (f64::from(fx.age_ms) / f64::from(fx.max_ms.max(1))).clamp(0.0, 1.0);
            let alpha = 1.0 - p;
            match &fx.kind {
                CombatFxKind::Tracer {
                    from,
                    to,
                    hit,
                    is_enemy,
                } => {
                    if *is_enemy {
                        cr.set_source_rgba(0.98, 0.30, 0.30, alpha);
                    } else if *hit {
                        cr.set_source_rgba(0.28, 0.92, 0.98, alpha);
                    } else {
                        cr.set_source_rgba(0.98, 0.85, 0.30, alpha * 0.75);
                    }
                    cr.set_line_width(2.6);
                    cr.move_to(from.0 * cell_w, from.1 * cell_h);
                    cr.line_to(to.0 * cell_w, to.1 * cell_h);
                    let _ = cr.stroke();
                }
                CombatFxKind::Blast { gx, gy } => {
                    let bx = (*gx as f64 + 0.5) * cell_w;
                    let by = (*gy as f64 + 0.5) * cell_h;
                    cr.set_source_rgba(0.98, 0.58, 0.14, alpha);
                    cr.set_line_width(3.0);
                    cr.arc(bx, by, cell_w * (0.4 + p * 1.4), 0.0, std::f64::consts::TAU);
                    let _ = cr.stroke();
                }
                CombatFxKind::Heal { gx, gy } => {
                    let hx = (*gx as f64 + 0.5) * cell_w;
                    let hy = (*gy as f64 + 0.5) * cell_h;
                    cr.set_source_rgba(0.20, 0.92, 0.56, alpha);
                    cr.set_line_width(2.5);
                    cr.arc(hx, hy, cell_w * (0.3 + p * 0.9), 0.0, std::f64::consts::TAU);
                    let _ = cr.stroke();
                }
                CombatFxKind::FloatingText {
                    gx,
                    gy,
                    text,
                    is_good,
                } => {
                    let tx = (*gx as f64 + 0.2) * cell_w;
                    let ty = (*gy as f64 + 0.3) * cell_h - p * 16.0;
                    cr.set_font_size(11.0);
                    if *is_good {
                        cr.set_source_rgba(0.98, 0.85, 0.25, alpha);
                    } else {
                        cr.set_source_rgba(0.98, 0.38, 0.38, alpha);
                    }
                    cr.move_to(tx, ty);
                    let _ = cr.show_text(text);
                }
            }
        }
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

    /// Headless Phoc smoke test verifying Title -> Base Creation -> Outpost ->
    /// Pine Point Directives GPS gate -> Squad Staging -> Ironman Tactical Save ->
    /// Abandon Cell, plus <= 360px layout width across all views.
    pub fn start_smoke_test(&self, app: &adw::Application) {
        let (win, root_stack, view_stack, mission_stack) = {
            let inner = self.inner.borrow();
            (
                inner.window.clone(),
                inner.root_stack.clone(),
                inner.view_stack.clone(),
                inner.mission_stack.clone(),
            )
        };
        let mut max_w = 0;

        // 1. Title screen (no cell yet)
        assert_eq!(root_stack.visible_child_name().as_deref(), Some("title"));
        let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        max_w = max_w.max(mw);
        assert!(mw <= 360, "Title screen width {mw} > 360px");

        // 2. Enter Base Creation screen and verify hard GPS lock gate before creation
        self.handle_title_primary();
        assert_eq!(root_stack.visible_child_name().as_deref(), Some("create"));
        {
            let inner = self.inner.borrow();
            assert!(inner.create_gps.is_none(), "Create must start with no default coords");
            assert!(!inner.create_confirm_btn.is_sensitive(), "Create button must be locked without GPS");
        }
        let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        max_w = max_w.max(mw);
        assert!(mw <= 360, "Create screen width {mw} > 360px");

        self.inner.borrow().create_name_entry.set_text("SmokeCell-01");
        self.confirm_create_cell();
        assert!(self.inner.borrow().cell.is_none(), "Hard GPS lock gate must reject creation without fix");

        // Supply a live GPS fix and verify base creation unlocks cleanly
        self.apply_gps_snapshot(
            GpsSnapshot {
                point: Some(GeoPoint {
                    lat: 51.5922,
                    lon: -1.4268,
                }),
                accuracy_m: Some(5.0),
                source: "Smoke GNSS".to_string(),
                sats_tracking: 6,
                sats_in_view: 12,
                fallback_desc: None,
            },
            true,
        );
        assert!(self.inner.borrow().create_confirm_btn.is_sensitive());
        self.confirm_create_cell();
        assert_eq!(root_stack.visible_child_name().as_deref(), Some("game"));
        assert!(crate::state::save_file_path().is_file(), "Ironman save must exist");

        // 3. Establish an Outpost 1.2km North of Home Base
        let (dir_id, dir_gps, outpost_ok) = {
            let mut inner = self.inner.borrow_mut();
            let hb = inner.cell.as_ref().unwrap().home_base.unwrap();
            let cell = inner.cell.as_mut().unwrap();
            cell.current_gps = offset_point(hb, 0.0, 1200.0);
            let op_res = cell.establish_outpost("SmokeOutpost-1", now_unix_secs());
            assert!(op_res.is_ok(), "Outpost failed: {op_res:?}");
            assert_eq!(cell.outposts.len(), 1);
            let first = cell.directives[0].clone();
            let _ = save_state(cell);
            (first.id, first.start_gps, true)
        };

        // Measure Directives page
        self.refresh_all_ui();
        mission_stack.set_visible_child_name("directives");
        view_stack.set_visible_child_name("mission");
        let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        max_w = max_w.max(mw);
        assert!(mw <= 360, "Directives width {mw} > 360px");

        // 4. Move to directive starting location -> stage 4-op squad -> deploy -> tactical Ironman save
        self.apply_new_gps(offset_point(dir_gps, 25.0, 0.0));
        self.open_staging_for_directive(&dir_id);
        assert_eq!(mission_stack.visible_child_name().as_deref(), Some("staging"));
        let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        max_w = max_w.max(mw);
        assert!(mw <= 360, "Staging width {mw} > 360px");

        self.deploy_staged_mission();
        assert_eq!(mission_stack.visible_child_name().as_deref(), Some("tactical"));
        {
            let restored = load_existing_cell().expect("reload Ironman cell");
            assert!(restored.active_mission.is_some(), "Active tactical op must autosave");
            assert_eq!(restored.active_mission.as_ref().unwrap().operatives.len(), 4);
        }

        // Complete or escape active mission & check all tabs <= 360px
        for tab in ["mission", "base", "squad", "sync"] {
            view_stack.set_visible_child_name(tab);
            let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
            max_w = max_w.max(mw);
            assert!(mw <= 360, "Tab '{tab}' width {mw} > 360px");
        }

        // 5. Abandon Cell (delete save -> return to Title Screen)
        self.perform_abandon_cell();
        assert_eq!(root_stack.visible_child_name().as_deref(), Some("title"));
        assert!(!crate::state::save_file_path().exists(), "Save must be deleted on abandon");

        println!(
            "PINEPOINT_RUST_SMOKE_OK create=ok gps_gate=ok outpost={outpost_ok} directives=ok ironman=ok abandon=ok max_min_w={max_w}"
        );
        TILE_CANVAS_CB.with(|slot| *slot.borrow_mut() = None);
        {
            let mut inner = self.inner.borrow_mut();
            inner.cleaned_up = true;
            inner.gps_stop.store(true, Ordering::Relaxed);
        }
        win.close();
        app.quit();
    }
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
