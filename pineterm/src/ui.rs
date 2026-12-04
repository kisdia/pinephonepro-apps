//! Native Rust GTK4 + Libadwaita + VTE 4 mobile console UI for PineTerm.

use adw::prelude::*;
use gtk4::glib::translate::{from_glib_full, ToGlibPtr};
use gtk4::{gdk, gio, glib, pango};
use libadwaita as adw;
use std::cell::RefCell;
use std::env;
use std::ffi::{c_char, CString};
use std::fs;
use std::path::PathBuf;
use std::rc::Rc;
use std::time::Duration;

use crate::config::{
    build_ssh_launch_command, grep_command_history, grep_files_in_dir, load_config, save_config,
    shell_single_quote, PineTermConfig, SshProfile,
};

pub const APP_ID: &str = "org.pinephone.PineTerm";
const STYLE_CSS: &str = include_str!("../style.css");

extern "C" {
    fn pineterm_vte_new() -> *mut gtk4::ffi::GtkWidget;
    fn pineterm_vte_spawn_shell(term: *mut gtk4::ffi::GtkWidget, cwd: *const c_char);
    fn pineterm_vte_feed(term: *mut gtk4::ffi::GtkWidget, data: *const c_char, len: i32);
    fn pineterm_vte_copy(term: *mut gtk4::ffi::GtkWidget);
    fn pineterm_vte_paste(term: *mut gtk4::ffi::GtkWidget);
    fn pineterm_vte_set_font_scale(term: *mut gtk4::ffi::GtkWidget, scale: f64);
}

struct PineTermInner {
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    vte_widget: gtk4::Widget,
    shortcut_btns: Vec<gtk4::Button>,
    arrow_btns: Vec<gtk4::Button>,
    ctrl_r_btn: gtk4::Button,
    grep_btn: gtk4::Button,
    config: PineTermConfig,
    pw_temp_files: Vec<PathBuf>,
    cleaned_up: bool,
}

#[derive(Clone)]
pub struct PineTermState {
    inner: Rc<RefCell<PineTermInner>>,
}

impl PineTermState {
    pub fn new(app: &adw::Application) -> Self {
        let mut config = load_config();
        config.sanitize();

        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PineTerm")
            .default_width(360)
            .default_height(680)
            .build();
        window.add_css_class("pineterm-window");

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let toolbar = adw::ToolbarView::new();
        toast_overlay.set_child(Some(&toolbar));

        let header = adw::HeaderBar::new();
        let ssh_btn = gtk4::Button::with_label("SSH");
        ssh_btn.add_css_class("pineterm-hdr-btn");
        ssh_btn.set_tooltip_text(Some("Saved SSH Connections"));
        let cmds_btn = gtk4::Button::with_label("Cmds");
        cmds_btn.add_css_class("pineterm-hdr-btn");
        cmds_btn.set_tooltip_text(Some("Edit 5 Quick Shortcut Keys"));
        header.pack_start(&ssh_btn);
        header.pack_start(&cmds_btn);

        let title_w = adw::WindowTitle::new("PineTerm", "Console");
        header.set_title_widget(Some(&title_w));

        let copy_btn = gtk4::Button::from_icon_name("edit-copy-symbolic");
        copy_btn.set_tooltip_text(Some("Copy selection"));
        let paste_btn = gtk4::Button::from_icon_name("edit-paste-symbolic");
        paste_btn.set_tooltip_text(Some("Paste"));
        header.pack_end(&paste_btn);
        header.pack_end(&copy_btn);
        toolbar.add_top_bar(&header);

        let root_vbox = gtk4::Box::new(gtk4::Orientation::Vertical, 0);

        // Native VTE 4 terminal screen
        let vte_widget: gtk4::Widget = unsafe { from_glib_full(pineterm_vte_new()) };
        let screen_box = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
        screen_box.add_css_class("pineterm-screen");
        screen_box.set_vexpand(true);
        screen_box.set_hexpand(true);
        screen_box.append(&vte_widget);
        root_vbox.append(&screen_box);

        unsafe {
            pineterm_vte_set_font_scale(vte_widget.to_glib_none().0, config.font_scale);
            let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
            let c_home = CString::new(home).unwrap_or_else(|_| CString::new("/home/mobian").unwrap());
            pineterm_vte_spawn_shell(vte_widget.to_glib_none().0, c_home.as_ptr());
        }

        // Always-visible 3-row mobile control & arrow dock
        let dock = gtk4::Box::new(gtk4::Orientation::Vertical, 5);
        dock.add_css_class("pineterm-dock");

        // Row 1: 5 user-customizable quick shortcut command buttons
        let r1 = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
        r1.set_homogeneous(true);
        let mut shortcut_btns = Vec::with_capacity(5);
        for sc in &config.shortcuts {
            let b = gtk4::Button::with_label(&sc.label);
            b.add_css_class("pineterm-shortcut-key");
            b.set_can_focus(false);
            r1.append(&b);
            shortcut_btns.push(b);
        }
        dock.append(&r1);

        // Row 2: Ctrl+R reverse search, user-friendly Grep search, Tab, Esc, Ctrl+C
        let r2 = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
        r2.set_homogeneous(true);
        let ctrl_r_btn = gtk4::Button::with_label("Ctrl+R");
        ctrl_r_btn.add_css_class("pineterm-key");
        ctrl_r_btn.add_css_class("pineterm-search-key");
        ctrl_r_btn.set_tooltip_text(Some("Quick reverse history search (Ctrl+R)"));

        let grep_btn = gtk4::Button::with_label("Grep");
        grep_btn.add_css_class("pineterm-key");
        grep_btn.add_css_class("pineterm-search-key");
        grep_btn.set_tooltip_text(Some("Friendly search over history and files with grep"));

        let tab_btn = gtk4::Button::with_label("Tab");
        tab_btn.add_css_class("pineterm-key");
        let esc_btn = gtk4::Button::with_label("Esc");
        esc_btn.add_css_class("pineterm-key");
        let ctrl_c_btn = gtk4::Button::with_label("^C");
        ctrl_c_btn.add_css_class("pineterm-key");

        for b in [&ctrl_r_btn, &grep_btn, &tab_btn, &esc_btn, &ctrl_c_btn] {
            b.set_can_focus(false);
            r2.append(b);
        }
        dock.append(&r2);

        // Row 3: Always-visible Arrow Keys
        let r3 = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        r3.set_homogeneous(true);
        let arrow_left = gtk4::Button::with_label("←");
        let arrow_down = gtk4::Button::with_label("↓");
        let arrow_up = gtk4::Button::with_label("↑");
        let arrow_right = gtk4::Button::with_label("→");
        let arrow_btns = vec![
            arrow_left.clone(),
            arrow_down.clone(),
            arrow_up.clone(),
            arrow_right.clone(),
        ];
        for b in &arrow_btns {
            b.add_css_class("pineterm-arrow-key");
            b.set_can_focus(false);
            r3.append(b);
        }
        dock.append(&r3);

        root_vbox.append(&dock);
        toolbar.set_content(Some(&root_vbox));

        let state = Self {
            inner: Rc::new(RefCell::new(PineTermInner {
                window,
                toast_overlay,
                vte_widget,
                shortcut_btns,
                arrow_btns,
                ctrl_r_btn,
                grep_btn,
                config,
                pw_temp_files: Vec::new(),
                cleaned_up: false,
            })),
        };

        state.setup_signals(
            ssh_btn, cmds_btn, copy_btn, paste_btn, tab_btn, esc_btn, ctrl_c_btn,
        );
        state
    }

    pub fn present(&self) {
        let (win, vte) = {
            let inner = self.inner.borrow();
            (inner.window.clone(), inner.vte_widget.clone())
        };
        win.present();
        vte.grab_focus();
    }

    pub fn feed_str(&self, s: &str) {
        let vte = self.inner.borrow().vte_widget.clone();
        let bytes = s.as_bytes();
        if !bytes.is_empty() {
            unsafe {
                pineterm_vte_feed(
                    vte.to_glib_none().0,
                    bytes.as_ptr() as *const c_char,
                    bytes.len() as i32,
                );
            }
        }
        vte.grab_focus();
    }

    fn setup_signals(
        &self,
        ssh_btn: gtk4::Button,
        cmds_btn: gtk4::Button,
        copy_btn: gtk4::Button,
        paste_btn: gtk4::Button,
        tab_btn: gtk4::Button,
        esc_btn: gtk4::Button,
        ctrl_c_btn: gtk4::Button,
    ) {
        let (window, shortcut_btns, arrow_btns, ctrl_r_btn, grep_btn, vte_widget) = {
            let inner = self.inner.borrow();
            (
                inner.window.clone(),
                inner.shortcut_btns.clone(),
                inner.arrow_btns.clone(),
                inner.ctrl_r_btn.clone(),
                inner.grep_btn.clone(),
                inner.vte_widget.clone(),
            )
        };

        // Always-visible arrow keys -> standard VT100 escape sequences
        let arrow_seqs = ["\x1b[D", "\x1b[B", "\x1b[A", "\x1b[C"];
        for (btn, seq) in arrow_btns.iter().zip(arrow_seqs.iter()) {
            let s = self.clone();
            let seq_s = (*seq).to_string();
            btn.connect_clicked(move |_| s.feed_str(&seq_s));
        }

        // Ctrl+R, Tab, Esc, Ctrl+C
        let s = self.clone();
        ctrl_r_btn.connect_clicked(move |_| s.feed_str("\x12"));

        let s = self.clone();
        tab_btn.connect_clicked(move |_| s.feed_str("\t"));

        let s = self.clone();
        esc_btn.connect_clicked(move |_| s.feed_str("\x1b"));

        let s = self.clone();
        ctrl_c_btn.connect_clicked(move |_| s.feed_str("\x03"));

        // 5 configurable quick shortcut buttons
        for (idx, btn) in shortcut_btns.iter().enumerate() {
            let s = self.clone();
            btn.connect_clicked(move |_| {
                let sc = s.inner.borrow().config.shortcuts[idx].clone();
                if sc.command.is_empty() {
                    s.show_toast("Shortcut command is empty (tap Cmds to edit)");
                    return;
                }
                if sc.auto_enter {
                    s.feed_str(&format!("{}\n", sc.command));
                } else {
                    s.feed_str(&sc.command);
                }
            });
        }

        // Copy / Paste
        let vte_c = vte_widget.clone();
        copy_btn.connect_clicked(move |_| unsafe {
            pineterm_vte_copy(vte_c.to_glib_none().0);
        });

        let vte_p = vte_widget;
        paste_btn.connect_clicked(move |_| {
            unsafe {
                pineterm_vte_paste(vte_p.to_glib_none().0);
            }
            vte_p.grab_focus();
        });

        let s = self.clone();
        grep_btn.connect_clicked(move |_| s.open_grep_dialog());

        let s = self.clone();
        ssh_btn.connect_clicked(move |_| s.open_ssh_dialog());

        let s = self.clone();
        cmds_btn.connect_clicked(move |_| s.open_shortcuts_dialog());

        let s_close = self.clone();
        window.connect_close_request(move |_| {
            let mut inner = s_close.inner.borrow_mut();
            inner.cleaned_up = true;
            for pw_file in inner.pw_temp_files.drain(..) {
                let _ = fs::remove_file(pw_file);
            }
            glib::Propagation::Proceed
        });
    }

    fn refresh_shortcut_labels(&self) {
        let (btns, shortcuts) = {
            let inner = self.inner.borrow();
            (inner.shortcut_btns.clone(), inner.config.shortcuts.clone())
        };
        for (btn, sc) in btns.iter().zip(shortcuts.iter()) {
            btn.set_label(&sc.label);
        }
    }

    /// Friendly grep search dialog for Bash History and Files.
    fn open_grep_dialog(&self) {
        let win = self.inner.borrow().window.clone();
        let dlg = adw::Dialog::new();
        dlg.set_title("Quick Grep Search");
        dlg.set_content_width(340);
        dlg.set_content_height(460);

        let toolbar = adw::ToolbarView::new();
        let hdr = adw::HeaderBar::new();
        let close_btn = gtk4::Button::with_label("Done");
        hdr.pack_end(&close_btn);
        toolbar.add_top_bar(&hdr);

        let vbox = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        vbox.set_margin_top(8);
        vbox.set_margin_bottom(12);
        vbox.set_margin_start(10);
        vbox.set_margin_end(10);

        let mode_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        mode_row.set_homogeneous(true);
        let hist_mode_btn = gtk4::ToggleButton::with_label("History");
        hist_mode_btn.add_css_class("pineterm-key");
        hist_mode_btn.set_active(true);
        let files_mode_btn = gtk4::ToggleButton::with_label("Files");
        files_mode_btn.add_css_class("pineterm-key");
        files_mode_btn.set_group(Some(&hist_mode_btn));
        mode_row.append(&hist_mode_btn);
        mode_row.append(&files_mode_btn);
        vbox.append(&mode_row);

        let home_dir = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
        let dir_entry = gtk4::Entry::new();
        dir_entry.set_text(&home_dir);
        dir_entry.set_placeholder_text(Some("Folder to grep…"));
        dir_entry.set_visible(false);
        vbox.append(&dir_entry);

        let search_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let query_entry = gtk4::SearchEntry::new();
        query_entry.set_hexpand(true);
        query_entry.set_placeholder_text(Some("Grep history (or blank = recent)…"));
        let go_btn = gtk4::Button::with_label("Grep");
        go_btn.add_css_class("suggested-action");
        search_row.append(&query_entry);
        search_row.append(&go_btn);
        vbox.append(&search_row);

        let status_lbl = gtk4::Label::new(Some("Recent commands from ~/.bash_history"));
        status_lbl.set_xalign(0.0);
        status_lbl.add_css_class("dim-label");
        vbox.append(&status_lbl);

        let scroll = gtk4::ScrolledWindow::new();
        scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        scroll.set_vexpand(true);
        let listbox = gtk4::ListBox::new();
        listbox.set_selection_mode(gtk4::SelectionMode::None);
        listbox.add_css_class("background");
        scroll.set_child(Some(&listbox));
        vbox.append(&scroll);

        toolbar.set_content(Some(&vbox));
        dlg.set_child(Some(&toolbar));

        let dir_c = dir_entry.clone();
        let qe_c = query_entry.clone();
        files_mode_btn.connect_toggled(move |b| {
            let is_files = b.is_active();
            dir_c.set_visible(is_files);
            qe_c.set_placeholder_text(Some(if is_files {
                "Text to search in files…"
            } else {
                "Grep history (or blank = recent)…"
            }));
        });

        let run_search = {
            let s = self.clone();
            let dlg_c = dlg.clone();
            let qe = query_entry.clone();
            let de = dir_entry.clone();
            let fm = files_mode_btn.clone();
            let lb = listbox.clone();
            let st_lbl = status_lbl.clone();
            move || {
                let q = qe.text().to_string();
                let is_files = fm.is_active();
                let dir_str = de.text().to_string();

                let s2 = s.clone();
                let dlg2 = dlg_c.clone();
                let lb2 = lb.clone();
                let st2 = st_lbl.clone();
                st2.set_label("Searching with grep…");

                glib::spawn_future_local(async move {
                    if !is_files {
                        let res = gio::spawn_blocking(move || grep_command_history(&q, None))
                            .await
                            .unwrap_or_default();
                        while let Some(c) = lb2.first_child() {
                            lb2.remove(&c);
                        }
                        st2.set_label(&format!("{} command match(es)", res.len()));
                        for cmd in res {
                            let row = gtk4::ListBoxRow::new();
                            row.set_activatable(false);
                            let card = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
                            card.add_css_class("pineterm-result-card");
                            card.set_margin_bottom(5);

                            let lbl = gtk4::Label::new(Some(&cmd));
                            lbl.set_hexpand(true);
                            lbl.set_xalign(0.0);
                            lbl.set_wrap(true);
                            lbl.set_wrap_mode(pango::WrapMode::WordChar);
                            card.append(&lbl);

                            let ins_btn = gtk4::Button::with_label("Use");
                            ins_btn.set_valign(gtk4::Align::Center);
                            let s_ins = s2.clone();
                            let d_ins = dlg2.clone();
                            let cmd_ins = cmd.clone();
                            ins_btn.connect_clicked(move |_| {
                                s_ins.feed_str(&cmd_ins);
                                d_ins.close();
                            });
                            card.append(&ins_btn);

                            let run_btn = gtk4::Button::with_label("Run");
                            run_btn.add_css_class("suggested-action");
                            run_btn.set_valign(gtk4::Align::Center);
                            let s_run = s2.clone();
                            let d_run = dlg2.clone();
                            let cmd_run = cmd.clone();
                            run_btn.connect_clicked(move |_| {
                                s_run.feed_str(&format!("{cmd_run}\n"));
                                d_run.close();
                            });
                            card.append(&run_btn);

                            row.set_child(Some(&card));
                            lb2.append(&row);
                        }
                    } else {
                        let dir_path = PathBuf::from(dir_str.trim());
                        let res = gio::spawn_blocking(move || grep_files_in_dir(&q, &dir_path))
                            .await
                            .unwrap_or_default();
                        while let Some(c) = lb2.first_child() {
                            lb2.remove(&c);
                        }
                        st2.set_label(&format!("{} file match(es)", res.len()));
                        for hit in res {
                            let row = gtk4::ListBoxRow::new();
                            row.set_activatable(false);
                            let btn = gtk4::Button::new();
                            btn.add_css_class("flat");
                            btn.add_css_class("pineterm-result-card");
                            btn.set_margin_bottom(5);

                            let bv = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
                            let title = format!(
                                "{}:{}",
                                hit.path
                                    .file_name()
                                    .map(|n| n.to_string_lossy().into_owned())
                                    .unwrap_or_else(|| hit.path.display().to_string()),
                                hit.line
                            );
                            let tl = gtk4::Label::new(Some(&title));
                            tl.set_xalign(0.0);
                            tl.add_css_class("heading");
                            tl.set_ellipsize(pango::EllipsizeMode::End);
                            bv.append(&tl);

                            let pl = gtk4::Label::new(Some(&hit.preview));
                            pl.set_xalign(0.0);
                            pl.set_wrap(true);
                            pl.set_wrap_mode(pango::WrapMode::WordChar);
                            pl.add_css_class("dim-label");
                            bv.append(&pl);

                            btn.set_child(Some(&bv));
                            let s_open = s2.clone();
                            let d_open = dlg2.clone();
                            let cmd = format!(
                                "less +{} {}\n",
                                hit.line,
                                shell_single_quote(&hit.path.to_string_lossy())
                            );
                            btn.connect_clicked(move |_| {
                                s_open.feed_str(&cmd);
                                d_open.close();
                            });

                            row.set_child(Some(&btn));
                            lb2.append(&row);
                        }
                    }
                });
            }
        };

        let rs_go = run_search.clone();
        go_btn.connect_clicked(move |_| rs_go());

        let rs_ent = run_search.clone();
        query_entry.connect_activate(move |_| rs_ent());

        let rs_hist = run_search.clone();
        hist_mode_btn.connect_toggled(move |b| {
            if b.is_active() {
                rs_hist();
            }
        });

        let dlg_close = dlg.clone();
        close_btn.connect_clicked(move |_| {
            dlg_close.close();
        });

        run_search();
        dlg.present(Some(&win));
        query_entry.grab_focus();
    }

    /// Saved SSH Connections manager (with saved username & password via `sshpass -f`).
    fn open_ssh_dialog(&self) {
        let win = self.inner.borrow().window.clone();
        let dlg = adw::Dialog::new();
        dlg.set_title("SSH Connections");
        dlg.set_content_width(340);
        dlg.set_content_height(500);

        let toolbar = adw::ToolbarView::new();
        let hdr = adw::HeaderBar::new();
        let close_btn = gtk4::Button::with_label("Done");
        hdr.pack_end(&close_btn);
        toolbar.add_top_bar(&hdr);

        let scroll = gtk4::ScrolledWindow::new();
        scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let body = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
        body.set_margin_top(10);
        body.set_margin_bottom(16);
        body.set_margin_start(10);
        body.set_margin_end(10);

        let list_grp = adw::PreferencesGroup::new();
        list_grp.set_title("Saved Hosts");
        let empty_lbl = gtk4::Label::new(Some("No saved SSH connections yet."));
        empty_lbl.set_xalign(0.0);
        empty_lbl.add_css_class("dim-label");
        let ssh_listbox = gtk4::ListBox::new();
        ssh_listbox.set_selection_mode(gtk4::SelectionMode::None);
        ssh_listbox.add_css_class("boxed-list");
        list_grp.add(&empty_lbl);
        list_grp.add(&ssh_listbox);
        body.append(&list_grp);

        let form_grp = adw::PreferencesGroup::new();
        form_grp.set_title("Add / Update Connection");

        let name_row = adw::EntryRow::builder().title("Label").build();
        let host_row = adw::EntryRow::builder().title("Host / IP").build();
        let port_row = adw::SpinRow::with_range(1.0, 65535.0, 1.0);
        port_row.set_title("Port");
        port_row.set_digits(0);
        port_row.set_value(22.0);
        let user_row = adw::EntryRow::builder().title("Username").build();
        let pass_row = adw::PasswordEntryRow::builder().title("Password").build();

        form_grp.add(&name_row);
        form_grp.add(&host_row);
        form_grp.add(&port_row);
        form_grp.add(&user_row);
        form_grp.add(&pass_row);

        let save_ssh_btn = gtk4::Button::with_label("Save SSH Profile");
        save_ssh_btn.add_css_class("suggested-action");
        save_ssh_btn.add_css_class("pill");
        save_ssh_btn.set_halign(gtk4::Align::Center);
        body.append(&form_grp);
        body.append(&save_ssh_btn);

        scroll.set_child(Some(&body));
        toolbar.set_content(Some(&scroll));
        dlg.set_child(Some(&toolbar));

        let edit_idx: Rc<RefCell<Option<usize>>> = Rc::new(RefCell::new(None));

        let render_list: Rc<RefCell<Option<Rc<dyn Fn()>>>> = Rc::new(RefCell::new(None));
        let render_cell_c = render_list.clone();

        let populate_fn: Rc<dyn Fn()> = {
            let s = self.clone();
            let lb = ssh_listbox.clone();
            let emp = empty_lbl.clone();
            let d = dlg.clone();
            let eidx = edit_idx.clone();
            let nr = name_row.clone();
            let hr = host_row.clone();
            let pr = port_row.clone();
            let ur = user_row.clone();
            let pwr = pass_row.clone();
            let rc_ref = render_cell_c.clone();
            Rc::new(move || {
                while let Some(c) = lb.first_child() {
                    lb.remove(&c);
                }
                let profiles = s.inner.borrow().config.ssh_profiles.clone();
                emp.set_visible(profiles.is_empty());
                lb.set_visible(!profiles.is_empty());

                for (i, prof) in profiles.into_iter().enumerate() {
                    let display_name = if prof.name.is_empty() {
                        prof.host.clone()
                    } else {
                        prof.name.clone()
                    };
                    let pw_note = if prof.password.is_empty() {
                        "key/prompt"
                    } else {
                        "pw saved"
                    };
                    let sub = format!("{}@{}:{} · {}", prof.username, prof.host, prof.port, pw_note);
                    let row = adw::ActionRow::builder()
                        .use_markup(false)
                        .title(glib::markup_escape_text(&display_name))
                        .subtitle(glib::markup_escape_text(&sub))
                        .build();

                    let conn_btn = gtk4::Button::with_label("Connect");
                    conn_btn.add_css_class("suggested-action");
                    conn_btn.set_valign(gtk4::Align::Center);
                    let s_conn = s.clone();
                    let d_conn = d.clone();
                    let p_conn = prof.clone();
                    conn_btn.connect_clicked(move |_| match build_ssh_launch_command(&p_conn) {
                        Ok((cmd, pw_opt)) => {
                            if let Some(pw_path) = pw_opt {
                                s_conn.inner.borrow_mut().pw_temp_files.push(pw_path.clone());
                                let s_rm = s_conn.clone();
                                glib::timeout_add_seconds_local_once(12, move || {
                                    let _ = fs::remove_file(&pw_path);
                                    s_rm.inner
                                        .borrow_mut()
                                        .pw_temp_files
                                        .retain(|p| p != &pw_path);
                                });
                            }
                            s_conn.feed_str(&cmd);
                            d_conn.close();
                        }
                        Err(e) => s_conn.show_toast(&e),
                    });
                    row.add_suffix(&conn_btn);

                    let ed_btn = gtk4::Button::from_icon_name("document-edit-symbolic");
                    ed_btn.add_css_class("flat");
                    ed_btn.set_valign(gtk4::Align::Center);
                    let e_c = eidx.clone();
                    let nr_c = nr.clone();
                    let hr_c = hr.clone();
                    let pr_c = pr.clone();
                    let ur_c = ur.clone();
                    let pwr_c = pwr.clone();
                    let p_ed = prof.clone();
                    ed_btn.connect_clicked(move |_| {
                        *e_c.borrow_mut() = Some(i);
                        nr_c.set_text(&p_ed.name);
                        hr_c.set_text(&p_ed.host);
                        pr_c.set_value(f64::from(p_ed.port));
                        ur_c.set_text(&p_ed.username);
                        pwr_c.set_text(&p_ed.password);
                    });
                    row.add_suffix(&ed_btn);

                    let del_btn = gtk4::Button::from_icon_name("user-trash-symbolic");
                    del_btn.add_css_class("flat");
                    del_btn.set_valign(gtk4::Align::Center);
                    let s_del = s.clone();
                    let rc_del = rc_ref.clone();
                    del_btn.connect_clicked(move |_| {
                        {
                            let mut inner = s_del.inner.borrow_mut();
                            if i < inner.config.ssh_profiles.len() {
                                inner.config.ssh_profiles.remove(i);
                                let _ = save_config(&inner.config);
                            }
                        }
                        if let Some(ref f) = *rc_del.borrow() {
                            f();
                        }
                    });
                    row.add_suffix(&del_btn);
                    lb.append(&row);
                }
            })
        };

        *render_list.borrow_mut() = Some(populate_fn.clone());
        populate_fn();

        let s_save = self.clone();
        let eidx_s = edit_idx;
        let nr_s = name_row;
        let hr_s = host_row;
        let pr_s = port_row;
        let ur_s = user_row;
        let pwr_s = pass_row;
        let rc_save = render_list.clone();
        save_ssh_btn.connect_clicked(move |_| {
            let prof = SshProfile {
                name: nr_s.text().trim().to_string(),
                host: hr_s.text().trim().to_string(),
                port: pr_s.value().round() as u16,
                username: ur_s.text().trim().to_string(),
                password: pwr_s.text().to_string(),
            };
            if prof.host.is_empty() || prof.username.is_empty() {
                s_save.show_toast("Enter host and username");
                return;
            }
            {
                let mut inner = s_save.inner.borrow_mut();
                let mut slot = eidx_s.borrow_mut();
                if let Some(idx) = slot.take() {
                    if idx < inner.config.ssh_profiles.len() {
                        inner.config.ssh_profiles[idx] = prof;
                    } else {
                        inner.config.ssh_profiles.push(prof);
                    }
                } else {
                    inner.config.ssh_profiles.push(prof);
                }
                inner.config.sanitize();
                let _ = save_config(&inner.config);
            }
            nr_s.set_text("");
            hr_s.set_text("");
            pr_s.set_value(22.0);
            ur_s.set_text("");
            pwr_s.set_text("");
            if let Some(ref f) = *rc_save.borrow() {
                f();
            }
            s_save.show_toast("Saved SSH profile");
        });

        let dlg_close = dlg.clone();
        close_btn.connect_clicked(move |_| {
            dlg_close.close();
        });
        dlg.present(Some(&win));
    }

    /// Dialog to customize the 5 user-settable quick shortcut keys.
    fn open_shortcuts_dialog(&self) {
        let (win, shortcuts) = {
            let inner = self.inner.borrow();
            (inner.window.clone(), inner.config.shortcuts.clone())
        };
        let dlg = adw::Dialog::new();
        dlg.set_title("Quick Shortcut Keys");
        dlg.set_content_width(340);
        dlg.set_content_height(520);

        let toolbar = adw::ToolbarView::new();
        let hdr = adw::HeaderBar::new();
        let cancel_btn = gtk4::Button::with_label("Cancel");
        let save_btn = gtk4::Button::with_label("Save");
        save_btn.add_css_class("suggested-action");
        hdr.pack_start(&cancel_btn);
        hdr.pack_end(&save_btn);
        toolbar.add_top_bar(&hdr);

        let scroll = gtk4::ScrolledWindow::new();
        scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let body = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
        body.set_margin_top(10);
        body.set_margin_bottom(16);
        body.set_margin_start(10);
        body.set_margin_end(10);

        let mut rows: Vec<(adw::EntryRow, adw::EntryRow, adw::SwitchRow)> = Vec::with_capacity(5);
        for (i, sc) in shortcuts.iter().enumerate() {
            let grp = adw::PreferencesGroup::new();
            grp.set_title(&format!("Shortcut {}", i + 1));

            let lbl_row = adw::EntryRow::builder().title("Label").text(&sc.label).build();
            let cmd_row = adw::EntryRow::builder()
                .title("Command")
                .text(&sc.command)
                .build();
            let auto_row = adw::SwitchRow::builder()
                .title("Press Enter automatically")
                .active(sc.auto_enter)
                .build();

            grp.add(&lbl_row);
            grp.add(&cmd_row);
            grp.add(&auto_row);
            body.append(&grp);
            rows.push((lbl_row, cmd_row, auto_row));
        }

        scroll.set_child(Some(&body));
        toolbar.set_content(Some(&scroll));
        dlg.set_child(Some(&toolbar));

        let d_c = dlg.clone();
        cancel_btn.connect_clicked(move |_| {
            d_c.close();
        });

        let s_save = self.clone();
        let d_s = dlg.clone();
        save_btn.connect_clicked(move |_| {
            {
                let mut inner = s_save.inner.borrow_mut();
                for (i, (lr, cr, ar)) in rows.iter().enumerate() {
                    if i < inner.config.shortcuts.len() {
                        inner.config.shortcuts[i].label = lr.text().to_string();
                        inner.config.shortcuts[i].command = cr.text().to_string();
                        inner.config.shortcuts[i].auto_enter = ar.is_active();
                    }
                }
                inner.config.sanitize();
                let _ = save_config(&inner.config);
            }
            s_save.refresh_shortcut_labels();
            s_save.show_toast("Saved 5 quick shortcuts");
            d_s.close();
        });

        dlg.present(Some(&win));
    }

    pub fn show_toast(&self, msg: &str) {
        let toast = adw::Toast::new(msg);
        self.inner.borrow().toast_overlay.add_toast(toast);
    }

    /// Headless Phoc smoke test verifying live VTE 4 PTY command execution, always-visible keys & <=360px layout.
    pub fn start_smoke_test(&self, app: &adw::Application) {
        let out_file = env::var("PINETERM_SMOKE_OUT")
            .map(PathBuf::from)
            .unwrap_or_else(|_| env::temp_dir().join("pineterm_smoke_pty.txt"));
        let cmd = format!(
            "printf 'PINETERM_PTY_OK\\n' > {}\n",
            shell_single_quote(&out_file.to_string_lossy())
        );

        let (win, arrows_vis, search_vis, shortcuts_len) = {
            let inner = self.inner.borrow();
            (
                inner.window.clone(),
                inner.arrow_btns.len() == 4 && inner.arrow_btns.iter().all(|b| b.is_visible()),
                inner.ctrl_r_btn.is_visible() && inner.grep_btn.is_visible(),
                inner.shortcut_btns.len(),
            )
        };
        assert!(arrows_vis, "All 4 arrow keys must be visible");
        assert!(search_vis, "Ctrl+R and Grep buttons must be visible");
        assert_eq!(shortcuts_len, 5, "Must show 5 user-settable shortcut buttons");

        let (min_w, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        assert!(min_w <= 360, "PineTerm min width {min_w}px exceeds 360px");

        let s_feed = self.clone();
        glib::timeout_add_local_once(Duration::from_millis(500), move || {
            s_feed.feed_str(&cmd);
        });

        let s = self.clone();
        let app_c = app.clone();
        let ticks = Rc::new(RefCell::new(0u32));
        glib::timeout_add_local(Duration::from_millis(150), move || {
            let mut t = ticks.borrow_mut();
            *t += 1;
            if *t > 45 {
                panic!("PineTerm smoke test timed out waiting for PTY output");
            }
            let content = fs::read_to_string(&out_file).unwrap_or_default();
            if content.contains("PINETERM_PTY_OK") {
                println!(
                    "PINETERM_RUST_SMOKE_OK pty_ok=true shortcuts={shortcuts_len} max_min_w={min_w}"
                );
                let mut inner = s.inner.borrow_mut();
                inner.cleaned_up = true;
                for pw_file in inner.pw_temp_files.drain(..) {
                    let _ = fs::remove_file(pw_file);
                }
                let win_c = inner.window.clone();
                drop(inner);
                win_c.close();
                app_c.quit();
                return glib::ControlFlow::Break;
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
