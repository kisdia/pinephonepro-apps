//! Native Rust GTK4 + Libadwaita stationary security camera UI for PineGuard.

use adw::prelude::*;
use gtk4::{gdk, gio, glib, pango};
use libadwaita as adw;
use std::cell::RefCell;
use std::env;
use std::fs;
use std::process::{Command, Stdio};
use std::rc::Rc;
use std::time::{Duration, Instant};

use crate::camera::{
    clear_camera_event_handler, send_sms_alert, set_camera_event_handler, CameraController,
    CameraEvent, LiveFrame,
};
use crate::config::{
    get_videos_dir_for, list_saved_media_for, load_config, new_timelapse_photo_path_for,
    sanitize_phone_number, save_config, sd_card_mount_path, CameraFacing, PineGuardConfig,
    Sensitivity, StorageLocation,
};
use crate::motion::MotionBBox;
use crate::wakelock::WakeLock;

pub const APP_ID: &str = "org.pinephone.PineGuard";
const STYLE_CSS: &str = include_str!("../style.css");

struct PineGuardInner {
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    view_stack: adw::ViewStack,

    // Monitor tab widgets
    status_pill: gtk4::Label,
    vf_stack: gtk4::Stack,
    viewfinder_pic: gtk4::Picture,
    hud_overlay: gtk4::DrawingArea,
    motion_bar: gtk4::ProgressBar,
    arm_btn: gtk4::Button,
    flip_btn: gtk4::Button,
    stealth_btn: gtk4::ToggleButton,
    rec_btn: gtk4::Button,
    timelapse_btn: gtk4::Button,
    timelapse_lbl: gtk4::Label,
    last_clip_lbl: gtk4::Label,

    // Clips tab widgets
    clips_summary_lbl: gtk4::Label,
    clips_empty_lbl: gtk4::Label,
    clips_listbox: gtk4::ListBox,

    // Settings tab widgets
    facing_row: adw::ComboRow,
    sens_row: adw::ComboRow,
    motion_pct_row: adw::SpinRow,
    arm_delay_row: adw::SpinRow,
    audio_row: adw::SwitchRow,
    post_secs_row: adw::SpinRow,
    max_clip_row: adw::SpinRow,
    wake_row: adw::SwitchRow,
    max_clips_row: adw::SpinRow,
    storage_row: adw::ComboRow,
    tl_interval_row: adw::SpinRow,
    tl_duration_row: adw::SpinRow,
    notify_row: adw::SwitchRow,
    voice_alert_row: adw::SwitchRow,
    sms_switch: adw::SwitchRow,
    sms_number_row: adw::EntryRow,
    sms_cooldown_row: adw::SpinRow,

    // State
    config: PineGuardConfig,
    controller: CameraController,
    wakelock: WakeLock,
    armed: bool,
    arm_countdown_left: u16,
    arm_timer_id: Option<glib::SourceId>,
    timelapse_active: bool,
    timelapse_photos: u32,
    timelapse_interval: Duration,
    timelapse_next_shot_at: Option<Instant>,
    timelapse_end_at: Option<Instant>,
    timelapse_timer_id: Option<glib::SourceId>,
    recording: bool,
    stealth_dim: bool,
    latest_bbox: Option<MotionBBox>,
    latest_texture: Option<gdk::MemoryTexture>,
    latest_recording: bool,
    latest_armed: bool,
    saved_events: u32,
    updating_ui: bool,
    cleaned_up: bool,
}

#[derive(Clone)]
pub struct PineGuardState {
    inner: Rc<RefCell<PineGuardInner>>,
}

impl PineGuardState {
    pub fn new(app: &adw::Application) -> Self {
        let mut config = load_config();
        config.sanitize();

        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PineGuard")
            .default_width(360)
            .default_height(680)
            .build();

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let toolbar_view = adw::ToolbarView::new();
        toast_overlay.set_child(Some(&toolbar_view));

        let header = adw::HeaderBar::new();
        let title_w = adw::WindowTitle::new("PineGuard", "Stationary Security Cam");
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

        // ================= TAB 1: MONITOR =================
        let mon_scroll = gtk4::ScrolledWindow::new();
        mon_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let mon_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        mon_box.set_margin_top(8);
        mon_box.set_margin_bottom(12);
        mon_box.set_margin_start(10);
        mon_box.set_margin_end(10);

        let status_pill = gtk4::Label::new(Some("Preview · Stationary Ready"));
        status_pill.add_css_class("pineguard-status-pill");
        status_pill.set_halign(gtk4::Align::Center);
        status_pill.set_ellipsize(pango::EllipsizeMode::End);
        mon_box.append(&status_pill);

        // Viewfinder stack: live camera feed vs Stealth Dim shield
        let vf_stack = gtk4::Stack::new();
        vf_stack.set_hhomogeneous(false);
        vf_stack.add_css_class("pineguard-viewfinder");
        vf_stack.set_overflow(gtk4::Overflow::Hidden);

        let vf_overlay = gtk4::Overlay::new();
        let viewfinder_pic = gtk4::Picture::new();
        viewfinder_pic.set_content_fit(gtk4::ContentFit::Contain);
        viewfinder_pic.set_can_shrink(true);
        viewfinder_pic.set_size_request(280, 210);
        vf_overlay.set_child(Some(&viewfinder_pic));

        let hud_overlay = gtk4::DrawingArea::new();
        hud_overlay.set_can_target(false);
        vf_overlay.add_overlay(&hud_overlay);
        vf_stack.add_named(&vf_overlay, Some("live"));

        let stealth_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        stealth_box.add_css_class("pineguard-stealth-box");
        stealth_box.set_valign(gtk4::Align::Center);
        let sh_icon = gtk4::Image::from_icon_name("security-high-symbolic");
        sh_icon.set_pixel_size(48);
        stealth_box.append(&sh_icon);
        let sh_lbl = gtk4::Label::new(Some("Stealth Dim Active\nMotion detection & mic audio running"));
        sh_lbl.set_justify(gtk4::Justification::Center);
        sh_lbl.set_wrap(true);
        sh_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        stealth_box.append(&sh_lbl);
        vf_stack.add_named(&stealth_box, Some("stealth"));
        vf_stack.set_visible_child_name("live");
        mon_box.append(&vf_stack);

        let motion_bar = gtk4::ProgressBar::new();
        motion_bar.add_css_class("pineguard-meter");
        mon_box.append(&motion_bar);

        // Primary controls
        let arm_btn = gtk4::Button::with_label("Arm Motion Guard");
        arm_btn.add_css_class("suggested-action");
        arm_btn.add_css_class("pill");
        arm_btn.set_halign(gtk4::Align::Center);
        mon_box.append(&arm_btn);

        let quick_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        quick_row.set_homogeneous(true);
        quick_row.set_hexpand(true);

        let flip_btn = gtk4::Button::with_label("Flip");
        flip_btn.add_css_class("pineguard-quick-btn");
        let stealth_btn = gtk4::ToggleButton::with_label("Dim");
        stealth_btn.add_css_class("pineguard-quick-btn");
        let rec_btn = gtk4::Button::with_label("Rec");
        rec_btn.add_css_class("pineguard-quick-btn");
        quick_row.append(&flip_btn);
        quick_row.append(&stealth_btn);
        quick_row.append(&rec_btn);
        mon_box.append(&quick_row);

        let timelapse_btn = gtk4::Button::with_label("Start Timelapse");
        timelapse_btn.add_css_class("pill");
        timelapse_btn.set_halign(gtk4::Align::Center);
        mon_box.append(&timelapse_btn);

        let timelapse_lbl = gtk4::Label::new(None);
        timelapse_lbl.set_wrap(true);
        timelapse_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        timelapse_lbl.set_justify(gtk4::Justification::Center);
        timelapse_lbl.add_css_class("dim-label");
        timelapse_lbl.set_visible(false);
        mon_box.append(&timelapse_lbl);

        let last_clip_lbl = gtk4::Label::new(Some("Stationary mode · MP4 video + AAC mic voice"));
        last_clip_lbl.set_wrap(true);
        last_clip_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        last_clip_lbl.set_justify(gtk4::Justification::Center);
        last_clip_lbl.add_css_class("dim-label");
        mon_box.append(&last_clip_lbl);

        mon_scroll.set_child(Some(&mon_box));
        view_stack.add_titled_with_icon(
            &mon_scroll,
            Some("monitor"),
            "Monitor",
            "camera-video-symbolic",
        );

        // ================= TAB 2: RECORDED CLIPS =================
        let clips_scroll = gtk4::ScrolledWindow::new();
        clips_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let clips_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        clips_box.set_margin_top(10);
        clips_box.set_margin_bottom(14);
        clips_box.set_margin_start(10);
        clips_box.set_margin_end(10);

        let clips_top = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        let clips_summary_lbl = gtk4::Label::new(Some("0 clips saved"));
        clips_summary_lbl.set_hexpand(true);
        clips_summary_lbl.set_halign(gtk4::Align::Start);
        clips_summary_lbl.set_ellipsize(pango::EllipsizeMode::End);
        clips_top.append(&clips_summary_lbl);

        let clear_clips_btn = gtk4::Button::with_label("Clear All");
        clear_clips_btn.add_css_class("destructive-action");
        clips_top.append(&clear_clips_btn);
        clips_box.append(&clips_top);

        let clips_empty_lbl = gtk4::Label::new(Some("No motion clips recorded yet."));
        clips_empty_lbl.set_halign(gtk4::Align::Start);
        clips_empty_lbl.add_css_class("dim-label");
        clips_box.append(&clips_empty_lbl);

        let clips_listbox = gtk4::ListBox::new();
        clips_listbox.set_selection_mode(gtk4::SelectionMode::None);
        clips_listbox.add_css_class("boxed-list");
        clips_box.append(&clips_listbox);

        clips_scroll.set_child(Some(&clips_box));
        view_stack.add_titled_with_icon(
            &clips_scroll,
            Some("clips"),
            "Clips",
            "folder-videos-symbolic",
        );

        // ================= TAB 3: SETTINGS =================
        let set_scroll = gtk4::ScrolledWindow::new();
        set_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let set_box = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        set_box.set_margin_top(10);
        set_box.set_margin_bottom(16);
        set_box.set_margin_start(10);
        set_box.set_margin_end(10);

        let grp_cam = adw::PreferencesGroup::new();
        grp_cam.set_title("Camera &amp; Motion");

        let facing_model = gtk4::StringList::new(&["Rear (Main)", "Front (Selfie)"]);
        let facing_row = adw::ComboRow::builder()
            .title("Camera")
            .model(&facing_model)
            .selected(config.facing.to_index())
            .build();
        grp_cam.add(&facing_row);

        let sens_model = gtk4::StringList::new(&["Low", "Medium", "High"]);
        let sens_row = adw::ComboRow::builder()
            .title("Pixel Sensitivity")
            .subtitle("Per-pixel light change")
            .model(&sens_model)
            .selected(config.sensitivity.to_index())
            .build();
        grp_cam.add(&sens_row);

        let motion_pct_row = adw::SpinRow::with_range(1.0, 80.0, 1.0);
        motion_pct_row.set_title("Motion Trigger (%)");
        motion_pct_row.set_subtitle("Ignore motion below this %");
        motion_pct_row.set_digits(0);
        motion_pct_row.set_value(config.motion_threshold_pct);
        grp_cam.add(&motion_pct_row);

        let arm_delay_row = adw::SpinRow::with_range(0.0, 120.0, 5.0);
        arm_delay_row.set_title("Arm Delay (sec)");
        arm_delay_row.set_subtitle("Countdown before arming");
        arm_delay_row.set_digits(0);
        arm_delay_row.set_value(f64::from(config.arm_delay_secs));
        grp_cam.add(&arm_delay_row);

        let post_secs_row = adw::SpinRow::with_range(5.0, 60.0, 5.0);
        post_secs_row.set_title("Tail Hold (sec)");
        post_secs_row.set_value(f64::from(config.post_motion_secs));
        grp_cam.add(&post_secs_row);

        let max_clip_row = adw::SpinRow::with_range(20.0, 300.0, 10.0);
        max_clip_row.set_title("Max Clip (sec)");
        max_clip_row.set_value(f64::from(config.max_clip_secs));
        grp_cam.add(&max_clip_row);

        set_box.append(&grp_cam);

        let grp_rec = adw::PreferencesGroup::new();
        grp_rec.set_title("Audio, Awake &amp; Storage");

        let audio_row = adw::SwitchRow::builder()
            .title("Record Voice Audio")
            .subtitle("Capture microphone alongside video")
            .active(config.record_audio)
            .build();
        grp_rec.add(&audio_row);

        let wake_row = adw::SwitchRow::builder()
            .title("Stay Open &amp; Awake")
            .subtitle("Prevent sleep while monitoring")
            .active(config.keep_awake)
            .build();
        grp_rec.add(&wake_row);

        let notify_row = adw::SwitchRow::builder()
            .title("Motion Notification")
            .active(config.notify_on_motion)
            .build();
        grp_rec.add(&notify_row);

        let voice_alert_row = adw::SwitchRow::builder()
            .title("Spoken Deterrent")
            .subtitle("Play TTS warning on trigger")
            .active(config.voice_alert)
            .build();
        grp_rec.add(&voice_alert_row);

        let max_clips_row = adw::SpinRow::with_range(5.0, 200.0, 5.0);
        max_clips_row.set_title("Max Saved Clips");
        max_clips_row.set_value(config.max_clips as f64);
        grp_rec.add(&max_clips_row);

        let storage_model = gtk4::StringList::new(&["Internal", "SD Card (/media/sd)"]);
        let storage_selected = if config.storage == StorageLocation::SdCard && sd_card_mount_path().is_some() {
            1
        } else {
            0
        };
        let storage_row = adw::ComboRow::builder()
            .title("Save Location")
            .subtitle("Store videos &amp; photos on SD")
            .model(&storage_model)
            .selected(storage_selected)
            .build();
        grp_rec.add(&storage_row);

        set_box.append(&grp_rec);

        let grp_tl = adw::PreferencesGroup::new();
        grp_tl.set_title("Timelapse Photos");

        let tl_interval_row = adw::SpinRow::with_range(1.0, 120.0, 1.0);
        tl_interval_row.set_title("Interval (min)");
        tl_interval_row.set_subtitle("Take photo every X minutes");
        tl_interval_row.set_digits(0);
        tl_interval_row.set_value(f64::from(config.timelapse_interval_mins));
        grp_tl.add(&tl_interval_row);

        let tl_duration_row = adw::SpinRow::with_range(0.0, 72.0, 1.0);
        tl_duration_row.set_title("Duration (hours)");
        tl_duration_row.set_subtitle("0 = run until stopped");
        tl_duration_row.set_digits(0);
        tl_duration_row.set_value(f64::from(config.timelapse_duration_hours));
        grp_tl.add(&tl_duration_row);

        set_box.append(&grp_tl);

        let grp_sms = adw::PreferencesGroup::new();
        grp_sms.set_title("SMS Text Alerts");

        let sms_switch = adw::SwitchRow::builder()
            .title("Send Alert SMS")
            .subtitle("Text number on motion")
            .active(config.sms_alert_enabled)
            .build();
        grp_sms.add(&sms_switch);

        let sms_number_row = adw::EntryRow::builder()
            .title("Alert Number")
            .text(&config.sms_phone_number)
            .input_purpose(gtk4::InputPurpose::Phone)
            .build();
        grp_sms.add(&sms_number_row);

        let sms_cooldown_row = adw::SpinRow::with_range(30.0, 600.0, 30.0);
        sms_cooldown_row.set_title("SMS Cooldown (sec)");
        sms_cooldown_row.set_subtitle("Wait between alert texts");
        sms_cooldown_row.set_digits(0);
        sms_cooldown_row.set_value(f64::from(config.sms_cooldown_secs));
        grp_sms.add(&sms_cooldown_row);

        let sms_test_row = adw::ActionRow::builder()
            .title("Test Alert SMS")
            .subtitle("Send a test text via modem")
            .build();
        let sms_test_btn = gtk4::Button::with_label("Send");
        sms_test_btn.set_valign(gtk4::Align::Center);
        sms_test_row.add_suffix(&sms_test_btn);
        grp_sms.add(&sms_test_row);

        set_box.append(&grp_sms);
        set_scroll.set_child(Some(&set_box));
        view_stack.add_titled_with_icon(
            &set_scroll,
            Some("settings"),
            "Settings",
            "preferences-system-symbolic",
        );

        let controller = CameraController::spawn(&config);
        let wakelock = WakeLock::new(app);

        let state = Self {
            inner: Rc::new(RefCell::new(PineGuardInner {
                window,
                toast_overlay,
                view_stack,
                status_pill,
                vf_stack,
                viewfinder_pic,
                hud_overlay,
                motion_bar,
                arm_btn,
                flip_btn,
                stealth_btn,
                rec_btn,
                timelapse_btn,
                timelapse_lbl,
                last_clip_lbl,
                clips_summary_lbl,
                clips_empty_lbl,
                clips_listbox,
                facing_row,
                sens_row,
                motion_pct_row,
                arm_delay_row,
                audio_row,
                post_secs_row,
                max_clip_row,
                wake_row,
                max_clips_row,
                storage_row,
                tl_interval_row,
                tl_duration_row,
                notify_row,
                voice_alert_row,
                sms_switch,
                sms_number_row,
                sms_cooldown_row,
                config,
                controller,
                wakelock,
                armed: false,
                arm_countdown_left: 0,
                arm_timer_id: None,
                timelapse_active: false,
                timelapse_photos: 0,
                timelapse_interval: Duration::from_secs(300),
                timelapse_next_shot_at: None,
                timelapse_end_at: None,
                timelapse_timer_id: None,
                recording: false,
                stealth_dim: false,
                latest_bbox: None,
                latest_texture: None,
                latest_recording: false,
                latest_armed: false,
                saved_events: 0,
                updating_ui: false,
                cleaned_up: false,
            })),
        };

        state.setup_signals(clear_clips_btn, sms_test_btn);
        state.sync_wakelock();
        state.refresh_clips_list();
        state
    }

    pub fn present(&self) {
        self.inner.borrow().window.present();
    }

    pub fn close_cleanly(&self) {
        clear_camera_event_handler();
        let win = {
            let mut inner = self.inner.borrow_mut();
            inner.cleaned_up = true;
            if let Some(id) = inner.arm_timer_id.take() {
                id.remove();
            }
            if let Some(id) = inner.timelapse_timer_id.take() {
                id.remove();
            }
            inner.arm_countdown_left = 0;
            inner.timelapse_active = false;
            inner.wakelock.release();
            inner.controller.shutdown();
            inner.window.clone()
        };
        win.close();
    }

    fn setup_signals(&self, clear_clips_btn: gtk4::Button, sms_test_btn: gtk4::Button) {
        let s_ev = self.clone();
        set_camera_event_handler(move |ev| s_ev.handle_camera_event(ev));

        let (
            window,
            hud_overlay,
            arm_btn,
            flip_btn,
            stealth_btn,
            rec_btn,
            timelapse_btn,
            facing_row,
            sens_row,
            motion_pct_row,
            arm_delay_row,
            audio_row,
            post_secs_row,
            max_clip_row,
            wake_row,
            max_clips_row,
            storage_row,
            tl_interval_row,
            tl_duration_row,
            notify_row,
            voice_alert_row,
            sms_switch,
            sms_number_row,
            sms_cooldown_row,
        ) = {
            let inner = self.inner.borrow();
            (
                inner.window.clone(),
                inner.hud_overlay.clone(),
                inner.arm_btn.clone(),
                inner.flip_btn.clone(),
                inner.stealth_btn.clone(),
                inner.rec_btn.clone(),
                inner.timelapse_btn.clone(),
                inner.facing_row.clone(),
                inner.sens_row.clone(),
                inner.motion_pct_row.clone(),
                inner.arm_delay_row.clone(),
                inner.audio_row.clone(),
                inner.post_secs_row.clone(),
                inner.max_clip_row.clone(),
                inner.wake_row.clone(),
                inner.max_clips_row.clone(),
                inner.storage_row.clone(),
                inner.tl_interval_row.clone(),
                inner.tl_duration_row.clone(),
                inner.notify_row.clone(),
                inner.voice_alert_row.clone(),
                inner.sms_switch.clone(),
                inner.sms_number_row.clone(),
                inner.sms_cooldown_row.clone(),
            )
        };

        // Motion bounding-box & REC indicator overlay on top of live viewfinder
        let s_hud = self.clone();
        hud_overlay.set_draw_func(move |_da, cr, w, h| {
            let inner = s_hud.inner.borrow();
            let fw = f64::from(w);
            let fh = f64::from(h);
            if let Some(bbox) = inner.latest_bbox {
                let x = bbox.x0 * fw;
                let y = bbox.y0 * fh;
                let bw = ((bbox.x1 - bbox.x0) * fw).max(16.0);
                let bh = ((bbox.y1 - bbox.y0) * fh).max(16.0);
                if inner.latest_recording {
                    cr.set_source_rgba(0.95, 0.22, 0.24, 0.92);
                } else if inner.latest_armed {
                    cr.set_source_rgba(0.24, 0.85, 0.55, 0.92);
                } else {
                    cr.set_source_rgba(0.98, 0.80, 0.25, 0.85);
                }
                cr.set_line_width(2.5);
                cr.rectangle(x, y, bw, bh);
                let _ = cr.stroke();
            }
            if inner.latest_recording {
                cr.set_source_rgba(0.92, 0.16, 0.20, 0.95);
                cr.arc(18.0, 18.0, 7.0, 0.0, std::f64::consts::TAU);
                let _ = cr.fill();
            }
        });

        let s = self.clone();
        arm_btn.connect_clicked(move |_| s.toggle_armed());

        let s = self.clone();
        flip_btn.connect_clicked(move |_| {
            let next_facing = {
                let inner = s.inner.borrow();
                match inner.config.facing {
                    CameraFacing::Rear => CameraFacing::Front,
                    CameraFacing::Front => CameraFacing::Rear,
                }
            };
            let facing_row_c = {
                let mut inner = s.inner.borrow_mut();
                inner.config.facing = next_facing;
                let cfg = inner.config.clone();
                let _ = save_config(&cfg);
                inner.controller.update_config(&cfg);
                inner.updating_ui = true;
                inner.facing_row.clone()
            };
            facing_row_c.set_selected(next_facing.to_index());
            s.inner.borrow_mut().updating_ui = false;
        });

        let s = self.clone();
        stealth_btn.connect_toggled(move |btn| {
            let on = btn.is_active();
            let vf_stack = {
                let mut inner = s.inner.borrow_mut();
                inner.stealth_dim = on;
                inner.vf_stack.clone()
            };
            vf_stack.set_visible_child_name(if on { "stealth" } else { "live" });
        });

        let s = self.clone();
        rec_btn.connect_clicked(move |_| {
            s.inner.borrow().controller.toggle_manual_record();
        });

        let s = self.clone();
        timelapse_btn.connect_clicked(move |_| s.toggle_timelapse());

        let s = self.clone();
        clear_clips_btn.connect_clicked(move |_| s.confirm_clear_all());

        let s = self.clone();
        facing_row.connect_selected_notify(move |r| {
            if s.inner.borrow().updating_ui {
                return;
            }
            let mut inner = s.inner.borrow_mut();
            inner.config.facing = CameraFacing::from_index(r.selected());
            let cfg = inner.config.clone();
            let _ = save_config(&cfg);
            inner.controller.update_config(&cfg);
        });

        let s = self.clone();
        sens_row.connect_selected_notify(move |r| {
            if s.inner.borrow().updating_ui {
                return;
            }
            let mut inner = s.inner.borrow_mut();
            inner.config.sensitivity = Sensitivity::from_index(r.selected());
            let cfg = inner.config.clone();
            let _ = save_config(&cfg);
            inner.controller.update_config(&cfg);
        });

        macro_rules! bind_switch {
            ($row:expr, $field:ident) => {
                let s = self.clone();
                $row.connect_active_notify(move |r| {
                    if s.inner.borrow().updating_ui {
                        return;
                    }
                    {
                        let mut inner = s.inner.borrow_mut();
                        inner.config.$field = r.is_active();
                        let cfg = inner.config.clone();
                        let _ = save_config(&cfg);
                        inner.controller.update_config(&cfg);
                    }
                    s.sync_wakelock();
                });
            };
        }
        bind_switch!(audio_row, record_audio);
        bind_switch!(wake_row, keep_awake);
        bind_switch!(notify_row, notify_on_motion);
        bind_switch!(voice_alert_row, voice_alert);
        bind_switch!(sms_switch, sms_alert_enabled);

        let s = self.clone();
        motion_pct_row.connect_value_notify(move |r| {
            if s.inner.borrow().updating_ui {
                return;
            }
            let mut inner = s.inner.borrow_mut();
            inner.config.motion_threshold_pct = r.value().round();
            inner.config.sanitize();
            let cfg = inner.config.clone();
            let _ = save_config(&cfg);
            inner.controller.update_config(&cfg);
        });

        macro_rules! bind_spin_u16 {
            ($row:expr, $field:ident) => {
                let s = self.clone();
                $row.connect_value_notify(move |r| {
                    if s.inner.borrow().updating_ui {
                        return;
                    }
                    let mut inner = s.inner.borrow_mut();
                    inner.config.$field = r.value().round() as u16;
                    inner.config.sanitize();
                    let cfg = inner.config.clone();
                    let _ = save_config(&cfg);
                    inner.controller.update_config(&cfg);
                });
            };
        }
        bind_spin_u16!(arm_delay_row, arm_delay_secs);
        bind_spin_u16!(post_secs_row, post_motion_secs);
        bind_spin_u16!(max_clip_row, max_clip_secs);
        bind_spin_u16!(tl_interval_row, timelapse_interval_mins);
        bind_spin_u16!(tl_duration_row, timelapse_duration_hours);
        bind_spin_u16!(sms_cooldown_row, sms_cooldown_secs);

        let s = self.clone();
        storage_row.connect_selected_notify(move |r| {
            if s.inner.borrow().updating_ui {
                return;
            }
            let want_sd = StorageLocation::from_index(r.selected()) == StorageLocation::SdCard;
            if want_sd && sd_card_mount_path().is_none() {
                let row_c = {
                    let mut inner = s.inner.borrow_mut();
                    inner.updating_ui = true;
                    inner.config.storage = StorageLocation::Internal;
                    let cfg = inner.config.clone();
                    let _ = save_config(&cfg);
                    inner.controller.update_config(&cfg);
                    inner.storage_row.clone()
                };
                row_c.set_selected(0);
                s.inner.borrow_mut().updating_ui = false;
                s.show_toast("SD card not mounted at /media/sd");
                return;
            }
            let next_storage = StorageLocation::from_index(r.selected());
            {
                let mut inner = s.inner.borrow_mut();
                inner.config.storage = next_storage;
                let cfg = inner.config.clone();
                let _ = save_config(&cfg);
                inner.controller.update_config(&cfg);
            }
            s.refresh_clips_list();
            s.show_toast(if next_storage == StorageLocation::SdCard {
                "Saving clips & photos to SD card"
            } else {
                "Saving clips & photos to Internal storage"
            });
        });

        let s = self.clone();
        max_clips_row.connect_value_notify(move |r| {
            if s.inner.borrow().updating_ui {
                return;
            }
            let mut inner = s.inner.borrow_mut();
            inner.config.max_clips = r.value().round() as usize;
            inner.config.sanitize();
            let cfg = inner.config.clone();
            let _ = save_config(&cfg);
            inner.controller.update_config(&cfg);
        });

        let s = self.clone();
        sms_number_row.connect_changed(move |r| {
            if s.inner.borrow().updating_ui {
                return;
            }
            let mut inner = s.inner.borrow_mut();
            inner.config.sms_phone_number = sanitize_phone_number(&r.text());
            let cfg = inner.config.clone();
            let _ = save_config(&cfg);
            inner.controller.update_config(&cfg);
        });

        let s = self.clone();
        sms_test_btn.connect_clicked(move |_| {
            let num = s.inner.borrow().config.sms_phone_number.clone();
            let digit_cnt = num.chars().filter(|c| c.is_ascii_digit()).count();
            if digit_cnt < 3 {
                s.show_toast("Enter a valid phone number first");
                return;
            }
            s.show_toast("Sending test SMS…");
            let s_done = s.clone();
            glib::spawn_future_local(async move {
                let res = gio::spawn_blocking(move || {
                    match send_sms_alert(&num, "PineGuard Test: Alert SMS is working.") {
                        Ok(msg) | Err(msg) => msg,
                    }
                })
                .await
                .unwrap_or_else(|_| "Failed to run SMS test".to_string());
                if !s_done.inner.borrow().cleaned_up {
                    s_done.show_toast(&res);
                }
            });
        });

        let s_close = self.clone();
        window.connect_close_request(move |_| {
            clear_camera_event_handler();
            let mut inner = s_close.inner.borrow_mut();
            inner.cleaned_up = true;
            if let Some(id) = inner.arm_timer_id.take() {
                id.remove();
            }
            if let Some(id) = inner.timelapse_timer_id.take() {
                id.remove();
            }
            inner.arm_countdown_left = 0;
            inner.timelapse_active = false;
            inner.wakelock.release();
            inner.controller.shutdown();
            glib::Propagation::Proceed
        });
    }

    fn toggle_timelapse(&self) {
        let active = self.inner.borrow().timelapse_active;
        if active {
            self.stop_timelapse(false);
        } else {
            self.start_timelapse();
        }
    }

    fn trigger_timelapse_shot(&self) {
        let (recording, tex_opt, storage) = {
            let inner = self.inner.borrow();
            (
                inner.recording,
                inner.latest_texture.clone(),
                inner.config.storage,
            )
        };
        if recording {
            if let Some(tex) = tex_opt {
                let path = new_timelapse_photo_path_for(storage, "png");
                if tex.save_to_png(&path).is_ok() {
                    let (btn, last_lbl, count) = {
                        let mut inner = self.inner.borrow_mut();
                        inner.timelapse_photos += 1;
                        (
                            inner.timelapse_btn.clone(),
                            inner.last_clip_lbl.clone(),
                            inner.timelapse_photos,
                        )
                    };
                    btn.set_label(&format!("Stop Timelapse ({count})"));
                    let fname = path
                        .file_name()
                        .map(|n| n.to_string_lossy().into_owned())
                        .unwrap_or_default();
                    last_lbl.set_label(&format!("Timelapse: {fname}"));
                    self.refresh_clips_list();
                }
            }
            return;
        }
        self.inner.borrow().controller.capture_timelapse_photo();
    }

    fn start_timelapse(&self) {
        let now = Instant::now();
        let (interval, duration_hours, tl_btn, tl_lbl) = {
            let mut inner = self.inner.borrow_mut();
            if let Some(id) = inner.timelapse_timer_id.take() {
                id.remove();
            }
            let interval_secs = env::var("PINEGUARD_TEST_TL_INTERVAL_SECS")
                .ok()
                .and_then(|v| v.parse::<u64>().ok())
                .filter(|&v| v > 0)
                .unwrap_or_else(|| u64::from(inner.config.timelapse_interval_mins) * 60);
            let interval = Duration::from_secs(interval_secs);
            let duration_hours = inner.config.timelapse_duration_hours;
            let end_at = if duration_hours == 0 {
                None
            } else {
                Some(now + Duration::from_secs(u64::from(duration_hours) * 3600))
            };
            inner.timelapse_active = true;
            inner.timelapse_photos = 0;
            inner.timelapse_interval = interval;
            inner.timelapse_next_shot_at = Some(now + interval);
            inner.timelapse_end_at = end_at;
            (
                interval,
                duration_hours,
                inner.timelapse_btn.clone(),
                inner.timelapse_lbl.clone(),
            )
        };

        tl_btn.set_label("Stop Timelapse (0)");
        tl_btn.add_css_class("destructive-action");
        tl_lbl.set_visible(true);
        let rem_str = if duration_hours == 0 {
            "Until stopped".to_string()
        } else {
            format!("{duration_hours}h limit")
        };
        let s_m = interval.as_secs() / 60;
        let s_s = interval.as_secs() % 60;
        tl_lbl.set_label(&format!("Timelapse: 0 photos · Next {s_m:02}:{s_s:02} · {rem_str}"));
        self.sync_wakelock();
        self.trigger_timelapse_shot();

        let s = self.clone();
        let id = glib::timeout_add_seconds_local(1, move || {
            let now = Instant::now();
            let (cleaned, active, shot_due, end_due, photos, next_secs, end_secs, lbl) = {
                let mut inner = s.inner.borrow_mut();
                if inner.cleaned_up || !inner.timelapse_active {
                    inner.timelapse_timer_id = None;
                    return glib::ControlFlow::Break;
                }
                let end_due = inner.timelapse_end_at.is_some_and(|e| now >= e);
                if end_due {
                    (
                        inner.cleaned_up,
                        inner.timelapse_active,
                        false,
                        true,
                        inner.timelapse_photos,
                        0u64,
                        None,
                        inner.timelapse_lbl.clone(),
                    )
                } else {
                    let shot_due = inner.timelapse_next_shot_at.is_some_and(|n| now >= n);
                    if shot_due {
                        inner.timelapse_next_shot_at = Some(now + inner.timelapse_interval);
                    }
                    let next_s = inner
                        .timelapse_next_shot_at
                        .map(|n| n.saturating_duration_since(now).as_secs())
                        .unwrap_or(0);
                    let end_s = inner
                        .timelapse_end_at
                        .map(|e| e.saturating_duration_since(now).as_secs());
                    (
                        inner.cleaned_up,
                        inner.timelapse_active,
                        shot_due,
                        false,
                        inner.timelapse_photos,
                        next_s,
                        end_s,
                        inner.timelapse_lbl.clone(),
                    )
                }
            };
            if cleaned || !active {
                return glib::ControlFlow::Break;
            }
            if end_due {
                s.stop_timelapse(true);
                return glib::ControlFlow::Break;
            }
            if shot_due {
                s.trigger_timelapse_shot();
            }
            let rem_text = match end_secs {
                None => "Until stopped".to_string(),
                Some(sec) => format!("Ends {:02}:{:02}", sec / 3600, (sec % 3600) / 60),
            };
            lbl.set_label(&format!(
                "Timelapse: {photos} photos · Next {:02}:{:02} · {rem_text}",
                next_secs / 60,
                next_secs % 60
            ));
            glib::ControlFlow::Continue
        });
        self.inner.borrow_mut().timelapse_timer_id = Some(id);
    }

    fn stop_timelapse(&self, completed: bool) {
        let (tl_btn, tl_lbl, photos) = {
            let mut inner = self.inner.borrow_mut();
            if let Some(id) = inner.timelapse_timer_id.take() {
                id.remove();
            }
            inner.timelapse_active = false;
            inner.timelapse_next_shot_at = None;
            inner.timelapse_end_at = None;
            (
                inner.timelapse_btn.clone(),
                inner.timelapse_lbl.clone(),
                inner.timelapse_photos,
            )
        };
        tl_btn.set_label("Start Timelapse");
        tl_btn.remove_css_class("destructive-action");
        tl_lbl.set_visible(false);
        self.sync_wakelock();
        if completed {
            self.show_toast(&format!("Timelapse complete ({photos} photos)"));
        }
    }

    fn cancel_arm_countdown(&self) {
        let mut inner = self.inner.borrow_mut();
        if let Some(id) = inner.arm_timer_id.take() {
            id.remove();
        }
        inner.arm_countdown_left = 0;
    }

    fn start_arm_countdown(&self, secs: u16) {
        self.cancel_arm_countdown();
        let (arm_btn, status_pill) = {
            let mut inner = self.inner.borrow_mut();
            inner.arm_countdown_left = secs;
            (inner.arm_btn.clone(), inner.status_pill.clone())
        };
        arm_btn.set_label(&format!("Cancel Arm ({secs}s)"));
        arm_btn.remove_css_class("suggested-action");
        arm_btn.add_css_class("destructive-action");

        status_pill.set_label(&format!("Arming in {:02}:{:02}", secs / 60, secs % 60));
        status_pill.remove_css_class("pineguard-rec");
        status_pill.remove_css_class("pineguard-armed");
        status_pill.add_css_class("pineguard-warmup");
        self.sync_wakelock();

        let s = self.clone();
        let id = glib::timeout_add_seconds_local(1, move || {
            let (cleaned, left) = {
                let mut inner = s.inner.borrow_mut();
                if inner.cleaned_up || inner.arm_countdown_left == 0 {
                    inner.arm_timer_id = None;
                    return glib::ControlFlow::Break;
                }
                inner.arm_countdown_left -= 1;
                if inner.arm_countdown_left == 0 {
                    inner.arm_timer_id = None;
                }
                (inner.cleaned_up, inner.arm_countdown_left)
            };
            if cleaned {
                return glib::ControlFlow::Break;
            }
            if left == 0 {
                s.set_armed(true);
                return glib::ControlFlow::Break;
            }
            let (btn, pill) = {
                let inner = s.inner.borrow();
                (inner.arm_btn.clone(), inner.status_pill.clone())
            };
            btn.set_label(&format!("Cancel Arm ({left}s)"));
            pill.set_label(&format!("Arming in {:02}:{:02}", left / 60, left % 60));
            glib::ControlFlow::Continue
        });
        self.inner.borrow_mut().arm_timer_id = Some(id);
    }

    pub fn set_armed(&self, armed: bool) {
        self.cancel_arm_countdown();
        let (arm_btn, status_pill) = {
            let mut inner = self.inner.borrow_mut();
            inner.armed = armed;
            inner.controller.set_armed(armed);
            (inner.arm_btn.clone(), inner.status_pill.clone())
        };
        if armed {
            arm_btn.set_label("Disarm Guard");
            arm_btn.remove_css_class("suggested-action");
            arm_btn.add_css_class("destructive-action");
        } else {
            arm_btn.set_label("Arm Motion Guard");
            arm_btn.remove_css_class("destructive-action");
            arm_btn.add_css_class("suggested-action");
            status_pill.remove_css_class("pineguard-warmup");
        }
        self.sync_wakelock();
    }

    fn toggle_armed(&self) {
        let (armed, countdown_left, delay_secs) = {
            let inner = self.inner.borrow();
            (
                inner.armed,
                inner.arm_countdown_left,
                inner.config.arm_delay_secs,
            )
        };
        if armed || countdown_left > 0 {
            self.set_armed(false);
        } else if delay_secs == 0 {
            self.set_armed(true);
        } else {
            self.start_arm_countdown(delay_secs);
        }
    }

    fn sync_wakelock(&self) {
        let mut inner = self.inner.borrow_mut();
        let want_awake = inner.config.keep_awake
            && (inner.armed
                || inner.recording
                || inner.arm_countdown_left > 0
                || inner.timelapse_active);
        let win = inner.window.clone();
        if want_awake {
            inner.wakelock.acquire(&win);
        } else {
            inner.wakelock.release();
        }
    }

    fn handle_camera_event(&self, ev: CameraEvent) {
        if self.inner.borrow().cleaned_up {
            return;
        }
        match ev {
            CameraEvent::Frame(frame) => self.on_live_frame(frame),
            CameraEvent::RecordingStarted(path) => {
                let (rec_btn, last_lbl) = {
                    let mut inner = self.inner.borrow_mut();
                    inner.recording = true;
                    (inner.rec_btn.clone(), inner.last_clip_lbl.clone())
                };
                rec_btn.set_label("Stop");
                let fname = path
                    .file_name()
                    .map(|n| n.to_string_lossy().into_owned())
                    .unwrap_or_default();
                last_lbl.set_label(&format!("Recording: {fname}"));
                self.sync_wakelock();
            }
            CameraEvent::RecordingSaved { path, clips_pruned } => {
                let (rec_btn, last_lbl) = {
                    let mut inner = self.inner.borrow_mut();
                    inner.recording = false;
                    inner.saved_events += 1;
                    (inner.rec_btn.clone(), inner.last_clip_lbl.clone())
                };
                rec_btn.set_label("Rec");
                let fname = path
                    .file_name()
                    .map(|n| n.to_string_lossy().into_owned())
                    .unwrap_or_default();
                let size_kb = fs::metadata(&path).map(|m| m.len() / 1024).unwrap_or(0);
                last_lbl.set_label(&format!("Saved: {fname} ({size_kb} KB)"));
                self.sync_wakelock();
                self.refresh_clips_list();
                if clips_pruned > 0 {
                    self.show_toast(&format!("Saved {fname} (pruned {clips_pruned} old clip(s))"));
                } else {
                    self.show_toast(&format!("Saved {fname}"));
                }
            }
            CameraEvent::TimelapseSaved { path } => {
                let (tl_active, tl_btn, last_lbl, count) = {
                    let mut inner = self.inner.borrow_mut();
                    inner.timelapse_photos += 1;
                    (
                        inner.timelapse_active,
                        inner.timelapse_btn.clone(),
                        inner.last_clip_lbl.clone(),
                        inner.timelapse_photos,
                    )
                };
                if tl_active {
                    tl_btn.set_label(&format!("Stop Timelapse ({count})"));
                }
                let fname = path
                    .file_name()
                    .map(|n| n.to_string_lossy().into_owned())
                    .unwrap_or_default();
                let size_kb = fs::metadata(&path).map(|m| m.len() / 1024).unwrap_or(0);
                last_lbl.set_label(&format!("Timelapse: {fname} ({size_kb} KB)"));
                self.refresh_clips_list();
            }
            CameraEvent::SmsStatus(msg) => {
                self.show_toast(&msg);
            }
            CameraEvent::Error(msg) => {
                self.show_toast(&msg);
            }
        }
    }

    fn on_live_frame(&self, frame: LiveFrame) {
        let bytes = glib::Bytes::from_owned(frame.bgra);
        let tex = gdk::MemoryTexture::new(
            frame.width,
            frame.height,
            gdk::MemoryFormat::B8g8r8a8Premultiplied,
            &bytes,
            frame.stride,
        );
        let (pic, hud, pill, bar, stealth, threshold, countdown_left) = {
            let mut inner = self.inner.borrow_mut();
            inner.latest_bbox = frame.bbox;
            inner.latest_texture = Some(tex.clone());
            inner.latest_recording = frame.recording;
            inner.latest_armed = frame.armed;
            (
                inner.viewfinder_pic.clone(),
                inner.hud_overlay.clone(),
                inner.status_pill.clone(),
                inner.motion_bar.clone(),
                inner.stealth_dim,
                inner.config.motion_threshold_pct.max(1.0),
                inner.arm_countdown_left,
            )
        };

        if !stealth {
            pic.set_paintable(Some(&tex));
            hud.queue_draw();
        }
        bar.set_fraction((frame.changed_pct / threshold).clamp(0.0, 1.0));

        if countdown_left == 0 || frame.recording {
            pill.set_label(&frame.status_text);
            pill.remove_css_class("pineguard-rec");
            pill.remove_css_class("pineguard-armed");
            pill.remove_css_class("pineguard-warmup");
            if frame.recording {
                pill.add_css_class("pineguard-rec");
            } else if frame.armed && frame.warmup_left > 0 {
                pill.add_css_class("pineguard-warmup");
            } else if frame.armed {
                pill.add_css_class("pineguard-armed");
            }
        }
    }

    fn refresh_clips_list(&self) {
        let (lb, summary_lbl, empty_lbl, storage) = {
            let inner = self.inner.borrow();
            (
                inner.clips_listbox.clone(),
                inner.clips_summary_lbl.clone(),
                inner.clips_empty_lbl.clone(),
                inner.config.storage,
            )
        };
        while let Some(child) = lb.first_child() {
            lb.remove(&child);
        }

        let items = list_saved_media_for(storage);
        let total_mb: f64 = items.iter().map(|c| c.size_bytes as f64).sum::<f64>() / (1024.0 * 1024.0);
        let sd_suffix = if storage == StorageLocation::SdCard && sd_card_mount_path().is_some() {
            " · SD"
        } else {
            ""
        };
        summary_lbl.set_label(&format!("{} items ({:.1} MB){}", items.len(), total_mb, sd_suffix));
        empty_lbl.set_visible(items.is_empty());
        lb.set_visible(!items.is_empty());

        for item in items {
            let title = glib::markup_escape_text(&item.name);
            let kb = (item.size_bytes as f64) / 1024.0;
            let kind_str = if item.is_photo {
                "Timelapse Photo"
            } else {
                "MP4 + Audio"
            };
            let sub = glib::markup_escape_text(&format!("{kb:.0} KB · {kind_str}"));
            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title(title)
                .subtitle(sub)
                .build();

            let open_icon = if item.is_photo {
                "image-x-generic-symbolic"
            } else {
                "media-playback-start-symbolic"
            };
            let play_btn = gtk4::Button::from_icon_name(open_icon);
            play_btn.set_valign(gtk4::Align::Center);
            play_btn.add_css_class("flat");
            let p_play = item.path.clone();
            play_btn.connect_clicked(move |_| {
                let _ = Command::new("gio")
                    .arg("open")
                    .arg(&p_play)
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .spawn();
            });
            row.add_suffix(&play_btn);

            let del_btn = gtk4::Button::from_icon_name("user-trash-symbolic");
            del_btn.set_valign(gtk4::Align::Center);
            del_btn.add_css_class("flat");
            let s_del = self.clone();
            let p_del = item.path.clone();
            del_btn.connect_clicked(move |_| {
                let _ = fs::remove_file(&p_del);
                s_del.refresh_clips_list();
            });
            row.add_suffix(&del_btn);

            lb.append(&row);
        }
    }

    fn confirm_clear_all(&self) {
        let storage = self.inner.borrow().config.storage;
        let items = list_saved_media_for(storage);
        if items.is_empty() {
            self.show_toast("No saved media to delete");
            return;
        }
        let window = self.inner.borrow().window.clone();
        let dlg = adw::AlertDialog::new(
            Some("Delete All Saved Media?"),
            Some(&format!(
                "This removes {} saved clip(s)/photo(s) from {}.",
                items.len(),
                get_videos_dir_for(storage).display()
            )),
        );
        dlg.add_responses(&[("cancel", "Cancel"), ("delete", "Delete All")]);
        dlg.set_response_appearance("delete", adw::ResponseAppearance::Destructive);
        dlg.set_default_response(Some("cancel"));

        let s = self.clone();
        dlg.choose(Some(&window), gio::Cancellable::NONE, move |resp| {
            if resp == "delete" {
                let cur_storage = s.inner.borrow().config.storage;
                for item in list_saved_media_for(cur_storage) {
                    let _ = fs::remove_file(&item.path);
                }
                s.refresh_clips_list();
                s.show_toast("Cleared all saved media");
            }
        });
    }

    pub fn show_toast(&self, msg: &str) {
        let toast = adw::Toast::new(msg);
        self.inner.borrow().toast_overlay.add_toast(toast);
    }

    /// Headless Phoc smoke test verifying SD card storage, timelapse JPEG, arm delay, motion MP4 & <=360px layout.
    pub fn start_smoke_test(&self, app: &adw::Application) {
        let use_sd = sd_card_mount_path().is_some();
        let target_storage = if use_sd {
            StorageLocation::SdCard
        } else {
            StorageLocation::Internal
        };

        let (
            sens_row_c,
            motion_pct_row_c,
            arm_delay_row_c,
            storage_row_c,
            tl_interval_row_c,
            tl_duration_row_c,
            sms_switch_c,
            sms_num_row_c,
        ) = {
            let mut inner = self.inner.borrow_mut();
            inner.config.sensitivity = Sensitivity::High;
            inner.config.motion_threshold_pct = 1.0;
            inner.config.arm_delay_secs = 1;
            inner.config.post_motion_secs = 5;
            inner.config.storage = target_storage;
            inner.config.timelapse_interval_mins = 1;
            inner.config.timelapse_duration_hours = 1;
            inner.config.sms_alert_enabled = true;
            inner.config.sms_phone_number = "+15550001234".to_string();
            let cfg = inner.config.clone();
            let _ = save_config(&cfg);
            inner.controller.update_config(&cfg);
            inner.updating_ui = true;
            (
                inner.sens_row.clone(),
                inner.motion_pct_row.clone(),
                inner.arm_delay_row.clone(),
                inner.storage_row.clone(),
                inner.tl_interval_row.clone(),
                inner.tl_duration_row.clone(),
                inner.sms_switch.clone(),
                inner.sms_number_row.clone(),
            )
        };
        sens_row_c.set_selected(Sensitivity::High.to_index());
        motion_pct_row_c.set_value(1.0);
        arm_delay_row_c.set_value(1.0);
        storage_row_c.set_selected(target_storage.to_index());
        tl_interval_row_c.set_value(1.0);
        tl_duration_row_c.set_value(1.0);
        sms_switch_c.set_active(true);
        sms_num_row_c.set_text("+15550001234");
        self.inner.borrow_mut().updating_ui = false;

        // First exercise Timelapse capture before arming motion guard
        self.toggle_timelapse();

        let s = self.clone();
        let app_c = app.clone();
        let stage = Rc::new(RefCell::new(0u8));
        let ticks = Rc::new(RefCell::new(0u32));

        glib::timeout_add_local(Duration::from_millis(200), move || {
            let mut t = ticks.borrow_mut();
            *t += 1;
            if *t > 120 {
                panic!("PineGuard smoke test timed out at stage {}", *stage.borrow());
            }

            let cur_stage = *stage.borrow();
            match cur_stage {
                0 => {
                    // Wait until timelapse captures its first real JPEG photo
                    let tl_count = s.inner.borrow().timelapse_photos;
                    if tl_count >= 1 {
                        s.stop_timelapse(false);
                        s.toggle_armed();
                        {
                            let inner = s.inner.borrow();
                            assert_eq!(inner.arm_countdown_left, 1, "Arm delay countdown should start at 1s");
                            assert!(!inner.armed, "Guard must not arm before delay expires");
                        }
                        *stage.borrow_mut() = 1;
                        *t = 0;
                    }
                }
                1 => {
                    // Wait until 1s arm delay countdown finishes and arms guard
                    let inner = s.inner.borrow();
                    if inner.armed && inner.arm_countdown_left == 0 {
                        *stage.borrow_mut() = 2;
                        *t = 0;
                    }
                }
                2 => {
                    // Wait until motion from videotestsrc pattern=ball triggers real MP4 recording
                    let rec = s.inner.borrow().recording;
                    if rec {
                        *stage.borrow_mut() = 3;
                        *t = 0;
                    }
                }
                3 => {
                    // Let H.264/AAC pipeline record ~1.4 seconds of video+audio, then disarm to finalize MP4
                    if *t >= 7 {
                        *stage.borrow_mut() = 4;
                        s.set_armed(false);
                    }
                }
                4 => {
                    let done = {
                        let inner = s.inner.borrow();
                        !inner.recording && inner.saved_events >= 1
                    };
                    if done {
                        let storage = s.inner.borrow().config.storage;
                        let media = list_saved_media_for(storage);
                        let clips: Vec<_> = media.iter().filter(|m| !m.is_photo).collect();
                        let photos: Vec<_> = media.iter().filter(|m| m.is_photo).collect();
                        assert!(!clips.is_empty(), "No recorded MP4 clip found after motion");
                        assert!(!photos.is_empty(), "No timelapse JPEG photo found");
                        let clip_size = clips[0].size_bytes;
                        let tl_size = photos[0].size_bytes;
                        assert!(clip_size > 3_000, "Recorded MP4 clip too small: {clip_size} bytes");
                        assert!(tl_size > 2_000, "Timelapse photo too small: {tl_size} bytes");
                        let hdr = fs::read(&photos[0].path).expect("read timelapse jpeg");
                        assert!(hdr.starts_with(&[0xFF, 0xD8, 0xFF]), "Timelapse photo is not valid JPEG");

                        let (win, stack) = {
                            let inner = s.inner.borrow();
                            (inner.window.clone(), inner.view_stack.clone())
                        };
                        let mut max_min_w = 0;
                        for tab in ["monitor", "clips", "settings"] {
                            stack.set_visible_child_name(tab);
                            let (min_w, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
                            max_min_w = max_min_w.max(min_w);
                            assert!(
                                min_w <= 360,
                                "Tab '{tab}' minimum width {min_w}px exceeds 360px phone screen"
                            );
                        }

                        println!(
                            "PINEGUARD_RUST_SMOKE_OK clip_bytes={clip_size} tl_bytes={tl_size} items={} max_min_w={max_min_w}",
                            media.len()
                        );
                        s.close_cleanly();
                        app_c.quit();
                        return glib::ControlFlow::Break;
                    }
                }
                _ => {}
            }
            glib::ControlFlow::Continue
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
