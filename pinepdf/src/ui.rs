//! Native Rust GTK4 + Libadwaita UI for PinePDF (touch reader, pinch-zoom, search, TOC, night mode).

use adw::prelude::*;
use gtk4::{gdk, gio, glib, pango};
use libadwaita as adw;
use std::cell::RefCell;
use std::fs;
use std::path::{Path, PathBuf};
use std::rc::Rc;

use crate::config::{load_state, save_state, AppState, FitMode, RecentDocument};
use crate::pdf::{generate_sample_pdf, transform_rect_for_rotation, OpenPdfError};
use crate::worker::{
    clear_worker_event_handler, set_worker_event_handler, CachedTexture, DocumentMeta, PageCache,
    RenderKey, RenderWorker, SearchHit, WorkerEvent, MAX_CACHED_PAGES,
};

pub const APP_ID: &str = "org.pinephone.PinePDF";
const STYLE_CSS: &str = include_str!("../style.css");

struct ActiveDoc {
    meta: DocumentMeta,
    page: usize,
    zoom: f64,
    fit_mode: FitMode,
    rotation: i32,
    night_mode: bool,
    pending_render_gen: u64,
    active_search_gen: u64,
    search_query: String,
    search_hits: Vec<SearchHit>,
    active_hit_idx: usize,
}

impl ActiveDoc {
    fn current_page_size(&self) -> (f64, f64) {
        self.meta
            .page_sizes
            .get(self.page)
            .copied()
            .unwrap_or((595.0, 842.0))
    }

    fn rotated_page_size(&self) -> (f64, f64) {
        let (pw, ph) = self.current_page_size();
        let rot = ((self.rotation % 360) + 360) % 360;
        if rot == 90 || rot == 270 {
            (ph, pw)
        } else {
            (pw, ph)
        }
    }

    fn effective_logical_scale(&self, vp_w: f64, vp_h: f64) -> f64 {
        let (rw, rh) = self.rotated_page_size();
        let avail_w = (vp_w - 24.0).max(220.0);
        let avail_h = (vp_h - 24.0).max(260.0);
        match self.fit_mode {
            FitMode::Width => (avail_w / rw).clamp(0.25, 4.0),
            FitMode::Page => (avail_w / rw).min(avail_h / rh).clamp(0.25, 4.0),
            FitMode::Custom => self.zoom.clamp(0.25, 4.0),
        }
    }

    fn total_search_matches(&self) -> usize {
        self.search_hits.iter().map(|h| h.rects.len()).sum()
    }
}

struct PdfStateInner {
    app: adw::Application,
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    view_stack: gtk4::Stack,
    window_title: adw::WindowTitle,
    home_btn: gtk4::Button,
    search_toggle_btn: gtk4::ToggleButton,
    toc_btn: gtk4::Button,

    search_bar: gtk4::SearchBar,
    search_entry: gtk4::SearchEntry,
    search_count_lbl: gtk4::Label,
    search_prev_btn: gtk4::Button,
    search_next_btn: gtk4::Button,

    recent_listbox: gtk4::ListBox,
    recent_empty_lbl: gtk4::Label,

    scrolled: gtk4::ScrolledWindow,
    page_picture: gtk4::Picture,
    highlight_area: gtk4::DrawingArea,
    bottom_bar: gtk4::Box,
    prev_btn: gtk4::Button,
    page_btn: gtk4::Button,
    next_btn: gtk4::Button,

    pinch_base_scale: f64,
    pinch_last_scale: f64,

    worker: RenderWorker,
    cache: PageCache,
    app_state: AppState,
    active_doc: Option<ActiveDoc>,
    cleaned_up: bool,
}

#[derive(Clone)]
pub struct PinePdfState {
    inner: Rc<RefCell<PdfStateInner>>,
}

impl PinePdfState {
    pub fn new(app: &adw::Application, initial_file: Option<PathBuf>) -> Self {
        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PinePDF")
            .default_width(360)
            .default_height(680)
            .build();

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let toolbar_view = adw::ToolbarView::new();
        toast_overlay.set_child(Some(&toolbar_view));

        let header = adw::HeaderBar::new();
        header.set_show_title(true);
        let window_title = adw::WindowTitle::new("PinePDF", "Native Rust Reader");
        header.set_title_widget(Some(&window_title));

        let home_btn = gtk4::Button::from_icon_name("go-home-symbolic");
        home_btn.set_tooltip_text(Some("Library"));
        home_btn.set_visible(false);
        header.pack_start(&home_btn);

        let search_toggle_btn = gtk4::ToggleButton::new();
        search_toggle_btn.set_icon_name("system-search-symbolic");
        search_toggle_btn.set_tooltip_text(Some("Search PDF (Ctrl+F)"));
        search_toggle_btn.set_visible(false);
        header.pack_end(&search_toggle_btn);

        let toc_btn = gtk4::Button::from_icon_name("view-list-symbolic");
        toc_btn.set_tooltip_text(Some("Table of Contents"));
        toc_btn.set_visible(false);
        header.pack_end(&toc_btn);

        let menu = gio::Menu::new();
        let sec_file = gio::Menu::new();
        sec_file.append(Some("Open PDF…"), Some("win.open-file"));
        sec_file.append(Some("Document Info"), Some("win.doc-info"));
        menu.append_section(None, &sec_file);

        let sec_view = gio::Menu::new();
        sec_view.append(Some("Fit Width"), Some("win.fit-width"));
        sec_view.append(Some("Fit Page"), Some("win.fit-page"));
        sec_view.append(Some("Zoom In"), Some("win.zoom-in"));
        sec_view.append(Some("Zoom Out"), Some("win.zoom-out"));
        sec_view.append(Some("Rotate 90°"), Some("win.rotate-right"));
        sec_view.append(Some("Night Mode"), Some("win.toggle-night"));
        sec_view.append(Some("Jump to Page…"), Some("win.jump-page"));
        menu.append_section(Some("View"), &sec_view);

        let menu_btn = gtk4::MenuButton::builder()
            .icon_name("open-menu-symbolic")
            .menu_model(&menu)
            .build();
        header.pack_end(&menu_btn);
        toolbar_view.add_top_bar(&header);

        // Collapsible search bar
        let search_bar = gtk4::SearchBar::new();
        let search_box = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        search_box.add_css_class("pinepdf-search-bar");
        let search_entry = gtk4::SearchEntry::new();
        search_entry.set_placeholder_text(Some("Find in PDF…"));
        search_entry.set_hexpand(true);
        let search_count_lbl = gtk4::Label::new(Some("0 / 0"));
        search_count_lbl.add_css_class("pinepdf-search-count");
        let search_prev_btn = gtk4::Button::from_icon_name("go-up-symbolic");
        search_prev_btn.set_tooltip_text(Some("Previous Match"));
        let search_next_btn = gtk4::Button::from_icon_name("go-down-symbolic");
        search_next_btn.set_tooltip_text(Some("Next Match"));

        search_box.append(&search_entry);
        search_box.append(&search_count_lbl);
        search_box.append(&search_prev_btn);
        search_box.append(&search_next_btn);
        search_bar.set_child(Some(&search_box));
        search_bar.connect_entry(&search_entry);
        toolbar_view.add_top_bar(&search_bar);

        // Main stack: Library + Reader
        let view_stack = gtk4::Stack::new();
        view_stack.set_transition_type(gtk4::StackTransitionType::Crossfade);
        view_stack.set_vexpand(true);
        toolbar_view.set_content(Some(&view_stack));

        // 1) Library View
        let lib_scroll = gtk4::ScrolledWindow::new();
        lib_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let lib_box = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        lib_box.set_margin_top(16);
        lib_box.set_margin_bottom(20);
        lib_box.set_margin_start(14);
        lib_box.set_margin_end(14);

        let status_page = adw::StatusPage::builder()
            .icon_name("application-pdf-symbolic")
            .title("PinePDF")
            .description("Fast zero-copy Poppler PDF reader for PinePhone Pro")
            .build();
        let open_btn = gtk4::Button::with_label("Open PDF Document");
        open_btn.add_css_class("suggested-action");
        open_btn.add_css_class("pill");
        open_btn.set_halign(gtk4::Align::Center);
        open_btn.set_action_name(Some("win.open-file"));
        status_page.set_child(Some(&open_btn));
        lib_box.append(&status_page);

        let rec_hdr = gtk4::Label::new(Some("Recent Documents"));
        rec_hdr.set_halign(gtk4::Align::Start);
        rec_hdr.add_css_class("heading");
        lib_box.append(&rec_hdr);

        let recent_empty_lbl = gtk4::Label::new(Some("No recent PDFs yet."));
        recent_empty_lbl.set_halign(gtk4::Align::Start);
        recent_empty_lbl.add_css_class("dim-label");
        lib_box.append(&recent_empty_lbl);

        let recent_listbox = gtk4::ListBox::new();
        recent_listbox.set_selection_mode(gtk4::SelectionMode::None);
        recent_listbox.add_css_class("boxed-list");
        lib_box.append(&recent_listbox);

        lib_scroll.set_child(Some(&lib_box));
        view_stack.add_named(&lib_scroll, Some("library"));

        // 2) Reader View
        let reader_box = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
        let scrolled = gtk4::ScrolledWindow::new();
        scrolled.set_vexpand(true);
        scrolled.set_hexpand(true);
        scrolled.set_policy(gtk4::PolicyType::Automatic, gtk4::PolicyType::Automatic);
        scrolled.add_css_class("pinepdf-viewport");

        let vp_center = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
        vp_center.set_halign(gtk4::Align::Center);
        vp_center.set_valign(gtk4::Align::Center);
        vp_center.set_hexpand(true);
        vp_center.set_vexpand(true);

        let page_frame = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
        page_frame.add_css_class("pinepdf-page-frame");
        page_frame.set_overflow(gtk4::Overflow::Hidden);

        let page_overlay = gtk4::Overlay::new();
        let page_picture = gtk4::Picture::new();
        page_picture.set_can_shrink(true);
        page_picture.set_content_fit(gtk4::ContentFit::Contain);
        page_overlay.set_child(Some(&page_picture));

        let highlight_area = gtk4::DrawingArea::new();
        highlight_area.set_can_target(false);
        page_overlay.add_overlay(&highlight_area);

        page_frame.append(&page_overlay);
        vp_center.append(&page_frame);
        scrolled.set_child(Some(&vp_center));
        reader_box.append(&scrolled);

        let bottom_bar = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        bottom_bar.add_css_class("pinepdf-bottom-bar");
        bottom_bar.set_visible(false);

        let prev_btn = gtk4::Button::from_icon_name("go-previous-symbolic");
        prev_btn.set_tooltip_text(Some("Previous Page"));
        prev_btn.add_css_class("pinepdf-nav-btn");

        let page_btn = gtk4::Button::with_label("1 / 1");
        page_btn.set_hexpand(true);
        page_btn.add_css_class("pinepdf-page-pill");
        page_btn.set_tooltip_text(Some("Tap to jump to page"));

        let next_btn = gtk4::Button::from_icon_name("go-next-symbolic");
        next_btn.set_tooltip_text(Some("Next Page"));
        next_btn.add_css_class("pinepdf-nav-btn");

        bottom_bar.append(&prev_btn);
        bottom_bar.append(&page_btn);
        bottom_bar.append(&next_btn);
        reader_box.append(&bottom_bar);

        view_stack.add_named(&reader_box, Some("reader"));
        view_stack.set_visible_child_name("library");

        let worker = RenderWorker::spawn();
        let app_state = load_state();

        let state = Self {
            inner: Rc::new(RefCell::new(PdfStateInner {
                app: app.clone(),
                window,
                toast_overlay,
                view_stack,
                window_title,
                home_btn,
                search_toggle_btn,
                toc_btn,
                search_bar,
                search_entry,
                search_count_lbl,
                search_prev_btn,
                search_next_btn,
                recent_listbox,
                recent_empty_lbl,
                scrolled,
                page_picture,
                highlight_area,
                bottom_bar,
                prev_btn,
                next_btn,
                page_btn,
                pinch_base_scale: 1.0,
                pinch_last_scale: 1.0,
                worker,
                cache: PageCache::new(MAX_CACHED_PAGES),
                app_state,
                active_doc: None,
                cleaned_up: false,
            })),
        };

        state.setup_signals_and_actions();
        state.refresh_recent_list();

        if let Some(path) = initial_file {
            state.open_file(path, None);
        }
        state
    }

    pub fn present(&self) {
        self.inner.borrow().window.present();
    }

    pub fn close_cleanly(&self) {
        self.persist_active_doc_state();
        clear_worker_event_handler();
        let win = {
            let mut inner = self.inner.borrow_mut();
            inner.cleaned_up = true;
            inner.worker.shutdown();
            inner.cache.clear();
            inner.window.clone()
        };
        win.close();
    }

    fn setup_signals_and_actions(&self) {
        let s_ev = self.clone();
        set_worker_event_handler(move |ev| {
            s_ev.handle_worker_event(ev);
        });

        let (
            window,
            app,
            home_btn,
            search_toggle_btn,
            toc_btn,
            search_bar,
            search_entry,
            search_prev_btn,
            search_next_btn,
            scrolled,
            page_picture,
            highlight_area,
            prev_btn,
            page_btn,
            next_btn,
        ) = {
            let inner = self.inner.borrow();
            (
                inner.window.clone(),
                inner.app.clone(),
                inner.home_btn.clone(),
                inner.search_toggle_btn.clone(),
                inner.toc_btn.clone(),
                inner.search_bar.clone(),
                inner.search_entry.clone(),
                inner.search_prev_btn.clone(),
                inner.search_next_btn.clone(),
                inner.scrolled.clone(),
                inner.page_picture.clone(),
                inner.highlight_area.clone(),
                inner.prev_btn.clone(),
                inner.page_btn.clone(),
                inner.next_btn.clone(),
            )
        };

        // Draw search highlights overlaid cleanly on top of the rasterized page
        let s_draw = self.clone();
        highlight_area.set_draw_func(move |_da, cr, width, height| {
            let inner = s_draw.inner.borrow();
            let Some(ref doc) = inner.active_doc else {
                return;
            };
            let Some(hit) = doc.search_hits.iter().find(|h| h.page == doc.page) else {
                return;
            };
            let (pw, ph) = doc.current_page_size();
            let (rw, rh) = doc.rotated_page_size();
            let sx = (width as f64) / rw.max(1.0);
            let sy = (height as f64) / rh.max(1.0);
            let scale = sx.min(sy);

            for (idx, rect) in hit.rects.iter().enumerate() {
                let (x, y, w, h) =
                    transform_rect_for_rotation(*rect, pw, ph, doc.rotation, scale);
                let is_selected = doc
                    .search_hits
                    .iter()
                    .take_while(|other| other.page < doc.page)
                    .map(|other| other.rects.len())
                    .sum::<usize>()
                    + idx
                    == doc.active_hit_idx;

                if is_selected {
                    cr.set_source_rgba(0.96, 0.55, 0.12, 0.45);
                } else {
                    cr.set_source_rgba(0.98, 0.85, 0.22, 0.34);
                }
                cr.rectangle(x, y, w, h);
                let _ = cr.fill();
            }
        });

        let add_simple = |name: &str, f: Box<dyn Fn()>| {
            let act = gio::SimpleAction::new(name, None);
            act.connect_activate(move |_, _| f());
            window.add_action(&act);
        };

        let s = self.clone();
        add_simple("open-file", Box::new(move || s.prompt_open_file()));
        let s = self.clone();
        add_simple("prev-page", Box::new(move || s.step_page(-1)));
        let s = self.clone();
        add_simple("next-page", Box::new(move || s.step_page(1)));
        let s = self.clone();
        add_simple("fit-width", Box::new(move || s.set_fit_mode(FitMode::Width)));
        let s = self.clone();
        add_simple("fit-page", Box::new(move || s.set_fit_mode(FitMode::Page)));
        let s = self.clone();
        add_simple("zoom-in", Box::new(move || s.multiply_zoom(1.2)));
        let s = self.clone();
        add_simple("zoom-out", Box::new(move || s.multiply_zoom(1.0 / 1.2)));
        let s = self.clone();
        add_simple("zoom-reset", Box::new(move || s.set_fit_mode(FitMode::Width)));
        let s = self.clone();
        add_simple("rotate-right", Box::new(move || s.rotate_90()));
        let s = self.clone();
        add_simple("jump-page", Box::new(move || s.open_jump_dialog()));
        let s = self.clone();
        add_simple("show-toc", Box::new(move || s.open_toc_dialog()));
        let s = self.clone();
        add_simple("doc-info", Box::new(move || s.open_info_dialog()));
        let s = self.clone();
        add_simple("find-in-pdf", Box::new(move || {
            let st_sb = s.inner.borrow().search_bar.clone();
            let next = !st_sb.is_search_mode();
            st_sb.set_search_mode(next);
            if next {
                s.inner.borrow().search_entry.grab_focus();
            }
        }));

        let act_night = gio::SimpleAction::new_stateful("toggle-night", None, &false.to_variant());
        let s = self.clone();
        act_night.connect_activate(move |act, _| {
            let cur = act.state().and_then(|v| v.get::<bool>()).unwrap_or(false);
            let next = !cur;
            act.set_state(&next.to_variant());
            s.set_night_mode(next);
        });
        window.add_action(&act_night);

        app.set_accels_for_action("win.open-file", &["<Control>o"]);
        app.set_accels_for_action("win.find-in-pdf", &["<Control>f"]);
        app.set_accels_for_action("win.jump-page", &["<Control>g"]);
        app.set_accels_for_action("win.show-toc", &["<Control>t"]);
        app.set_accels_for_action("win.rotate-right", &["<Control>r"]);
        app.set_accels_for_action("win.toggle-night", &["<Control>d"]);
        app.set_accels_for_action("win.zoom-in", &["<Control>plus", "<Control>equal"]);
        app.set_accels_for_action("win.zoom-out", &["<Control>minus"]);
        app.set_accels_for_action("win.zoom-reset", &["<Control>0"]);
        app.set_accels_for_action("win.prev-page", &["Left", "Page_Up"]);
        app.set_accels_for_action("win.next-page", &["Right", "Page_Down"]);

        let s = self.clone();
        home_btn.connect_clicked(move |_| s.show_library());

        let s = self.clone();
        toc_btn.connect_clicked(move |_| s.open_toc_dialog());

        let sb = search_bar.clone();
        search_toggle_btn.connect_toggled(move |btn| {
            let want = btn.is_active();
            if sb.is_search_mode() != want {
                sb.set_search_mode(want);
            }
        });

        let stb = search_toggle_btn.clone();
        let s_search_close = self.clone();
        search_bar.connect_search_mode_enabled_notify(move |bar| {
            let on = bar.is_search_mode();
            if stb.is_active() != on {
                stb.set_active(on);
            }
            if !on {
                s_search_close.clear_search();
            }
        });

        let s = self.clone();
        search_entry.connect_activate(move |entry| {
            s.start_or_next_search(&entry.text());
        });
        let s = self.clone();
        search_entry.connect_search_changed(move |entry| {
            let q = entry.text().to_string();
            if q.is_empty() {
                s.clear_search();
            } else {
                s.run_search(&q);
            }
        });

        let s = self.clone();
        search_prev_btn.connect_clicked(move |_| s.step_search_hit(-1));
        let s = self.clone();
        search_next_btn.connect_clicked(move |_| s.step_search_hit(1));

        let s = self.clone();
        prev_btn.connect_clicked(move |_| s.step_page(-1));
        let s = self.clone();
        next_btn.connect_clicked(move |_| s.step_page(1));
        let s = self.clone();
        page_btn.connect_clicked(move |_| s.open_jump_dialog());

        // Double-tap on page toggles Fit-Width <-> 1.8x zoom
        let tap = gtk4::GestureClick::new();
        tap.set_button(1);
        let s = self.clone();
        tap.connect_pressed(move |_, n_press, _, _| {
            if n_press == 2 {
                s.toggle_double_tap_zoom();
            }
        });
        page_picture.add_controller(tap);

        // Two-finger pinch-to-zoom: smooth GPU preview scaling, crisp HiDPI render on release
        let zoom_gesture = gtk4::GestureZoom::new();
        let s_begin = self.clone();
        zoom_gesture.connect_begin(move |_, _| {
            let (vp_w, vp_h) = s_begin.viewport_size();
            let mut inner = s_begin.inner.borrow_mut();
            if let Some(ref doc) = inner.active_doc {
                let base = doc.effective_logical_scale(vp_w, vp_h);
                inner.pinch_base_scale = base;
                inner.pinch_last_scale = base;
            }
        });
        let s_chg = self.clone();
        zoom_gesture.connect_scale_changed(move |_, scale_delta| {
            let (new_w, new_h, new_scale) = {
                let mut inner = s_chg.inner.borrow_mut();
                let Some(ref doc) = inner.active_doc else {
                    return;
                };
                let (rw, rh) = doc.rotated_page_size();
                let target = (inner.pinch_base_scale * scale_delta).clamp(0.25, 4.0);
                inner.pinch_last_scale = target;
                ((rw * target).round() as i32, (rh * target).round() as i32, target)
            };
            let _ = new_scale;
            let inner = s_chg.inner.borrow();
            inner.page_picture.set_size_request(new_w.max(60), new_h.max(60));
            inner.highlight_area.set_size_request(new_w.max(60), new_h.max(60));
        });
        let s_end = self.clone();
        zoom_gesture.connect_end(move |_, _| {
            let target = {
                let mut inner = s_end.inner.borrow_mut();
                let t = inner.pinch_last_scale;
                if let Some(ref mut doc) = inner.active_doc {
                    doc.fit_mode = FitMode::Custom;
                    doc.zoom = t;
                }
                t
            };
            let _ = target;
            s_end.request_render_current();
            s_end.update_chrome();
            s_end.persist_active_doc_state();
        });
        scrolled.add_controller(zoom_gesture);

        // Refit when viewport size changes (e.g. orientation change or window resize)
        let s_resize = self.clone();
        window.connect_default_width_notify(move |_| s_resize.on_viewport_resized());
        let s_resize_h = self.clone();
        window.connect_default_height_notify(move |_| s_resize_h.on_viewport_resized());
        let s_map = self.clone();
        scrolled.connect_map(move |_| s_map.on_viewport_resized());

        let s_close = self.clone();
        window.connect_close_request(move |_| {
            s_close.persist_active_doc_state();
            clear_worker_event_handler();
            let mut inner = s_close.inner.borrow_mut();
            inner.cleaned_up = true;
            inner.worker.shutdown();
            inner.cache.clear();
            glib::Propagation::Proceed
        });
    }

    fn viewport_size(&self) -> (f64, f64) {
        let scrolled = self.inner.borrow().scrolled.clone();
        let w = scrolled.width();
        let h = scrolled.height();
        (
            if w > 80 { f64::from(w) } else { 360.0 },
            if h > 80 { f64::from(h) } else { 540.0 },
        )
    }

    fn on_viewport_resized(&self) {
        let should_render = {
            let inner = self.inner.borrow();
            inner
                .active_doc
                .as_ref()
                .is_some_and(|d| d.fit_mode != FitMode::Custom)
        };
        if should_render {
            self.request_render_current();
        }
    }

    pub fn prompt_open_file(&self) {
        let window = self.inner.borrow().window.clone();
        let filter = gtk4::FileFilter::new();
        filter.set_name(Some("PDF Documents"));
        filter.add_mime_type("application/pdf");
        filter.add_pattern("*.pdf");
        filter.add_pattern("*.PDF");

        let filters = gio::ListStore::new::<gtk4::FileFilter>();
        filters.append(&filter);

        let dlg = gtk4::FileDialog::builder()
            .title("Open PDF")
            .modal(true)
            .filters(&filters)
            .build();

        let s = self.clone();
        dlg.open(Some(&window), gio::Cancellable::NONE, move |res| {
            if let Ok(file) = res {
                if let Some(path) = file.path() {
                    s.open_file(path, None);
                }
            }
        });
    }

    pub fn open_file(&self, path: PathBuf, password: Option<String>) {
        self.persist_active_doc_state();
        let doc_id = {
            let mut inner = self.inner.borrow_mut();
            inner.cache.clear();
            inner.active_doc = None;
            inner.worker.open_document(path, password)
        };
        let _ = doc_id;
        self.show_toast("Opening PDF…");
    }

    fn handle_worker_event(&self, ev: WorkerEvent) {
        match ev {
            WorkerEvent::Opened(Err((path, OpenPdfError::NeedsPassword))) => {
                self.prompt_password(path);
            }
            WorkerEvent::Opened(Err((_path, OpenPdfError::Failed(msg)))) => {
                self.show_toast(&format!("Open failed: {msg}"));
            }
            WorkerEvent::Opened(Ok(meta)) => {
                self.on_document_opened(meta);
            }
            WorkerEvent::Rendered(data) => {
                self.on_page_rendered(data);
            }
            WorkerEvent::SearchDone {
                doc_id,
                search_gen,
                query,
                hits,
            } => {
                self.on_search_done(doc_id, search_gen, query, hits);
            }
        }
    }

    fn on_document_opened(&self, meta: DocumentMeta) {
        let night_val = {
            let mut inner = self.inner.borrow_mut();
            let saved = inner.app_state.find_recent(&meta.path).cloned();
            let count = meta.page_count.max(1);
            let (page, zoom, fit_mode, rotation, night_mode) = match saved {
                Some(ref r) => (
                    r.page.min(count - 1),
                    r.zoom.clamp(0.25, 4.0),
                    r.fit_mode,
                    r.rotation,
                    r.night_mode,
                ),
                None => (0, 1.0, FitMode::Width, 0, false),
            };
            inner.active_doc = Some(ActiveDoc {
                meta,
                page,
                zoom,
                fit_mode,
                rotation,
                night_mode,
                pending_render_gen: 0,
                active_search_gen: 0,
                search_query: String::new(),
                search_hits: Vec::new(),
                active_hit_idx: 0,
            });
            night_mode
        };

        let (window, view_stack) = {
            let inner = self.inner.borrow();
            (inner.window.clone(), inner.view_stack.clone())
        };
        if let Some(act) = window.lookup_action("toggle-night") {
            if let Some(sa) = act.downcast_ref::<gio::SimpleAction>() {
                sa.set_state(&night_val.to_variant());
            }
        }
        view_stack.set_visible_child_name("reader");

        self.persist_active_doc_state();
        self.refresh_recent_list();
        self.update_chrome();
        self.request_render_current();
    }

    fn request_render_current(&self) {
        let (vp_w, vp_h) = self.viewport_size();
        let scale_factor = self.inner.borrow().window.scale_factor().max(1) as f64;

        let cached_or_req = {
            let mut inner = self.inner.borrow_mut();
            let Some(ref doc) = inner.active_doc else {
                return;
            };
            let logical_scale = doc.effective_logical_scale(vp_w, vp_h);
            let pixel_scale = logical_scale * scale_factor;
            let doc_id = doc.meta.doc_id;
            let page = doc.page;
            let rot = doc.rotation;
            let night = doc.night_mode;
            let (rw, rh) = doc.rotated_page_size();
            let key = RenderKey::new(doc_id, page, pixel_scale, rot, night);

            if let Some(hit) = inner.cache.get(&key) {
                Ok((
                    hit,
                    (rw * logical_scale).round() as i32,
                    (rh * logical_scale).round() as i32,
                ))
            } else {
                let gen = inner
                    .worker
                    .request_render(doc_id, page, pixel_scale, rot, night);
                if let Some(ref mut d) = inner.active_doc {
                    d.pending_render_gen = gen;
                }
                Err(())
            }
        };

        if let Ok((tex, lw, lh)) = cached_or_req {
            let inner = self.inner.borrow();
            inner.page_picture.set_paintable(Some(&tex.texture));
            inner.page_picture.set_size_request(lw.max(60), lh.max(60));
            inner.highlight_area.set_size_request(lw.max(60), lh.max(60));
            inner.highlight_area.queue_draw();
        }
    }

    fn on_page_rendered(&self, data: crate::worker::RenderedPageData) {
        let bytes = glib::Bytes::from_owned(data.bgra);
        let tex = gdk::MemoryTexture::new(
            data.width,
            data.height,
            gdk::MemoryFormat::B8g8r8a8Premultiplied,
            &bytes,
            data.stride,
        );
        let cached = CachedTexture { texture: tex };

        let (vp_w, vp_h) = self.viewport_size();
        let display_info = {
            let mut inner = self.inner.borrow_mut();
            let same_doc = inner
                .active_doc
                .as_ref()
                .is_some_and(|d| d.meta.doc_id == data.key.doc_id);
            if !same_doc {
                return;
            }
            inner.cache.insert(data.key, cached.clone());

            let doc = inner.active_doc.as_ref().unwrap();
            let matches_current = doc.page == data.key.page
                && doc.rotation == data.key.rotation
                && doc.night_mode == data.key.night_mode
                && (data.gen == doc.pending_render_gen || !data.is_prefetch);
            if matches_current {
                let logical_scale = doc.effective_logical_scale(vp_w, vp_h);
                let (rw, rh) = doc.rotated_page_size();
                Some((
                    cached,
                    (rw * logical_scale).round() as i32,
                    (rh * logical_scale).round() as i32,
                ))
            } else {
                None
            }
        };

        if let Some((ctex, lw, lh)) = display_info {
            let inner = self.inner.borrow();
            inner.page_picture.set_paintable(Some(&ctex.texture));
            inner.page_picture.set_size_request(lw.max(60), lh.max(60));
            inner.highlight_area.set_size_request(lw.max(60), lh.max(60));
            inner.highlight_area.queue_draw();
        }
    }

    fn show_library(&self) {
        self.persist_active_doc_state();
        self.refresh_recent_list();
        let (search_bar, view_stack) = {
            let mut inner = self.inner.borrow_mut();
            inner.active_doc = None;
            inner.cache.clear();
            (inner.search_bar.clone(), inner.view_stack.clone())
        };
        search_bar.set_search_mode(false);
        view_stack.set_visible_child_name("library");
        self.update_chrome();
    }

    fn step_page(&self, delta: isize) {
        let changed = {
            let mut inner = self.inner.borrow_mut();
            let Some(ref mut doc) = inner.active_doc else {
                return;
            };
            let max_p = doc.meta.page_count.saturating_sub(1) as isize;
            let target = ((doc.page as isize) + delta).clamp(0, max_p) as usize;
            if target == doc.page {
                false
            } else {
                doc.page = target;
                true
            }
        };
        if changed {
            self.scroll_to_top();
            self.update_chrome();
            self.request_render_current();
            self.persist_active_doc_state();
        }
    }

    pub fn go_to_page(&self, page_index: usize) {
        let changed = {
            let mut inner = self.inner.borrow_mut();
            let Some(ref mut doc) = inner.active_doc else {
                return;
            };
            let max_p = doc.meta.page_count.saturating_sub(1);
            let target = page_index.min(max_p);
            if target == doc.page {
                false
            } else {
                doc.page = target;
                true
            }
        };
        if changed {
            self.scroll_to_top();
            self.update_chrome();
            self.request_render_current();
            self.persist_active_doc_state();
        }
    }

    fn scroll_to_top(&self) {
        let vadj = self.inner.borrow().scrolled.vadjustment();
        vadj.set_value(vadj.lower());
    }

    fn set_fit_mode(&self, mode: FitMode) {
        {
            let mut inner = self.inner.borrow_mut();
            let Some(ref mut doc) = inner.active_doc else {
                return;
            };
            doc.fit_mode = mode;
        }
        self.update_chrome();
        self.request_render_current();
        self.persist_active_doc_state();
    }

    fn multiply_zoom(&self, factor: f64) {
        let (vp_w, vp_h) = self.viewport_size();
        let new_zoom = {
            let mut inner = self.inner.borrow_mut();
            let Some(ref mut doc) = inner.active_doc else {
                return;
            };
            let base = doc.effective_logical_scale(vp_w, vp_h);
            let next = (base * factor).clamp(0.25, 4.0);
            doc.fit_mode = FitMode::Custom;
            doc.zoom = next;
            next
        };
        self.update_chrome();
        self.request_render_current();
        self.persist_active_doc_state();
        self.show_toast(&format!("Zoom {}%", (new_zoom * 100.0).round() as i32));
    }

    fn toggle_double_tap_zoom(&self) {
        let fit_mode = {
            let inner = self.inner.borrow();
            inner.active_doc.as_ref().map(|d| d.fit_mode)
        };
        match fit_mode {
            Some(FitMode::Width) => {
                let (vp_w, vp_h) = self.viewport_size();
                {
                    let mut inner = self.inner.borrow_mut();
                    if let Some(ref mut doc) = inner.active_doc {
                        let base = doc.effective_logical_scale(vp_w, vp_h);
                        doc.fit_mode = FitMode::Custom;
                        doc.zoom = (base * 1.75).clamp(0.5, 4.0);
                    }
                }
                self.update_chrome();
                self.request_render_current();
            }
            Some(_) => self.set_fit_mode(FitMode::Width),
            None => {}
        }
    }

    fn rotate_90(&self) {
        {
            let mut inner = self.inner.borrow_mut();
            let Some(ref mut doc) = inner.active_doc else {
                return;
            };
            doc.rotation = (doc.rotation + 90) % 360;
        }
        self.update_chrome();
        self.request_render_current();
        self.persist_active_doc_state();
    }

    pub fn set_night_mode(&self, enabled: bool) {
        {
            let mut inner = self.inner.borrow_mut();
            let Some(ref mut doc) = inner.active_doc else {
                return;
            };
            if doc.night_mode == enabled {
                return;
            }
            doc.night_mode = enabled;
        }
        self.update_chrome();
        self.request_render_current();
        self.persist_active_doc_state();
    }

    pub fn run_search(&self, query: &str) {
        let trimmed = query.trim().to_string();
        if trimmed.is_empty() {
            self.clear_search();
            return;
        }
        let mut inner = self.inner.borrow_mut();
        let doc_id = match inner.active_doc {
            Some(ref d) => d.meta.doc_id,
            None => return,
        };
        let gen = inner.worker.request_search(doc_id, trimmed.clone());
        if let Some(ref mut d) = inner.active_doc {
            d.active_search_gen = gen;
            d.search_query = trimmed;
        }
    }

    fn start_or_next_search(&self, query: &str) {
        let matches_existing = {
            let inner = self.inner.borrow();
            inner.active_doc.as_ref().is_some_and(|d| {
                d.search_query == query.trim() && !d.search_hits.is_empty()
            })
        };
        if matches_existing {
            self.step_search_hit(1);
        } else {
            self.run_search(query);
        }
    }

    fn on_search_done(&self, doc_id: u64, search_gen: u64, query: String, hits: Vec<SearchHit>) {
        let jump_to = {
            let mut inner = self.inner.borrow_mut();
            let Some(ref mut doc) = inner.active_doc else {
                return;
            };
            if doc.meta.doc_id != doc_id || doc.active_search_gen != search_gen {
                return;
            }
            doc.search_query = query;
            doc.search_hits = hits;
            doc.active_hit_idx = 0;

            let cur_page = doc.page;
            if doc.search_hits.is_empty() {
                None
            } else {
                // Prefer first match on or after current page
                let mut cumulative = 0usize;
                let mut found_idx = 0usize;
                let mut target_page = doc.search_hits[0].page;
                for h in &doc.search_hits {
                    if h.page >= cur_page {
                        found_idx = cumulative;
                        target_page = h.page;
                        break;
                    }
                    cumulative += h.rects.len();
                }
                doc.active_hit_idx = found_idx;
                Some(target_page)
            }
        };

        if let Some(p) = jump_to {
            self.go_to_page(p);
        }
        self.update_chrome();
        self.inner.borrow().highlight_area.queue_draw();
    }

    fn step_search_hit(&self, delta: isize) {
        let jump_page = {
            let mut inner = self.inner.borrow_mut();
            let Some(ref mut doc) = inner.active_doc else {
                return;
            };
            let total = doc.total_search_matches();
            if total == 0 {
                return;
            }
            let cur = doc.active_hit_idx as isize;
            let next = ((cur + delta).rem_euclid(total as isize)) as usize;
            doc.active_hit_idx = next;

            let mut acc = 0usize;
            let mut target = doc.page;
            for h in &doc.search_hits {
                if next < acc + h.rects.len() {
                    target = h.page;
                    break;
                }
                acc += h.rects.len();
            }
            Some(target)
        };

        if let Some(p) = jump_page {
            self.go_to_page(p);
        }
        self.update_chrome();
        self.inner.borrow().highlight_area.queue_draw();
    }

    fn clear_search(&self) {
        let mut inner = self.inner.borrow_mut();
        if let Some(ref mut doc) = inner.active_doc {
            doc.search_query.clear();
            doc.search_hits.clear();
            doc.active_hit_idx = 0;
        }
        inner.search_count_lbl.set_label("0 / 0");
        inner.highlight_area.queue_draw();
    }

    fn update_chrome(&self) {
        let (vp_w, vp_h) = self.viewport_size();
        let inner = self.inner.borrow();
        if let Some(ref doc) = inner.active_doc {
            let count = doc.meta.page_count.max(1);
            let page1 = doc.page + 1;
            let pct = (doc.effective_logical_scale(vp_w, vp_h) * 100.0).round() as i32;
            let night_tag = if doc.night_mode { " · Night" } else { "" };

            inner.window_title.set_title(&doc.meta.title);
            inner
                .window_title
                .set_subtitle(&format!("Page {page1} / {count} · {pct}%{night_tag}"));
            inner.home_btn.set_visible(true);
            inner.search_toggle_btn.set_visible(true);
            inner
                .toc_btn
                .set_visible(!doc.meta.outline.is_empty());
            inner.bottom_bar.set_visible(true);
            inner.prev_btn.set_sensitive(doc.page > 0);
            inner.next_btn.set_sensitive(page1 < count);
            inner.page_btn.set_label(&format!("Page {page1} / {count}"));

            let total_hits = doc.total_search_matches();
            if total_hits > 0 {
                inner
                    .search_count_lbl
                    .set_label(&format!("{} / {total_hits}", doc.active_hit_idx + 1));
            } else {
                inner.search_count_lbl.set_label("0 / 0");
            }
        } else {
            inner.window_title.set_title("PinePDF");
            inner.window_title.set_subtitle("Native Rust Reader");
            inner.home_btn.set_visible(false);
            inner.search_toggle_btn.set_visible(false);
            inner.toc_btn.set_visible(false);
            inner.bottom_bar.set_visible(false);
        }
    }

    fn persist_active_doc_state(&self) {
        let mut inner = self.inner.borrow_mut();
        let Some(ref doc) = inner.active_doc else {
            return;
        };
        let entry = RecentDocument {
            path: doc.meta.path.to_string_lossy().into_owned(),
            title: doc.meta.title.clone(),
            page: doc.page,
            page_count: doc.meta.page_count,
            zoom: doc.zoom,
            fit_mode: doc.fit_mode,
            rotation: doc.rotation,
            night_mode: doc.night_mode,
        };
        inner.app_state.upsert_recent(entry);
        let _ = save_state(&inner.app_state);
    }

    fn refresh_recent_list(&self) {
        let (lb, empty_lbl, recents) = {
            let inner = self.inner.borrow();
            (
                inner.recent_listbox.clone(),
                inner.recent_empty_lbl.clone(),
                inner.app_state.recents.clone(),
            )
        };

        while let Some(child) = lb.first_child() {
            lb.remove(&child);
        }

        let visible_recents: Vec<RecentDocument> = recents
            .into_iter()
            .filter(|r| Path::new(&r.path).exists())
            .collect();

        empty_lbl.set_visible(visible_recents.is_empty());
        lb.set_visible(!visible_recents.is_empty());

        for rec in visible_recents {
            let row = gtk4::ListBoxRow::new();
            let hbox = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
            hbox.add_css_class("pinepdf-recent-row");

            let vbox = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
            vbox.set_hexpand(true);

            let title = gtk4::Label::new(Some(&rec.title));
            title.set_halign(gtk4::Align::Start);
            title.set_ellipsize(pango::EllipsizeMode::End);
            title.add_css_class("pinepdf-recent-title");
            vbox.append(&title);

            let sub_txt = format!(
                "Page {} / {} · {}",
                rec.page + 1,
                rec.page_count.max(1),
                rec.path
            );
            let sub = gtk4::Label::new(Some(&sub_txt));
            sub.set_halign(gtk4::Align::Start);
            sub.set_ellipsize(pango::EllipsizeMode::Middle);
            sub.add_css_class("pinepdf-recent-sub");
            vbox.append(&sub);

            hbox.append(&vbox);

            let del_btn = gtk4::Button::from_icon_name("user-trash-symbolic");
            del_btn.add_css_class("flat");
            del_btn.set_valign(gtk4::Align::Center);
            let s_del = self.clone();
            let path_del = rec.path.clone();
            del_btn.connect_clicked(move |_| {
                {
                    let mut inner = s_del.inner.borrow_mut();
                    inner.app_state.remove_recent(&path_del);
                    let _ = save_state(&inner.app_state);
                }
                s_del.refresh_recent_list();
            });
            hbox.append(&del_btn);

            let tap = gtk4::GestureClick::new();
            let s_open = self.clone();
            let path_open = PathBuf::from(&rec.path);
            tap.connect_pressed(move |_, n_press, _, _| {
                if n_press == 1 {
                    s_open.open_file(path_open.clone(), None);
                }
            });
            vbox.add_controller(tap);

            row.set_child(Some(&hbox));
            lb.append(&row);
        }
    }

    fn prompt_password(&self, path: PathBuf) {
        let window = self.inner.borrow().window.clone();
        let dlg = adw::AlertDialog::new(
            Some("Encrypted PDF"),
            Some("Enter the document password to unlock this PDF."),
        );
        dlg.add_responses(&[("cancel", "Cancel"), ("open", "Unlock")]);
        dlg.set_response_appearance("open", adw::ResponseAppearance::Suggested);
        dlg.set_default_response(Some("open"));

        let pw_entry = gtk4::PasswordEntry::new();
        pw_entry.set_show_peek_icon(true);
        dlg.set_extra_child(Some(&pw_entry));

        let s = self.clone();
        let pw_clone = pw_entry.clone();
        dlg.choose(Some(&window), gio::Cancellable::NONE, move |resp| {
            if resp == "open" {
                s.open_file(path.clone(), Some(pw_clone.text().to_string()));
            }
        });
    }

    fn open_jump_dialog(&self) {
        let (window, cur_page, total_pages) = {
            let inner = self.inner.borrow();
            let Some(ref doc) = inner.active_doc else {
                return;
            };
            (inner.window.clone(), doc.page + 1, doc.meta.page_count.max(1))
        };

        let dlg = adw::AlertDialog::new(
            Some("Jump to Page"),
            Some(&format!("Enter a page number (1 – {total_pages}):")),
        );
        dlg.add_responses(&[("cancel", "Cancel"), ("go", "Go")]);
        dlg.set_response_appearance("go", adw::ResponseAppearance::Suggested);
        dlg.set_default_response(Some("go"));

        let spin = gtk4::SpinButton::with_range(1.0, total_pages as f64, 1.0);
        spin.set_value(cur_page as f64);
        dlg.set_extra_child(Some(&spin));

        let s = self.clone();
        let spin_c = spin.clone();
        dlg.choose(Some(&window), gio::Cancellable::NONE, move |resp| {
            if resp == "go" {
                let target = (spin_c.value() as usize).saturating_sub(1);
                s.go_to_page(target);
            }
        });
    }

    fn open_toc_dialog(&self) {
        let (window, outline) = {
            let inner = self.inner.borrow();
            let Some(ref doc) = inner.active_doc else {
                return;
            };
            (inner.window.clone(), doc.meta.outline.clone())
        };
        if outline.is_empty() {
            self.show_toast("This PDF has no table of contents");
            return;
        }

        let dlg = adw::Dialog::builder()
            .title("Table of Contents")
            .content_width(340)
            .content_height(460)
            .build();

        let tview = adw::ToolbarView::new();
        let hdr = adw::HeaderBar::new();
        let close_btn = gtk4::Button::with_label("Close");
        let dlg_c = dlg.clone();
        close_btn.connect_clicked(move |_| {
            dlg_c.close();
        });
        hdr.pack_start(&close_btn);
        tview.add_top_bar(&hdr);

        let scroll = gtk4::ScrolledWindow::new();
        scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);

        let lb = gtk4::ListBox::new();
        lb.set_selection_mode(gtk4::SelectionMode::None);
        lb.add_css_class("boxed-list");
        lb.set_margin_top(10);
        lb.set_margin_bottom(14);
        lb.set_margin_start(10);
        lb.set_margin_end(10);

        let pages: Rc<Vec<usize>> = Rc::new(outline.iter().map(|e| e.page_index).collect());
        for entry in outline {
            let row = gtk4::ListBoxRow::new();
            let hbox = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
            hbox.set_margin_top(8);
            hbox.set_margin_bottom(8);
            hbox.set_margin_start(10 + entry.level.min(4) * 14);
            hbox.set_margin_end(10);

            let lbl = gtk4::Label::new(Some(&entry.title));
            lbl.set_halign(gtk4::Align::Start);
            lbl.set_hexpand(true);
            lbl.set_ellipsize(pango::EllipsizeMode::End);
            hbox.append(&lbl);

            let p_lbl = gtk4::Label::new(Some(&format!("p.{}", entry.page_index + 1)));
            p_lbl.add_css_class("dim-label");
            hbox.append(&p_lbl);

            row.set_child(Some(&hbox));
            lb.append(&row);
        }

        let s = self.clone();
        let dlg_r = dlg.clone();
        lb.connect_row_activated(move |_, row| {
            let idx = row.index();
            if idx >= 0 {
                if let Some(&target_page) = pages.get(idx as usize) {
                    dlg_r.close();
                    s.go_to_page(target_page);
                }
            }
        });

        scroll.set_child(Some(&lb));
        tview.set_content(Some(&scroll));
        dlg.set_child(Some(&tview));
        dlg.present(Some(&window));
    }

    fn open_info_dialog(&self) {
        let (window, summary) = {
            let inner = self.inner.borrow();
            let Some(ref doc) = inner.active_doc else {
                drop(inner);
                self.show_toast("Open a PDF first");
                return;
            };
            let size_bytes = fs::metadata(&doc.meta.path).map(|m| m.len()).unwrap_or(0);
            let (pw, ph) = doc.current_page_size();
            let author = if doc.meta.author.is_empty() {
                "—"
            } else {
                &doc.meta.author
            };
            let txt = format!(
                "Title: {}\nAuthor: {author}\nPages: {}\nPage size: {:.0} × {:.0} pt\nFile size: {:.1} KB\nPath: {}",
                doc.meta.title,
                doc.meta.page_count,
                pw,
                ph,
                (size_bytes as f64) / 1024.0,
                doc.meta.path.display()
            );
            (inner.window.clone(), txt)
        };

        let dlg = adw::AlertDialog::new(Some("Document Info"), Some(&summary));
        dlg.add_response("ok", "OK");
        dlg.present(Some(&window));
    }

    pub fn show_toast(&self, msg: &str) {
        let toast = adw::Toast::new(msg);
        self.inner.borrow().toast_overlay.add_toast(toast);
    }

    /// Runs an asynchronous end-to-end UI + Poppler worker verification under headless Phoc.
    pub fn start_smoke_test(&self, app: &adw::Application) {
        let smoke_pdf = std::env::temp_dir().join(format!("pinepdf_smoke_{}.pdf", std::process::id()));
        assert!(generate_sample_pdf(&smoke_pdf), "Failed to generate smoke PDF");
        self.open_file(smoke_pdf.clone(), None);

        let s = self.clone();
        let app_c = app.clone();
        let stage = Rc::new(RefCell::new(0u8));
        let ticks = Rc::new(RefCell::new(0u32));

        glib::timeout_add_local(std::time::Duration::from_millis(80), move || {
            let mut t = ticks.borrow_mut();
            *t += 1;
            if *t > 125 {
                panic!("PinePDF smoke test timed out at stage {}", *stage.borrow());
            }

            let cur_stage = *stage.borrow();
            match cur_stage {
                0 => {
                    let ready = {
                        let inner = s.inner.borrow();
                        inner.active_doc.as_ref().is_some_and(|d| d.meta.page_count == 3)
                            && inner.page_picture.paintable().is_some()
                    };
                    if ready {
                        *stage.borrow_mut() = 1;
                        s.step_page(1);
                        s.set_night_mode(true);
                        s.run_search("RK3399");
                    }
                }
                1 => {
                    let done = {
                        let inner = s.inner.borrow();
                        let doc_ok = inner.active_doc.as_ref().is_some_and(|d| {
                            d.night_mode
                                && d.total_search_matches() >= 1
                                && d.page == 0
                        });
                        doc_ok && inner.cache.len() >= 2 && inner.page_picture.paintable().is_some()
                    };
                    if done {
                        let cache_len = s.inner.borrow().cache.len();
                        let state_path = crate::config::get_config_dir().join("state.json");
                        assert!(state_path.exists(), "state.json was not persisted");
                        println!("PINEPDF_RUST_SMOKE_OK cache_entries={cache_len}");
                        let _ = fs::remove_file(&smoke_pdf);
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
