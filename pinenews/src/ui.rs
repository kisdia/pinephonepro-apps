//! Fast-loading GTK4 + Libadwaita mobile UI for PineNews using adw::NavigationView.

use adw::prelude::*;
use gtk4::{gdk, gio, glib, pango};
use libadwaita as adw;
use std::cell::RefCell;
use std::process::{Command, Stdio};
use std::rc::Rc;
use std::time::Duration;

use crate::cluster::{
    build_story_clusters, format_relative_age, load_cached_feed, save_cached_feed, BlindspotKind,
    CachedFeedState, StoryCluster,
};
use crate::feed::{fetch_all_feeds, now_epoch_secs};

pub const APP_ID: &str = "org.pinephone.PineNews";
const STYLE_CSS: &str = include_str!("../style.css");

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum FrontFilter {
    All,
    MultiSource,
    Blindspots,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum DetailBiasFilter {
    All,
    Left,
    Center,
    Right,
}

struct PineNewsInner {
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    nav_view: adw::NavigationView,
    front_title: adw::WindowTitle,
    search_entry: gtk4::SearchEntry,
    refresh_btn: gtk4::Button,
    refresh_spinner: gtk4::Spinner,
    filter_all_btn: gtk4::ToggleButton,
    filter_multi_btn: gtk4::ToggleButton,
    filter_blind_btn: gtk4::ToggleButton,
    front_listbox: gtk4::ListBox,
    front_empty_lbl: gtk4::Label,

    stories: Vec<StoryCluster>,
    front_filter: FrontFilter,
    search_query: String,
    feeds_ok: usize,
    feeds_total: usize,
    last_fetched_ts: i64,
    refreshing: bool,
    cleaned_up: bool,
    smoke_detail_sources: usize,
}

#[derive(Clone)]
pub struct PineNewsState {
    inner: Rc<RefCell<PineNewsInner>>,
}

impl PineNewsState {
    pub fn new(app: &adw::Application) -> Self {
        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PineNews")
            .default_width(360)
            .default_height(680)
            .build();
        window.add_css_class("pinenews-window");

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let nav_view = adw::NavigationView::new();
        toast_overlay.set_child(Some(&nav_view));

        // ================= FRONT PAGE (clean, fast headlines only) =================
        let front_toolbar = adw::ToolbarView::new();
        let front_header = adw::HeaderBar::new();
        let front_title = adw::WindowTitle::new("PineNews", "Loading headlines…");
        front_header.set_title_widget(Some(&front_title));

        let search_btn = gtk4::ToggleButton::new();
        search_btn.set_icon_name("system-search-symbolic");
        search_btn.set_tooltip_text(Some("Search headlines"));
        front_header.pack_start(&search_btn);

        let right_hdr_box = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
        let refresh_spinner = gtk4::Spinner::new();
        refresh_spinner.set_visible(false);
        let refresh_btn = gtk4::Button::from_icon_name("view-refresh-symbolic");
        refresh_btn.set_tooltip_text(Some("Refresh all news feeds"));
        right_hdr_box.append(&refresh_spinner);
        right_hdr_box.append(&refresh_btn);
        front_header.pack_end(&right_hdr_box);
        front_toolbar.add_top_bar(&front_header);

        let front_vbox = gtk4::Box::new(gtk4::Orientation::Vertical, 6);

        let search_bar = gtk4::SearchBar::new();
        let search_entry = gtk4::SearchEntry::new();
        search_entry.set_hexpand(true);
        search_entry.set_placeholder_text(Some("Filter headlines…"));
        search_bar.set_child(Some(&search_entry));
        search_bar.connect_entry(&search_entry);
        front_vbox.append(&search_bar);

        search_btn
            .bind_property("active", &search_bar, "search-mode-enabled")
            .bidirectional()
            .sync_create()
            .build();

        // Compact 3-button filter bar (<= 360px)
        let filter_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        filter_row.set_homogeneous(true);
        filter_row.set_margin_top(6);
        filter_row.set_margin_start(10);
        filter_row.set_margin_end(10);

        let filter_all_btn = gtk4::ToggleButton::with_label("All");
        filter_all_btn.add_css_class("pinenews-filter-btn");
        filter_all_btn.set_active(true);

        let filter_multi_btn = gtk4::ToggleButton::with_label("Multi");
        filter_multi_btn.add_css_class("pinenews-filter-btn");
        filter_multi_btn.set_group(Some(&filter_all_btn));

        let filter_blind_btn = gtk4::ToggleButton::with_label("Blindspots");
        filter_blind_btn.add_css_class("pinenews-filter-btn");
        filter_blind_btn.set_group(Some(&filter_all_btn));

        filter_row.append(&filter_all_btn);
        filter_row.append(&filter_multi_btn);
        filter_row.append(&filter_blind_btn);
        front_vbox.append(&filter_row);

        let front_scroll = gtk4::ScrolledWindow::new();
        front_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        front_scroll.set_vexpand(true);

        let list_wrap = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        list_wrap.set_margin_top(6);
        list_wrap.set_margin_bottom(14);
        list_wrap.set_margin_start(10);
        list_wrap.set_margin_end(10);

        let front_empty_lbl = gtk4::Label::new(Some("Fetching news feeds…"));
        front_empty_lbl.set_wrap(true);
        front_empty_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        front_empty_lbl.set_justify(gtk4::Justification::Center);
        front_empty_lbl.add_css_class("dim-label");
        front_empty_lbl.set_margin_top(24);
        list_wrap.append(&front_empty_lbl);

        let front_listbox = gtk4::ListBox::new();
        front_listbox.set_selection_mode(gtk4::SelectionMode::None);
        front_listbox.set_activate_on_single_click(true);
        front_listbox.add_css_class("background");
        list_wrap.append(&front_listbox);

        front_scroll.set_child(Some(&list_wrap));
        front_vbox.append(&front_scroll);
        front_toolbar.set_content(Some(&front_vbox));

        let front_page = adw::NavigationPage::builder()
            .title("PineNews")
            .tag("front")
            .child(&front_toolbar)
            .build();
        nav_view.add(&front_page);

        let initial_cache = load_cached_feed();
        let (stories, feeds_ok, feeds_total, last_fetched_ts) = match initial_cache {
            Some(c) => (c.stories, c.feeds_ok, c.feeds_total, c.fetched_ts),
            None => (Vec::new(), 0, crate::sources::SOURCES.len(), 0),
        };

        let state = Self {
            inner: Rc::new(RefCell::new(PineNewsInner {
                window,
                toast_overlay,
                nav_view,
                front_title,
                search_entry,
                refresh_btn,
                refresh_spinner,
                filter_all_btn,
                filter_multi_btn,
                filter_blind_btn,
                front_listbox,
                front_empty_lbl,
                stories,
                front_filter: FrontFilter::All,
                search_query: String::new(),
                feeds_ok,
                feeds_total,
                last_fetched_ts,
                refreshing: false,
                cleaned_up: false,
                smoke_detail_sources: 0,
            })),
        };

        state.setup_signals();
        state.render_front_list();
        state.trigger_refresh();
        state
    }

    pub fn present(&self) {
        self.inner.borrow().window.present();
    }

    fn setup_signals(&self) {
        let (
            window,
            refresh_btn,
            filter_all_btn,
            filter_multi_btn,
            filter_blind_btn,
            search_entry,
        ) = {
            let inner = self.inner.borrow();
            (
                inner.window.clone(),
                inner.refresh_btn.clone(),
                inner.filter_all_btn.clone(),
                inner.filter_multi_btn.clone(),
                inner.filter_blind_btn.clone(),
                inner.search_entry.clone(),
            )
        };

        let s = self.clone();
        refresh_btn.connect_clicked(move |_| s.trigger_refresh());

        let bind_filter = |btn: &gtk4::ToggleButton, kind: FrontFilter| {
            let st = self.clone();
            btn.connect_toggled(move |b| {
                if !b.is_active() {
                    return;
                }
                st.inner.borrow_mut().front_filter = kind;
                st.render_front_list();
            });
        };
        bind_filter(&filter_all_btn, FrontFilter::All);
        bind_filter(&filter_multi_btn, FrontFilter::MultiSource);
        bind_filter(&filter_blind_btn, FrontFilter::Blindspots);

        let s = self.clone();
        search_entry.connect_search_changed(move |e| {
            s.inner.borrow_mut().search_query = e.text().to_string().to_ascii_lowercase();
            s.render_front_list();
        });

        let s_close = self.clone();
        window.connect_close_request(move |_| {
            s_close.inner.borrow_mut().cleaned_up = true;
            glib::Propagation::Proceed
        });
    }

    pub fn trigger_refresh(&self) {
        let (already, spinner, btn) = {
            let mut inner = self.inner.borrow_mut();
            if inner.refreshing || inner.cleaned_up {
                return;
            }
            inner.refreshing = true;
            (
                false,
                inner.refresh_spinner.clone(),
                inner.refresh_btn.clone(),
            )
        };
        if already {
            return;
        }
        spinner.set_visible(true);
        spinner.start();
        btn.set_sensitive(false);

        let s = self.clone();
        glib::spawn_future_local(async move {
            let res = gio::spawn_blocking(|| {
                let rep = fetch_all_feeds();
                let stories = build_story_clusters(&rep.articles);
                CachedFeedState {
                    fetched_ts: rep.fetched_ts,
                    feeds_ok: rep.feeds_ok,
                    feeds_total: rep.feeds_total,
                    stories,
                }
            })
            .await;

            let (spinner_c, btn_c, cleaned) = {
                let inner = s.inner.borrow();
                (
                    inner.refresh_spinner.clone(),
                    inner.refresh_btn.clone(),
                    inner.cleaned_up,
                )
            };
            spinner_c.stop();
            spinner_c.set_visible(false);
            btn_c.set_sensitive(true);
            s.inner.borrow_mut().refreshing = false;

            if cleaned {
                return;
            }

            if let Ok(state_data) = res {
                if !state_data.stories.is_empty() {
                    let _ = save_cached_feed(&state_data);
                    {
                        let mut inner = s.inner.borrow_mut();
                        inner.stories = state_data.stories;
                        inner.feeds_ok = state_data.feeds_ok;
                        inner.feeds_total = state_data.feeds_total;
                        inner.last_fetched_ts = state_data.fetched_ts;
                    }
                    s.render_front_list();
                } else {
                    s.show_toast("Could not reach RSS feeds; keeping cached stories");
                    s.render_front_list();
                }
            }
        });
    }

    fn render_front_list(&self) {
        let (lb, empty_lbl, title_w, stories, filter, query, feeds_ok, feeds_total, refreshing) = {
            let inner = self.inner.borrow();
            (
                inner.front_listbox.clone(),
                inner.front_empty_lbl.clone(),
                inner.front_title.clone(),
                inner.stories.clone(),
                inner.front_filter,
                inner.search_query.clone(),
                inner.feeds_ok,
                inner.feeds_total,
                inner.refreshing,
            )
        };

        while let Some(child) = lb.first_child() {
            lb.remove(&child);
        }

        let filtered: Vec<(usize, &StoryCluster)> = stories
            .iter()
            .enumerate()
            .filter(|(_, st)| match filter {
                FrontFilter::All => true,
                FrontFilter::MultiSource => st.articles.len() >= 2,
                FrontFilter::Blindspots => st.blindspot.is_blindspot(),
            })
            .filter(|(_, st)| {
                query.is_empty()
                    || st.headline.to_ascii_lowercase().contains(&query)
                    || st.summary.to_ascii_lowercase().contains(&query)
            })
            .collect();

        let sub = if stories.is_empty() && refreshing {
            "Fetching headlines…".to_string()
        } else if feeds_ok > 0 {
            format!("{} stories · {feeds_ok}/{feeds_total} sources", filtered.len())
        } else {
            format!("{} stories · cached", filtered.len())
        };
        title_w.set_subtitle(&sub);

        if filtered.is_empty() {
            empty_lbl.set_visible(true);
            empty_lbl.set_label(if refreshing && stories.is_empty() {
                "Fetching news across 24 balanced sources…"
            } else {
                "No stories match this filter."
            });
            lb.set_visible(false);
            return;
        }
        empty_lbl.set_visible(false);
        lb.set_visible(true);

        let now = now_epoch_secs();
        for (_idx, story) in filtered {
            let row = gtk4::ListBoxRow::new();
            row.set_activatable(false);

            let card = gtk4::Button::new();
            card.add_css_class("flat");
            card.add_css_class("pinenews-card");
            card.set_margin_bottom(6);

            let vbox = gtk4::Box::new(gtk4::Orientation::Vertical, 6);

            let hl = gtk4::Label::new(Some(&story.headline));
            hl.set_xalign(0.0);
            hl.set_wrap(true);
            hl.set_wrap_mode(pango::WrapMode::WordChar);
            hl.add_css_class("pinenews-headline");
            vbox.append(&hl);

            // Compact 6px bias bar (shows Left / Center / Right proportion visually)
            let bar = build_bias_bar(story.bucket_pcts, 6);
            vbox.append(&bar);

            // Compact single meta row: "<N> sources · <age>" + blindspot/balanced pill
            let meta_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
            let src_word = if story.articles.len() == 1 {
                "source"
            } else {
                "sources"
            };
            let age = format_relative_age(story.latest_ts, now);
            let meta_lbl = gtk4::Label::new(Some(&format!(
                "{} {src_word} · {age}",
                story.articles.len()
            )));
            meta_lbl.add_css_class("pinenews-meta");
            meta_lbl.set_hexpand(true);
            meta_lbl.set_xalign(0.0);
            meta_lbl.set_ellipsize(pango::EllipsizeMode::End);
            meta_row.append(&meta_lbl);

            if let Some(badge_txt) = story.blindspot.badge_label() {
                let pill = gtk4::Label::new(Some(badge_txt));
                pill.add_css_class("pinenews-pill");
                match story.blindspot {
                    BlindspotKind::LeftBlindspot => pill.add_css_class("pinenews-blindspot-left"),
                    BlindspotKind::RightBlindspot => pill.add_css_class("pinenews-blindspot-right"),
                    BlindspotKind::Balanced => pill.add_css_class("pinenews-balanced"),
                    BlindspotKind::None => {}
                }
                meta_row.append(&pill);
            }

            vbox.append(&meta_row);
            card.set_child(Some(&vbox));

            let s_tap = self.clone();
            let st_clone = story.clone();
            card.connect_clicked(move |_| s_tap.open_story_detail(&st_clone));

            row.set_child(Some(&card));
            lb.append(&row);
        }
    }

    /// Push on-demand Story Detail Page showing Bias, Ownership, Blindspot, and individual Sources.
    pub fn open_story_detail(&self, story: &StoryCluster) {
        self.inner.borrow_mut().smoke_detail_sources = story.articles.len();

        let toolbar = adw::ToolbarView::new();
        let header = adw::HeaderBar::new();
        let hdr_title = adw::WindowTitle::new(
            "Story Analysis",
            &format!("{} sources", story.articles.len()),
        );
        header.set_title_widget(Some(&hdr_title));
        toolbar.add_top_bar(&header);

        let scroll = gtk4::ScrolledWindow::new();
        scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        scroll.set_vexpand(true);

        let body = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        body.set_margin_top(10);
        body.set_margin_bottom(18);
        body.set_margin_start(10);
        body.set_margin_end(10);

        // 1. Lead Headline + Summary
        let hl = gtk4::Label::new(Some(&story.headline));
        hl.set_xalign(0.0);
        hl.set_wrap(true);
        hl.set_wrap_mode(pango::WrapMode::WordChar);
        hl.add_css_class("title-3");
        body.append(&hl);

        if !story.summary.is_empty() {
            let sum = gtk4::Label::new(Some(&story.summary));
            sum.set_xalign(0.0);
            sum.set_wrap(true);
            sum.set_wrap_mode(pango::WrapMode::WordChar);
            sum.add_css_class("dim-label");
            body.append(&sum);
        }

        // 2. Political Bias & Blindspot Card
        let bias_card = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        bias_card.add_css_class("pinenews-detail-box");

        let bias_hdr = gtk4::Label::new(Some("Political Bias & Blindspots"));
        bias_hdr.set_xalign(0.0);
        bias_hdr.add_css_class("heading");
        bias_card.append(&bias_hdr);

        bias_card.append(&build_bias_bar(story.bucket_pcts, 12));

        let pct_lbl = gtk4::Label::new(Some(&format!(
            "Left {}% · Center {}% · Right {}%",
            story.bucket_pcts[0], story.bucket_pcts[1], story.bucket_pcts[2]
        )));
        pct_lbl.set_xalign(0.0);
        pct_lbl.add_css_class("pinenews-meta");
        bias_card.append(&pct_lbl);

        let counts_lbl = gtk4::Label::new(Some(&format!(
            "Outlets: L {} · Lean-L {} · Center {} · Lean-R {} · R {}",
            story.bias_counts[0],
            story.bias_counts[1],
            story.bias_counts[2],
            story.bias_counts[3],
            story.bias_counts[4]
        )));
        counts_lbl.set_xalign(0.0);
        counts_lbl.set_wrap(true);
        counts_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        counts_lbl.add_css_class("pinenews-meta");
        bias_card.append(&counts_lbl);

        let callout = gtk4::Label::new(Some(&blindspot_explanation(story)));
        callout.set_xalign(0.0);
        callout.set_wrap(true);
        callout.set_wrap_mode(pango::WrapMode::WordChar);
        callout.add_css_class("pinenews-callout");
        bias_card.append(&callout);
        body.append(&bias_card);

        // 3. Ownership Breakdown Card
        let own_card = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        own_card.add_css_class("pinenews-detail-box");

        let own_hdr = gtk4::Label::new(Some("Media Ownership"));
        own_hdr.set_xalign(0.0);
        own_hdr.add_css_class("heading");
        own_card.append(&own_hdr);

        for b in &story.ownership_summary {
            let line = gtk4::Label::new(Some(&format!(
                "{} ({}): {}",
                b.kind.label(),
                b.count,
                b.outlets.join(", ")
            )));
            line.set_xalign(0.0);
            line.set_wrap(true);
            line.set_wrap_mode(pango::WrapMode::WordChar);
            own_card.append(&line);
        }

        if let Some(ref note) = story.owner_concentration_note {
            let note_lbl = gtk4::Label::new(Some(note));
            note_lbl.set_xalign(0.0);
            note_lbl.set_wrap(true);
            note_lbl.set_wrap_mode(pango::WrapMode::WordChar);
            note_lbl.add_css_class("pinenews-meta");
            own_card.append(&note_lbl);
        }
        body.append(&own_card);

        // 4. Sources Covering This Story (filterable by All / Left / Center / Right)
        let src_hdr = gtk4::Label::new(Some(&format!("Sources ({})", story.articles.len())));
        src_hdr.set_xalign(0.0);
        src_hdr.add_css_class("heading");
        body.append(&src_hdr);

        let seg_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        seg_row.set_homogeneous(true);
        let b_all = gtk4::ToggleButton::with_label("All");
        b_all.add_css_class("pinenews-filter-btn");
        b_all.set_active(true);
        let b_left = gtk4::ToggleButton::with_label("Left");
        b_left.add_css_class("pinenews-filter-btn");
        b_left.set_group(Some(&b_all));
        let b_ctr = gtk4::ToggleButton::with_label("Center");
        b_ctr.add_css_class("pinenews-filter-btn");
        b_ctr.set_group(Some(&b_all));
        let b_right = gtk4::ToggleButton::with_label("Right");
        b_right.add_css_class("pinenews-filter-btn");
        b_right.set_group(Some(&b_all));
        seg_row.append(&b_all);
        seg_row.append(&b_left);
        seg_row.append(&b_ctr);
        seg_row.append(&b_right);
        body.append(&seg_row);

        let src_listbox = gtk4::ListBox::new();
        src_listbox.set_selection_mode(gtk4::SelectionMode::None);
        src_listbox.add_css_class("background");
        body.append(&src_listbox);

        let populate_sources = {
            let lb = src_listbox.clone();
            let articles = story.articles.clone();
            move |flt: DetailBiasFilter| {
                while let Some(c) = lb.first_child() {
                    lb.remove(&c);
                }
                let now = now_epoch_secs();
                for art in &articles {
                    let keep = match flt {
                        DetailBiasFilter::All => true,
                        DetailBiasFilter::Left => art.bias.bucket() == 0,
                        DetailBiasFilter::Center => art.bias.bucket() == 1,
                        DetailBiasFilter::Right => art.bias.bucket() == 2,
                    };
                    if !keep {
                        continue;
                    }
                    let row = gtk4::ListBoxRow::new();
                    row.set_activatable(false);

                    let btn = gtk4::Button::new();
                    btn.add_css_class("flat");
                    btn.add_css_class("pinenews-card");
                    btn.set_margin_bottom(6);

                    let bv = gtk4::Box::new(gtk4::Orientation::Vertical, 4);

                    let top_r = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
                    let name_lbl = gtk4::Label::new(Some(&art.source_name));
                    name_lbl.add_css_class("heading");
                    name_lbl.set_hexpand(true);
                    name_lbl.set_xalign(0.0);
                    name_lbl.set_ellipsize(pango::EllipsizeMode::End);
                    top_r.append(&name_lbl);

                    let bias_pill = gtk4::Label::new(Some(art.bias.short_label()));
                    bias_pill.add_css_class("pinenews-pill");
                    bias_pill.add_css_class(art.bias.css_class());
                    top_r.append(&bias_pill);
                    bv.append(&top_r);

                    let own_lbl = gtk4::Label::new(Some(&format!(
                        "{} · {} · {}",
                        art.owner,
                        art.ownership_kind.label(),
                        format_relative_age(art.published_ts, now)
                    )));
                    own_lbl.set_xalign(0.0);
                    own_lbl.set_wrap(true);
                    own_lbl.set_wrap_mode(pango::WrapMode::WordChar);
                    own_lbl.add_css_class("pinenews-meta");
                    bv.append(&own_lbl);

                    let art_hl = gtk4::Label::new(Some(&art.headline));
                    art_hl.set_xalign(0.0);
                    art_hl.set_wrap(true);
                    art_hl.set_wrap_mode(pango::WrapMode::WordChar);
                    bv.append(&art_hl);

                    btn.set_child(Some(&bv));
                    let url = art.url.clone();
                    btn.connect_clicked(move |_| {
                        let _ = Command::new("gio")
                            .args(["open", &url])
                            .stdout(Stdio::null())
                            .stderr(Stdio::null())
                            .spawn();
                    });
                    row.set_child(Some(&btn));
                    lb.append(&row);
                }
            }
        };

        populate_sources(DetailBiasFilter::All);

        let bind_det = |b: &gtk4::ToggleButton, flt: DetailBiasFilter| {
            let pop = populate_sources.clone();
            b.connect_toggled(move |btn| {
                if btn.is_active() {
                    pop(flt);
                }
            });
        };
        bind_det(&b_all, DetailBiasFilter::All);
        bind_det(&b_left, DetailBiasFilter::Left);
        bind_det(&b_ctr, DetailBiasFilter::Center);
        bind_det(&b_right, DetailBiasFilter::Right);

        scroll.set_child(Some(&body));
        toolbar.set_content(Some(&scroll));

        let detail_page = adw::NavigationPage::builder()
            .title("Story Analysis")
            .tag("detail")
            .child(&toolbar)
            .build();

        let nav_view = self.inner.borrow().nav_view.clone();
        nav_view.push(&detail_page);
    }

    pub fn show_toast(&self, msg: &str) {
        let toast = adw::Toast::new(msg);
        self.inner.borrow().toast_overlay.add_toast(toast);
    }

    /// Headless Phoc smoke test verifying clean front page, on-demand detail page, and <=360px layout.
    pub fn start_smoke_test(&self, app: &adw::Application) {
        let s = self.clone();
        let app_c = app.clone();
        let stage = Rc::new(RefCell::new(0u8));
        let ticks = Rc::new(RefCell::new(0u32));

        glib::timeout_add_local(Duration::from_millis(200), move || {
            let mut t = ticks.borrow_mut();
            *t += 1;
            if *t > 50 {
                panic!("PineNews smoke test timed out at stage {}", *stage.borrow());
            }

            let cur_stage = *stage.borrow();
            match cur_stage {
                0 => {
                    let ready = {
                        let inner = s.inner.borrow();
                        !inner.refreshing && !inner.stories.is_empty()
                    };
                    if ready {
                        let (win, first_story) = {
                            let inner = s.inner.borrow();
                            (inner.window.clone(), inner.stories[0].clone())
                        };
                        let (front_w, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
                        assert!(
                            front_w <= 360,
                            "Front page min width {front_w}px exceeds 360px phone width"
                        );
                        s.open_story_detail(&first_story);
                        *stage.borrow_mut() = 1;
                    }
                }
                1 => {
                    let (win, nav, story_cnt, det_sources) = {
                        let inner = s.inner.borrow();
                        (
                            inner.window.clone(),
                            inner.nav_view.clone(),
                            inner.stories.len(),
                            inner.smoke_detail_sources,
                        )
                    };
                    let (det_w, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
                    assert!(
                        det_w <= 360,
                        "Detail page min width {det_w}px exceeds 360px phone width"
                    );
                    assert!(det_sources >= 2, "Expected multi-source detail breakdown");
                    nav.pop();
                    let max_min_w = det_w;
                    println!(
                        "PINENEWS_RUST_SMOKE_OK stories={story_cnt} detail_sources={det_sources} max_min_w={max_min_w}"
                    );
                    s.inner.borrow_mut().cleaned_up = true;
                    win.close();
                    app_c.quit();
                    return glib::ControlFlow::Break;
                }
                _ => {}
            }
            glib::ControlFlow::Continue
        });
    }
}

fn build_bias_bar(pcts: [u8; 3], height: i32) -> gtk4::DrawingArea {
    let da = gtk4::DrawingArea::new();
    da.set_content_height(height);
    da.set_hexpand(true);
    let [pl, pc, _pr] = pcts;
    da.set_draw_func(move |_da, cr, w, h| {
        let fw = f64::from(w).max(1.0);
        let fh = f64::from(h).max(1.0);
        let wl = fw * (f64::from(pl) / 100.0);
        let wc = fw * (f64::from(pc) / 100.0);
        let wr = (fw - wl - wc).max(0.0);

        if wl > 0.5 {
            cr.set_source_rgba(0.23, 0.51, 0.96, 0.92);
            cr.rectangle(0.0, 0.0, wl, fh);
            let _ = cr.fill();
        }
        if wc > 0.5 {
            cr.set_source_rgba(0.58, 0.64, 0.72, 0.85);
            cr.rectangle(wl, 0.0, wc, fh);
            let _ = cr.fill();
        }
        if wr > 0.5 {
            cr.set_source_rgba(0.94, 0.27, 0.27, 0.92);
            cr.rectangle(wl + wc, 0.0, wr, fh);
            let _ = cr.fill();
        }
    });
    da
}

fn blindspot_explanation(story: &StoryCluster) -> String {
    match story.blindspot {
        BlindspotKind::LeftBlindspot => format!(
            "Left Blindspot: {} of {} outlets covering this story lean Right, with minimal Left-leaning coverage.",
            story.bias_counts[3] + story.bias_counts[4],
            story.articles.len()
        ),
        BlindspotKind::RightBlindspot => format!(
            "Right Blindspot: {} of {} outlets covering this story lean Left, with minimal Right-leaning coverage.",
            story.bias_counts[0] + story.bias_counts[1],
            story.articles.len()
        ),
        BlindspotKind::Balanced => {
            "Cross-Spectrum Coverage: Reported by outlets on both the Left and the Right.".to_string()
        }
        BlindspotKind::None => {
            if story.articles.len() <= 1 {
                "Single-Source Report: Currently only covered by one outlet in your feed list.".to_string()
            } else {
                "Limited Spectrum: Coverage comes primarily from Center outlets.".to_string()
            }
        }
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
