//! Minimalist ultra-fast single-page GTK4 + Libadwaita notes UI.

use adw::prelude::*;
use gtk4::{gdk, glib};
use libadwaita as adw;
use std::cell::RefCell;
use std::rc::Rc;
use std::time::Duration;

use crate::storage::{
    backup_before_clear, ensure_daily_backup_if_needed, load_notes, save_notes_and_daily_backup,
};

pub const APP_ID: &str = "org.pinephone.PineNotes";
const STYLE_CSS: &str = include_str!("../style.css");

struct PineNotesInner {
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    title_widget: adw::WindowTitle,
    text_view: gtk4::TextView,
    buffer: gtk4::TextBuffer,
    dirty: bool,
    save_timer_id: Option<glib::SourceId>,
    backup_timer_id: Option<glib::SourceId>,
    cleaned_up: bool,
}

#[derive(Clone)]
pub struct PineNotesState {
    inner: Rc<RefCell<PineNotesInner>>,
}

impl PineNotesState {
    pub fn new(app: &adw::Application) -> Self {
        let initial_text = load_notes();
        let _ = ensure_daily_backup_if_needed(&initial_text);
        let init_sub = if initial_text.trim().is_empty() {
            "Ready"
        } else {
            "Saved"
        };

        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PineNotes")
            .default_width(360)
            .default_height(680)
            .build();
        window.add_css_class("pinenotes-window");

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let toolbar_view = adw::ToolbarView::new();
        toast_overlay.set_child(Some(&toolbar_view));

        let header = adw::HeaderBar::new();
        let title_widget = adw::WindowTitle::new("PineNotes", init_sub);
        header.set_title_widget(Some(&title_widget));

        let clear_btn = gtk4::Button::with_label("Clear");
        clear_btn.set_tooltip_text(Some("Clear the notes page"));
        header.pack_end(&clear_btn);
        toolbar_view.add_top_bar(&header);

        let scroll = gtk4::ScrolledWindow::new();
        scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        scroll.set_vexpand(true);

        let buffer = gtk4::TextBuffer::new(None::<&gtk4::TextTagTable>);
        if !initial_text.is_empty() {
            buffer.set_text(&initial_text);
        }

        let text_view = gtk4::TextView::with_buffer(&buffer);
        text_view.add_css_class("pinenotes-editor");
        text_view.set_wrap_mode(gtk4::WrapMode::WordChar);
        text_view.set_top_margin(12);
        text_view.set_bottom_margin(18);
        text_view.set_left_margin(14);
        text_view.set_right_margin(14);
        text_view.set_pixels_below_lines(3);
        text_view.set_accepts_tab(false);
        text_view.set_vexpand(true);
        text_view.set_hexpand(true);

        // Place cursor at end of restored notes
        let mut end_iter = buffer.end_iter();
        buffer.place_cursor(&end_iter);
        let _ = &mut end_iter;

        scroll.set_child(Some(&text_view));
        toolbar_view.set_content(Some(&scroll));

        let state = Self {
            inner: Rc::new(RefCell::new(PineNotesInner {
                window,
                toast_overlay,
                title_widget,
                text_view,
                buffer,
                dirty: false,
                save_timer_id: None,
                backup_timer_id: None,
                cleaned_up: false,
            })),
        };

        state.setup_signals(clear_btn);
        state
    }

    pub fn present(&self) {
        let (win, tv) = {
            let inner = self.inner.borrow();
            (inner.window.clone(), inner.text_view.clone())
        };
        win.present();
        tv.grab_focus();
    }

    fn current_text(&self) -> String {
        let buf = self.inner.borrow().buffer.clone();
        let start = buf.start_iter();
        let end = buf.end_iter();
        buf.text(&start, &end, true).to_string()
    }

    fn flush_save(&self) {
        let title_w = {
            let mut inner = self.inner.borrow_mut();
            if let Some(id) = inner.save_timer_id.take() {
                id.remove();
            }
            inner.title_widget.clone()
        };
        let text = self.current_text();
        match save_notes_and_daily_backup(&text) {
            Ok(()) => {
                self.inner.borrow_mut().dirty = false;
                if text.trim().is_empty() {
                    title_w.set_subtitle("Empty");
                } else {
                    title_w.set_subtitle("Saved");
                }
            }
            Err(e) => {
                title_w.set_subtitle("Save error");
                self.show_toast(&format!("Could not save note: {e}"));
            }
        }
    }

    pub fn clear_page_now(&self) {
        let prev = self.current_text();
        let _ = backup_before_clear(&prev);
        let (buf, tv, title_w) = {
            let mut inner = self.inner.borrow_mut();
            if let Some(id) = inner.save_timer_id.take() {
                id.remove();
            }
            (
                inner.buffer.clone(),
                inner.text_view.clone(),
                inner.title_widget.clone(),
            )
        };
        buf.set_text("");
        if let Some(id) = self.inner.borrow_mut().save_timer_id.take() {
            id.remove();
        }
        let _ = save_notes_and_daily_backup("");
        self.inner.borrow_mut().dirty = false;
        title_w.set_subtitle("Cleared");
        tv.grab_focus();
    }

    fn setup_signals(&self, clear_btn: gtk4::Button) {
        let (window, buffer) = {
            let inner = self.inner.borrow();
            (inner.window.clone(), inner.buffer.clone())
        };

        let s_ch = self.clone();
        buffer.connect_changed(move |_| {
            let title_w = {
                let mut inner = s_ch.inner.borrow_mut();
                if inner.cleaned_up {
                    return;
                }
                inner.dirty = true;
                if let Some(id) = inner.save_timer_id.take() {
                    id.remove();
                }
                inner.title_widget.clone()
            };
            title_w.set_subtitle("Editing…");

            let s_deb = s_ch.clone();
            let id = glib::timeout_add_local_once(Duration::from_millis(400), move || {
                {
                    let mut inner = s_deb.inner.borrow_mut();
                    inner.save_timer_id = None;
                    if inner.cleaned_up {
                        return;
                    }
                }
                s_deb.flush_save();
            });
            s_ch.inner.borrow_mut().save_timer_id = Some(id);
        });

        let s_clr = self.clone();
        clear_btn.connect_clicked(move |_| {
            let cur = s_clr.current_text();
            if cur.trim().is_empty() {
                s_clr.show_toast("Page is already empty");
                return;
            }
            let win = s_clr.inner.borrow().window.clone();
            let dlg = adw::AlertDialog::new(
                Some("Clear Notes?"),
                Some("Clear the current page? Daily backups remain safely stored on disk."),
            );
            dlg.add_responses(&[("cancel", "Cancel"), ("clear", "Clear")]);
            dlg.set_response_appearance("clear", adw::ResponseAppearance::Destructive);
            dlg.set_default_response(Some("cancel"));

            let s_resp = s_clr.clone();
            dlg.choose(Some(&win), gtk4::gio::Cancellable::NONE, move |resp| {
                if resp == "clear" {
                    s_resp.clear_page_now();
                }
            });
        });

        // Immediate autosave when window loses focus
        let s_act = self.clone();
        window.connect_is_active_notify(move |w| {
            if !w.is_active() {
                let is_dirty = s_act.inner.borrow().dirty;
                if is_dirty {
                    s_act.flush_save();
                }
            }
        });

        // Hourly timer guarantees daily backup ticks over if left open across midnight
        let s_bk = self.clone();
        let b_id = glib::timeout_add_seconds_local(3600, move || {
            if s_bk.inner.borrow().cleaned_up {
                return glib::ControlFlow::Break;
            }
            let txt = s_bk.current_text();
            let _ = ensure_daily_backup_if_needed(&txt);
            glib::ControlFlow::Continue
        });
        self.inner.borrow_mut().backup_timer_id = Some(b_id);

        let s_close = self.clone();
        window.connect_close_request(move |_| {
            {
                let mut inner = s_close.inner.borrow_mut();
                inner.cleaned_up = true;
                if let Some(id) = inner.save_timer_id.take() {
                    id.remove();
                }
                if let Some(id) = inner.backup_timer_id.take() {
                    id.remove();
                }
            }
            let txt = s_close.current_text();
            let _ = save_notes_and_daily_backup(&txt);
            glib::Propagation::Proceed
        });
    }

    pub fn show_toast(&self, msg: &str) {
        let toast = adw::Toast::new(msg);
        self.inner.borrow().toast_overlay.add_toast(toast);
    }

    /// Smoke Phase 1: enter text, trigger 400ms debounced autosave, verify files + <=360px width.
    pub fn start_smoke_phase1(&self, app: &adw::Application) {
        let buf = self.inner.borrow().buffer.clone();
        buf.set_text("Meeting notes: check PinePhone battery");

        let s = self.clone();
        let app_c = app.clone();
        glib::timeout_add_local(Duration::from_millis(150), move || {
            let (dirty, text, win) = {
                let inner = s.inner.borrow();
                (inner.dirty, s.current_text(), inner.window.clone())
            };
            if !dirty && text == "Meeting notes: check PinePhone battery" {
                let saved = load_notes();
                if saved == text {
                    let (min_w, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
                    assert!(min_w <= 360, "PineNotes min width {min_w}px exceeds 360px");
                    s.inner.borrow_mut().cleaned_up = true;
                    win.close();
                    app_c.quit();
                    return glib::ControlFlow::Break;
                }
            }
            glib::ControlFlow::Continue
        });
    }

    /// Smoke Phase 2: verify previous note loaded on reopen, explicit clear wipes page while keeping backup.
    pub fn start_smoke_phase2(&self, app: &adw::Application) {
        let restored = self.current_text();
        assert_eq!(
            restored, "Meeting notes: check PinePhone battery",
            "Expected persisted note on reopen, got: {restored:?}"
        );

        self.clear_page_now();
        assert_eq!(load_notes(), "", "Active notes.txt must be empty after Clear");

        let daily = crate::storage::backups_dir()
            .join(format!("{}.txt", crate::storage::local_date_ymd()));
        let bak_txt = std::fs::read_to_string(&daily).expect("Daily backup missing after clear");
        assert_eq!(
            bak_txt, "Meeting notes: check PinePhone battery",
            "Daily backup must remain intact after Clear"
        );

        let win = self.inner.borrow().window.clone();
        let (min_w, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        assert!(min_w <= 360, "PineNotes min width {min_w}px exceeds 360px");

        println!("PINENOTES_RUST_SMOKE_OK restored=true backup_preserved=true max_min_w={min_w}");
        self.inner.borrow_mut().cleaned_up = true;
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
