//! Native Rust GTK4 + Libadwaita Wireshark analyzer UI for PineShark.

use adw::prelude::*;
use gtk4::{gdk, gio, glib, pango};
use libadwaita as adw;
use std::cell::RefCell;
use std::fs;
use std::path::PathBuf;
use std::rc::Rc;
use std::time::Duration;

use crate::capture::{
    clear_capture_event_handler, compute_stats, get_captures_dir, inspect_packet_detail,
    list_interfaces, list_saved_captures, new_capture_path, read_pcap_packets,
    set_capture_event_handler, write_sample_pcap, CaptureEvent, LiveCaptureHandle, PacketRow,
};

pub const APP_ID: &str = "org.pinephone.PineShark";
const STYLE_CSS: &str = include_str!("../style.css");
const MAX_DISPLAY_PACKETS: usize = 400;

struct PineSharkInner {
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    nav_view: adw::NavigationView,
    view_stack: adw::ViewStack,
    hdr_title: adw::WindowTitle,

    // Packets tab widgets
    iface_dropdown: gtk4::DropDown,
    interfaces: Vec<String>,
    capture_btn: gtk4::Button,
    live_pill: gtk4::Label,
    filter_entry: gtk4::SearchEntry,
    apply_btn: gtk4::Button,
    pkt_listbox: gtk4::ListBox,
    pkt_empty_lbl: gtk4::Label,

    // Stats tab widgets
    stats_summary_lbl: gtk4::Label,
    stats_proto_box: gtk4::Box,
    stats_hosts_box: gtk4::Box,

    // Files tab widgets
    files_listbox: gtk4::ListBox,
    files_empty_lbl: gtk4::Label,

    // State
    active_pcap: Option<PathBuf>,
    live_handle: Option<LiveCaptureHandle>,
    packets: Vec<PacketRow>,
    cleaned_up: bool,
}

#[derive(Clone)]
pub struct PineSharkState {
    inner: Rc<RefCell<PineSharkInner>>,
}

impl PineSharkState {
    pub fn new(app: &adw::Application) -> Self {
        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PineShark")
            .default_width(360)
            .default_height(680)
            .build();
        window.add_css_class("pineshark-window");

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let nav_view = adw::NavigationView::new();
        toast_overlay.set_child(Some(&nav_view));

        let toolbar = adw::ToolbarView::new();
        let header = adw::HeaderBar::new();

        let open_btn = gtk4::Button::from_icon_name("document-open-symbolic");
        open_btn.set_tooltip_text(Some("Open .pcap / .pcapng file"));
        header.pack_start(&open_btn);

        let hdr_title = adw::WindowTitle::new("PineShark", "0 packets");
        header.set_title_widget(Some(&hdr_title));

        let clear_btn = gtk4::Button::from_icon_name("edit-clear-all-symbolic");
        clear_btn.set_tooltip_text(Some("Clear packet list"));
        header.pack_end(&clear_btn);
        toolbar.add_top_bar(&header);

        let view_stack = adw::ViewStack::new();
        view_stack.set_hhomogeneous(false);
        view_stack.set_vexpand(true);
        toolbar.set_content(Some(&view_stack));

        let switcher = adw::ViewSwitcherBar::new();
        switcher.set_stack(Some(&view_stack));
        switcher.set_reveal(true);
        toolbar.add_bottom_bar(&switcher);

        // ================= TAB 1: PACKETS =================
        let pkt_vbox = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
        pkt_vbox.set_margin_top(6);
        pkt_vbox.set_margin_bottom(8);
        pkt_vbox.set_margin_start(8);
        pkt_vbox.set_margin_end(8);

        let cap_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let interfaces = list_interfaces();
        let iface_strs: Vec<&str> = interfaces.iter().map(String::as_str).collect();
        let iface_model = gtk4::StringList::new(&iface_strs);
        let iface_dropdown = gtk4::DropDown::new(Some(iface_model), gtk4::Expression::NONE);
        iface_dropdown.set_hexpand(true);
        cap_row.append(&iface_dropdown);

        let capture_btn = gtk4::Button::with_label("Capture");
        capture_btn.add_css_class("suggested-action");
        capture_btn.add_css_class("pill");
        cap_row.append(&capture_btn);

        let live_pill = gtk4::Label::new(Some("Idle"));
        live_pill.add_css_class("pineshark-live-pill");
        cap_row.append(&live_pill);
        pkt_vbox.append(&cap_row);

        let flt_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let filter_entry = gtk4::SearchEntry::new();
        filter_entry.set_hexpand(true);
        filter_entry.set_placeholder_text(Some("Filter: dns, tcp, tls…"));
        let apply_btn = gtk4::Button::with_label("Apply");
        apply_btn.add_css_class("pineshark-chip");
        flt_row.append(&filter_entry);
        flt_row.append(&apply_btn);
        pkt_vbox.append(&flt_row);

        // Quick display filter chips (fits strictly <= 360px)
        let chips_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
        chips_row.set_homogeneous(true);
        let chip_defs = [
            ("All", ""),
            ("DNS", "dns"),
            ("TCP", "tcp"),
            ("TLS", "tls"),
            ("HTTP", "http"),
            ("UDP", "udp"),
        ];
        let mut chip_btns = Vec::with_capacity(chip_defs.len());
        for (lbl, expr) in chip_defs {
            let b = gtk4::Button::with_label(lbl);
            b.add_css_class("pineshark-chip");
            chips_row.append(&b);
            chip_btns.push((b, expr.to_string()));
        }
        pkt_vbox.append(&chips_row);

        let pkt_scroll = gtk4::ScrolledWindow::new();
        pkt_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        pkt_scroll.set_vexpand(true);
        let pkt_wrap = gtk4::Box::new(gtk4::Orientation::Vertical, 6);

        let pkt_empty_lbl = gtk4::Label::new(Some(
            "Tap Capture to inspect live traffic or open Demo PCAP in the Files tab.",
        ));
        pkt_empty_lbl.set_wrap(true);
        pkt_empty_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        pkt_empty_lbl.set_justify(gtk4::Justification::Center);
        pkt_empty_lbl.add_css_class("dim-label");
        pkt_empty_lbl.set_margin_top(28);
        pkt_wrap.append(&pkt_empty_lbl);

        let pkt_listbox = gtk4::ListBox::new();
        pkt_listbox.set_selection_mode(gtk4::SelectionMode::None);
        pkt_listbox.add_css_class("background");
        pkt_wrap.append(&pkt_listbox);

        pkt_scroll.set_child(Some(&pkt_wrap));
        pkt_vbox.append(&pkt_scroll);

        view_stack.add_titled_with_icon(
            &pkt_vbox,
            Some("packets"),
            "Packets",
            "network-transmit-receive-symbolic",
        );

        // ================= TAB 2: STATS =================
        let stats_scroll = gtk4::ScrolledWindow::new();
        stats_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let stats_box = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        stats_box.set_margin_top(10);
        stats_box.set_margin_bottom(16);
        stats_box.set_margin_start(10);
        stats_box.set_margin_end(10);

        let stats_summary_lbl = gtk4::Label::new(Some("No packets loaded."));
        stats_summary_lbl.set_xalign(0.0);
        stats_summary_lbl.set_wrap(true);
        stats_summary_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        stats_summary_lbl.add_css_class("pineshark-card");
        stats_box.append(&stats_summary_lbl);

        let proto_hdr = gtk4::Label::new(Some("Protocol Hierarchy"));
        proto_hdr.set_xalign(0.0);
        proto_hdr.add_css_class("heading");
        stats_box.append(&proto_hdr);

        let stats_proto_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        stats_proto_box.add_css_class("pineshark-card");
        stats_box.append(&stats_proto_box);

        let host_hdr = gtk4::Label::new(Some("Top Endpoints"));
        host_hdr.set_xalign(0.0);
        host_hdr.add_css_class("heading");
        stats_box.append(&host_hdr);

        let stats_hosts_box = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
        stats_hosts_box.add_css_class("pineshark-card");
        stats_box.append(&stats_hosts_box);

        stats_scroll.set_child(Some(&stats_box));
        view_stack.add_titled_with_icon(
            &stats_scroll,
            Some("stats"),
            "Stats",
            "view-list-symbolic",
        );

        // ================= TAB 3: SAVED FILES =================
        let files_scroll = gtk4::ScrolledWindow::new();
        files_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let files_box = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        files_box.set_margin_top(10);
        files_box.set_margin_bottom(16);
        files_box.set_margin_start(10);
        files_box.set_margin_end(10);

        let files_top = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        let files_hdr = gtk4::Label::new(Some("Saved PCAP Captures"));
        files_hdr.set_hexpand(true);
        files_hdr.set_xalign(0.0);
        files_hdr.add_css_class("heading");
        files_top.append(&files_hdr);

        let demo_btn = gtk4::Button::with_label("Load Demo");
        demo_btn.add_css_class("suggested-action");
        files_top.append(&demo_btn);
        files_box.append(&files_top);

        let files_empty_lbl = gtk4::Label::new(Some("No saved captures yet."));
        files_empty_lbl.set_xalign(0.0);
        files_empty_lbl.add_css_class("dim-label");
        files_box.append(&files_empty_lbl);

        let files_listbox = gtk4::ListBox::new();
        files_listbox.set_selection_mode(gtk4::SelectionMode::None);
        files_listbox.add_css_class("boxed-list");
        files_box.append(&files_listbox);

        files_scroll.set_child(Some(&files_box));
        view_stack.add_titled_with_icon(
            &files_scroll,
            Some("files"),
            "Files",
            "folder-symbolic",
        );

        let main_page = adw::NavigationPage::builder()
            .title("PineShark")
            .tag("main")
            .child(&toolbar)
            .build();
        nav_view.add(&main_page);

        let state = Self {
            inner: Rc::new(RefCell::new(PineSharkInner {
                window,
                toast_overlay,
                nav_view,
                view_stack,
                hdr_title,
                iface_dropdown,
                interfaces,
                capture_btn,
                live_pill,
                filter_entry,
                apply_btn,
                pkt_listbox,
                pkt_empty_lbl,
                stats_summary_lbl,
                stats_proto_box,
                stats_hosts_box,
                files_listbox,
                files_empty_lbl,
                active_pcap: None,
                live_handle: None,
                packets: Vec::new(),
                cleaned_up: false,
            })),
        };

        state.setup_signals(open_btn, clear_btn, demo_btn, chip_btns);
        state.refresh_files_list();
        state.refresh_stats();
        state
    }

    pub fn present(&self) {
        self.inner.borrow().window.present();
    }

    fn setup_signals(
        &self,
        open_btn: gtk4::Button,
        clear_btn: gtk4::Button,
        demo_btn: gtk4::Button,
        chip_btns: Vec<(gtk4::Button, String)>,
    ) {
        let s_ev = self.clone();
        set_capture_event_handler(move |ev| s_ev.handle_capture_event(ev));

        let (window, capture_btn, filter_entry, apply_btn) = {
            let inner = self.inner.borrow();
            (
                inner.window.clone(),
                inner.capture_btn.clone(),
                inner.filter_entry.clone(),
                inner.apply_btn.clone(),
            )
        };

        let s = self.clone();
        capture_btn.connect_clicked(move |_| s.toggle_capture());

        let s = self.clone();
        apply_btn.connect_clicked(move |_| s.apply_display_filter());

        let s = self.clone();
        filter_entry.connect_activate(move |_| s.apply_display_filter());

        for (btn, expr) in chip_btns {
            let s = self.clone();
            btn.connect_clicked(move |_| {
                let fe = s.inner.borrow().filter_entry.clone();
                fe.set_text(&expr);
                s.apply_display_filter();
            });
        }

        let s = self.clone();
        clear_btn.connect_clicked(move |_| {
            {
                let mut inner = s.inner.borrow_mut();
                inner.packets.clear();
            }
            s.render_packets_and_stats();
        });

        let s = self.clone();
        demo_btn.connect_clicked(move |_| s.load_or_create_demo());

        let s = self.clone();
        open_btn.connect_clicked(move |_| s.open_pcap_chooser());

        let s_close = self.clone();
        window.connect_close_request(move |_| {
            clear_capture_event_handler();
            let mut inner = s_close.inner.borrow_mut();
            inner.cleaned_up = true;
            if let Some(mut handle) = inner.live_handle.take() {
                handle.stop();
            }
            glib::Propagation::Proceed
        });
    }

    fn handle_capture_event(&self, ev: CaptureEvent) {
        if self.inner.borrow().cleaned_up {
            return;
        }
        match ev {
            CaptureEvent::Packet(row) => {
                {
                    let mut inner = self.inner.borrow_mut();
                    inner.packets.push(row);
                    if inner.packets.len() > MAX_DISPLAY_PACKETS {
                        let excess = inner.packets.len() - MAX_DISPLAY_PACKETS;
                        inner.packets.drain(..excess);
                    }
                }
                self.render_packets_and_stats();
            }
            CaptureEvent::Stopped { path, error } => {
                let (cap_btn, pill) = {
                    let mut inner = self.inner.borrow_mut();
                    inner.live_handle = None;
                    inner.active_pcap = Some(path.clone());
                    (inner.capture_btn.clone(), inner.live_pill.clone())
                };
                cap_btn.set_label("Capture");
                cap_btn.remove_css_class("destructive-action");
                cap_btn.add_css_class("suggested-action");
                pill.set_label("Idle");
                pill.remove_css_class("pineshark-live-active");
                self.refresh_files_list();
                if let Some(msg) = error {
                    self.show_toast(&msg);
                } else {
                    self.load_pcap_file(path, None);
                }
            }
        }
    }

    fn toggle_capture(&self) {
        let is_live = self.inner.borrow().live_handle.is_some();
        if is_live {
            let handle_opt = self.inner.borrow_mut().live_handle.take();
            if let Some(mut handle) = handle_opt {
                handle.stop();
            }
            return;
        }

        let (iface, out_path, cap_btn, pill) = {
            let mut inner = self.inner.borrow_mut();
            let idx = inner.iface_dropdown.selected() as usize;
            let iface = inner
                .interfaces
                .get(idx)
                .cloned()
                .unwrap_or_else(|| "any".to_string());
            let out_path = new_capture_path();
            inner.packets.clear();
            inner.active_pcap = Some(out_path.clone());
            (
                iface,
                out_path,
                inner.capture_btn.clone(),
                inner.live_pill.clone(),
            )
        };
        self.render_packets_and_stats();

        match LiveCaptureHandle::start(&iface, out_path) {
            Ok(handle) => {
                self.inner.borrow_mut().live_handle = Some(handle);
                cap_btn.set_label("Stop");
                cap_btn.remove_css_class("suggested-action");
                cap_btn.add_css_class("destructive-action");
                pill.set_label("Live");
                pill.add_css_class("pineshark-live-active");
            }
            Err(e) => self.show_toast(&e),
        }
    }

    pub fn load_or_create_demo(&self) {
        let path = get_captures_dir().join("DEMO_PinePhone_Diagnostic.pcap");
        if let Err(e) = write_sample_pcap(&path) {
            self.show_toast(&format!("Failed creating demo PCAP: {e}"));
            return;
        }
        self.refresh_files_list();
        self.load_pcap_file(path, Some("packets"));
    }

    fn open_pcap_chooser(&self) {
        let win = self.inner.borrow().window.clone();
        let dlg = gtk4::FileDialog::new();
        dlg.set_title("Open Packet Capture");

        let filter = gtk4::FileFilter::new();
        filter.set_name(Some("Packet Captures (*.pcap, *.pcapng)"));
        filter.add_pattern("*.pcap");
        filter.add_pattern("*.pcapng");
        let list = gio::ListStore::new::<gtk4::FileFilter>();
        list.append(&filter);
        dlg.set_filters(Some(&list));

        let s = self.clone();
        dlg.open(Some(&win), gio::Cancellable::NONE, move |res| {
            if let Ok(file) = res {
                if let Some(path) = file.path() {
                    s.load_pcap_file(path, Some("packets"));
                }
            }
        });
    }

    fn apply_display_filter(&self) {
        let (path_opt, expr) = {
            let inner = self.inner.borrow();
            (inner.active_pcap.clone(), inner.filter_entry.text().to_string())
        };
        let Some(path) = path_opt else {
            self.show_toast("Load a PCAP or capture packets first");
            return;
        };
        if self.inner.borrow().live_handle.is_some() {
            self.show_toast("Stop live capture before applying offline Wireshark filter");
            return;
        }
        self.load_pcap_with_filter(path, expr, None);
    }

    pub fn load_pcap_file(&self, path: PathBuf, switch_to_tab: Option<&str>) {
        let expr = self.inner.borrow().filter_entry.text().to_string();
        self.load_pcap_with_filter(path, expr, switch_to_tab);
    }

    fn load_pcap_with_filter(&self, path: PathBuf, expr: String, switch_to_tab: Option<&str>) {
        let tab_opt = switch_to_tab.map(str::to_string);
        let s = self.clone();
        glib::spawn_future_local(async move {
            let p_clone = path.clone();
            let e_clone = expr.clone();
            let res = gio::spawn_blocking(move || read_pcap_packets(&p_clone, &e_clone, MAX_DISPLAY_PACKETS))
                .await
                .unwrap_or_else(|_| Err("Worker panic".to_string()));
            if s.inner.borrow().cleaned_up {
                return;
            }
            match res {
                Ok(pkts) => {
                    let stack = {
                        let mut inner = s.inner.borrow_mut();
                        inner.active_pcap = Some(path);
                        inner.packets = pkts;
                        inner.view_stack.clone()
                    };
                    s.render_packets_and_stats();
                    if let Some(tab) = tab_opt {
                        stack.set_visible_child_name(&tab);
                    }
                }
                Err(msg) => s.show_toast(&msg),
            }
        });
    }

    fn render_packets_and_stats(&self) {
        let (lb, empty_lbl, title_w, packets) = {
            let inner = self.inner.borrow();
            (
                inner.pkt_listbox.clone(),
                inner.pkt_empty_lbl.clone(),
                inner.hdr_title.clone(),
                inner.packets.clone(),
            )
        };

        title_w.set_subtitle(&format!("{} packets", packets.len()));
        while let Some(c) = lb.first_child() {
            lb.remove(&c);
        }
        empty_lbl.set_visible(packets.is_empty());
        lb.set_visible(!packets.is_empty());

        for pkt in &packets {
            let row = gtk4::ListBoxRow::new();
            row.set_activatable(false);

            let btn = gtk4::Button::new();
            btn.add_css_class("flat");
            btn.add_css_class("pineshark-card");
            btn.set_margin_bottom(5);

            let bv = gtk4::Box::new(gtk4::Orientation::Vertical, 4);

            let top = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
            let proto_lbl = gtk4::Label::new(Some(&pkt.protocol));
            proto_lbl.add_css_class("pineshark-proto");
            proto_lbl.add_css_class(proto_css_class(&pkt.protocol));
            top.append(&proto_lbl);

            let num_lbl = gtk4::Label::new(Some(&format!("#{} · {}B · {}s", pkt.number, pkt.length, pkt.time_rel)));
            num_lbl.add_css_class("pineshark-meta");
            num_lbl.set_hexpand(true);
            num_lbl.set_xalign(1.0);
            num_lbl.set_ellipsize(pango::EllipsizeMode::End);
            top.append(&num_lbl);
            bv.append(&top);

            let flow_lbl = gtk4::Label::new(Some(&format!("{} -> {}", pkt.src, pkt.dst)));
            flow_lbl.set_xalign(0.0);
            flow_lbl.add_css_class("heading");
            flow_lbl.set_ellipsize(pango::EllipsizeMode::Middle);
            bv.append(&flow_lbl);

            if !pkt.info.is_empty() {
                let info_lbl = gtk4::Label::new(Some(&pkt.info));
                info_lbl.set_xalign(0.0);
                info_lbl.set_wrap(true);
                info_lbl.set_wrap_mode(pango::WrapMode::WordChar);
                info_lbl.add_css_class("pineshark-meta");
                bv.append(&info_lbl);
            }

            btn.set_child(Some(&bv));
            let s_tap = self.clone();
            let pkt_c = pkt.clone();
            btn.connect_clicked(move |_| s_tap.open_packet_detail(&pkt_c));

            row.set_child(Some(&btn));
            lb.append(&row);
        }

        self.refresh_stats();
    }

    fn refresh_stats(&self) {
        let (sum_lbl, proto_box, hosts_box, packets, active_pcap) = {
            let inner = self.inner.borrow();
            (
                inner.stats_summary_lbl.clone(),
                inner.stats_proto_box.clone(),
                inner.stats_hosts_box.clone(),
                inner.packets.clone(),
                inner.active_pcap.clone(),
            )
        };

        while let Some(c) = proto_box.first_child() {
            proto_box.remove(&c);
        }
        while let Some(c) = hosts_box.first_child() {
            hosts_box.remove(&c);
        }

        if packets.is_empty() {
            sum_lbl.set_label("No packets loaded.");
            return;
        }

        let stats = compute_stats(&packets);
        let kb = (stats.total_bytes as f64) / 1024.0;
        let fname = active_pcap
            .and_then(|p| p.file_name().map(|n| n.to_string_lossy().into_owned()))
            .unwrap_or_else(|| "Live stream".to_string());
        sum_lbl.set_label(&format!(
            "Capture: {fname}\n{} packets · {:.1} KB total",
            stats.total_packets, kb
        ));

        let total_f = stats.total_packets.max(1) as f64;
        for (proto, cnt) in stats.protocols {
            let pct = (cnt as f64 / total_f) * 100.0;
            let row = gtk4::Box::new(gtk4::Orientation::Vertical, 3);
            let lbl = gtk4::Label::new(Some(&format!("{proto}: {cnt} ({pct:.0}%)")));
            lbl.set_xalign(0.0);
            let bar = gtk4::ProgressBar::new();
            bar.set_fraction((cnt as f64 / total_f).clamp(0.0, 1.0));
            row.append(&lbl);
            row.append(&bar);
            proto_box.append(&row);
        }

        for (host, cnt) in stats.top_hosts {
            let lbl = gtk4::Label::new(Some(&format!("{host} ({cnt} pkts)")));
            lbl.set_xalign(0.0);
            lbl.set_ellipsize(pango::EllipsizeMode::End);
            hosts_box.append(&lbl);
        }
    }

    fn refresh_files_list(&self) {
        let (lb, empty_lbl) = {
            let inner = self.inner.borrow();
            (inner.files_listbox.clone(), inner.files_empty_lbl.clone())
        };
        while let Some(c) = lb.first_child() {
            lb.remove(&c);
        }

        let caps = list_saved_captures();
        empty_lbl.set_visible(caps.is_empty());
        lb.set_visible(!caps.is_empty());

        for cap in caps {
            let kb = (cap.size_bytes as f64) / 1024.0;
            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title(glib::markup_escape_text(&cap.name))
                .subtitle(glib::markup_escape_text(&format!("{kb:.1} KB")))
                .build();

            let load_btn = gtk4::Button::with_label("Open");
            load_btn.set_valign(gtk4::Align::Center);
            let s_load = self.clone();
            let p_load = cap.path.clone();
            load_btn.connect_clicked(move |_| s_load.load_pcap_file(p_load.clone(), Some("packets")));
            row.add_suffix(&load_btn);

            let del_btn = gtk4::Button::from_icon_name("user-trash-symbolic");
            del_btn.add_css_class("flat");
            del_btn.set_valign(gtk4::Align::Center);
            let s_del = self.clone();
            let p_del = cap.path.clone();
            del_btn.connect_clicked(move |_| {
                let _ = fs::remove_file(&p_del);
                s_del.refresh_files_list();
            });
            row.add_suffix(&del_btn);

            lb.append(&row);
        }
    }

    /// Push on-demand Packet Inspector page displaying full Wireshark protocol tree (`tshark -V`) and hex dump (`-x`).
    pub fn open_packet_detail(&self, pkt: &PacketRow) {
        let (active_pcap, nav_view) = {
            let inner = self.inner.borrow();
            (inner.active_pcap.clone(), inner.nav_view.clone())
        };

        let toolbar = adw::ToolbarView::new();
        let hdr = adw::HeaderBar::new();
        let title_w = adw::WindowTitle::new(
            &format!("Packet #{}", pkt.number),
            &format!("{} · {} B", pkt.protocol, pkt.length),
        );
        hdr.set_title_widget(Some(&title_w));
        toolbar.add_top_bar(&hdr);

        let scroll = gtk4::ScrolledWindow::new();
        scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        scroll.set_vexpand(true);

        let body = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        body.set_margin_top(10);
        body.set_margin_bottom(16);
        body.set_margin_start(10);
        body.set_margin_end(10);

        let sum_card = gtk4::Label::new(Some(&format!(
            "{} -> {}\nProtocol: {} · Length: {} bytes · Time: {}s\n{}",
            pkt.src, pkt.dst, pkt.protocol, pkt.length, pkt.time_rel, pkt.info
        )));
        sum_card.set_xalign(0.0);
        sum_card.set_wrap(true);
        sum_card.set_wrap_mode(pango::WrapMode::WordChar);
        sum_card.add_css_class("pineshark-card");
        body.append(&sum_card);

        let tree_hdr = gtk4::Label::new(Some("Protocol Dissection Tree"));
        tree_hdr.set_xalign(0.0);
        tree_hdr.add_css_class("heading");
        body.append(&tree_hdr);

        let tree_buf = gtk4::TextBuffer::new(None::<&gtk4::TextTagTable>);
        tree_buf.set_text("Dissecting packet via tshark…");
        let tree_tv = gtk4::TextView::with_buffer(&tree_buf);
        tree_tv.set_editable(false);
        tree_tv.set_wrap_mode(gtk4::WrapMode::WordChar);
        tree_tv.add_css_class("pineshark-mono");
        body.append(&tree_tv);

        let hex_hdr = gtk4::Label::new(Some("Hex & ASCII Dump"));
        hex_hdr.set_xalign(0.0);
        hex_hdr.add_css_class("heading");
        body.append(&hex_hdr);

        let hex_buf = gtk4::TextBuffer::new(None::<&gtk4::TextTagTable>);
        hex_buf.set_text("Loading bytes…");
        let hex_tv = gtk4::TextView::with_buffer(&hex_buf);
        hex_tv.set_editable(false);
        hex_tv.set_wrap_mode(gtk4::WrapMode::Char);
        hex_tv.add_css_class("pineshark-mono");
        body.append(&hex_tv);

        scroll.set_child(Some(&body));
        toolbar.set_content(Some(&scroll));

        let detail_page = adw::NavigationPage::builder()
            .title(&format!("Packet #{}", pkt.number))
            .tag("detail")
            .child(&toolbar)
            .build();
        nav_view.push(&detail_page);

        if let Some(pcap_path) = active_pcap {
            let fno = pkt.number;
            glib::spawn_future_local(async move {
                let res = gio::spawn_blocking(move || inspect_packet_detail(&pcap_path, fno))
                    .await
                    .unwrap_or_else(|_| Err("Dissection worker failed".to_string()));
                match res {
                    Ok(det) => {
                        tree_buf.set_text(&det.tree_text);
                        hex_buf.set_text(&det.hex_text);
                    }
                    Err(e) => {
                        tree_buf.set_text(&format!("Error dissecting packet: {e}"));
                        hex_buf.set_text("");
                    }
                }
            });
        } else {
            tree_buf.set_text("No PCAP file backing this packet yet.");
            hex_buf.set_text("");
        }
    }

    pub fn show_toast(&self, msg: &str) {
        let toast = adw::Toast::new(msg);
        self.inner.borrow().toast_overlay.add_toast(toast);
    }

    /// Headless Phoc smoke test verifying demo PCAP tshark load, DNS display filter, detail dissection & <=360px layout.
    pub fn start_smoke_test(&self, app: &adw::Application) {
        self.load_or_create_demo();

        let s = self.clone();
        let app_c = app.clone();
        let stage = Rc::new(RefCell::new(0u8));
        let ticks = Rc::new(RefCell::new(0u32));
        let all_count = Rc::new(RefCell::new(0usize));
        let dns_count = Rc::new(RefCell::new(0usize));

        glib::timeout_add_local(Duration::from_millis(200), move || {
            let mut t = ticks.borrow_mut();
            *t += 1;
            if *t > 50 {
                panic!("PineShark smoke test timed out at stage {}", *stage.borrow());
            }

            let cur = *stage.borrow();
            match cur {
                0 => {
                    let cnt = s.inner.borrow().packets.len();
                    if cnt == 3 {
                        *all_count.borrow_mut() = cnt;
                        let fe = s.inner.borrow().filter_entry.clone();
                        fe.set_text("dns");
                        s.apply_display_filter();
                        *stage.borrow_mut() = 1;
                    }
                }
                1 => {
                    let pkt_opt = {
                        let inner = s.inner.borrow();
                        if inner.packets.len() == 1 && inner.packets[0].protocol == "DNS" {
                            Some(inner.packets[0].clone())
                        } else {
                            None
                        }
                    };
                    if let Some(dns_pkt) = pkt_opt {
                        *dns_count.borrow_mut() = 1;
                        let (win, stack) = {
                            let inner = s.inner.borrow();
                            (inner.window.clone(), inner.view_stack.clone())
                        };
                        let mut max_w = 0;
                        for tab in ["packets", "stats", "files"] {
                            stack.set_visible_child_name(tab);
                            let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
                            max_w = max_w.max(mw);
                            assert!(mw <= 360, "Tab '{tab}' min width {mw}px exceeds 360px");
                        }
                        s.open_packet_detail(&dns_pkt);
                        let (dw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
                        max_w = max_w.max(dw);
                        assert!(dw <= 360, "Detail page min width {dw}px exceeds 360px");

                        let path = s.inner.borrow().active_pcap.clone().unwrap();
                        let det = inspect_packet_detail(&path, dns_pkt.number).unwrap();
                        assert!(det.tree_text.contains("Domain Name System"));

                        println!(
                            "PINESHARK_RUST_SMOKE_OK packets={} filtered_dns={} detail_bytes={} max_min_w={max_w}",
                            *all_count.borrow(),
                            *dns_count.borrow(),
                            det.tree_text.len() + det.hex_text.len()
                        );
                        s.inner.borrow_mut().cleaned_up = true;
                        win.close();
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

fn proto_css_class(proto: &str) -> &'static str {
    let up = proto.to_ascii_uppercase();
    if up.contains("DNS") || up.contains("MDNS") {
        "pineshark-proto-dns"
    } else if up.contains("TLS") || up.contains("SSL") {
        "pineshark-proto-tls"
    } else if up.contains("HTTP") {
        "pineshark-proto-http"
    } else if up.contains("TCP") {
        "pineshark-proto-tcp"
    } else if up.contains("UDP") || up.contains("QUIC") {
        "pineshark-proto-udp"
    } else if up.contains("ICMP") {
        "pineshark-proto-icmp"
    } else {
        "pineshark-proto-other"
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
