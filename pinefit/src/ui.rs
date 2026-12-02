//! Native Rust GTK4 + Libadwaita mobile UI for PineFit.

use adw::prelude::*;
use gtk4::{gdk, gio, glib, pango};
use libadwaita as adw;
use std::cell::RefCell;
use std::path::PathBuf;
use std::rc::Rc;
use std::thread;
use std::time::Duration;

use crate::alarm::{build_on_calendar_lines, sync_systemd_alarms, trigger_alarm_ring};
use crate::anime::draw_anime_character;
use crate::audio::{AudioCoach, MusicPlayer};
use crate::config::{
    current_local_day_number, current_weekday_index, load_config, save_config, Focus, Intensity,
    MusicMode, PineFitConfig, SessionMode, DAY_LONG, DAY_NAMES,
};
use crate::progress::{achievement_statuses, rank_for_points, record_completed_workout};
use crate::workout::{
    focus_for_weekday, generate_workout_for_focus, total_workout_secs, AnimePose, StepKind,
    WorkoutStep,
};

pub const APP_ID: &str = "org.pinephone.PineFit";
const STYLE_CSS: &str = include_str!("../style.css");

struct SessionTimer {
    steps: Vec<WorkoutStep>,
    step_idx: usize,
    secs_left: u16,
    total_secs: u32,
    elapsed_secs: u32,
    paused: bool,
}

struct PineFitInner {
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    view_stack: adw::ViewStack,

    // Idle vs Active containers on Workout tab
    idle_box: gtk4::Box,
    active_box: gtk4::Box,
    idle_rank_lbl: gtk4::Label,
    summary_lbl: gtk4::Label,
    start_btn: gtk4::Button,

    // Active Workout widgets
    anime_area: gtk4::DrawingArea,
    idle_anime_area: gtk4::DrawingArea,
    badge_lbl: gtk4::Label,
    ex_name_lbl: gtk4::Label,
    ex_cue_lbl: gtk4::Label,
    timer_lbl: gtk4::Label,
    step_progress: gtk4::ProgressBar,
    next_lbl: gtk4::Label,
    pause_btn: gtk4::Button,
    prev_step_btn: gtk4::Button,
    next_step_btn: gtk4::Button,
    stop_btn: gtk4::Button,

    // Music & audio bar
    music_status_lbl: gtk4::Label,
    music_play_btn: gtk4::Button,
    music_next_btn: gtk4::Button,
    voice_quick_btn: gtk4::ToggleButton,

    // Plan tab controls
    session_mode_row: adw::ComboRow,
    intensity_row: adw::ComboRow,
    focus_row: adw::ComboRow,
    duration_row: adw::SpinRow,
    work_row: adw::SpinRow,
    rest_row: adw::SpinRow,
    spd_row: adw::SpinRow,
    spw_row: adw::SpinRow,
    weights_row: adw::SwitchRow,
    elastic_row: adw::SwitchRow,
    voice_row: adw::SwitchRow,
    beeps_row: adw::SwitchRow,
    music_mode_row: adw::ComboRow,
    music_folder_row: adw::ActionRow,
    music_vol_row: adw::SpinRow,
    routine_listbox: gtk4::ListBox,

    // Schedule tab controls
    day_buttons: Vec<gtk4::ToggleButton>,
    weekly_stats_lbl: gtk4::Label,
    alarm_switch: adw::SwitchRow,
    time_rows: Vec<(adw::PreferencesGroup, adw::SpinRow, adw::SpinRow)>,
    alarm_status_lbl: gtk4::Label,

    // Progress tab controls
    rank_title_lbl: gtk4::Label,
    rank_stats_lbl: gtk4::Label,
    rank_progress_bar: gtk4::ProgressBar,
    achievements_listbox: gtk4::ListBox,

    // Runtime state
    config: PineFitConfig,
    session: Option<SessionTimer>,
    anim_phase: f64,
    tick_timer_id: Option<glib::SourceId>,
    anim_timer_id: Option<glib::SourceId>,
    coach: AudioCoach,
    music: MusicPlayer,
    updating_ui: bool,
    cleaned_up: bool,
}

#[derive(Clone)]
pub struct PineFitState {
    inner: Rc<RefCell<PineFitInner>>,
}

impl PineFitState {
    pub fn new(app: &adw::Application) -> Self {
        let mut config = load_config();
        config.sanitize();

        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PineFit")
            .default_width(360)
            .default_height(680)
            .build();

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let toolbar_view = adw::ToolbarView::new();
        toast_overlay.set_child(Some(&toolbar_view));

        let header = adw::HeaderBar::new();
        let title_w = adw::WindowTitle::new("PineFit", "Bodyweight Anime Coach");
        header.set_title_widget(Some(&title_w));
        toolbar_view.add_top_bar(&header);

        let view_stack = adw::ViewStack::new();
        view_stack.set_hhomogeneous(false);
        view_stack.set_vexpand(true);
        toolbar_view.set_content(Some(&view_stack));

        let switcher_bar = adw::ViewSwitcherBar::new();
        switcher_bar.set_stack(Some(&view_stack));
        switcher_bar.set_reveal(true);
        toolbar_view.add_bottom_bar(&switcher_bar);

        // ================= PAGE 1: WORKOUT =================
        let workout_scroll = gtk4::ScrolledWindow::new();
        workout_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let workout_root = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        workout_root.set_margin_top(10);
        workout_root.set_margin_bottom(14);
        workout_root.set_margin_start(10);
        workout_root.set_margin_end(10);

        // Idle container
        let idle_box = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        let hero_card = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        hero_card.add_css_class("pinefit-hero-card");

        let idle_anime_area = gtk4::DrawingArea::new();
        idle_anime_area.set_content_width(280);
        idle_anime_area.set_content_height(185);
        idle_anime_area.set_hexpand(true);
        hero_card.append(&idle_anime_area);

        let idle_rank_lbl = gtk4::Label::new(Some("Lv 1 Fresh Sprout · 0 ★ · 0 pts"));
        idle_rank_lbl.add_css_class("pinefit-rank-pill");
        idle_rank_lbl.set_halign(gtk4::Align::Center);
        idle_rank_lbl.set_ellipsize(pango::EllipsizeMode::End);
        hero_card.append(&idle_rank_lbl);

        let summary_lbl = gtk4::Label::new(None);
        summary_lbl.set_wrap(true);
        summary_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        summary_lbl.set_justify(gtk4::Justification::Center);
        hero_card.append(&summary_lbl);

        let start_btn = gtk4::Button::with_label("Start Routine");
        start_btn.add_css_class("suggested-action");
        start_btn.add_css_class("pill");
        start_btn.set_halign(gtk4::Align::Center);
        hero_card.append(&start_btn);
        idle_box.append(&hero_card);
        workout_root.append(&idle_box);

        // Active workout container
        let active_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        active_box.set_visible(false);

        let anime_area = gtk4::DrawingArea::new();
        anime_area.set_content_width(280);
        anime_area.set_content_height(210);
        anime_area.set_hexpand(true);
        active_box.append(&anime_area);

        let badge_lbl = gtk4::Label::new(Some("ACTIVE"));
        badge_lbl.add_css_class("pinefit-step-badge");
        badge_lbl.set_halign(gtk4::Align::Center);
        badge_lbl.set_ellipsize(pango::EllipsizeMode::End);
        active_box.append(&badge_lbl);

        let ex_name_lbl = gtk4::Label::new(Some("Jumping Jacks"));
        ex_name_lbl.add_css_class("pinefit-ex-title");
        ex_name_lbl.set_wrap(true);
        ex_name_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        ex_name_lbl.set_justify(gtk4::Justification::Center);
        active_box.append(&ex_name_lbl);

        let ex_cue_lbl = gtk4::Label::new(Some("Soft knees, arms overhead"));
        ex_cue_lbl.add_css_class("pinefit-ex-cue");
        ex_cue_lbl.set_wrap(true);
        ex_cue_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        ex_cue_lbl.set_justify(gtk4::Justification::Center);
        active_box.append(&ex_cue_lbl);

        let timer_lbl = gtk4::Label::new(Some("00:40"));
        timer_lbl.add_css_class("pinefit-timer");
        timer_lbl.set_halign(gtk4::Align::Center);
        active_box.append(&timer_lbl);

        let step_progress = gtk4::ProgressBar::new();
        active_box.append(&step_progress);

        let next_lbl = gtk4::Label::new(Some("Next: Active Recovery Rest"));
        next_lbl.add_css_class("pinefit-next-chip");
        next_lbl.set_halign(gtk4::Align::Center);
        next_lbl.set_ellipsize(pango::EllipsizeMode::End);
        active_box.append(&next_lbl);

        let controls = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        controls.set_halign(gtk4::Align::Center);
        controls.set_margin_top(4);
        let prev_step_btn = gtk4::Button::from_icon_name("media-skip-backward-symbolic");
        prev_step_btn.add_css_class("circular");
        let pause_btn = gtk4::Button::with_label("Pause");
        pause_btn.add_css_class("suggested-action");
        pause_btn.add_css_class("pill");
        let next_step_btn = gtk4::Button::from_icon_name("media-skip-forward-symbolic");
        next_step_btn.add_css_class("circular");
        let stop_btn = gtk4::Button::from_icon_name("media-playback-stop-symbolic");
        stop_btn.add_css_class("destructive-action");
        stop_btn.add_css_class("circular");

        controls.append(&prev_step_btn);
        controls.append(&pause_btn);
        controls.append(&next_step_btn);
        controls.append(&stop_btn);
        active_box.append(&controls);
        workout_root.append(&active_box);

        // Compact shared Background Music & Voice Coach Bar
        let music_bar = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        music_bar.add_css_class("pinefit-music-bar");
        let music_play_btn = gtk4::Button::from_icon_name("media-playback-start-symbolic");
        music_play_btn.add_css_class("flat");
        music_play_btn.set_tooltip_text(Some("Play / Pause Background Music"));

        let music_next_btn = gtk4::Button::from_icon_name("media-skip-forward-symbolic");
        music_next_btn.add_css_class("flat");
        music_next_btn.set_tooltip_text(Some("Next Track"));

        let music_status_lbl = gtk4::Label::new(Some("Music"));
        music_status_lbl.set_hexpand(true);
        music_status_lbl.set_halign(gtk4::Align::Start);
        music_status_lbl.set_ellipsize(pango::EllipsizeMode::End);

        let voice_quick_btn = gtk4::ToggleButton::new();
        voice_quick_btn.set_icon_name("audio-speakers-symbolic");
        voice_quick_btn.set_active(config.voice_enabled);
        voice_quick_btn.set_tooltip_text(Some("Toggle Voice Coach"));

        music_bar.append(&music_play_btn);
        music_bar.append(&music_next_btn);
        music_bar.append(&music_status_lbl);
        music_bar.append(&voice_quick_btn);
        workout_root.append(&music_bar);

        workout_scroll.set_child(Some(&workout_root));
        view_stack.add_titled_with_icon(
            &workout_scroll,
            Some("workout"),
            "Workout",
            "media-playback-start-symbolic",
        );

        // ================= PAGE 2: PLAN CUSTOMISER =================
        let plan_scroll = gtk4::ScrolledWindow::new();
        plan_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let plan_box = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        plan_box.set_margin_top(10);
        plan_box.set_margin_bottom(16);
        plan_box.set_margin_start(10);
        plan_box.set_margin_end(10);

        let grp_routine = adw::PreferencesGroup::new();
        grp_routine.set_title("Routine &amp; Environment");

        let mode_model = gtk4::StringList::new(&[
            "Indoors (All)",
            "Standing Only",
            "Mat / Floor",
            "Outdoors",
        ]);
        let session_mode_row = adw::ComboRow::builder()
            .title("Location")
            .model(&mode_model)
            .selected(config.session_mode.to_index())
            .build();
        grp_routine.add(&session_mode_row);

        let intensity_model = gtk4::StringList::new(&["Gentle", "Moderate", "Intense"]);
        let intensity_row = adw::ComboRow::builder()
            .title("Intensity")
            .model(&intensity_model)
            .selected(config.intensity.to_index())
            .build();
        grp_routine.add(&intensity_row);

        let focus_model = gtk4::StringList::new(&[
            "Full Body",
            "Cardio & HIIT",
            "Upper & Core",
            "Lower Body",
            "Mobility",
        ]);
        let focus_row = adw::ComboRow::builder()
            .title("Focus")
            .model(&focus_model)
            .selected(config.focus.to_index())
            .build();
        grp_routine.add(&focus_row);

        let duration_row = adw::SpinRow::with_range(3.0, 60.0, 1.0);
        duration_row.set_title("Duration (min)");
        duration_row.set_value(f64::from(config.duration_mins));
        grp_routine.add(&duration_row);

        let work_row = adw::SpinRow::with_range(10.0, 120.0, 5.0);
        work_row.set_title("Work (sec)");
        work_row.set_value(f64::from(config.work_secs));
        grp_routine.add(&work_row);

        let rest_row = adw::SpinRow::with_range(5.0, 60.0, 5.0);
        rest_row.set_title("Rest (sec)");
        rest_row.set_value(f64::from(config.rest_secs));
        grp_routine.add(&rest_row);

        let spd_row = adw::SpinRow::with_range(1.0, 4.0, 1.0);
        spd_row.set_title("Sessions / Day");
        spd_row.set_value(f64::from(config.sessions_per_day));
        grp_routine.add(&spd_row);

        let spw_row = adw::SpinRow::with_range(1.0, 7.0, 1.0);
        spw_row.set_title("Days / Week");
        spw_row.set_value(f64::from(config.sessions_per_week));
        grp_routine.add(&spw_row);

        plan_box.append(&grp_routine);

        let grp_gear = adw::PreferencesGroup::new();
        grp_gear.set_title("Optional Equipment");
        let weights_row = adw::SwitchRow::builder()
            .title("Weights / Dumbbells")
            .subtitle("Goblet squats, presses &amp; rows")
            .active(config.has_weights)
            .build();
        grp_gear.add(&weights_row);

        let elastic_row = adw::SwitchRow::builder()
            .title("Elastic Band")
            .subtitle("Pull-aparts, banded squats &amp; rows")
            .active(config.has_elastic)
            .build();
        grp_gear.add(&elastic_row);
        plan_box.append(&grp_gear);

        let grp_audio = adw::PreferencesGroup::new();
        grp_audio.set_title("Voice &amp; Music");

        let voice_row = adw::SwitchRow::builder()
            .title("Voice Coach")
            .subtitle("Piper spoken transitions")
            .active(config.voice_enabled)
            .build();
        grp_audio.add(&voice_row);

        let beeps_row = adw::SwitchRow::builder()
            .title("3-2-1 Beeps")
            .active(config.beeps_enabled)
            .build();
        grp_audio.add(&beeps_row);

        let music_model = gtk4::StringList::new(&[
            "Built-In Beat",
            "Music Folder",
            "External App",
        ]);
        let music_mode_row = adw::ComboRow::builder()
            .title("Music Source")
            .model(&music_model)
            .selected(config.music_mode.to_index())
            .build();
        grp_audio.add(&music_mode_row);

        let music_folder_sub = glib::markup_escape_text(&config.music_dir);
        let music_folder_row = adw::ActionRow::builder()
            .use_markup(false)
            .title("Music Folder")
            .subtitle(music_folder_sub)
            .subtitle_lines(1)
            .activatable(true)
            .build();
        let choose_btn = gtk4::Button::with_label("Choose");
        choose_btn.set_valign(gtk4::Align::Center);
        music_folder_row.add_suffix(&choose_btn);
        grp_audio.add(&music_folder_row);

        let music_vol_row = adw::SpinRow::with_range(5.0, 100.0, 5.0);
        music_vol_row.set_title("Music Volume (%)");
        music_vol_row.set_value(f64::from(config.music_volume));
        grp_audio.add(&music_vol_row);

        plan_box.append(&grp_audio);

        let prev_hdr = gtk4::Label::new(Some("Generated Circuit Preview"));
        prev_hdr.set_halign(gtk4::Align::Start);
        prev_hdr.add_css_class("heading");
        plan_box.append(&prev_hdr);

        let routine_listbox = gtk4::ListBox::new();
        routine_listbox.set_selection_mode(gtk4::SelectionMode::None);
        routine_listbox.add_css_class("boxed-list");
        plan_box.append(&routine_listbox);

        plan_scroll.set_child(Some(&plan_box));
        view_stack.add_titled_with_icon(
            &plan_scroll,
            Some("plan"),
            "Plan",
            "preferences-system-symbolic",
        );

        // ================= PAGE 3: SCHEDULE & ALARMS =================
        let sched_scroll = gtk4::ScrolledWindow::new();
        sched_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let sched_box = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        sched_box.set_margin_top(10);
        sched_box.set_margin_bottom(16);
        sched_box.set_margin_start(10);
        sched_box.set_margin_end(10);

        let weekly_stats_lbl = gtk4::Label::new(None);
        weekly_stats_lbl.add_css_class("pinefit-hero-card");
        weekly_stats_lbl.set_wrap(true);
        weekly_stats_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        weekly_stats_lbl.set_justify(gtk4::Justification::Center);
        sched_box.append(&weekly_stats_lbl);

        let days_hdr = gtk4::Label::new(Some("Weekly Training Days"));
        days_hdr.set_halign(gtk4::Align::Start);
        days_hdr.add_css_class("heading");
        sched_box.append(&days_hdr);

        let days_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 3);
        days_row.set_homogeneous(true);
        days_row.set_hexpand(true);
        days_row.set_halign(gtk4::Align::Fill);
        let day_short = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
        let mut day_buttons = Vec::with_capacity(7);
        for i in 0..7 {
            let btn = gtk4::ToggleButton::with_label(day_short[i]);
            btn.add_css_class("pinefit-day-btn");
            btn.set_active(config.active_days[i]);
            days_row.append(&btn);
            day_buttons.push(btn);
        }
        sched_box.append(&days_row);

        let alarm_grp = adw::PreferencesGroup::new();
        alarm_grp.set_title("Weekly Workout Alarms");
        let alarm_switch = adw::SwitchRow::builder()
            .title("Enable Weekly Alarms")
            .subtitle("Rings via systemd even if closed")
            .active(config.alarm_enabled)
            .build();
        alarm_grp.add(&alarm_switch);
        sched_box.append(&alarm_grp);

        let mut time_rows = Vec::with_capacity(4);
        for slot_idx in 0..4 {
            let grp = adw::PreferencesGroup::new();
            grp.set_title(&format!("Daily Session #{} Time", slot_idx + 1));

            let hr_row = adw::SpinRow::with_range(0.0, 23.0, 1.0);
            hr_row.set_title("Hour (24h)");
            hr_row.set_value(f64::from(config.session_times[slot_idx].hour));
            grp.add(&hr_row);

            let min_row = adw::SpinRow::with_range(0.0, 59.0, 5.0);
            min_row.set_title("Minute");
            min_row.set_value(f64::from(config.session_times[slot_idx].minute));
            grp.add(&min_row);

            grp.set_visible(slot_idx < config.sessions_per_day as usize);
            sched_box.append(&grp);
            time_rows.push((grp, hr_row, min_row));
        }

        let alarm_btns = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        alarm_btns.set_halign(gtk4::Align::Center);
        let sync_alarm_btn = gtk4::Button::with_label("Sync Alarms");
        sync_alarm_btn.add_css_class("suggested-action");
        sync_alarm_btn.add_css_class("pill");
        let test_alarm_btn = gtk4::Button::with_label("Test Alarm");
        test_alarm_btn.add_css_class("pill");
        alarm_btns.append(&sync_alarm_btn);
        alarm_btns.append(&test_alarm_btn);
        sched_box.append(&alarm_btns);

        let alarm_status_lbl = gtk4::Label::new(Some("Alarms paused"));
        alarm_status_lbl.add_css_class("pinefit-alarm-status");
        alarm_status_lbl.set_wrap(true);
        alarm_status_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        sched_box.append(&alarm_status_lbl);

        sched_scroll.set_child(Some(&sched_box));
        view_stack.add_titled_with_icon(
            &sched_scroll,
            Some("schedule"),
            "Schedule",
            "alarm-symbolic",
        );

        // ================= PAGE 4: PROGRESSION & ACHIEVEMENTS =================
        let prog_scroll = gtk4::ScrolledWindow::new();
        prog_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let prog_box = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        prog_box.set_margin_top(10);
        prog_box.set_margin_bottom(16);
        prog_box.set_margin_start(10);
        prog_box.set_margin_end(10);

        let rank_card = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        rank_card.add_css_class("pinefit-rank-card");

        let rank_title_lbl = gtk4::Label::new(Some("Lv 1 · Fresh Sprout"));
        rank_title_lbl.add_css_class("pinefit-ex-title");
        rank_title_lbl.set_halign(gtk4::Align::Start);
        rank_title_lbl.set_ellipsize(pango::EllipsizeMode::End);
        rank_card.append(&rank_title_lbl);

        let rank_progress_bar = gtk4::ProgressBar::new();
        rank_progress_bar.set_show_text(true);
        rank_card.append(&rank_progress_bar);

        let rank_stats_lbl = gtk4::Label::new(None);
        rank_stats_lbl.set_halign(gtk4::Align::Start);
        rank_stats_lbl.set_wrap(true);
        rank_stats_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        rank_card.append(&rank_stats_lbl);
        prog_box.append(&rank_card);

        let ach_hdr = gtk4::Label::new(Some("Long-Term Achievements"));
        ach_hdr.set_halign(gtk4::Align::Start);
        ach_hdr.add_css_class("heading");
        prog_box.append(&ach_hdr);

        let achievements_listbox = gtk4::ListBox::new();
        achievements_listbox.set_selection_mode(gtk4::SelectionMode::None);
        achievements_listbox.add_css_class("boxed-list");
        prog_box.append(&achievements_listbox);

        prog_scroll.set_child(Some(&prog_box));
        view_stack.add_titled_with_icon(
            &prog_scroll,
            Some("progress"),
            "Progress",
            "starred-symbolic",
        );

        let coach = AudioCoach::spawn();
        let music = MusicPlayer::new(
            config.music_mode,
            PathBuf::from(&config.music_dir),
            config.music_volume,
        );

        let state = Self {
            inner: Rc::new(RefCell::new(PineFitInner {
                window,
                toast_overlay,
                view_stack,
                idle_box,
                active_box,
                idle_rank_lbl,
                summary_lbl,
                start_btn,
                anime_area,
                idle_anime_area,
                badge_lbl,
                ex_name_lbl,
                ex_cue_lbl,
                timer_lbl,
                step_progress,
                next_lbl,
                pause_btn,
                prev_step_btn,
                next_step_btn,
                stop_btn,
                music_status_lbl,
                music_play_btn,
                music_next_btn,
                voice_quick_btn,
                session_mode_row,
                intensity_row,
                focus_row,
                duration_row,
                work_row,
                rest_row,
                spd_row,
                spw_row,
                weights_row,
                elastic_row,
                voice_row,
                beeps_row,
                music_mode_row,
                music_folder_row,
                music_vol_row,
                routine_listbox,
                day_buttons,
                weekly_stats_lbl,
                alarm_switch,
                time_rows,
                alarm_status_lbl,
                rank_title_lbl,
                rank_stats_lbl,
                rank_progress_bar,
                achievements_listbox,
                config,
                session: None,
                anim_phase: 0.0,
                tick_timer_id: None,
                anim_timer_id: None,
                coach,
                music,
                updating_ui: false,
                cleaned_up: false,
            })),
        };

        state.setup_signals(choose_btn, sync_alarm_btn, test_alarm_btn);
        state.refresh_plan_and_schedule_views();
        state
    }

    pub fn present(&self) {
        self.inner.borrow().window.present();
    }

    pub fn close_cleanly(&self) {
        let win = {
            let mut inner = self.inner.borrow_mut();
            inner.cleaned_up = true;
            if let Some(id) = inner.tick_timer_id.take() {
                id.remove();
            }
            if let Some(id) = inner.anim_timer_id.take() {
                id.remove();
            }
            inner.music.stop();
            inner.coach.shutdown();
            inner.window.clone()
        };
        win.close();
    }

    fn setup_signals(
        &self,
        choose_btn: gtk4::Button,
        sync_alarm_btn: gtk4::Button,
        test_alarm_btn: gtk4::Button,
    ) {
        let (
            window,
            anime_area,
            idle_anime_area,
            start_btn,
            pause_btn,
            prev_step_btn,
            next_step_btn,
            stop_btn,
            music_play_btn,
            music_next_btn,
            voice_quick_btn,
            session_mode_row,
            intensity_row,
            focus_row,
            duration_row,
            work_row,
            rest_row,
            spd_row,
            spw_row,
            weights_row,
            elastic_row,
            voice_row,
            beeps_row,
            music_mode_row,
            music_folder_row,
            music_vol_row,
            day_buttons,
            alarm_switch,
            time_rows,
        ) = {
            let inner = self.inner.borrow();
            (
                inner.window.clone(),
                inner.anime_area.clone(),
                inner.idle_anime_area.clone(),
                inner.start_btn.clone(),
                inner.pause_btn.clone(),
                inner.prev_step_btn.clone(),
                inner.next_step_btn.clone(),
                inner.stop_btn.clone(),
                inner.music_play_btn.clone(),
                inner.music_next_btn.clone(),
                inner.voice_quick_btn.clone(),
                inner.session_mode_row.clone(),
                inner.intensity_row.clone(),
                inner.focus_row.clone(),
                inner.duration_row.clone(),
                inner.work_row.clone(),
                inner.rest_row.clone(),
                inner.spd_row.clone(),
                inner.spw_row.clone(),
                inner.weights_row.clone(),
                inner.elastic_row.clone(),
                inner.voice_row.clone(),
                inner.beeps_row.clone(),
                inner.music_mode_row.clone(),
                inner.music_folder_row.clone(),
                inner.music_vol_row.clone(),
                inner.day_buttons.clone(),
                inner.alarm_switch.clone(),
                inner.time_rows.clone(),
            )
        };

        // Cairo anime mascot draw functions
        let s_draw = self.clone();
        anime_area.set_draw_func(move |_da, cr, w, h| {
            let inner = s_draw.inner.borrow();
            let (pose, is_rest) = match inner.session {
                Some(ref sess) => {
                    let st = &sess.steps[sess.step_idx];
                    (st.pose, st.kind == StepKind::Rest || st.kind == StepKind::Cooldown)
                }
                None => (AnimePose::Rest, true),
            };
            draw_anime_character(cr, f64::from(w), f64::from(h), pose, inner.anim_phase, is_rest);
        });

        let s_idle = self.clone();
        idle_anime_area.set_draw_func(move |_da, cr, w, h| {
            let mode = s_idle.inner.borrow().config.session_mode;
            let preview_pose = match mode {
                SessionMode::OutdoorWalkRun => AnimePose::OutdoorWalk,
                SessionMode::IndoorMat => AnimePose::Plank,
                SessionMode::IndoorStanding | SessionMode::IndoorAll => AnimePose::JumpingJacks,
            };
            draw_anime_character(cr, f64::from(w), f64::from(h), preview_pose, 0.25, false);
        });

        let s = self.clone();
        start_btn.connect_clicked(move |_| s.start_workout());

        let s = self.clone();
        pause_btn.connect_clicked(move |_| s.toggle_pause());

        let s = self.clone();
        prev_step_btn.connect_clicked(move |_| s.advance_step(-1));

        let s = self.clone();
        next_step_btn.connect_clicked(move |_| s.advance_step(1));

        let s = self.clone();
        stop_btn.connect_clicked(move |_| s.stop_workout(false));

        let s = self.clone();
        music_play_btn.connect_clicked(move |_| s.toggle_music());

        let s = self.clone();
        music_next_btn.connect_clicked(move |_| {
            {
                let inner = s.inner.borrow();
                inner.music.next_track();
            }
            s.refresh_music_bar();
        });

        let s = self.clone();
        voice_quick_btn.connect_toggled(move |btn| {
            if s.inner.borrow().updating_ui {
                return;
            }
            let on = btn.is_active();
            let voice_row_c = {
                let mut inner = s.inner.borrow_mut();
                inner.config.voice_enabled = on;
                let _ = save_config(&inner.config);
                inner.updating_ui = true;
                inner.voice_row.clone()
            };
            voice_row_c.set_active(on);
            s.inner.borrow_mut().updating_ui = false;
        });

        // Plan customiser signals
        let s = self.clone();
        session_mode_row.connect_selected_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                inner.config.session_mode = SessionMode::from_index(row.selected());
                let _ = save_config(&inner.config);
            }
            s.refresh_plan_and_schedule_views();
        });

        let s = self.clone();
        intensity_row.connect_selected_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                inner.config.intensity = Intensity::from_index(row.selected());
                let _ = save_config(&inner.config);
            }
            s.refresh_plan_and_schedule_views();
        });

        let s = self.clone();
        focus_row.connect_selected_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                inner.config.focus = Focus::from_index(row.selected());
                let _ = save_config(&inner.config);
            }
            s.refresh_plan_and_schedule_views();
        });

        macro_rules! bind_spin_u16 {
            ($row:expr, $field:ident) => {
                let s = self.clone();
                $row.connect_value_notify(move |row| {
                    if s.inner.borrow().updating_ui {
                        return;
                    }
                    {
                        let mut inner = s.inner.borrow_mut();
                        inner.config.$field = row.value().round() as u16;
                        inner.config.sanitize();
                        let _ = save_config(&inner.config);
                    }
                    s.refresh_plan_and_schedule_views();
                });
            };
        }
        bind_spin_u16!(duration_row, duration_mins);
        bind_spin_u16!(work_row, work_secs);
        bind_spin_u16!(rest_row, rest_secs);

        let s = self.clone();
        spd_row.connect_value_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                inner.config.sessions_per_day = (row.value().round() as u8).clamp(1, 4);
                inner.config.sanitize();
                let _ = save_config(&inner.config);
            }
            s.refresh_plan_and_schedule_views();
        });

        let s = self.clone();
        spw_row.connect_value_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                let target = (row.value().round() as u8).clamp(1, 7);
                inner.config.apply_sessions_per_week(target);
                let _ = save_config(&inner.config);
            }
            s.refresh_plan_and_schedule_views();
        });

        let s = self.clone();
        weights_row.connect_active_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                inner.config.has_weights = row.is_active();
                let _ = save_config(&inner.config);
            }
            s.refresh_plan_and_schedule_views();
        });

        let s = self.clone();
        elastic_row.connect_active_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                inner.config.has_elastic = row.is_active();
                let _ = save_config(&inner.config);
            }
            s.refresh_plan_and_schedule_views();
        });

        let s = self.clone();
        voice_row.connect_active_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            let on = row.is_active();
            let vq = {
                let mut inner = s.inner.borrow_mut();
                inner.config.voice_enabled = on;
                let _ = save_config(&inner.config);
                inner.updating_ui = true;
                inner.voice_quick_btn.clone()
            };
            vq.set_active(on);
            s.inner.borrow_mut().updating_ui = false;
        });

        let s = self.clone();
        beeps_row.connect_active_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            let mut inner = s.inner.borrow_mut();
            inner.config.beeps_enabled = row.is_active();
            let _ = save_config(&inner.config);
        });

        let s = self.clone();
        music_mode_row.connect_selected_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                inner.config.music_mode = MusicMode::from_index(row.selected());
                let dir = PathBuf::from(&inner.config.music_dir);
                let mode = inner.config.music_mode;
                let vol = inner.config.music_volume;
                inner.music.configure(mode, dir, vol);
                let _ = save_config(&inner.config);
            }
            s.refresh_music_bar();
        });

        let s = self.clone();
        music_vol_row.connect_value_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                inner.config.music_volume = (row.value().round() as u8).clamp(5, 100);
                let dir = PathBuf::from(&inner.config.music_dir);
                let mode = inner.config.music_mode;
                let vol = inner.config.music_volume;
                inner.music.configure(mode, dir, vol);
                let _ = save_config(&inner.config);
            }
        });

        let s_folder = self.clone();
        choose_btn.connect_clicked(move |_| s_folder.pick_music_folder());
        let s_row_act = self.clone();
        music_folder_row.connect_activated(move |_| s_row_act.pick_music_folder());

        // Schedule day toggles & times
        for (idx, btn) in day_buttons.into_iter().enumerate() {
            let s = self.clone();
            btn.connect_toggled(move |b| {
                if s.inner.borrow().updating_ui {
                    return;
                }
                {
                    let mut inner = s.inner.borrow_mut();
                    inner.config.active_days[idx] = b.is_active();
                    inner.config.sessions_per_week = inner.config.active_day_count().max(1);
                    let _ = save_config(&inner.config);
                }
                s.refresh_plan_and_schedule_views();
            });
        }

        let s = self.clone();
        alarm_switch.connect_active_notify(move |row| {
            if s.inner.borrow().updating_ui {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                inner.config.alarm_enabled = row.is_active();
                let _ = save_config(&inner.config);
            }
            s.apply_and_report_alarms(false);
        });

        for (slot_idx, (_grp, hr_row, min_row)) in time_rows.into_iter().enumerate() {
            let s = self.clone();
            hr_row.connect_value_notify(move |r| {
                if s.inner.borrow().updating_ui {
                    return;
                }
                {
                    let mut inner = s.inner.borrow_mut();
                    inner.config.session_times[slot_idx].hour = (r.value().round() as u8).min(23);
                    let _ = save_config(&inner.config);
                }
                s.refresh_alarm_preview_only();
            });
            let s = self.clone();
            min_row.connect_value_notify(move |r| {
                if s.inner.borrow().updating_ui {
                    return;
                }
                {
                    let mut inner = s.inner.borrow_mut();
                    inner.config.session_times[slot_idx].minute = (r.value().round() as u8).min(59);
                    let _ = save_config(&inner.config);
                }
                s.refresh_alarm_preview_only();
            });
        }

        let s = self.clone();
        sync_alarm_btn.connect_clicked(move |_| s.apply_and_report_alarms(true));

        let s = self.clone();
        test_alarm_btn.connect_clicked(move |_| {
            s.show_toast("Playing test workout alarm…");
            thread::spawn(move || {
                trigger_alarm_ring();
            });
        });

        let s_close = self.clone();
        window.connect_close_request(move |_| {
            let mut inner = s_close.inner.borrow_mut();
            inner.cleaned_up = true;
            if let Some(id) = inner.tick_timer_id.take() {
                id.remove();
            }
            if let Some(id) = inner.anim_timer_id.take() {
                id.remove();
            }
            inner.music.stop();
            inner.coach.shutdown();
            glib::Propagation::Proceed
        });
    }

    fn pick_music_folder(&self) {
        let window = self.inner.borrow().window.clone();
        let dlg = gtk4::FileDialog::builder()
            .title("Select Music Folder")
            .modal(true)
            .build();
        let s = self.clone();
        dlg.select_folder(Some(&window), gio::Cancellable::NONE, move |res| {
            if let Ok(folder) = res {
                if let Some(path) = folder.path() {
                    {
                        let mut inner = s.inner.borrow_mut();
                        inner.config.music_dir = path.to_string_lossy().into_owned();
                        inner.config.music_mode = MusicMode::MusicFolder;
                        let mode = inner.config.music_mode;
                        let vol = inner.config.music_volume;
                        inner.music.configure(mode, path, vol);
                        let _ = save_config(&inner.config);
                    }
                    s.refresh_plan_and_schedule_views();
                }
            }
        });
    }

    pub fn refresh_plan_and_schedule_views(&self) {
        let (
            cfg,
            idle_anime_area,
            idle_rank_lbl,
            summary_lbl,
            routine_listbox,
            session_mode_row,
            weights_row,
            elastic_row,
            spw_row,
            music_mode_row,
            music_folder_row,
            day_buttons,
            time_rows,
            weekly_stats_lbl,
            rank_title_lbl,
            rank_stats_lbl,
            rank_progress_bar,
            achievements_listbox,
        ) = {
            let mut inner = self.inner.borrow_mut();
            inner.updating_ui = true;
            (
                inner.config.clone(),
                inner.idle_anime_area.clone(),
                inner.idle_rank_lbl.clone(),
                inner.summary_lbl.clone(),
                inner.routine_listbox.clone(),
                inner.session_mode_row.clone(),
                inner.weights_row.clone(),
                inner.elastic_row.clone(),
                inner.spw_row.clone(),
                inner.music_mode_row.clone(),
                inner.music_folder_row.clone(),
                inner.day_buttons.clone(),
                inner.time_rows.clone(),
                inner.weekly_stats_lbl.clone(),
                inner.rank_title_lbl.clone(),
                inner.rank_stats_lbl.clone(),
                inner.rank_progress_bar.clone(),
                inner.achievements_listbox.clone(),
            )
        };

        let today = current_weekday_index();
        let today_focus = focus_for_weekday(cfg.focus, today);
        let steps = generate_workout_for_focus(&cfg, today_focus);
        let mins = (total_workout_secs(&steps) + 30) / 60;
        let work_count = steps.iter().filter(|s| s.kind == StepKind::Work).count();
        let rank = rank_for_points(cfg.points);

        idle_anime_area.queue_draw();
        idle_rank_lbl.set_label(&format!(
            "Lv {} {} · {} ★ · {} pts",
            rank.level, rank.title, cfg.stars, cfg.points
        ));

        let gear_tag = match (cfg.has_weights, cfg.has_elastic, cfg.session_mode) {
            (_, _, SessionMode::OutdoorWalkRun) => "Bodyweight Trail",
            (true, true, _) => "Weights + Elastic",
            (true, false, _) => "Weights",
            (false, true, _) => "Elastic Band",
            (false, false, _) => "No Equipment",
        };
        summary_lbl.set_label(&format!(
            "{} · {} · {}\n{} ({}) · ~{} min · {} moves · {}×/day",
            cfg.session_mode.label(),
            cfg.intensity.label(),
            gear_tag,
            today_focus.label(),
            DAY_LONG[today],
            mins,
            work_count,
            cfg.sessions_per_day
        ));

        session_mode_row.set_selected(cfg.session_mode.to_index());
        weights_row.set_active(cfg.has_weights);
        elastic_row.set_active(cfg.has_elastic);
        spw_row.set_value(f64::from(cfg.sessions_per_week));
        music_mode_row.set_selected(cfg.music_mode.to_index());
        music_folder_row.set_subtitle(&glib::markup_escape_text(&cfg.music_dir));
        for (i, b) in day_buttons.iter().enumerate() {
            b.set_active(cfg.active_days[i]);
        }
        for (i, (grp, hr, min)) in time_rows.iter().enumerate() {
            grp.set_visible(i < cfg.sessions_per_day as usize);
            hr.set_value(f64::from(cfg.session_times[i].hour));
            min.set_value(f64::from(cfg.session_times[i].minute));
        }

        let target_week_sessions = (cfg.active_day_count() as u16) * (cfg.sessions_per_day as u16);
        let done_this_week: u16 = cfg.week_completions.iter().map(|&c| c as u16).sum();
        weekly_stats_lbl.set_label(&format!(
            "This Week: {} / {} sessions · Total Completed: {}\nToday ({}) Completed: {} / {}",
            done_this_week,
            target_week_sessions.max(1),
            cfg.total_sessions_done,
            DAY_NAMES[today],
            cfg.week_completions[today],
            cfg.sessions_per_day
        ));

        while let Some(child) = routine_listbox.first_child() {
            routine_listbox.remove(&child);
        }
        for step in steps.iter().filter(|s| s.kind != StepKind::Rest).take(14) {
            let title = glib::markup_escape_text(&step.name);
            let sub = glib::markup_escape_text(&format!(
                "{} · {}s · {}",
                step.kind.label(),
                step.duration_secs,
                step.muscle
            ));
            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title(title)
                .subtitle(sub)
                .build();
            routine_listbox.append(&row);
        }

        // Refresh Progress & Achievements tab
        rank_title_lbl.set_label(&format!("Lv {} · {}", rank.level, rank.title));
        rank_progress_bar.set_fraction(rank.fraction);
        rank_progress_bar.set_text(Some(&format!(
            "{} / {} pts",
            rank.current_pts, rank.next_level_pts
        )));
        rank_stats_lbl.set_label(&format!(
            "Stars: {} ★   ·   Streak: {}d (Best: {}d)\nSessions: {}   ·   Active Minutes: {}",
            cfg.stars,
            cfg.current_streak_days,
            cfg.best_streak_days,
            cfg.total_sessions_done,
            cfg.total_minutes
        ));

        while let Some(child) = achievements_listbox.first_child() {
            achievements_listbox.remove(&child);
        }
        for ach in achievement_statuses(&cfg) {
            let status_mark = if ach.unlocked { "✅ " } else { "☆ " };
            let title = glib::markup_escape_text(&format!("{}{}", status_mark, ach.title));
            let sub = glib::markup_escape_text(&format!(
                "{} ({}/{}) · +{} ★",
                ach.description, ach.current, ach.target, ach.reward_stars
            ));
            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title(title)
                .subtitle(sub)
                .build();
            achievements_listbox.append(&row);
        }

        self.inner.borrow_mut().updating_ui = false;
        self.refresh_music_bar();
        self.refresh_alarm_preview_only();
    }

    fn refresh_alarm_preview_only(&self) {
        let (lbl, text) = {
            let inner = self.inner.borrow();
            let lines = build_on_calendar_lines(&inner.config);
            let txt = if !inner.config.alarm_enabled {
                if lines.is_empty() {
                    "Alarms off — select training days above".to_string()
                } else {
                    format!("Alarms paused · Draft: {}", lines.join(" | "))
                }
            } else if lines.is_empty() {
                "Alarms enabled, but no days selected".to_string()
            } else {
                format!("Scheduled: {}", lines.join(" | "))
            };
            (inner.alarm_status_lbl.clone(), txt)
        };
        lbl.set_label(&text);
    }

    fn apply_and_report_alarms(&self, show_toast: bool) {
        let cfg = self.inner.borrow().config.clone();
        let res = sync_systemd_alarms(&cfg);
        let lbl = self.inner.borrow().alarm_status_lbl.clone();
        match res {
            Ok(msg) => {
                lbl.set_label(&msg);
                if show_toast {
                    self.show_toast("Weekly alarms updated");
                }
            }
            Err(err) => {
                lbl.set_label(&format!("Alarm sync failed: {err}"));
                if show_toast {
                    self.show_toast(&format!("Alarm sync failed: {err}"));
                }
            }
        }
    }

    fn refresh_music_bar(&self) {
        let (lbl, btn, next_btn, txt, playing, can_next) = {
            let inner = self.inner.borrow();
            let playing = inner.music.is_playing();
            let can_next = inner.config.music_mode == MusicMode::MusicFolder;
            (
                inner.music_status_lbl.clone(),
                inner.music_play_btn.clone(),
                inner.music_next_btn.clone(),
                inner.music.current_label(),
                playing,
                can_next,
            )
        };
        lbl.set_label(&txt);
        btn.set_icon_name(if playing {
            "media-playback-pause-symbolic"
        } else {
            "media-playback-start-symbolic"
        });
        next_btn.set_visible(can_next);
    }

    fn toggle_music(&self) {
        {
            let inner = self.inner.borrow();
            if inner.config.music_mode == MusicMode::ExternalOnly {
                drop(inner);
                self.show_toast("External App mode: play music in your media player");
                return;
            }
            if inner.music.is_playing() {
                inner.music.stop();
            } else {
                inner.music.play();
            }
        }
        self.refresh_music_bar();
    }

    pub fn start_workout(&self) {
        let (idle_box, active_box, should_play_music) = {
            let mut inner = self.inner.borrow_mut();
            let today = current_weekday_index();
            let focus = focus_for_weekday(inner.config.focus, today);
            let steps = generate_workout_for_focus(&inner.config, focus);
            let total_secs = total_workout_secs(&steps);
            let first_dur = steps.first().map(|s| s.duration_secs).unwrap_or(30);

            // Pre-synthesize upcoming TTS cues in background
            if inner.config.voice_enabled {
                for s in steps.iter().take(4) {
                    inner.coach.prefetch(&Self::announcement_for_step(s));
                }
            }

            inner.session = Some(SessionTimer {
                steps,
                step_idx: 0,
                secs_left: first_dur,
                total_secs,
                elapsed_secs: 0,
                paused: false,
            });
            inner.anim_phase = 0.0;
            let play_bg = inner.config.music_mode != MusicMode::ExternalOnly;
            (inner.idle_box.clone(), inner.active_box.clone(), play_bg)
        };

        idle_box.set_visible(false);
        active_box.set_visible(true);
        if should_play_music {
            self.inner.borrow().music.play();
        }
        self.announce_current_step();
        self.update_active_ui();
        self.refresh_music_bar();
        self.start_timers();
    }

    fn start_timers(&self) {
        let mut inner = self.inner.borrow_mut();
        if inner.tick_timer_id.is_none() {
            let s = self.clone();
            inner.tick_timer_id = Some(glib::timeout_add_seconds_local(1, move || {
                s.on_second_tick()
            }));
        }
        if inner.anim_timer_id.is_none() {
            let s = self.clone();
            inner.anim_timer_id = Some(glib::timeout_add_local(Duration::from_millis(40), move || {
                s.on_anim_frame()
            }));
        }
    }

    fn stop_timers(&self) {
        let mut inner = self.inner.borrow_mut();
        if let Some(id) = inner.tick_timer_id.take() {
            id.remove();
        }
        if let Some(id) = inner.anim_timer_id.take() {
            id.remove();
        }
    }

    fn on_anim_frame(&self) -> glib::ControlFlow {
        let da = {
            let mut inner = self.inner.borrow_mut();
            if inner.cleaned_up {
                inner.anim_timer_id = None;
                return glib::ControlFlow::Break;
            }
            let Some(ref sess) = inner.session else {
                inner.anim_timer_id = None;
                return glib::ControlFlow::Break;
            };
            if sess.paused {
                return glib::ControlFlow::Continue;
            }
            let speed = match sess.steps[sess.step_idx].kind {
                StepKind::Work => 0.032,
                StepKind::Warmup => 0.024,
                StepKind::Rest | StepKind::Cooldown => 0.015,
            };
            inner.anim_phase = (inner.anim_phase + speed).fract();
            inner.anime_area.clone()
        };
        da.queue_draw();
        glib::ControlFlow::Continue
    }

    fn on_second_tick(&self) -> glib::ControlFlow {
        enum Outcome {
            Break,
            Stay(Option<bool>), // optional beep (high)
            StepChanged,
            Completed,
        }

        let outcome = {
            let mut inner = self.inner.borrow_mut();
            if inner.cleaned_up {
                inner.tick_timer_id = None;
                Outcome::Break
            } else if let Some(ref mut sess) = inner.session {
                if sess.paused {
                    Outcome::Stay(None)
                } else if sess.secs_left > 1 {
                    sess.secs_left -= 1;
                    sess.elapsed_secs += 1;
                    let beep = if sess.secs_left <= 3 {
                        Some(false)
                    } else {
                        None
                    };
                    Outcome::Stay(beep)
                } else {
                    sess.elapsed_secs += 1;
                    if sess.step_idx + 1 < sess.steps.len() {
                        sess.step_idx += 1;
                        sess.secs_left = sess.steps[sess.step_idx].duration_secs;
                        Outcome::StepChanged
                    } else {
                        Outcome::Completed
                    }
                }
            } else {
                inner.tick_timer_id = None;
                Outcome::Break
            }
        };

        match outcome {
            Outcome::Break => glib::ControlFlow::Break,
            Outcome::Stay(beep) => {
                if let Some(high) = beep {
                    let inner = self.inner.borrow();
                    if inner.config.beeps_enabled {
                        inner.coach.beep(high);
                    }
                }
                self.update_active_ui();
                glib::ControlFlow::Continue
            }
            Outcome::StepChanged => {
                {
                    let inner = self.inner.borrow();
                    if inner.config.beeps_enabled {
                        inner.coach.beep(true);
                    }
                }
                self.announce_current_step();
                self.update_active_ui();
                glib::ControlFlow::Continue
            }
            Outcome::Completed => {
                self.stop_workout(true);
                glib::ControlFlow::Break
            }
        }
    }

    fn announcement_for_step(step: &WorkoutStep) -> String {
        match step.kind {
            StepKind::Rest => format!("Rest for {} seconds. {}", step.duration_secs, step.muscle),
            StepKind::Warmup => format!("Warm up: {}. {} seconds.", step.name, step.duration_secs),
            StepKind::Cooldown => format!("Cool down: {}. {} seconds.", step.name, step.duration_secs),
            StepKind::Work => format!("Next exercise: {}. {} seconds. {}", step.name, step.duration_secs, step.cue),
        }
    }

    fn announce_current_step(&self) {
        let inner = self.inner.borrow();
        if !inner.config.voice_enabled {
            return;
        }
        let Some(ref sess) = inner.session else {
            return;
        };
        let step = &sess.steps[sess.step_idx];
        inner.coach.speak(&Self::announcement_for_step(step));
        if let Some(next_step) = sess.steps.get(sess.step_idx + 1) {
            inner.coach.prefetch(&Self::announcement_for_step(next_step));
        }
    }

    fn toggle_pause(&self) {
        let (paused, pause_btn) = {
            let mut inner = self.inner.borrow_mut();
            let Some(ref mut sess) = inner.session else {
                return;
            };
            sess.paused = !sess.paused;
            let p = sess.paused;
            if p {
                inner.music.stop();
            } else if inner.config.music_mode != MusicMode::ExternalOnly {
                inner.music.play();
            }
            (p, inner.pause_btn.clone())
        };
        pause_btn.set_label(if paused { "Resume" } else { "Pause" });
        self.refresh_music_bar();
    }

    pub fn advance_step(&self, delta: isize) {
        let changed = {
            let mut inner = self.inner.borrow_mut();
            let Some(ref mut sess) = inner.session else {
                return;
            };
            let max_i = sess.steps.len().saturating_sub(1) as isize;
            let next_i = ((sess.step_idx as isize) + delta).clamp(0, max_i) as usize;
            if next_i == sess.step_idx {
                false
            } else {
                sess.step_idx = next_i;
                sess.secs_left = sess.steps[next_i].duration_secs;
                true
            }
        };
        if changed {
            self.announce_current_step();
            self.update_active_ui();
        }
    }

    pub fn stop_workout(&self, completed: bool) {
        self.stop_timers();
        let (idle_box, active_box, pause_btn, reward_msg) = {
            let mut inner = self.inner.borrow_mut();
            inner.music.stop();
            let elapsed = inner.session.as_ref().map(|s| s.elapsed_secs).unwrap_or(0);
            let planned_mins = inner.config.duration_mins as u32;
            inner.session = None;

            let reward_msg = if completed {
                let completed_mins = if elapsed >= 60 {
                    (elapsed + 30) / 60
                } else {
                    planned_mins.max(1)
                };
                let weekday = current_weekday_index();
                let local_day = current_local_day_number();
                let reward = record_completed_workout(
                    &mut inner.config,
                    completed_mins,
                    local_day,
                    weekday,
                );
                let _ = save_config(&inner.config);
                if inner.config.beeps_enabled {
                    inner.coach.complete_chime();
                }
                if inner.config.voice_enabled {
                    if let Some((lvl, title)) = reward.ranked_up {
                        inner.coach.speak(&format!(
                            "Workout complete! You reached level {lvl}, {title}!"
                        ));
                    } else if let Some(first_ach) = reward.newly_unlocked.first() {
                        inner.coach.speak(&format!(
                            "Workout complete! Unlocked achievement: {first_ach}!"
                        ));
                    } else {
                        inner.coach.speak("Workout complete! Amazing job today!");
                    }
                }
                let mut parts = vec![format!("+{} pts", reward.points_earned)];
                if reward.stars_earned > 0 {
                    parts.push(format!("+{} ★", reward.stars_earned));
                }
                if let Some((lvl, title)) = reward.ranked_up {
                    parts.push(format!("Rank Up: Lv {lvl} {title}!"));
                } else if let Some(ach) = reward.newly_unlocked.first() {
                    parts.push(format!("Unlocked: {ach}"));
                }
                Some(parts.join(" · "))
            } else {
                None
            };
            (
                inner.idle_box.clone(),
                inner.active_box.clone(),
                inner.pause_btn.clone(),
                reward_msg,
            )
        };
        pause_btn.set_label("Pause");
        active_box.set_visible(false);
        idle_box.set_visible(true);
        self.refresh_plan_and_schedule_views();
        if let Some(msg) = reward_msg {
            self.show_toast(&msg);
        }
    }

    fn update_active_ui(&self) {
        let inner = self.inner.borrow();
        let Some(ref sess) = inner.session else {
            return;
        };
        let step = &sess.steps[sess.step_idx];
        let round_tag = if step.total_rounds > 1 && (step.kind == StepKind::Work || step.kind == StepKind::Rest) {
            format!(" · R{}/{}", step.round, step.total_rounds)
        } else {
            String::new()
        };
        inner.badge_lbl.set_label(&format!(
            "{} · Step {} / {}{}",
            step.kind.label(),
            sess.step_idx + 1,
            sess.steps.len(),
            round_tag
        ));
        if step.kind == StepKind::Rest || step.kind == StepKind::Cooldown {
            inner.badge_lbl.add_css_class("pinefit-rest-badge");
        } else {
            inner.badge_lbl.remove_css_class("pinefit-rest-badge");
        }
        inner.ex_name_lbl.set_label(&step.name);
        inner.ex_cue_lbl.set_label(&step.cue);
        let mins = sess.secs_left / 60;
        let secs = sess.secs_left % 60;
        inner.timer_lbl.set_label(&format!("{mins:02}:{secs:02}"));

        let frac = if sess.total_secs > 0 {
            (sess.elapsed_secs as f64 / sess.total_secs as f64).clamp(0.0, 1.0)
        } else {
            0.0
        };
        inner.step_progress.set_fraction(frac);

        if let Some(next) = sess.steps.get(sess.step_idx + 1) {
            inner
                .next_lbl
                .set_label(&format!("Next: {} ({}s)", next.name, next.duration_secs));
        } else {
            inner.next_lbl.set_label("Final stretch — almost done!");
        }
        inner.anime_area.queue_draw();
    }

    pub fn show_toast(&self, msg: &str) {
        let toast = adw::Toast::new(msg);
        self.inner.borrow().toast_overlay.add_toast(toast);
    }

    /// Headless Phoc integration check exercising modes, optional gear, anime frames, alarms, and progression.
    pub fn start_smoke_test(&self, app: &adw::Application) {
        for mode in [
            SessionMode::OutdoorWalkRun,
            SessionMode::IndoorStanding,
            SessionMode::IndoorMat,
            SessionMode::IndoorAll,
        ] {
            {
                let mut inner = self.inner.borrow_mut();
                inner.config.session_mode = mode;
                inner.config.has_weights = mode == SessionMode::IndoorAll;
                inner.config.has_elastic = mode == SessionMode::IndoorAll;
                inner.config.intensity = Intensity::Moderate;
                inner.config.duration_mins = 10;
                inner.config.sessions_per_day = 2;
                inner.config.apply_sessions_per_week(4);
                inner.config.alarm_enabled = true;
                let _ = save_config(&inner.config);
            }
            self.refresh_plan_and_schedule_views();
        }
        self.apply_and_report_alarms(false);
        self.start_workout();

        let s = self.clone();
        let app_c = app.clone();
        let step_num = Rc::new(RefCell::new(0u8));
        glib::timeout_add_local(Duration::from_millis(120), move || {
            let mut n = step_num.borrow_mut();
            *n += 1;
            match *n {
                1 => {
                    s.advance_step(1);
                    glib::ControlFlow::Continue
                }
                2 => {
                    s.advance_step(1); // lands on Work step (with weights/elastic pose)
                    let active = {
                        let inner = s.inner.borrow();
                        inner.active_box.is_visible()
                            && inner.session.as_ref().is_some_and(|st| st.step_idx == 2)
                    };
                    assert!(active, "Active workout view / step advance failed");
                    s.stop_workout(true);
                    let cfg_file = crate::config::get_config_dir().join("config.json");
                    assert!(cfg_file.exists(), "config.json not saved");
                    let (done_cnt, pts, stars, first_unlocked) = {
                        let inner = s.inner.borrow();
                        (
                            inner.config.total_sessions_done,
                            inner.config.points,
                            inner.config.stars,
                            inner
                                .config
                                .unlocked_achievements
                                .iter()
                                .any(|id| id == "first_step"),
                        )
                    };
                    assert_eq!(done_cnt, 1, "Completed session not counted");
                    assert!(pts > 0, "Expected progression points > 0");
                    assert!(stars >= 1, "Expected progression stars >= 1");
                    assert!(first_unlocked, "Expected first_step achievement unlocked");

                    let (win, stack) = {
                        let inner = s.inner.borrow();
                        (inner.window.clone(), inner.view_stack.clone())
                    };
                    let mut max_min_w = 0;
                    for tab in ["workout", "plan", "schedule", "progress"] {
                        stack.set_visible_child_name(tab);
                        let (min_w, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
                        max_min_w = max_min_w.max(min_w);
                        assert!(
                            min_w <= 360,
                            "Tab '{tab}' minimum width {min_w}px exceeds 360px phone screen"
                        );
                    }

                    println!(
                        "PINEFIT_RUST_SMOKE_OK sessions={done_cnt} pts={pts} stars={stars} max_min_w={max_min_w}"
                    );
                    s.close_cleanly();
                    app_c.quit();
                    glib::ControlFlow::Break
                }
                _ => glib::ControlFlow::Continue,
            }
        });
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
