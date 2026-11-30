//! Native GTK4 + Libadwaita + WebKitGTK 6.0 UI and tab hibernation engine for PineBrowse.

use adw::prelude::*;
use gtk4::gdk;
use gtk4::gio;
use gtk4::glib;
use gtk4::pango;
use libadwaita as adw;
use std::cell::RefCell;
use std::fs;
use std::path::PathBuf;
use std::rc::Rc;
use std::time::{Duration, Instant};
use webkit6::prelude::*;
use webkit6::{
    CacheModel, CookieAcceptPolicy, CookiePersistentStorage, FindOptions, HardwareAccelerationPolicy,
    LoadEvent, MemoryPressureSettings, NetworkSession, PolicyDecisionType, Settings,
    UserContentFilter, UserContentManager, WebContext, WebView,
};

use crate::adblock::load_or_compile_filter;
use crate::config::{
    downloads_dir, get_cache_dir, get_data_dir, html_escape, load_config, next_unique_download_path,
    normalize_input_to_url, save_config, url_host, Bookmark, BrowserConfig as AppConfig, HOME_URI,
};

pub const APP_ID: &str = "org.pinephone.PineBrowse";
pub const MAX_TABS: usize = 5;
pub const MAX_LIVE_WEBVIEWS: usize = 3;
pub const IDLE_HIBERNATE_SECS: u64 = 120;
pub const DEFAULT_ZOOM: f64 = 1.0;

const MOBILE_UA: &str = "Mozilla/5.0 (Linux; Android 14; Mobile) \
    AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Mobile Safari/537.36";
const DESKTOP_UA: &str = "Mozilla/5.0 (X11; Linux x86_64) \
    AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36";

const STYLE_CSS: &str = include_str!("../style.css");

struct BrowserTab {
    tab_id: u32,
    webview: Option<WebView>,
    title: String,
    uri: String,
    is_loading: bool,
    progress: f64,
    last_active: Instant,
    hibernated: bool,
}

fn build_home_html(bookmarks: &[Bookmark], tab_count: usize, live_count: usize) -> String {
    let mut cards = String::new();
    for bm in bookmarks.iter().take(12) {
        let title = html_escape(if bm.title.trim().is_empty() {
            &bm.url
        } else {
            &bm.title
        });
        let url = html_escape(&bm.url);
        let host = html_escape(url_host(&bm.url));
        cards.push_str(&format!(
            "<a class=\"card\" href=\"{url}\">\
             <div class=\"card-title\">{title}</div>\
             <div class=\"card-url\">{host}</div>\
             </a>"
        ));
    }
    if cards.is_empty() {
        cards.push_str("<p class=\"muted\">No bookmarks yet.</p>");
    }

    format!(
        "<!DOCTYPE html>
<html>
<head>
<meta charset=\"utf-8\">
<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">
<title>New Tab</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{
    margin: 0; padding: 20px 14px 32px;
    font-family: system-ui, -apple-system, sans-serif;
    background: #16181d; color: #eceff4;
  }}
  .hero {{ text-align: center; margin: 12px 0 18px; }}
  .hero h1 {{ margin: 0 0 4px; font-size: 1.35rem; }}
  .muted {{ color: #9aa4b2; font-size: 0.85rem; margin: 0; }}
  form {{ display: flex; gap: 8px; margin: 0 0 20px; }}
  input {{
    flex: 1; padding: 11px 13px; border-radius: 99px; border: 1px solid #303642;
    background: #22262e; color: #ffffff; font-size: 0.95rem;
  }}
  button {{
    padding: 0 16px; border-radius: 99px; border: none;
    background: #3584e4; color: #fff; font-weight: 600; font-size: 0.9rem;
  }}
  .grid {{
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px;
  }}
  .card {{
    display: block; text-decoration: none; color: inherit;
    background: #21252d; border: 1px solid #2d333f; border-radius: 12px;
    padding: 12px;
  }}
  .card-title {{ font-weight: 600; font-size: 0.92rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .card-url {{ color: #8b95a5; font-size: 0.76rem; margin-top: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
</style>
</head>
<body>
  <div class=\"hero\">
    <h1>PineBrowse</h1>
    <p class=\"muted\">Native Rust · Ad-Block Active · {tab_count}/{MAX_TABS} Tabs ({live_count} live)</p>
  </div>
  <form action=\"https://duckduckgo.com/\" method=\"get\">
    <input type=\"search\" name=\"q\" placeholder=\"Search DuckDuckGo or enter URL above...\" autocomplete=\"off\">
    <button type=\"submit\">Go</button>
  </form>
  <div class=\"grid\">{cards}</div>
</body>
</html>"
    )
}

#[derive(Clone)]
pub struct PineBrowseState {
    inner: Rc<RefCell<BrowserStateInner>>,
}

struct BrowserStateInner {
    app: adw::Application,
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    window_title: adw::WindowTitle,
    back_btn: gtk4::Button,
    reload_btn: gtk4::Button,
    url_entry: gtk4::Entry,
    go_btn: gtk4::Button,
    tab_btn: gtk4::Button,
    find_bar: gtk4::SearchBar,
    find_entry: gtk4::SearchEntry,
    tab_stack: gtk4::Stack,
    progress_bar: gtk4::ProgressBar,

    network_session: NetworkSession,
    settings: Settings,
    ucm: UserContentManager,
    adblock_filter: Option<UserContentFilter>,

    config: AppConfig,
    tabs: Vec<BrowserTab>,
    active_tab_id: Option<u32>,
    next_tab_id: u32,
    idle_timer_id: Option<glib::SourceId>,
    cleaned_up: bool,
}

impl PineBrowseState {
    pub fn new(app: &adw::Application, initial_url: Option<&str>) -> Self {
        let data_dir = get_data_dir();
        let cache_dir = get_cache_dir();
        let _ = fs::create_dir_all(&data_dir);
        let _ = fs::create_dir_all(&cache_dir);

        if let Some(ctx) = WebContext::default() {
            ctx.set_cache_model(CacheModel::DocumentViewer);
        }

        let network_session =
            NetworkSession::new(Some(&data_dir.to_string_lossy()), Some(&cache_dir.to_string_lossy()));
        network_session.set_persistent_credential_storage_enabled(true);

        let mut mps = MemoryPressureSettings::new();
        mps.set_memory_limit(320);
        mps.set_conservative_threshold(0.35);
        mps.set_strict_threshold(0.60);
        mps.set_kill_threshold(0.85);
        mps.set_poll_interval(30.0);
        NetworkSession::set_memory_pressure_settings(&mut mps);

        if let Some(cookie_mgr) = network_session.cookie_manager() {
            cookie_mgr.set_persistent_storage(
                &data_dir.join("cookies.sqlite").to_string_lossy(),
                CookiePersistentStorage::Sqlite,
            );
            cookie_mgr.set_accept_policy(CookieAcceptPolicy::NoThirdParty);
        }

        let config = load_config();
        let settings = Settings::new();
        settings.set_user_agent(Some(if config.desktop_mode {
            DESKTOP_UA
        } else {
            MOBILE_UA
        }));
        settings.set_enable_javascript(true);
        settings.set_enable_smooth_scrolling(true);
        settings.set_enable_back_forward_navigation_gestures(true);
        settings.set_enable_media(true);
        settings.set_enable_mediasource(true);
        settings.set_media_playback_requires_user_gesture(true);
        settings.set_enable_page_cache(true);
        settings.set_enable_webrtc(false);
        settings.set_enable_media_stream(false);
        settings.set_enable_webgl(false);
        settings.set_hardware_acceleration_policy(HardwareAccelerationPolicy::Never);

        let ucm = UserContentManager::new();

        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PineBrowse")
            .default_width(360)
            .default_height(680)
            .build();

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let toolbar_view = adw::ToolbarView::new();
        toast_overlay.set_child(Some(&toolbar_view));

        let header = adw::HeaderBar::new();
        header.set_show_title(true);
        let window_title = adw::WindowTitle::new("PineBrowse", "");
        header.set_title_widget(Some(&window_title));

        let back_btn = gtk4::Button::from_icon_name("go-previous-symbolic");
        back_btn.set_tooltip_text(Some("Back"));
        header.pack_start(&back_btn);

        let reload_btn = gtk4::Button::from_icon_name("view-refresh-symbolic");
        reload_btn.set_tooltip_text(Some("Reload / Stop"));
        header.pack_start(&reload_btn);

        let tab_btn = gtk4::Button::with_label(&format!("1/{MAX_TABS}"));
        tab_btn.add_css_class("pinebrowse-tab-pill");
        tab_btn.set_tooltip_text(Some(&format!("Tabs (max {MAX_TABS})")));
        header.pack_end(&tab_btn);

        let menu = gio::Menu::new();
        let sec_nav = gio::Menu::new();
        sec_nav.append(Some("New Tab (max 5)"), Some("win.new-tab"));
        sec_nav.append(Some("Forward"), Some("win.go-forward"));
        sec_nav.append(Some("Find in Page"), Some("win.find-in-page"));
        menu.append_section(None, &sec_nav);

        let sec_bm = gio::Menu::new();
        sec_bm.append(Some("Bookmarks"), Some("win.bookmarks"));
        sec_bm.append(Some("Bookmark This Page"), Some("win.add-bookmark"));
        menu.append_section(None, &sec_bm);

        let sec_perf = gio::Menu::new();
        sec_perf.append(Some("Ad & Tracker Blocker"), Some("win.toggle-adblock"));
        sec_perf.append(Some("Desktop Site"), Some("win.toggle-desktop"));
        sec_perf.append(Some("Hibernate Background Tabs"), Some("win.hibernate-bg"));
        sec_perf.append(Some("Zoom In"), Some("win.zoom-in"));
        sec_perf.append(Some("Zoom Out"), Some("win.zoom-out"));
        sec_perf.append(Some("Reset Zoom"), Some("win.zoom-reset"));
        menu.append_section(Some("Performance & View"), &sec_perf);

        let sec_priv = gio::Menu::new();
        sec_priv.append(Some("Clear Cache & Cookies"), Some("win.clear-data"));
        menu.append_section(None, &sec_priv);

        let menu_btn = gtk4::MenuButton::builder()
            .icon_name("open-menu-symbolic")
            .menu_model(&menu)
            .build();
        header.pack_end(&menu_btn);
        toolbar_view.add_top_bar(&header);

        let addr_bar = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        addr_bar.add_css_class("pinebrowse-addr-bar");
        addr_bar.set_hexpand(true);

        let url_entry = gtk4::Entry::new();
        url_entry.set_placeholder_text(Some("Search or enter URL"));
        url_entry.set_hexpand(true);
        url_entry.set_width_chars(10);
        url_entry.set_input_purpose(gtk4::InputPurpose::Url);
        url_entry.add_css_class("pinebrowse-url-entry");

        let go_btn = gtk4::Button::from_icon_name("go-next-symbolic");
        go_btn.set_tooltip_text(Some("Go"));
        go_btn.add_css_class("pinebrowse-go-btn");
        go_btn.add_css_class("suggested-action");

        addr_bar.append(&url_entry);
        addr_bar.append(&go_btn);
        toolbar_view.add_top_bar(&addr_bar);

        let content_box = gtk4::Box::new(gtk4::Orientation::Vertical, 0);

        let find_bar = gtk4::SearchBar::new();
        let find_entry = gtk4::SearchEntry::new();
        find_entry.set_placeholder_text(Some("Find in page..."));
        find_entry.set_hexpand(true);
        find_bar.set_child(Some(&find_entry));
        find_bar.connect_entry(&find_entry);
        content_box.append(&find_bar);

        let overlay = gtk4::Overlay::new();
        overlay.set_vexpand(true);

        let tab_stack = gtk4::Stack::new();
        tab_stack.set_transition_type(gtk4::StackTransitionType::None);
        overlay.set_child(Some(&tab_stack));

        let progress_bar = gtk4::ProgressBar::new();
        progress_bar.add_css_class("pinebrowse-progress");
        progress_bar.set_valign(gtk4::Align::Start);
        progress_bar.set_halign(gtk4::Align::Fill);
        progress_bar.set_can_target(false);
        progress_bar.set_visible(false);
        overlay.add_overlay(&progress_bar);

        content_box.append(&overlay);
        toolbar_view.set_content(Some(&content_box));

        let state = Self {
            inner: Rc::new(RefCell::new(BrowserStateInner {
                app: app.clone(),
                window,
                toast_overlay,
                window_title,
                back_btn,
                reload_btn,
                url_entry,
                go_btn,
                tab_btn,
                find_bar,
                find_entry,
                tab_stack,
                progress_bar,
                network_session,
                settings,
                ucm,
                adblock_filter: None,
                config,
                tabs: Vec::new(),
                active_tab_id: None,
                next_tab_id: 1,
                idle_timer_id: None,
                cleaned_up: false,
            })),
        };

        state.setup_signals_and_actions(data_dir);

        let target = initial_url
            .map(normalize_input_to_url)
            .unwrap_or_else(|| HOME_URI.to_string());
        state.open_new_tab(&target, true);
        state
    }

    pub fn present(&self) {
        self.inner.borrow().window.present();
    }

    pub fn close_cleanly(&self) {
        let (win, to_terminate) = {
            let mut inner = self.inner.borrow_mut();
            inner.cleaned_up = true;
            if let Some(id) = inner.idle_timer_id.take() {
                id.remove();
            }
            let wvs: Vec<WebView> = inner
                .tabs
                .iter_mut()
                .filter_map(|tab| tab.webview.take())
                .collect();
            (inner.window.clone(), wvs)
        };
        for wv in to_terminate {
            wv.terminate_web_process();
        }
        win.close();
    }

    fn setup_signals_and_actions(&self, data_dir: PathBuf) {
        // Async compiled content-blocker filter load
        let st_flt = self.clone();
        load_or_compile_filter(&data_dir.join("adblock-store"), move |flt| {
            let mut inner = st_flt.inner.borrow_mut();
            inner.adblock_filter = flt.clone();
            if let Some(ref filter) = flt {
                if inner.config.adblock_enabled {
                    inner.ucm.add_filter(filter);
                }
            }
        });

        // Downloads handler
        let st_dl = self.clone();
        self.inner
            .borrow()
            .network_session
            .connect_download_started(move |_sess, dl| {
                let downloads = downloads_dir();
                let _ = fs::create_dir_all(&downloads);

                let dl_dir = downloads.clone();
                dl.connect_decide_destination(move |download, suggested| {
                    let dest = next_unique_download_path(&dl_dir, suggested);
                    let uri = gio::File::for_path(&dest).uri();
                    download.set_destination(&uri);
                    true
                });

                let st_done = st_dl.clone();
                dl.connect_finished(move |download| {
                    let fname = download
                        .destination()
                        .and_then(|u| {
                            PathBuf::from(u.as_str())
                                .file_name()
                                .map(|n| n.to_string_lossy().into_owned())
                        })
                        .unwrap_or_else(|| "download".to_string());
                    st_done.show_toast(&format!("Saved to Downloads/{fname}"));
                });
            });

        let (window, app, back_btn, reload_btn, url_entry, go_btn, tab_btn, find_entry, adblock_on, desktop_on) = {
            let inner = self.inner.borrow();
            (
                inner.window.clone(),
                inner.app.clone(),
                inner.back_btn.clone(),
                inner.reload_btn.clone(),
                inner.url_entry.clone(),
                inner.go_btn.clone(),
                inner.tab_btn.clone(),
                inner.find_entry.clone(),
                inner.config.adblock_enabled,
                inner.config.desktop_mode,
            )
        };

        // Window actions
        let add_simple = |name: &str, f: Box<dyn Fn()>| {
            let act = gio::SimpleAction::new(name, None);
            act.connect_activate(move |_, _| f());
            window.add_action(&act);
        };

        let s = self.clone();
        add_simple("new-tab", Box::new(move || { s.open_new_tab(HOME_URI, true); }));
        let s = self.clone();
        add_simple("close-tab", Box::new(move || {
            let tid = s.inner.borrow().active_tab_id;
            s.close_tab(tid);
        }));
        let s = self.clone();
        add_simple("go-forward", Box::new(move || s.go_forward()));
        let s = self.clone();
        add_simple("find-in-page", Box::new(move || {
            let fb = s.inner.borrow().find_bar.clone();
            fb.set_search_mode(!fb.is_search_mode());
        }));
        let s = self.clone();
        add_simple("focus-url", Box::new(move || {
            let entry = s.inner.borrow().url_entry.clone();
            entry.grab_focus();
            entry.select_region(0, -1);
        }));
        let s = self.clone();
        add_simple("bookmarks", Box::new(move || s.open_bookmarks_dialog()));
        let s = self.clone();
        add_simple("add-bookmark", Box::new(move || s.bookmark_current_page()));
        let s = self.clone();
        add_simple("hibernate-bg", Box::new(move || {
            let count = s.hibernate_all_background(Duration::ZERO);
            if count > 0 {
                s.show_toast(&format!("Hibernated {count} background tab(s)"));
            } else {
                s.show_toast("No active background tabs to hibernate");
            }
        }));
        let s = self.clone();
        add_simple("zoom-in", Box::new(move || s.adjust_zoom(Some(0.1))));
        let s = self.clone();
        add_simple("zoom-out", Box::new(move || s.adjust_zoom(Some(-0.1))));
        let s = self.clone();
        add_simple("zoom-reset", Box::new(move || s.adjust_zoom(None)));
        let s = self.clone();
        add_simple("clear-data", Box::new(move || s.confirm_clear_data()));

        // Stateful actions
        let act_ad = gio::SimpleAction::new_stateful("toggle-adblock", None, &adblock_on.to_variant());
        let s = self.clone();
        act_ad.connect_activate(move |act, _| {
            let cur = act.state().and_then(|v| v.get::<bool>()).unwrap_or(true);
            let next = !cur;
            act.set_state(&next.to_variant());
            s.toggle_adblock(next);
        });
        window.add_action(&act_ad);

        let act_desk = gio::SimpleAction::new_stateful("toggle-desktop", None, &desktop_on.to_variant());
        let s = self.clone();
        act_desk.connect_activate(move |act, _| {
            let cur = act.state().and_then(|v| v.get::<bool>()).unwrap_or(false);
            let next = !cur;
            act.set_state(&next.to_variant());
            s.toggle_desktop_mode(next);
        });
        window.add_action(&act_desk);

        app.set_accels_for_action("win.new-tab", &["<Control>t"]);
        app.set_accels_for_action("win.close-tab", &["<Control>w"]);
        app.set_accels_for_action("win.find-in-page", &["<Control>f"]);
        app.set_accels_for_action("win.focus-url", &["<Control>l"]);

        // Header & Find UI signals
        let s = self.clone();
        back_btn.connect_clicked(move |_| s.go_back());

        let s = self.clone();
        reload_btn.connect_clicked(move |_| s.reload_or_stop());

        let s = self.clone();
        url_entry.connect_activate(move |_| s.navigate_from_url_entry());

        let s = self.clone();
        go_btn.connect_clicked(move |_| s.navigate_from_url_entry());

        url_entry.connect_changed(|entry| {
            let has_text = !entry.text().is_empty();
            entry.set_secondary_icon_name(if has_text {
                Some("edit-clear-symbolic")
            } else {
                None
            });
        });

        url_entry.connect_icon_release(|entry, pos| {
            if pos == gtk4::EntryIconPosition::Secondary {
                entry.set_text("");
                entry.grab_focus();
            }
        });

        let s = self.clone();
        tab_btn.connect_clicked(move |_| s.open_tabs_dialog());

        let s = self.clone();
        find_entry.connect_search_changed(move |entry| s.find_in_active(&entry.text()));
        let s = self.clone();
        find_entry.connect_activate(move |_| s.find_next());

        // Pause/resume hibernation timer based on window focus (0 wakeups in background)
        let s = self.clone();
        window.connect_is_active_notify(move |_| s.sync_idle_timer());

        let s = self.clone();
        window.connect_close_request(move |_| {
            let to_terminate: Vec<WebView> = {
                let mut inner = s.inner.borrow_mut();
                inner.cleaned_up = true;
                if let Some(id) = inner.idle_timer_id.take() {
                    id.remove();
                }
                inner
                    .tabs
                    .iter_mut()
                    .filter_map(|tab| tab.webview.take())
                    .collect()
            };
            for wv in to_terminate {
                wv.terminate_web_process();
            }
            glib::Propagation::Proceed
        });
    }

    fn live_tab_count(&self) -> usize {
        self.inner
            .borrow()
            .tabs
            .iter()
            .filter(|t| t.webview.is_some())
            .count()
    }

    fn sync_idle_timer(&self) {
        let should_run = {
            let inner = self.inner.borrow();
            !inner.cleaned_up
                && inner.window.is_active()
                && inner.tabs.iter().filter(|t| t.webview.is_some()).count() > 1
        };

        let mut inner = self.inner.borrow_mut();
        if should_run && inner.idle_timer_id.is_none() {
            let s = self.clone();
            let id = glib::timeout_add_seconds_local(30, move || {
                if s.inner.borrow().cleaned_up || !s.inner.borrow().window.is_active() {
                    s.inner.borrow_mut().idle_timer_id = None;
                    return glib::ControlFlow::Break;
                }
                s.hibernate_all_background(Duration::from_secs(IDLE_HIBERNATE_SECS));
                if s.live_tab_count() <= 1 {
                    s.inner.borrow_mut().idle_timer_id = None;
                    glib::ControlFlow::Break
                } else {
                    glib::ControlFlow::Continue
                }
            });
            inner.idle_timer_id = Some(id);
        } else if !should_run {
            if let Some(id) = inner.idle_timer_id.take() {
                id.remove();
            }
        }
    }

    pub fn open_new_tab(&self, raw_url: &str, switch_to: bool) -> Option<u32> {
        let count = self.inner.borrow().tabs.len();
        if count >= MAX_TABS {
            if raw_url != HOME_URI {
                if let Some(tid) = self.inner.borrow().active_tab_id {
                    self.navigate_tab(tid, raw_url);
                    self.show_toast(&format!("Max {MAX_TABS} tabs reached — opened in current tab"));
                    return Some(tid);
                }
            }
            self.show_toast(&format!("Maximum {MAX_TABS} tabs open — close a tab first"));
            return None;
        }

        // Enforce strict MAX_LIVE_WEBVIEWS (3 live processes max) by hibernating oldest background tab
        self.enforce_live_tab_cap(MAX_LIVE_WEBVIEWS.saturating_sub(1));

        let tid = {
            let mut inner = self.inner.borrow_mut();
            let id = inner.next_tab_id;
            inner.next_tab_id += 1;
            inner.tabs.push(BrowserTab {
                tab_id: id,
                webview: None,
                title: "New Tab".to_string(),
                uri: raw_url.to_string(),
                is_loading: false,
                progress: 0.0,
                last_active: Instant::now(),
                hibernated: false,
            });
            id
        };

        self.attach_webview_for_tab(tid);
        self.navigate_tab(tid, raw_url);
        if switch_to || self.inner.borrow().active_tab_id.is_none() {
            self.switch_tab(tid);
        } else {
            if let Some(t) = self.inner.borrow().tabs.iter().find(|t| t.tab_id == tid) {
                if let Some(ref wv) = t.webview {
                    wv.set_is_muted(true);
                }
            }
            self.update_chrome();
        }
        self.sync_idle_timer();
        Some(tid)
    }

    fn attach_webview_for_tab(&self, tab_id: u32) {
        let (ns, settings, ucm, zoom, stack) = {
            let inner = self.inner.borrow();
            (
                inner.network_session.clone(),
                inner.settings.clone(),
                inner.ucm.clone(),
                inner.config.zoom_level.clamp(0.5, 1.8),
                inner.tab_stack.clone(),
            )
        };

        let wv = WebView::builder()
            .network_session(&ns)
            .settings(&settings)
            .user_content_manager(&ucm)
            .build();
        wv.set_vexpand(true);
        wv.set_hexpand(true);
        wv.set_zoom_level(zoom);

        let name = tab_id.to_string();
        stack.add_named(&wv, Some(&name));

        {
            let mut inner = self.inner.borrow_mut();
            if let Some(tab) = inner.tabs.iter_mut().find(|t| t.tab_id == tab_id) {
                tab.webview = Some(wv.clone());
                tab.hibernated = false;
                tab.last_active = Instant::now();
            }
        }

        let s = self.clone();
        wv.connect_load_changed(move |_, ev| {
            let is_active = {
                let mut inner = s.inner.borrow_mut();
                if let Some(tab) = inner.tabs.iter_mut().find(|t| t.tab_id == tab_id) {
                    match ev {
                        LoadEvent::Started => tab.is_loading = true,
                        LoadEvent::Finished => {
                            tab.is_loading = false;
                            tab.progress = 1.0;
                        }
                        _ => {}
                    }
                }
                inner.active_tab_id == Some(tab_id)
            };
            if is_active {
                s.update_chrome();
            }
        });

        let s = self.clone();
        wv.connect_load_failed(move |_, _ev, uri, err| {
            let is_active = {
                let mut inner = s.inner.borrow_mut();
                if let Some(tab) = inner.tabs.iter_mut().find(|t| t.tab_id == tab_id) {
                    tab.is_loading = false;
                }
                inner.active_tab_id == Some(tab_id)
            };
            if err.code() == 302 {
                return true;
            }
            if is_active {
                s.update_chrome();
                s.show_toast(&format!("{} ({uri})", err.message()));
            }
            false
        });

        let s = self.clone();
        wv.connect_notify_local(Some("title"), move |view, _| {
            let mut inner = s.inner.borrow_mut();
            if let Some(tab) = inner.tabs.iter_mut().find(|t| t.tab_id == tab_id) {
                let t = view.title().map(|g| g.trim().to_string()).unwrap_or_default();
                tab.title = if !t.is_empty() {
                    t
                } else if tab.uri == HOME_URI {
                    "New Tab".to_string()
                } else {
                    tab.uri.clone()
                };
            }
        });

        let s = self.clone();
        wv.connect_notify_local(Some("uri"), move |view, _| {
            let new_uri = view.uri().map(|g| g.to_string()).unwrap_or_else(|| HOME_URI.to_string());
            let is_active = {
                let mut inner = s.inner.borrow_mut();
                if let Some(tab) = inner.tabs.iter_mut().find(|t| t.tab_id == tab_id) {
                    tab.uri = new_uri;
                }
                inner.active_tab_id == Some(tab_id)
            };
            if is_active {
                s.update_chrome();
            }
        });

        let s = self.clone();
        wv.connect_notify_local(Some("estimated-load-progress"), move |view, _| {
            let prog = view.estimated_load_progress();
            let is_active = {
                let mut inner = s.inner.borrow_mut();
                if let Some(tab) = inner.tabs.iter_mut().find(|t| t.tab_id == tab_id) {
                    tab.progress = prog;
                }
                inner.active_tab_id == Some(tab_id)
            };
            if is_active {
                s.update_chrome();
            }
        });

        let s = self.clone();
        wv.connect_create(move |_, nav_action| {
            if let Some(uri) = nav_action.request().and_then(|r| r.uri()) {
                s.open_new_tab(&uri, true);
            }
            None
        });

        let _s = self.clone();
        wv.connect_decide_policy(move |_, _decision, decision_type| {
            if decision_type == PolicyDecisionType::NewWindowAction {
                return false;
            }
            false
        });

        let s = self.clone();
        wv.connect_web_process_terminated(move |_, _reason| {
            let is_active = {
                let mut inner = s.inner.borrow_mut();
                if let Some(tab) = inner.tabs.iter_mut().find(|t| t.tab_id == tab_id) {
                    tab.is_loading = false;
                }
                inner.active_tab_id == Some(tab_id)
            };
            if is_active {
                s.update_chrome();
                s.show_toast("Tab stopped — tap Reload");
            }
        });
    }

    pub fn switch_tab(&self, tab_id: u32) {
        let (old_id, need_wake, wake_uri) = {
            let mut inner = self.inner.borrow_mut();
            let old = inner.active_tab_id;
            inner.active_tab_id = Some(tab_id);
            let mut wake = false;
            let mut uri = HOME_URI.to_string();
            for tab in &mut inner.tabs {
                if Some(tab.tab_id) == old && old != Some(tab_id) {
                    tab.last_active = Instant::now();
                    if let Some(ref wv) = tab.webview {
                        wv.set_is_muted(true);
                    }
                }
                if tab.tab_id == tab_id {
                    tab.last_active = Instant::now();
                    if tab.webview.is_none() {
                        wake = true;
                        uri = tab.uri.clone();
                    } else if let Some(ref wv) = tab.webview {
                        wv.set_is_muted(false);
                    }
                }
            }
            let _ = old;
            (old, wake, uri)
        };
        let _ = old_id;

        if need_wake {
            self.enforce_live_tab_cap(MAX_LIVE_WEBVIEWS.saturating_sub(1));
            self.attach_webview_for_tab(tab_id);
            self.navigate_tab(tab_id, &wake_uri);
        }

        let stack = self.inner.borrow().tab_stack.clone();
        stack.set_visible_child_name(&tab_id.to_string());
        self.update_chrome();
        self.sync_idle_timer();
    }

    fn take_tab_for_hibernation(tab: &mut BrowserTab) -> Option<WebView> {
        let wv = tab.webview.take()?;
        tab.is_loading = false;
        tab.progress = 0.0;
        tab.hibernated = true;
        Some(wv)
    }

    fn detach_and_terminate(stack: &gtk4::Stack, webviews: Vec<WebView>) {
        for wv in webviews {
            wv.set_is_muted(true);
            wv.stop_loading();
            stack.remove(&wv);
            wv.terminate_web_process();
        }
    }

    pub fn hibernate_all_background(&self, min_idle: Duration) -> usize {
        let now = Instant::now();
        let (stack, to_hibernate) = {
            let mut inner = self.inner.borrow_mut();
            let active = inner.active_tab_id;
            let stack = inner.tab_stack.clone();
            let mut wvs = Vec::new();
            for tab in &mut inner.tabs {
                if Some(tab.tab_id) != active
                    && tab.webview.is_some()
                    && !tab.is_loading
                    && now.duration_since(tab.last_active) >= min_idle
                {
                    if let Some(wv) = Self::take_tab_for_hibernation(tab) {
                        wvs.push(wv);
                    }
                }
            }
            (stack, wvs)
        };
        let count = to_hibernate.len();
        Self::detach_and_terminate(&stack, to_hibernate);
        if count > 0 {
            self.update_chrome();
            self.sync_idle_timer();
        }
        count
    }

    fn enforce_live_tab_cap(&self, max_allowed: usize) {
        let (stack, to_hibernate) = {
            let mut inner = self.inner.borrow_mut();
            let active = inner.active_tab_id;
            let stack = inner.tab_stack.clone();
            let mut wvs = Vec::new();
            loop {
                let live_cnt = inner.tabs.iter().filter(|t| t.webview.is_some()).count();
                if live_cnt <= max_allowed {
                    break;
                }
                let oldest_idx = inner
                    .tabs
                    .iter()
                    .enumerate()
                    .filter(|(_, t)| t.webview.is_some() && Some(t.tab_id) != active)
                    .min_by_key(|(_, t)| t.last_active)
                    .map(|(i, _)| i);
                match oldest_idx {
                    Some(idx) => {
                        if let Some(wv) = Self::take_tab_for_hibernation(&mut inner.tabs[idx]) {
                            wvs.push(wv);
                        }
                    }
                    None => break,
                }
            }
            (stack, wvs)
        };
        Self::detach_and_terminate(&stack, to_hibernate);
    }

    pub fn close_tab(&self, tab_id: Option<u32>) {
        let Some(target_id) = tab_id else {
            return;
        };

        let (stack, removed_wv, next_switch) = {
            let mut inner = self.inner.borrow_mut();
            let Some(idx) = inner.tabs.iter().position(|t| t.tab_id == target_id) else {
                return;
            };
            let mut tab = inner.tabs.remove(idx);
            let wv = tab.webview.take();
            let next = if inner.tabs.is_empty() {
                inner.active_tab_id = None;
                None
            } else if inner.active_tab_id == Some(target_id) {
                let next_idx = idx.min(inner.tabs.len() - 1);
                Some(inner.tabs[next_idx].tab_id)
            } else {
                Some(inner.active_tab_id.unwrap_or(inner.tabs[0].tab_id))
            };
            (inner.tab_stack.clone(), wv, next)
        };

        if let Some(wv) = removed_wv {
            Self::detach_and_terminate(&stack, vec![wv]);
        }

        match next_switch {
            None => {
                self.open_new_tab(HOME_URI, true);
            }
            Some(next_id) => {
                self.switch_tab(next_id);
            }
        }
    }

    fn navigate_from_url_entry(&self) {
        let (raw, active_tid) = {
            let inner = self.inner.borrow();
            (inner.url_entry.text().to_string(), inner.active_tab_id)
        };
        let url = normalize_input_to_url(&raw);
        if let Some(tid) = active_tid {
            self.navigate_tab(tid, &url);
        }
        if let Some(wv) = self.active_webview() {
            wv.grab_focus();
        }
        self.update_chrome();
    }

    fn navigate_tab(&self, tab_id: u32, url: &str) {
        let (wv_opt, home_html) = {
            let mut inner = self.inner.borrow_mut();
            let tab_len = inner.tabs.len();
            let live_len = inner.tabs.iter().filter(|t| t.webview.is_some()).count();
            let bookmarks = inner.config.bookmarks.clone();
            let Some(tab) = inner.tabs.iter_mut().find(|t| t.tab_id == tab_id) else {
                return;
            };
            tab.uri = url.to_string();
            let html = if url == HOME_URI {
                tab.title = "New Tab".to_string();
                Some(build_home_html(&bookmarks, tab_len, live_len))
            } else {
                None
            };
            (tab.webview.clone(), html)
        };

        if let Some(wv) = wv_opt {
            if let Some(html) = home_html {
                wv.load_html(&html, Some(HOME_URI));
            } else {
                wv.load_uri(url);
            }
        }
        self.update_chrome();
    }

    fn update_chrome(&self) {
        let inner = self.inner.borrow();
        inner
            .tab_btn
            .set_label(&format!("{}/{MAX_TABS}", inner.tabs.len()));
        let active = inner
            .tabs
            .iter()
            .find(|t| Some(t.tab_id) == inner.active_tab_id)
            .or_else(|| inner.tabs.first());
        let Some(tab) = active else {
            return;
        };

        let can_back = tab.webview.as_ref().is_some_and(|w| w.can_go_back());
        inner.back_btn.set_sensitive(can_back);
        inner.reload_btn.set_icon_name(if tab.is_loading {
            "process-stop-symbolic"
        } else {
            "view-refresh-symbolic"
        });

        let show_prog = tab.is_loading && tab.progress > 0.0 && tab.progress < 1.0;
        inner.progress_bar.set_visible(show_prog);
        if show_prog {
            inner.progress_bar.set_fraction(tab.progress);
        }

        let subtitle = if tab.uri == HOME_URI {
            ""
        } else {
            url_host(&tab.uri)
        };
        inner.window_title.set_subtitle(subtitle);

        if !inner.url_entry.has_focus() {
            let disp = if tab.uri == HOME_URI { "" } else { &tab.uri };
            if inner.url_entry.text().as_str() != disp {
                inner.url_entry.set_text(disp);
            }
        }
    }

    fn active_webview(&self) -> Option<WebView> {
        let inner = self.inner.borrow();
        inner
            .tabs
            .iter()
            .find(|t| Some(t.tab_id) == inner.active_tab_id)
            .and_then(|t| t.webview.clone())
    }

    fn go_back(&self) {
        if let Some(wv) = self.active_webview() {
            if wv.can_go_back() {
                wv.go_back();
            }
        }
    }

    fn go_forward(&self) {
        if let Some(wv) = self.active_webview() {
            if wv.can_go_forward() {
                wv.go_forward();
            }
        }
    }

    fn reload_or_stop(&self) {
        let active_info = {
            let inner = self.inner.borrow();
            inner
                .tabs
                .iter()
                .find(|t| Some(t.tab_id) == inner.active_tab_id)
                .map(|t| (t.tab_id, t.uri.clone(), t.is_loading, t.webview.clone()))
        };
        let Some((tid, uri, is_loading, wv_opt)) = active_info else {
            return;
        };
        if let Some(wv) = wv_opt {
            if is_loading {
                wv.stop_loading();
            } else if uri == HOME_URI {
                self.navigate_tab(tid, HOME_URI);
            } else {
                wv.reload();
            }
        } else {
            self.switch_tab(tid);
        }
    }

    fn find_in_active(&self, query: &str) {
        let Some(wv) = self.active_webview() else {
            return;
        };
        let Some(fc) = wv.find_controller() else {
            return;
        };
        if query.is_empty() {
            fc.search_finish();
        } else {
            let opts = (FindOptions::CASE_INSENSITIVE | FindOptions::WRAP_AROUND).bits();
            fc.search(query, opts, 200);
        }
    }

    fn find_next(&self) {
        if let Some(wv) = self.active_webview() {
            if let Some(fc) = wv.find_controller() {
                fc.search_next();
            }
        }
    }

    fn toggle_adblock(&self, enabled: bool) {
        {
            let mut inner = self.inner.borrow_mut();
            inner.config.adblock_enabled = enabled;
            let _ = save_config(&inner.config);
            if enabled {
                if let Some(ref flt) = inner.adblock_filter {
                    inner.ucm.add_filter(flt);
                }
            } else {
                inner.ucm.remove_all_filters();
            }
        }
        self.show_toast(if enabled {
            "Ad blocker enabled"
        } else {
            "Ad blocker paused"
        });
    }

    fn toggle_desktop_mode(&self, desktop: bool) {
        let active_reload = {
            let mut inner = self.inner.borrow_mut();
            inner.config.desktop_mode = desktop;
            let _ = save_config(&inner.config);
            inner
                .settings
                .set_user_agent(Some(if desktop { DESKTOP_UA } else { MOBILE_UA }));
            inner
                .tabs
                .iter()
                .find(|t| Some(t.tab_id) == inner.active_tab_id && t.uri != HOME_URI)
                .and_then(|t| t.webview.clone())
        };
        if let Some(wv) = active_reload {
            wv.reload();
        }
        self.show_toast(if desktop {
            "Desktop UA active"
        } else {
            "Mobile UA active"
        });
    }

    fn adjust_zoom(&self, delta: Option<f64>) {
        let new_zoom = {
            let mut inner = self.inner.borrow_mut();
            let base = inner
                .tabs
                .iter()
                .find(|t| Some(t.tab_id) == inner.active_tab_id)
                .and_then(|t| t.webview.as_ref())
                .map(|w| w.zoom_level())
                .unwrap_or(inner.config.zoom_level);
            let next = match delta {
                None => DEFAULT_ZOOM,
                Some(d) => ((base + d) * 100.0).round() / 100.0,
            }
            .clamp(0.5, 1.8);
            for tab in &inner.tabs {
                if let Some(ref wv) = tab.webview {
                    wv.set_zoom_level(next);
                }
            }
            inner.config.zoom_level = next;
            let _ = save_config(&inner.config);
            next
        };
        self.show_toast(&format!("Zoom {}%", (new_zoom * 100.0).round() as i32));
    }

    fn open_tabs_dialog(&self) {
        let (window, tabs_snapshot, active_id) = {
            let inner = self.inner.borrow();
            let snap: Vec<(u32, String, String, bool)> = inner
                .tabs
                .iter()
                .map(|t| (t.tab_id, t.title.clone(), t.uri.clone(), t.hibernated))
                .collect();
            (inner.window.clone(), snap, inner.active_tab_id)
        };

        let dlg = adw::Dialog::builder()
            .title(&format!("Tabs ({}/{MAX_TABS})", tabs_snapshot.len()))
            .content_width(340)
            .content_height(430)
            .build();

        let tview = adw::ToolbarView::new();
        let hdr = adw::HeaderBar::new();

        let close_btn = gtk4::Button::with_label("Done");
        let dlg_c = dlg.clone();
        close_btn.connect_clicked(move |_| {
            dlg_c.close();
        });
        hdr.pack_start(&close_btn);

        let new_btn = gtk4::Button::with_label("New Tab");
        new_btn.add_css_class("suggested-action");
        new_btn.set_sensitive(tabs_snapshot.len() < MAX_TABS);
        let s = self.clone();
        let dlg_n = dlg.clone();
        new_btn.connect_clicked(move |_| {
            dlg_n.close();
            s.open_new_tab(HOME_URI, true);
        });
        hdr.pack_end(&new_btn);
        tview.add_top_bar(&hdr);

        let scroll = gtk4::ScrolledWindow::new();
        scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);

        let container = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        container.set_margin_top(10);
        container.set_margin_bottom(14);
        container.set_margin_start(10);
        container.set_margin_end(10);

        let lb = gtk4::ListBox::new();
        lb.set_selection_mode(gtk4::SelectionMode::None);
        lb.add_css_class("boxed-list");

        let tab_ids: Rc<RefCell<Vec<u32>>> = Rc::new(RefCell::new(Vec::with_capacity(tabs_snapshot.len())));
        for (tid, title, uri, hibernated) in tabs_snapshot {
            tab_ids.borrow_mut().push(tid);
            let row = gtk4::ListBoxRow::new();
            let outer = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
            outer.add_css_class("tab-row");

            let col = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
            col.set_hexpand(true);

            let prefix = if Some(tid) == active_id {
                "● "
            } else if hibernated {
                "💤 "
            } else {
                ""
            };
            let t_lbl = gtk4::Label::new(Some(&format!("{prefix}{title}")));
            t_lbl.set_halign(gtk4::Align::Start);
            t_lbl.set_ellipsize(pango::EllipsizeMode::End);
            t_lbl.add_css_class("tab-title");
            col.append(&t_lbl);

            let u_text = if uri == HOME_URI { "Home" } else { &uri };
            let u_lbl = gtk4::Label::new(Some(u_text));
            u_lbl.set_halign(gtk4::Align::Start);
            u_lbl.set_ellipsize(pango::EllipsizeMode::End);
            u_lbl.add_css_class("tab-url");
            col.append(&u_lbl);
            outer.append(&col);

            let x_btn = gtk4::Button::from_icon_name("window-close-symbolic");
            x_btn.add_css_class("flat");
            x_btn.set_valign(gtk4::Align::Center);
            let s = self.clone();
            let dlg_x = dlg.clone();
            x_btn.connect_clicked(move |_| {
                dlg_x.close();
                s.close_tab(Some(tid));
            });
            outer.append(&x_btn);

            row.set_child(Some(&outer));
            lb.append(&row);
        }

        let s = self.clone();
        let dlg_r = dlg.clone();
        lb.connect_row_activated(move |_, row| {
            let idx = row.index();
            if idx >= 0 {
                if let Some(&tid) = tab_ids.borrow().get(idx as usize) {
                    dlg_r.close();
                    s.switch_tab(tid);
                }
            }
        });

        container.append(&lb);
        scroll.set_child(Some(&container));
        tview.set_content(Some(&scroll));
        dlg.set_child(Some(&tview));
        dlg.present(Some(&window));
    }

    fn bookmark_current_page(&self) {
        let mut inner = self.inner.borrow_mut();
        let active = inner
            .tabs
            .iter()
            .find(|t| Some(t.tab_id) == inner.active_tab_id)
            .map(|t| (t.uri.clone(), t.title.clone()));
        let Some((uri, title)) = active else {
            return;
        };
        if uri == HOME_URI {
            drop(inner);
            self.show_toast("Open a webpage to bookmark it.");
            return;
        }
        if inner.config.bookmarks.iter().any(|b| b.url == uri) {
            drop(inner);
            self.show_toast("Already bookmarked");
            return;
        }
        let final_title = if title.trim().is_empty() {
            uri.clone()
        } else {
            title
        };
        inner.config.bookmarks.insert(
            0,
            Bookmark {
                title: final_title,
                url: uri,
            },
        );
        let _ = save_config(&inner.config);
        drop(inner);
        self.show_toast("Bookmark saved");
    }

    fn open_bookmarks_dialog(&self) {
        let (window, bookmarks) = {
            let inner = self.inner.borrow();
            (inner.window.clone(), inner.config.bookmarks.clone())
        };

        let dlg = adw::Dialog::builder()
            .title("Bookmarks")
            .content_width(340)
            .content_height(420)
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

        let container = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        container.set_margin_top(10);
        container.set_margin_bottom(14);
        container.set_margin_start(10);
        container.set_margin_end(10);

        let lb = gtk4::ListBox::new();
        lb.set_selection_mode(gtk4::SelectionMode::None);
        lb.add_css_class("boxed-list");

        let urls: Rc<RefCell<Vec<String>>> = Rc::new(RefCell::new(Vec::with_capacity(bookmarks.len())));
        for (idx, bm) in bookmarks.into_iter().enumerate() {
            urls.borrow_mut().push(bm.url.clone());
            let row = gtk4::ListBoxRow::new();
            let outer = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
            outer.add_css_class("tab-row");

            let col = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
            col.set_hexpand(true);
            let tl = gtk4::Label::new(Some(if bm.title.is_empty() { &bm.url } else { &bm.title }));
            tl.set_halign(gtk4::Align::Start);
            tl.set_ellipsize(pango::EllipsizeMode::End);
            tl.add_css_class("tab-title");
            col.append(&tl);

            let ul = gtk4::Label::new(Some(&bm.url));
            ul.set_halign(gtk4::Align::Start);
            ul.set_ellipsize(pango::EllipsizeMode::End);
            ul.add_css_class("tab-url");
            col.append(&ul);
            outer.append(&col);

            let del_btn = gtk4::Button::from_icon_name("user-trash-symbolic");
            del_btn.add_css_class("flat");
            let s = self.clone();
            let dlg_d = dlg.clone();
            del_btn.connect_clicked(move |_| {
                {
                    let mut inner = s.inner.borrow_mut();
                    if idx < inner.config.bookmarks.len() {
                        inner.config.bookmarks.remove(idx);
                        let _ = save_config(&inner.config);
                    }
                }
                dlg_d.close();
                s.open_bookmarks_dialog();
            });
            outer.append(&del_btn);

            row.set_child(Some(&outer));
            lb.append(&row);
        }

        let s = self.clone();
        let dlg_r = dlg.clone();
        lb.connect_row_activated(move |_, row| {
            let idx = row.index();
            if idx >= 0 {
                if let Some(url) = urls.borrow().get(idx as usize).cloned() {
                    dlg_r.close();
                    if let Some(tid) = s.inner.borrow().active_tab_id {
                        s.navigate_tab(tid, &url);
                    }
                }
            }
        });

        container.append(&lb);
        scroll.set_child(Some(&container));
        tview.set_content(Some(&scroll));
        dlg.set_child(Some(&tview));
        dlg.present(Some(&window));
    }

    fn confirm_clear_data(&self) {
        let (window, network_session) = {
            let inner = self.inner.borrow();
            (inner.window.clone(), inner.network_session.clone())
        };
        let dlg = adw::AlertDialog::new(
            Some("Clear Browsing Data?"),
            Some("This removes cached pages and cookies across PineBrowse tabs."),
        );
        dlg.add_responses(&[("cancel", "Cancel"), ("clear", "Clear")]);
        dlg.set_response_appearance("clear", adw::ResponseAppearance::Destructive);
        dlg.set_default_response(Some("cancel"));

        let s = self.clone();
        dlg.choose(Some(&window), gio::Cancellable::NONE, move |resp| {
            if resp == "clear" {
                if let Some(wdm) = network_session.website_data_manager() {
                    wdm.clear(
                        webkit6::WebsiteDataTypes::ALL,
                        glib::TimeSpan::from_seconds(0),
                        gio::Cancellable::NONE,
                        |_| {},
                    );
                }
                s.show_toast("Cleared browsing cache and cookies");
            }
        });
    }

    pub fn show_toast(&self, msg: &str) {
        let toast = adw::Toast::new(msg);
        self.inner.borrow().toast_overlay.add_toast(toast);
    }

    pub fn run_smoke_assertions(&self) {
        let url_entry = self.inner.borrow().url_entry.clone();
        assert!(
            gtk4::prelude::WidgetExt::is_visible(&url_entry),
            "Address bar entry must be visible"
        );
        assert!(url_entry.is_mapped(), "Address bar entry must be mapped");
        assert!(
            url_entry.width() >= 200,
            "Address bar entry too narrow: {}px",
            url_entry.width()
        );

        let t2 = self.open_new_tab("https://example.org", false);
        assert!(t2.is_some());
        let hib_count = self.hibernate_all_background(Duration::ZERO);
        assert_eq!(hib_count, 1, "Expected 1 hibernated background tab");
        assert_eq!(self.live_tab_count(), 1);
        let t3 = self.open_new_tab("https://example.com", true);
        let t4 = self.open_new_tab("https://duckduckgo.com", true);
        let t5 = self.open_new_tab("https://en.m.wikipedia.org", true);
        assert!(t3.is_some() && t4.is_some() && t5.is_some());
        assert!(
            self.live_tab_count() <= MAX_LIVE_WEBVIEWS,
            "Live WebViews exceeded cap: {}",
            self.live_tab_count()
        );
        // 6th tab hits MAX_TABS cap and reuses active tab without adding a 6th tab
        let t6 = self.open_new_tab(HOME_URI, false);
        assert!(t6.is_none());
        assert_eq!(self.inner.borrow().tabs.len(), MAX_TABS);

        url_entry.set_text("example.org");
        self.navigate_from_url_entry();
        let active_uri = {
            let inner = self.inner.borrow();
            inner
                .tabs
                .iter()
                .find(|t| Some(t.tab_id) == inner.active_tab_id)
                .map(|t| t.uri.clone())
                .unwrap_or_default()
        };
        assert!(
            active_uri == "https://example.org" || active_uri == "https://example.org/",
            "Address bar navigation did not update active tab URI: {active_uri}"
        );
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
