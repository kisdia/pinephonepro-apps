//! Fast native Rust GTK4 + Libadwaita UI for PineContacts.
//! - Contacts Tab: minimal fast list (details shown only when tapped) + AI natural-language search
//! - Black Book Tab: password-protected ChaCha20-Poly1305 encrypted contact vault
//! - Passwords Tab: comprehensive AEAD encrypted password manager with live RFC 6238 TOTP & generator

use adw::prelude::*;
use gtk4::{gdk, gdk_pixbuf, gio, glib, pango};
use libadwaita as adw;
use std::cell::RefCell;
use std::fs;
use std::path::PathBuf;
use std::rc::Rc;
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::capture::{
    capture_camera_photo, parse_voice_transcript, scan_business_card_image,
    transcribe_voice_file, ParsedContactDraft, VoiceRecorder,
};
use crate::context::{
    autofill_public_profile, capture_full_metadata, current_time_fields, poll_current_gps,
};
use crate::crypto::{base64_decode, base64_encode, generate_password, generate_totp, password_strength};
use crate::models::{
    blackbook_exists, compute_sas_code, export_crm_csv, load_blackbook, load_normal_book,
    load_passwords, new_id, now_iso_string, parse_vcard_contacts, passwords_exists, photos_dir,
    run_daily_sd_backup, save_blackbook, save_normal_book, save_passwords, search_contacts_natural,
    today_date_string, BlackBookVault, CaptureMetadata, Contact, NormalBook, PasswordCategory,
    PasswordEntry, PasswordVault,
};

pub const APP_ID: &str = "org.pinephone.PineContacts";
const STYLE_CSS: &str = include_str!("../style.css");

#[derive(Clone)]
struct BookUiWidgets {
    stack: gtk4::Stack,
    search_entry: gtk4::SearchEntry,
    filter_mode: Rc<RefCell<u8>>, // 0=All, 1=CRM, 2=Matrix
    listbox: gtk4::ListBox,
    detail_box: gtk4::Box,
    // Editor controls
    ed_title_lbl: gtk4::Label,
    ed_name: gtk4::Entry,
    ed_company: gtk4::Entry,
    ed_job_title: gtk4::Entry,
    ed_phone: gtk4::Entry,
    ed_phone_alt: gtk4::Entry,
    ed_email: gtk4::Entry,
    ed_website: gtk4::Entry,
    ed_address: gtk4::Entry,
    ed_whatsapp: gtk4::Entry,
    ed_wechat: gtk4::Entry,
    ed_linkedin: gtk4::Entry,
    ed_instagram: gtk4::Entry,
    ed_matrix_id: gtk4::Entry,
    ed_matrix_fp: gtk4::Entry,
    ed_matrix_verified: gtk4::Switch,
    ed_marketing: gtk4::Switch,
    ed_crm_tags: gtk4::Entry,
    ed_notes: gtk4::TextView,
    ed_place: gtk4::Entry,
    ed_weather: gtk4::Entry,
    ed_tod: gtk4::Entry,
    ed_context: gtk4::Entry,
    ed_photo_lbl: gtk4::Label,
}

struct PineContactsInner {
    window: adw::ApplicationWindow,
    toast_overlay: adw::ToastOverlay,
    view_stack: adw::ViewStack,
    title_w: adw::WindowTitle,

    normal_ui: BookUiWidgets,
    bb_ui: BookUiWidgets,
    bb_outer_stack: gtk4::Stack,
    pw_outer_stack: gtk4::Stack,
    pw_stack: gtk4::Stack,

    // Unlock / setup forms (one pair per vault tab; both unlock the shared master password)
    bb_pw1: gtk4::PasswordEntry,
    bb_pw2: gtk4::PasswordEntry,
    bb_lock_btn: gtk4::Button,
    bb_lock_desc: gtk4::Label,
    pw_pw1: gtk4::PasswordEntry,
    pw_pw2: gtk4::PasswordEntry,
    pw_lock_btn: gtk4::Button,
    pw_lock_desc: gtk4::Label,

    // Password manager widgets
    pw_search: gtk4::SearchEntry,
    pw_cat_dd: gtk4::DropDown,
    pw_listbox: gtk4::ListBox,
    pw_detail_box: gtk4::Box,
    pw_ed_title: gtk4::Entry,
    pw_ed_cat: gtk4::DropDown,
    pw_ed_user: gtk4::Entry,
    pw_ed_pass: gtk4::Entry,
    pw_ed_strength: gtk4::Label,
    pw_ed_url: gtk4::Entry,
    pw_ed_totp: gtk4::Entry,
    pw_ed_notes: gtk4::TextView,
    pw_ed_fav: gtk4::Switch,

    // Voice recorder
    voice_rec: Arc<Mutex<VoiceRecorder>>,
    voice_btn_normal: gtk4::Button,
    voice_btn_bb: gtk4::Button,

    // Data state
    normal_book: NormalBook,
    blackbook: Option<BlackBookVault>,
    passwords: Option<PasswordVault>,
    master_password: Option<String>,

    // Active editing/detail IDs
    selected_normal_id: Option<String>,
    editing_normal_id: Option<String>,
    selected_bb_id: Option<String>,
    editing_bb_id: Option<String>,
    editing_meta_normal: CaptureMetadata,
    editing_photo_normal: Option<String>,
    editing_meta_bb: CaptureMetadata,
    editing_photo_b64_bb: Option<String>,
    selected_pw_id: Option<String>,
    editing_pw_id: Option<String>,
    pw_reveal_secret: bool,

    cleaned_up: bool,
}

#[derive(Clone)]
pub struct PineContactsState {
    inner: Rc<RefCell<PineContactsInner>>,
}

struct BookActionBtns {
    add_btn: gtk4::Button,
    card_btn: gtk4::Button,
    voice_btn: gtk4::Button,
    filter_all: gtk4::ToggleButton,
    filter_crm: gtk4::ToggleButton,
    filter_mtx: gtk4::ToggleButton,
    ed_cancel: gtk4::Button,
    ed_save: gtk4::Button,
    ed_autofill: gtk4::Button,
    ed_ctx_btn: gtk4::Button,
    ed_cam_photo: gtk4::Button,
    ed_file_photo: gtk4::Button,
    ed_card_scan: gtk4::Button,
    ed_dictate_btn: gtk4::Button,
}

fn build_book_tab(is_blackbook: bool) -> (gtk4::Stack, BookUiWidgets, BookActionBtns) {
    let stack = gtk4::Stack::new();
    stack.set_hhomogeneous(false);
    stack.set_vhomogeneous(false);

    // 1. LIST PAGE (Details strictly hidden until contact is tapped!)
    let list_scroll = gtk4::ScrolledWindow::new();
    list_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
    let list_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
    list_box.set_margin_top(8);
    list_box.set_margin_bottom(12);
    list_box.set_margin_start(8);
    list_box.set_margin_end(8);

    let search_entry = gtk4::SearchEntry::new();
    search_entry.set_placeholder_text(Some(if is_blackbook {
        "Search secret vault (AI metadata & notes)…"
    } else {
        "Search name, place, weather, notes…"
    }));
    list_box.append(&search_entry);

    let act_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    act_row.set_homogeneous(true);
    let add_btn = gtk4::Button::with_label("+ New");
    add_btn.add_css_class("pc-btn");
    add_btn.add_css_class("suggested-action");
    let card_btn = gtk4::Button::with_label("Scan Card");
    card_btn.add_css_class("pc-btn");
    let voice_btn = gtk4::Button::with_label("Voice");
    voice_btn.add_css_class("pc-btn");
    act_row.append(&add_btn);
    act_row.append(&card_btn);
    act_row.append(&voice_btn);
    list_box.append(&act_row);

    let filter_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    filter_row.set_homogeneous(true);
    let filter_all = gtk4::ToggleButton::with_label("All");
    filter_all.set_active(true);
    filter_all.add_css_class("pc-btn");
    let filter_crm = gtk4::ToggleButton::with_label("CRM");
    filter_crm.set_group(Some(&filter_all));
    filter_crm.add_css_class("pc-btn");
    let filter_mtx = gtk4::ToggleButton::with_label("Matrix");
    filter_mtx.set_group(Some(&filter_all));
    filter_mtx.add_css_class("pc-btn");
    filter_row.append(&filter_all);
    filter_row.append(&filter_crm);
    filter_row.append(&filter_mtx);
    list_box.append(&filter_row);

    let listbox = gtk4::ListBox::new();
    listbox.set_selection_mode(gtk4::SelectionMode::None);
    listbox.add_css_class("boxed-list");
    list_box.append(&listbox);

    list_scroll.set_child(Some(&list_box));
    stack.add_named(&list_scroll, Some("list"));

    // 2. DETAIL PAGE (Shown only after selecting a contact)
    let det_scroll = gtk4::ScrolledWindow::new();
    det_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
    let detail_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
    detail_box.set_margin_top(8);
    detail_box.set_margin_bottom(14);
    detail_box.set_margin_start(10);
    detail_box.set_margin_end(10);
    det_scroll.set_child(Some(&detail_box));
    stack.add_named(&det_scroll, Some("detail"));

    // 3. EDITOR PAGE
    let ed_scroll = gtk4::ScrolledWindow::new();
    ed_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
    let ed_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
    ed_box.set_margin_top(8);
    ed_box.set_margin_bottom(16);
    ed_box.set_margin_start(10);
    ed_box.set_margin_end(10);

    let ed_top = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
    let ed_cancel = gtk4::Button::with_label("Cancel");
    let ed_title_lbl = gtk4::Label::new(Some("Contact"));
    ed_title_lbl.set_hexpand(true);
    ed_title_lbl.set_xalign(0.5);
    ed_title_lbl.add_css_class("heading");
    let ed_save = gtk4::Button::with_label("Save");
    ed_save.add_css_class("suggested-action");
    ed_top.append(&ed_cancel);
    ed_top.append(&ed_title_lbl);
    ed_top.append(&ed_save);
    ed_box.append(&ed_top);

    // Quick AI / Camera / Context / Web Fill tools
    let tool_row1 = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    tool_row1.set_homogeneous(true);
    let ed_autofill = gtk4::Button::with_label("Web Auto-Fill");
    ed_autofill.add_css_class("pc-btn");
    let ed_ctx_btn = gtk4::Button::with_label("GPS & Weather");
    ed_ctx_btn.add_css_class("pc-btn");
    let ed_card_scan = gtk4::Button::with_label("Card Scan");
    ed_card_scan.add_css_class("pc-btn");
    tool_row1.append(&ed_autofill);
    tool_row1.append(&ed_ctx_btn);
    tool_row1.append(&ed_card_scan);
    ed_box.append(&tool_row1);

    let tool_row2 = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
    tool_row2.set_homogeneous(true);
    let ed_cam_photo = gtk4::Button::with_label("Cam Photo");
    ed_cam_photo.add_css_class("pc-btn");
    let ed_file_photo = gtk4::Button::with_label("Pick Photo");
    ed_file_photo.add_css_class("pc-btn");
    let ed_dictate_btn = gtk4::Button::with_label("Parse Text");
    ed_dictate_btn.add_css_class("pc-btn");
    tool_row2.append(&ed_cam_photo);
    tool_row2.append(&ed_file_photo);
    tool_row2.append(&ed_dictate_btn);
    ed_box.append(&tool_row2);

    let ed_photo_lbl = gtk4::Label::new(Some("Photo: None"));
    ed_photo_lbl.set_xalign(0.0);
    ed_photo_lbl.set_ellipsize(pango::EllipsizeMode::End);
    ed_photo_lbl.add_css_class("pc-meta");
    ed_box.append(&ed_photo_lbl);

    let mk_entry = |ph: &str| {
        let e = gtk4::Entry::new();
        e.set_placeholder_text(Some(ph));
        e
    };

    let ed_name = mk_entry("Full Name *");
    let ed_company = mk_entry("Company / Organization");
    let ed_job_title = mk_entry("Role / Job Title");
    let ed_phone = mk_entry("Primary Phone");
    let ed_phone_alt = mk_entry("Secondary Phone");
    let ed_email = mk_entry("Email");
    let ed_website = mk_entry("Website URL");
    let ed_address = mk_entry("Street / Mailing Address");
    let ed_whatsapp = mk_entry("WhatsApp Number");
    let ed_wechat = mk_entry("WeChat ID");
    let ed_linkedin = mk_entry("LinkedIn URL or handle");
    let ed_instagram = mk_entry("Instagram @handle");
    let ed_matrix_id = mk_entry("Matrix ID (@user:server)");
    let ed_matrix_fp = mk_entry("Matrix Device Key / Fingerprint");

    for w in [
        &ed_name,
        &ed_company,
        &ed_job_title,
        &ed_phone,
        &ed_phone_alt,
        &ed_email,
        &ed_website,
        &ed_address,
        &ed_whatsapp,
        &ed_wechat,
        &ed_linkedin,
        &ed_instagram,
        &ed_matrix_id,
        &ed_matrix_fp,
    ] {
        ed_box.append(w);
    }

    let mtx_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    mtx_row.add_css_class("pc-card");
    let mtx_lbl = gtk4::Label::new(Some("Matrix Verified In-Person"));
    mtx_lbl.set_hexpand(true);
    mtx_lbl.set_xalign(0.0);
    let ed_matrix_verified = gtk4::Switch::new();
    mtx_row.append(&mtx_lbl);
    mtx_row.append(&ed_matrix_verified);
    ed_box.append(&mtx_row);

    let crm_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
    crm_row.add_css_class("pc-card");
    let crm_lbl = gtk4::Label::new(Some("Business Marketing / CRM Opt-In"));
    crm_lbl.set_hexpand(true);
    crm_lbl.set_xalign(0.0);
    crm_lbl.set_wrap(true);
    crm_lbl.set_wrap_mode(pango::WrapMode::WordChar);
    let ed_marketing = gtk4::Switch::new();
    crm_row.append(&crm_lbl);
    crm_row.append(&ed_marketing);
    ed_box.append(&crm_row);

    let ed_crm_tags = mk_entry("CRM Tags (comma separated)");
    ed_box.append(&ed_crm_tags);

    let notes_hdr = gtk4::Label::new(Some("Notes"));
    notes_hdr.set_xalign(0.0);
    notes_hdr.add_css_class("heading");
    ed_box.append(&notes_hdr);

    let ed_notes = gtk4::TextView::new();
    ed_notes.set_wrap_mode(gtk4::WrapMode::WordChar);
    ed_notes.set_height_request(76);
    ed_notes.add_css_class("pc-card");
    ed_box.append(&ed_notes);

    let ctx_hdr = gtk4::Label::new(Some("AI Searchable Metadata (Where / Weather / Time)"));
    ctx_hdr.set_xalign(0.0);
    ctx_hdr.add_css_class("heading");
    ed_box.append(&ctx_hdr);

    let ed_place = mk_entry("Location / Venue (e.g. Hilton London)");
    let ed_weather = mk_entry("Weather (e.g. Stormy, 11°C)");
    let ed_tod = mk_entry("Time of Day (morning/afternoon/evening/night)");
    let ed_context = mk_entry("Meeting Context / Memory Hook");
    for w in [&ed_place, &ed_weather, &ed_tod, &ed_context] {
        ed_box.append(w);
    }

    ed_scroll.set_child(Some(&ed_box));
    stack.add_named(&ed_scroll, Some("editor"));
    stack.set_visible_child_name("list");

    let widgets = BookUiWidgets {
        stack: stack.clone(),
        search_entry,
        filter_mode: Rc::new(RefCell::new(0)),
        listbox,
        detail_box,
        ed_title_lbl,
        ed_name,
        ed_company,
        ed_job_title,
        ed_phone,
        ed_phone_alt,
        ed_email,
        ed_website,
        ed_address,
        ed_whatsapp,
        ed_wechat,
        ed_linkedin,
        ed_instagram,
        ed_matrix_id,
        ed_matrix_fp,
        ed_matrix_verified,
        ed_marketing,
        ed_crm_tags,
        ed_notes,
        ed_place,
        ed_weather,
        ed_tod,
        ed_context,
        ed_photo_lbl,
    };

    let btns = BookActionBtns {
        add_btn,
        card_btn,
        voice_btn,
        filter_all,
        filter_crm,
        filter_mtx,
        ed_cancel,
        ed_save,
        ed_autofill,
        ed_ctx_btn,
        ed_cam_photo,
        ed_file_photo,
        ed_card_scan,
        ed_dictate_btn,
    };

    (stack, widgets, btns)
}

fn build_vault_lock_screen(
    heading: &str,
    sub: &str,
    card_class: &str,
) -> (
    gtk4::ScrolledWindow,
    gtk4::PasswordEntry,
    gtk4::PasswordEntry,
    gtk4::Button,
    gtk4::Label,
) {
    let sc = gtk4::ScrolledWindow::new();
    sc.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
    let bx = gtk4::Box::new(gtk4::Orientation::Vertical, 10);
    bx.set_margin_top(16);
    bx.set_margin_bottom(16);
    bx.set_margin_start(12);
    bx.set_margin_end(12);

    let hero = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
    hero.add_css_class(card_class);
    let h_lbl = gtk4::Label::new(Some(heading));
    h_lbl.set_xalign(0.0);
    h_lbl.add_css_class("title-3");
    let desc_lbl = gtk4::Label::new(Some(sub));
    desc_lbl.set_xalign(0.0);
    desc_lbl.set_wrap(true);
    desc_lbl.set_wrap_mode(pango::WrapMode::WordChar);
    desc_lbl.add_css_class("pc-meta");
    hero.append(&h_lbl);
    hero.append(&desc_lbl);
    bx.append(&hero);

    let pw1 = gtk4::PasswordEntry::new();
    pw1.set_show_peek_icon(true);
    pw1.set_placeholder_text(Some("Master Vault Password"));
    bx.append(&pw1);

    let pw2 = gtk4::PasswordEntry::new();
    pw2.set_show_peek_icon(true);
    pw2.set_placeholder_text(Some("Confirm Master Password (New Vault)"));
    bx.append(&pw2);

    let btn = gtk4::Button::with_label("Unlock Vault");
    btn.add_css_class("suggested-action");
    bx.append(&btn);

    sc.set_child(Some(&bx));
    (sc, pw1, pw2, btn, desc_lbl)
}

impl PineContactsState {
    pub fn new(app: &adw::Application) -> Self {
        let normal_book = load_normal_book();

        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("PineContacts")
            .default_width(360)
            .default_height(680)
            .build();
        window.add_css_class("pinecontacts-window");

        let toast_overlay = adw::ToastOverlay::new();
        window.set_content(Some(&toast_overlay));

        let toolbar = adw::ToolbarView::new();
        toast_overlay.set_child(Some(&toolbar));

        let header = adw::HeaderBar::new();
        let title_w = adw::WindowTitle::new("PineContacts", "Address Book & Encrypted Vaults");
        header.set_title_widget(Some(&title_w));

        let menu_model = gio::Menu::new();
        menu_model.append(Some("Backup to SD Card Now"), Some("app.backup_sd"));
        menu_model.append(Some("Import vCard (.vcf)"), Some("app.import_vcf"));
        menu_model.append(Some("Export CRM Marketing CSV"), Some("app.export_crm"));
        menu_model.append(Some("Lock Black Book & Passwords"), Some("app.lock_vaults"));
        let menu_btn = gtk4::MenuButton::builder()
            .icon_name("open-menu-symbolic")
            .menu_model(&menu_model)
            .build();
        header.pack_end(&menu_btn);
        toolbar.add_top_bar(&header);

        let view_stack = adw::ViewStack::new();
        view_stack.set_hhomogeneous(false);
        view_stack.set_vexpand(true);
        toolbar.set_content(Some(&view_stack));

        let switcher = adw::ViewSwitcherBar::new();
        switcher.set_stack(Some(&view_stack));
        switcher.set_reveal(true);
        toolbar.add_bottom_bar(&switcher);

        // TAB 1: NORMAL CONTACTS
        let (norm_stack, normal_ui, norm_btns) = build_book_tab(false);
        view_stack.add_titled_with_icon(
            &norm_stack,
            Some("contacts"),
            "Contacts",
            "x-office-address-book-symbolic",
        );

        // TAB 2: BLACK BOOK (ENCRYPTED VAULT)
        let bb_outer_stack = gtk4::Stack::new();
        bb_outer_stack.set_hhomogeneous(false);
        bb_outer_stack.set_vhomogeneous(false);
        let (bb_lock_page, bb_pw1, bb_pw2, bb_lock_btn, bb_lock_desc) = build_vault_lock_screen(
            "Black Book Vault",
            "ChaCha20-Poly1305 AEAD encrypted contacts & private photos. Protected by your Master Vault Password.",
            "pc-black-hero",
        );
        let (bb_inner_stack, bb_ui, bb_btns) = build_book_tab(true);
        bb_outer_stack.add_named(&bb_lock_page, Some("locked"));
        bb_outer_stack.add_named(&bb_inner_stack, Some("unlocked"));
        bb_outer_stack.set_visible_child_name("locked");
        view_stack.add_titled_with_icon(
            &bb_outer_stack,
            Some("blackbook"),
            "Black Book",
            "security-high-symbolic",
        );

        // TAB 3: PASSWORD MANAGER (ENCRYPTED VAULT)
        let pw_outer_stack = gtk4::Stack::new();
        pw_outer_stack.set_hhomogeneous(false);
        pw_outer_stack.set_vhomogeneous(false);
        let (pw_lock_page, pw_pw1, pw_pw2, pw_lock_btn, pw_lock_desc) = build_vault_lock_screen(
            "Password Vault",
            "Comprehensive encrypted credential manager with CSPRNG generator & live 2FA TOTP codes.",
            "pc-hero",
        );

        let pw_stack = gtk4::Stack::new();
        pw_stack.set_hhomogeneous(false);
        pw_stack.set_vhomogeneous(false);

        // Passwords List
        let pwl_scroll = gtk4::ScrolledWindow::new();
        pwl_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let pwl_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        pwl_box.set_margin_top(8);
        pwl_box.set_margin_bottom(12);
        pwl_box.set_margin_start(8);
        pwl_box.set_margin_end(8);

        let pw_search = gtk4::SearchEntry::new();
        pw_search.set_placeholder_text(Some("Search service, username, URL…"));
        pwl_box.append(&pw_search);

        let pw_top_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let mut cat_items = vec!["All"];
        for c in PasswordCategory::ALL {
            cat_items.push(c.label());
        }
        let pw_cat_dd = gtk4::DropDown::new(
            Some(gtk4::StringList::new(&cat_items)),
            gtk4::Expression::NONE,
        );
        pw_cat_dd.set_hexpand(true);
        let pw_add_btn = gtk4::Button::with_label("+ Add");
        pw_add_btn.add_css_class("suggested-action");
        pw_add_btn.add_css_class("pc-btn");
        let pw_lock_now_btn = gtk4::Button::with_label("Lock");
        pw_lock_now_btn.add_css_class("pc-btn");
        pw_top_row.append(&pw_cat_dd);
        pw_top_row.append(&pw_add_btn);
        pw_top_row.append(&pw_lock_now_btn);
        pwl_box.append(&pw_top_row);

        let pw_listbox = gtk4::ListBox::new();
        pw_listbox.set_selection_mode(gtk4::SelectionMode::None);
        pw_listbox.add_css_class("boxed-list");
        pwl_box.append(&pw_listbox);
        pwl_scroll.set_child(Some(&pwl_box));
        pw_stack.add_named(&pwl_scroll, Some("list"));

        // Passwords Detail
        let pwd_scroll = gtk4::ScrolledWindow::new();
        pwd_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let pw_detail_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        pw_detail_box.set_margin_top(8);
        pw_detail_box.set_margin_bottom(14);
        pw_detail_box.set_margin_start(10);
        pw_detail_box.set_margin_end(10);
        pwd_scroll.set_child(Some(&pw_detail_box));
        pw_stack.add_named(&pwd_scroll, Some("detail"));

        // Passwords Editor
        let pwe_scroll = gtk4::ScrolledWindow::new();
        pwe_scroll.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        let pwe_box = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        pwe_box.set_margin_top(8);
        pwe_box.set_margin_bottom(14);
        pwe_box.set_margin_start(10);
        pwe_box.set_margin_end(10);

        let pwe_top = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let pw_ed_cancel = gtk4::Button::with_label("Cancel");
        let pwe_lbl = gtk4::Label::new(Some("Vault Entry"));
        pwe_lbl.set_hexpand(true);
        pwe_lbl.add_css_class("heading");
        let pw_ed_save = gtk4::Button::with_label("Save");
        pw_ed_save.add_css_class("suggested-action");
        pwe_top.append(&pw_ed_cancel);
        pwe_top.append(&pwe_lbl);
        pwe_top.append(&pw_ed_save);
        pwe_box.append(&pwe_top);

        let pw_ed_title = gtk4::Entry::new();
        pw_ed_title.set_placeholder_text(Some("Service / Account Title *"));
        let cat_only: Vec<&str> = PasswordCategory::ALL.iter().map(|c| c.label()).collect();
        let pw_ed_cat = gtk4::DropDown::new(
            Some(gtk4::StringList::new(&cat_only)),
            gtk4::Expression::NONE,
        );
        let pw_ed_user = gtk4::Entry::new();
        pw_ed_user.set_placeholder_text(Some("Username / Email / Login ID"));
        let pw_pass_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        let pw_ed_pass = gtk4::Entry::new();
        pw_ed_pass.set_hexpand(true);
        pw_ed_pass.set_placeholder_text(Some("Secret Password / Key"));
        let pw_gen_btn = gtk4::Button::with_label("Generate");
        pw_gen_btn.add_css_class("pc-btn");
        pw_pass_row.append(&pw_ed_pass);
        pw_pass_row.append(&pw_gen_btn);

        let pw_ed_strength = gtk4::Label::new(Some("Strength: Empty"));
        pw_ed_strength.set_xalign(0.0);
        pw_ed_strength.add_css_class("pc-meta");

        let pw_ed_url = gtk4::Entry::new();
        pw_ed_url.set_placeholder_text(Some("URL / Host / IP"));
        let pw_ed_totp = gtk4::Entry::new();
        pw_ed_totp.set_placeholder_text(Some("2FA TOTP Secret (Base32, optional)"));

        let fav_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        fav_row.add_css_class("pc-card");
        let fav_lbl = gtk4::Label::new(Some("Pin as Favorite"));
        fav_lbl.set_hexpand(true);
        fav_lbl.set_xalign(0.0);
        let pw_ed_fav = gtk4::Switch::new();
        fav_row.append(&fav_lbl);
        fav_row.append(&pw_ed_fav);

        let pw_ed_notes = gtk4::TextView::new();
        pw_ed_notes.set_wrap_mode(gtk4::WrapMode::WordChar);
        pw_ed_notes.set_height_request(76);
        pw_ed_notes.add_css_class("pc-card");

        pwe_box.append(&pw_ed_title);
        pwe_box.append(&pw_ed_cat);
        pwe_box.append(&pw_ed_user);
        pwe_box.append(&pw_pass_row);
        pwe_box.append(&pw_ed_strength);
        pwe_box.append(&pw_ed_url);
        pwe_box.append(&pw_ed_totp);
        pwe_box.append(&fav_row);
        pwe_box.append(&pw_ed_notes);
        pwe_scroll.set_child(Some(&pwe_box));
        pw_stack.add_named(&pwe_scroll, Some("editor"));
        pw_stack.set_visible_child_name("list");

        pw_outer_stack.add_named(&pw_lock_page, Some("locked"));
        pw_outer_stack.add_named(&pw_stack, Some("unlocked"));
        pw_outer_stack.set_visible_child_name("locked");
        view_stack.add_titled_with_icon(
            &pw_outer_stack,
            Some("passwords"),
            "Passwords",
            "dialog-password-symbolic",
        );

        let v_btn_norm = norm_btns.voice_btn.clone();
        let v_btn_bb = bb_btns.voice_btn.clone();

        let state = Self {
            inner: Rc::new(RefCell::new(PineContactsInner {
                window,
                toast_overlay,
                view_stack,
                title_w,
                normal_ui,
                bb_ui,
                bb_outer_stack,
                pw_outer_stack,
                pw_stack,
                bb_pw1,
                bb_pw2,
                bb_lock_btn,
                bb_lock_desc,
                pw_pw1,
                pw_pw2,
                pw_lock_btn,
                pw_lock_desc,
                pw_search,
                pw_cat_dd,
                pw_listbox,
                pw_detail_box,
                pw_ed_title,
                pw_ed_cat,
                pw_ed_user,
                pw_ed_pass,
                pw_ed_strength,
                pw_ed_url,
                pw_ed_totp,
                pw_ed_notes,
                pw_ed_fav,
                voice_rec: Arc::new(Mutex::new(VoiceRecorder::new())),
                voice_btn_normal: v_btn_norm,
                voice_btn_bb: v_btn_bb,
                normal_book,
                blackbook: None,
                passwords: None,
                master_password: None,
                selected_normal_id: None,
                editing_normal_id: None,
                selected_bb_id: None,
                editing_bb_id: None,
                editing_meta_normal: CaptureMetadata::default(),
                editing_photo_normal: None,
                editing_meta_bb: CaptureMetadata::default(),
                editing_photo_b64_bb: None,
                selected_pw_id: None,
                editing_pw_id: None,
                pw_reveal_secret: false,
                cleaned_up: false,
            })),
        };

        state.setup_actions(app);
        state.bind_book_signals(false, norm_btns);
        state.bind_book_signals(true, bb_btns);
        state.bind_vault_signals(
            pw_add_btn,
            pw_lock_now_btn,
            pw_ed_cancel,
            pw_ed_save,
            pw_gen_btn,
        );
        state.refresh_vault_lock_views();
        state.refresh_contact_list(false);
        state.start_background_sd_backup_and_totp_timer();
        state
    }

    pub fn present(&self) {
        self.inner.borrow().window.present();
    }

    fn setup_actions(&self, app: &adw::Application) {
        let act_sd = gio::SimpleAction::new("backup_sd", None);
        let s = self.clone();
        act_sd.connect_activate(move |_, _| {
            s.trigger_sd_backup(true);
        });
        app.add_action(&act_sd);

        let act_lock = gio::SimpleAction::new("lock_vaults", None);
        let s = self.clone();
        act_lock.connect_activate(move |_, _| {
            s.lock_all_vaults();
        });
        app.add_action(&act_lock);

        let act_crm = gio::SimpleAction::new("export_crm", None);
        let s = self.clone();
        act_crm.connect_activate(move |_, _| {
            let res = {
                let inner = s.inner.borrow();
                let out_path = crate::models::get_data_dir()
                    .join(format!("crm_marketing_{}.csv", today_date_string()));
                export_crm_csv(&inner.normal_book.contacts, &out_path).map(|n| (n, out_path))
            };
            match res {
                Ok((n, p)) => s.show_toast(&format!("Exported {n} CRM opt-ins to {}", p.display())),
                Err(e) => s.show_toast(&e),
            }
        });
        app.add_action(&act_crm);

        let act_vcf = gio::SimpleAction::new("import_vcf", None);
        let s = self.clone();
        act_vcf.connect_activate(move |_, _| {
            let win = s.inner.borrow().window.clone();
            let dlg = gtk4::FileDialog::builder().title("Import vCard (.vcf)").build();
            let s_cb = s.clone();
            dlg.open(Some(&win), gio::Cancellable::NONE, move |res| {
                if let Ok(file) = res {
                    if let Some(p) = file.path() {
                        if let Ok(txt) = fs::read_to_string(&p) {
                            let imported = parse_vcard_contacts(&txt);
                            let count = imported.len();
                            if count > 0 {
                                {
                                    let mut inner = s_cb.inner.borrow_mut();
                                    inner.normal_book.contacts.extend(imported);
                                    let _ = save_normal_book(&inner.normal_book);
                                }
                                s_cb.refresh_contact_list(false);
                                s_cb.show_toast(&format!("Imported {count} contacts"));
                            } else {
                                s_cb.show_toast("No vCard entries found");
                            }
                        }
                    }
                }
            });
        });
        app.add_action(&act_vcf);
    }

    fn bind_book_signals(&self, is_bb: bool, btns: BookActionBtns) {
        let ui = {
            let inner = self.inner.borrow();
            if is_bb {
                inner.bb_ui.clone()
            } else {
                inner.normal_ui.clone()
            }
        };

        let s = self.clone();
        ui.search_entry.connect_search_changed(move |_| {
            s.refresh_contact_list(is_bb);
        });

        let bind_flt = |btn: &gtk4::ToggleButton, mode: u8| {
            let st = self.clone();
            let fm = ui.filter_mode.clone();
            btn.connect_toggled(move |b| {
                if b.is_active() {
                    *fm.borrow_mut() = mode;
                    st.refresh_contact_list(is_bb);
                }
            });
        };
        bind_flt(&btns.filter_all, 0);
        bind_flt(&btns.filter_crm, 1);
        bind_flt(&btns.filter_mtx, 2);

        let s = self.clone();
        btns.add_btn.connect_clicked(move |_| {
            s.open_contact_editor(is_bb, None, None);
        });

        let s = self.clone();
        btns.card_btn.connect_clicked(move |_| {
            s.scan_card_flow(is_bb, true);
        });

        let s = self.clone();
        btns.ed_card_scan.connect_clicked(move |_| {
            s.scan_card_flow(is_bb, false);
        });

        let s = self.clone();
        btns.voice_btn.connect_clicked(move |_| {
            s.toggle_voice_capture(is_bb);
        });

        let s = self.clone();
        btns.ed_cancel.connect_clicked(move |_| {
            s.go_contact_back_from_editor(is_bb);
        });

        let s = self.clone();
        btns.ed_save.connect_clicked(move |_| {
            s.save_contact_from_editor(is_bb);
        });

        let s = self.clone();
        btns.ed_ctx_btn.connect_clicked(move |_| {
            s.refresh_editor_context(is_bb);
        });

        let s = self.clone();
        btns.ed_autofill.connect_clicked(move |_| {
            s.run_editor_autofill(is_bb);
        });

        let s = self.clone();
        btns.ed_cam_photo.connect_clicked(move |_| {
            s.capture_photo_into_editor(is_bb);
        });

        let s = self.clone();
        btns.ed_file_photo.connect_clicked(move |_| {
            s.pick_photo_into_editor(is_bb);
        });

        let s = self.clone();
        btns.ed_dictate_btn.connect_clicked(move |_| {
            let notes_txt = {
                let inner = s.inner.borrow();
                let u = if is_bb { &inner.bb_ui } else { &inner.normal_ui };
                let buf = u.ed_notes.buffer();
                buf.text(&buf.start_iter(), &buf.end_iter(), true).to_string()
            };
            let draft = parse_voice_transcript(&notes_txt);
            s.apply_draft_to_editor(is_bb, &draft, false);
            s.show_toast("Parsed notes text into empty contact fields");
        });
    }

    fn bind_vault_signals(
        &self,
        pw_add_btn: gtk4::Button,
        pw_lock_now_btn: gtk4::Button,
        pw_ed_cancel: gtk4::Button,
        pw_ed_save: gtk4::Button,
        pw_gen_btn: gtk4::Button,
    ) {
        let (
            bb_lock_btn,
            pw_lock_btn,
            bb_pw1,
            bb_pw2,
            pw_pw1,
            pw_pw2,
            pw_search,
            pw_cat_dd,
            pw_ed_pass,
            pw_ed_strength,
            window,
        ) = {
            let inner = self.inner.borrow();
            (
                inner.bb_lock_btn.clone(),
                inner.pw_lock_btn.clone(),
                inner.bb_pw1.clone(),
                inner.bb_pw2.clone(),
                inner.pw_pw1.clone(),
                inner.pw_pw2.clone(),
                inner.pw_search.clone(),
                inner.pw_cat_dd.clone(),
                inner.pw_ed_pass.clone(),
                inner.pw_ed_strength.clone(),
                inner.window.clone(),
            )
        };

        let s = self.clone();
        bb_lock_btn.connect_clicked(move |_| {
            let p1 = bb_pw1.text().to_string();
            let p2 = bb_pw2.text().to_string();
            s.try_unlock_vaults(&p1, &p2);
        });

        let s = self.clone();
        pw_lock_btn.connect_clicked(move |_| {
            let p1 = pw_pw1.text().to_string();
            let p2 = pw_pw2.text().to_string();
            s.try_unlock_vaults(&p1, &p2);
        });

        let s = self.clone();
        pw_lock_now_btn.connect_clicked(move |_| {
            s.lock_all_vaults();
        });

        let s = self.clone();
        pw_search.connect_search_changed(move |_| {
            s.refresh_password_list();
        });

        let s = self.clone();
        pw_cat_dd.connect_selected_notify(move |_| {
            s.refresh_password_list();
        });

        let s = self.clone();
        pw_add_btn.connect_clicked(move |_| {
            s.open_password_editor(None);
        });

        let s = self.clone();
        pw_ed_cancel.connect_clicked(move |_| {
            let st = s.inner.borrow().pw_stack.clone();
            let has_sel = s.inner.borrow().selected_pw_id.is_some();
            st.set_visible_child_name(if has_sel { "detail" } else { "list" });
        });

        let s = self.clone();
        pw_ed_save.connect_clicked(move |_| {
            s.save_password_from_editor();
        });

        pw_ed_pass.connect_changed(move |e| {
            let (lbl, _) = password_strength(&e.text());
            pw_ed_strength.set_label(&format!("Strength: {lbl}"));
        });

        let s = self.clone();
        pw_gen_btn.connect_clicked(move |_| {
            let pw = generate_password(18, true, true, true, true);
            let inner = s.inner.borrow();
            inner.pw_ed_pass.set_text(&pw);
        });

        let s_close = self.clone();
        window.connect_close_request(move |_| {
            s_close.inner.borrow_mut().cleaned_up = true;
            glib::Propagation::Proceed
        });
    }

    fn start_background_sd_backup_and_totp_timer(&self) {
        if std::env::var("PINECONTACTS_OFFLINE_TEST").is_ok_and(|v| v == "1") {
            return;
        }
        // Daily auto-backup check on SD card mount
        let s_sd = self.clone();
        glib::spawn_future_local(async move {
            let res = gio::spawn_blocking(|| run_daily_sd_backup(false))
                .await
                .unwrap_or_else(|_| Err("SD task failed".to_string()));
            if s_sd.inner.borrow().cleaned_up {
                return;
            }
            if let Ok(msg) = res {
                let tw = s_sd.inner.borrow().title_w.clone();
                if msg.contains("Backed up") || msg.contains("up to date") {
                    tw.set_subtitle("SD Daily Backup OK");
                }
            }
        });

        // 1-second timer to keep live TOTP codes ticking when viewing a Password entry detail
        let s_totp = self.clone();
        glib::timeout_add_local(Duration::from_secs(1), move || {
            let (cleaned, should_tick) = {
                let inner = s_totp.inner.borrow();
                let on_pw_detail = inner.view_stack.visible_child_name().as_deref()
                    == Some("passwords")
                    && inner.pw_outer_stack.visible_child_name().as_deref() == Some("unlocked")
                    && inner.pw_stack.visible_child_name().as_deref() == Some("detail");
                (inner.cleaned_up, on_pw_detail)
            };
            if cleaned {
                return glib::ControlFlow::Break;
            }
            if should_tick {
                s_totp.refresh_password_detail();
            }
            glib::ControlFlow::Continue
        });
    }

    fn trigger_sd_backup(&self, force: bool) {
        let s = self.clone();
        glib::spawn_future_local(async move {
            let res = gio::spawn_blocking(move || run_daily_sd_backup(force))
                .await
                .unwrap_or_else(|_| Err("SD backup failed".to_string()));
            if s.inner.borrow().cleaned_up {
                return;
            }
            match res {
                Ok(m) | Err(m) => s.show_toast(&m),
            }
        });
    }

    // ==================== VAULT UNLOCK / LOCK ====================

    fn refresh_vault_lock_views(&self) {
        let is_new = !blackbook_exists() && !passwords_exists();
        let (bb_pw2, pw_pw2, bb_btn, pw_btn, bb_desc, pw_desc, unlocked, bb_out, pw_out) = {
            let inner = self.inner.borrow();
            (
                inner.bb_pw2.clone(),
                inner.pw_pw2.clone(),
                inner.bb_lock_btn.clone(),
                inner.pw_lock_btn.clone(),
                inner.bb_lock_desc.clone(),
                inner.pw_lock_desc.clone(),
                inner.master_password.is_some(),
                inner.bb_outer_stack.clone(),
                inner.pw_outer_stack.clone(),
            )
        };

        bb_pw2.set_visible(is_new);
        pw_pw2.set_visible(is_new);
        bb_btn.set_label(if is_new {
            "Create Encrypted Vaults"
        } else {
            "Unlock Black Book"
        });
        pw_btn.set_label(if is_new {
            "Create Encrypted Vaults"
        } else {
            "Unlock Password Vault"
        });
        if is_new {
            bb_desc.set_label(
                "Create a Master Password to initialize both encrypted Black Book contacts and Password Manager.",
            );
            pw_desc.set_label(
                "Create a Master Password to initialize both encrypted Password Manager and Black Book contacts.",
            );
        } else {
            bb_desc.set_label(
                "ChaCha20-Poly1305 AEAD encrypted contacts & photos. Enter Master Password to unlock.",
            );
            pw_desc.set_label(
                "Comprehensive encrypted password manager with live TOTP. Enter Master Password to unlock.",
            );
        }

        bb_out.set_visible_child_name(if unlocked { "unlocked" } else { "locked" });
        pw_out.set_visible_child_name(if unlocked { "unlocked" } else { "locked" });
    }

    pub fn try_unlock_vaults(&self, pw1: &str, pw2: &str) {
        let is_new = !blackbook_exists() && !passwords_exists();
        if pw1.trim().is_empty() {
            self.show_toast("Enter master vault password");
            return;
        }
        if is_new {
            if pw1.len() < 4 {
                self.show_toast("Use at least 4 characters for master password");
                return;
            }
            if pw1 != pw2 {
                self.show_toast("Master passwords do not match");
                return;
            }
            let bb = BlackBookVault::default();
            let pv = PasswordVault::default();
            if let Err(e) = save_blackbook(pw1, &bb) {
                return self.show_toast(&e);
            }
            if let Err(e) = save_passwords(pw1, &pv) {
                return self.show_toast(&e);
            }
            {
                let mut inner = self.inner.borrow_mut();
                inner.master_password = Some(pw1.to_string());
                inner.blackbook = Some(bb);
                inner.passwords = Some(pv);
                inner.bb_pw1.set_text("");
                inner.bb_pw2.set_text("");
                inner.pw_pw1.set_text("");
                inner.pw_pw2.set_text("");
            }
            self.refresh_vault_lock_views();
            self.refresh_contact_list(true);
            self.refresh_password_list();
            self.show_toast("Encrypted vaults initialized & unlocked");
            return;
        }

        let bb_res = load_blackbook(pw1);
        let pw_res = load_passwords(pw1);
        match (bb_res, pw_res) {
            (Ok(bb), Ok(pv)) => {
                {
                    let mut inner = self.inner.borrow_mut();
                    inner.master_password = Some(pw1.to_string());
                    inner.blackbook = Some(bb);
                    inner.passwords = Some(pv);
                    inner.bb_pw1.set_text("");
                    inner.pw_pw1.set_text("");
                }
                self.refresh_vault_lock_views();
                self.refresh_contact_list(true);
                self.refresh_password_list();
                self.show_toast("Encrypted vaults unlocked");
            }
            (Err(e), _) | (_, Err(e)) => {
                self.show_toast(&e);
            }
        }
    }

    pub fn lock_all_vaults(&self) {
        {
            let mut inner = self.inner.borrow_mut();
            inner.master_password = None;
            inner.blackbook = None;
            inner.passwords = None;
            inner.selected_bb_id = None;
            inner.editing_bb_id = None;
            inner.selected_pw_id = None;
            inner.editing_pw_id = None;
            inner.pw_reveal_secret = false;
            inner.bb_ui.stack.set_visible_child_name("list");
            inner.pw_stack.set_visible_child_name("list");
        }
        self.refresh_vault_lock_views();
        self.show_toast("Black Book & Password Vault locked");
    }

    // ==================== CONTACTS LIST / DETAIL / EDITOR (UNIFIED) ====================

    fn contacts_slice<'a>(inner: &'a PineContactsInner, is_bb: bool) -> &'a [Contact] {
        if is_bb {
            inner
                .blackbook
                .as_ref()
                .map(|b| b.contacts.as_slice())
                .unwrap_or(&[])
        } else {
            inner.normal_book.contacts.as_slice()
        }
    }

    pub fn refresh_contact_list(&self, is_bb: bool) {
        let (listbox, query, mode, list_copy) = {
            let inner = self.inner.borrow();
            let ui = if is_bb { &inner.bb_ui } else { &inner.normal_ui };
            let m = *ui.filter_mode.borrow();
            (
                ui.listbox.clone(),
                ui.search_entry.text().to_string(),
                m,
                Self::contacts_slice(&inner, is_bb).to_vec(),
            )
        };

        while let Some(c) = listbox.first_child() {
            listbox.remove(&c);
        }

        let searching = !query.trim().is_empty();
        let ranked = search_contacts_natural(&list_copy, &query);
        let mut shown = 0usize;

        for (idx, _score, reason) in ranked {
            let c = &list_copy[idx];
            if mode == 1 && !c.marketing_opt_in {
                continue;
            }
            if mode == 2 && c.matrix.matrix_id.trim().is_empty() {
                continue;
            }
            shown += 1;
            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title(glib::markup_escape_text(if c.full_name.is_empty() {
                    "(Unnamed Contact)"
                } else {
                    &c.full_name
                }))
                .activatable(true)
                .build();
            if searching && !reason.is_empty() {
                row.set_subtitle(&glib::markup_escape_text(&format!("Match: {reason}")));
            }
            let av = adw::Avatar::new(34, Some(&c.full_name), true);
            row.add_prefix(&av);
            row.add_suffix(&gtk4::Image::from_icon_name("go-next-symbolic"));

            let cid = c.id.clone();
            let s = self.clone();
            row.connect_activated(move |_| {
                s.open_contact_detail(is_bb, &cid);
            });
            listbox.append(&row);
        }

        if shown == 0 {
            let empty_row = adw::ActionRow::builder()
                .use_markup(false)
                .title(if searching {
                    "No matching contacts"
                } else {
                    "No contacts yet"
                })
                .subtitle("Tap + New, Scan Card, or Voice to add one")
                .build();
            listbox.append(&empty_row);
        }
    }

    fn open_contact_detail(&self, is_bb: bool, id: &str) {
        let stack = {
            let mut inner = self.inner.borrow_mut();
            if is_bb {
                inner.selected_bb_id = Some(id.to_string());
                inner.bb_ui.stack.clone()
            } else {
                inner.selected_normal_id = Some(id.to_string());
                inner.normal_ui.stack.clone()
            }
        };
        self.refresh_contact_detail(is_bb);
        stack.set_visible_child_name("detail");
    }

    fn refresh_contact_detail(&self, is_bb: bool) {
        let (detail_box, contact_opt) = {
            let inner = self.inner.borrow();
            let ui = if is_bb { &inner.bb_ui } else { &inner.normal_ui };
            let target_id = if is_bb {
                inner.selected_bb_id.as_deref()
            } else {
                inner.selected_normal_id.as_deref()
            };
            let found = target_id.and_then(|id| {
                Self::contacts_slice(&inner, is_bb)
                    .iter()
                    .find(|c| c.id == id)
                    .cloned()
            });
            (ui.detail_box.clone(), found)
        };

        while let Some(c) = detail_box.first_child() {
            detail_box.remove(&c);
        }
        let Some(c) = contact_opt else {
            return;
        };

        // Top navigation & action bar
        let top = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
        let back_btn = gtk4::Button::with_label("Back");
        back_btn.add_css_class("pc-btn");
        let s_back = self.clone();
        back_btn.connect_clicked(move |_| {
            let st = {
                let inner = s_back.inner.borrow();
                if is_bb {
                    inner.bb_ui.stack.clone()
                } else {
                    inner.normal_ui.stack.clone()
                }
            };
            st.set_visible_child_name("list");
        });

        let edit_btn = gtk4::Button::with_label("Edit");
        edit_btn.add_css_class("pc-btn");
        edit_btn.add_css_class("suggested-action");
        let cid_ed = c.id.clone();
        let s_ed = self.clone();
        edit_btn.connect_clicked(move |_| {
            s_ed.open_contact_editor(is_bb, Some(&cid_ed), None);
        });

        let move_btn = gtk4::Button::with_label(if is_bb { "-> Normal" } else { "-> Vault" });
        move_btn.add_css_class("pc-btn");
        let cid_mv = c.id.clone();
        let s_mv = self.clone();
        move_btn.connect_clicked(move |_| {
            s_mv.move_contact_between_books(is_bb, &cid_mv);
        });

        let del_btn = gtk4::Button::with_label("Del");
        del_btn.add_css_class("pc-btn");
        del_btn.add_css_class("destructive-action");
        let cid_del = c.id.clone();
        let s_del = self.clone();
        del_btn.connect_clicked(move |_| {
            s_del.delete_contact(is_bb, &cid_del);
        });

        top.append(&back_btn);
        let spacer = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
        spacer.set_hexpand(true);
        top.append(&spacer);
        top.append(&edit_btn);
        top.append(&move_btn);
        top.append(&del_btn);
        detail_box.append(&top);

        // Hero identity + optional photo
        let hero = gtk4::Box::new(gtk4::Orientation::Horizontal, 10);
        hero.add_css_class("pc-card");
        if let Some(pic) = load_contact_picture_widget(&c) {
            hero.append(&pic);
        } else {
            hero.append(&adw::Avatar::new(52, Some(&c.full_name), true));
        }
        let id_col = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
        let nm = gtk4::Label::new(Some(if c.full_name.is_empty() {
            "(Unnamed)"
        } else {
            &c.full_name
        }));
        nm.set_xalign(0.0);
        nm.set_wrap(true);
        nm.set_wrap_mode(pango::WrapMode::WordChar);
        nm.add_css_class("title-3");
        id_col.append(&nm);

        if !c.job_title.is_empty() || !c.company.is_empty() {
            let sub_txt = match (c.job_title.is_empty(), c.company.is_empty()) {
                (false, false) => format!("{} @ {}", c.job_title, c.company),
                (false, true) => c.job_title.clone(),
                _ => c.company.clone(),
            };
            let sub_lbl = gtk4::Label::new(Some(&sub_txt));
            sub_lbl.set_xalign(0.0);
            sub_lbl.set_wrap(true);
            sub_lbl.set_wrap_mode(pango::WrapMode::WordChar);
            sub_lbl.add_css_class("pc-meta");
            id_col.append(&sub_lbl);
        }
        hero.append(&id_col);
        detail_box.append(&hero);

        // Channels & Contact Info Card
        let fields = [
            ("Phone", c.phone.as_str()),
            ("Alt Phone", c.phone_alt.as_str()),
            ("Email", c.email.as_str()),
            ("WhatsApp", c.whatsapp.as_str()),
            ("WeChat ID", c.wechat_id.as_str()),
            ("LinkedIn", c.linkedin.as_str()),
            ("Instagram", c.instagram.as_str()),
            ("Website", c.website.as_str()),
            ("Address", c.address.as_str()),
        ];
        let info_lb = gtk4::ListBox::new();
        info_lb.set_selection_mode(gtk4::SelectionMode::None);
        info_lb.add_css_class("boxed-list");
        let mut any_field = false;
        for (k, v) in fields {
            if v.trim().is_empty() {
                continue;
            }
            any_field = true;
            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title(k)
                .subtitle(glib::markup_escape_text(v))
                .build();
            let cp = gtk4::Button::with_label("Copy");
            cp.add_css_class("pc-btn");
            cp.set_valign(gtk4::Align::Center);
            let val_s = v.to_string();
            let s_cp = self.clone();
            cp.connect_clicked(move |_| {
                s_cp.copy_text(&val_s, k, false);
            });
            row.add_suffix(&cp);
            info_lb.append(&row);
        }
        if any_field {
            detail_box.append(&info_lb);
        }

        // Matrix + In-Person Verification Card
        if !c.matrix.matrix_id.trim().is_empty() || c.matrix.verified_in_person {
            let mcard = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
            mcard.add_css_class("pc-card");
            let mtop = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
            let m_hdr = gtk4::Label::new(Some("Matrix Integration"));
            m_hdr.set_hexpand(true);
            m_hdr.set_xalign(0.0);
            m_hdr.add_css_class("heading");
            let pill = gtk4::Label::new(Some(if c.matrix.verified_in_person {
                "VERIFIED IN-PERSON"
            } else {
                "UNVERIFIED"
            }));
            pill.add_css_class("pc-pill");
            pill.add_css_class(if c.matrix.verified_in_person {
                "pc-pill-ok"
            } else {
                "pc-pill-warn"
            });
            mtop.append(&m_hdr);
            mtop.append(&pill);
            mcard.append(&mtop);

            let mid_lbl = gtk4::Label::new(Some(&format!(
                "Matrix ID: {}\nDevice Key: {}",
                c.matrix.matrix_id,
                if c.matrix.device_fingerprint.is_empty() {
                    "—"
                } else {
                    &c.matrix.device_fingerprint
                }
            )));
            mid_lbl.set_xalign(0.0);
            mid_lbl.set_wrap(true);
            mid_lbl.set_wrap_mode(pango::WrapMode::WordChar);
            mid_lbl.add_css_class("pc-meta");
            mcard.append(&mid_lbl);

            let sas = if c.matrix.sas_code.is_empty() {
                compute_sas_code("LocalDevice", &c.matrix.matrix_id, &today_date_string())
            } else {
                c.matrix.sas_code.clone()
            };
            let sas_lbl = gtk4::Label::new(Some(&format!("In-Person SAS Code: {sas}")));
            sas_lbl.set_xalign(0.0);
            sas_lbl.set_wrap(true);
            sas_lbl.set_wrap_mode(pango::WrapMode::WordChar);
            sas_lbl.add_css_class("pc-mono");
            mcard.append(&sas_lbl);

            let ver_btn = gtk4::Button::with_label(if c.matrix.verified_in_person {
                "Re-Verify SAS In-Person"
            } else {
                "Confirm In-Person Verification"
            });
            ver_btn.add_css_class("suggested-action");
            let cid_v = c.id.clone();
            let s_v = self.clone();
            ver_btn.connect_clicked(move |_| {
                s_v.verify_matrix_in_person(is_bb, &cid_v, &sas);
            });
            mcard.append(&ver_btn);
            detail_box.append(&mcard);
        }

        // CRM Business Marketing Card
        let crm_card = gtk4::Box::new(gtk4::Orientation::Vertical, 4);
        crm_card.add_css_class("pc-card");
        let crm_txt = if c.marketing_opt_in {
            format!(
                "CRM / Business Marketing: OPTED IN{}\nTags: {}",
                c.marketing_consent_date
                    .as_deref()
                    .map(|d| format!(" (consent {d})"))
                    .unwrap_or_default(),
                if c.crm_tags.is_empty() {
                    "—".to_string()
                } else {
                    c.crm_tags.join(", ")
                }
            )
        } else {
            format!(
                "CRM / Business Marketing: Not opted in\nTags: {}",
                if c.crm_tags.is_empty() {
                    "—".to_string()
                } else {
                    c.crm_tags.join(", ")
                }
            )
        };
        let crm_lbl = gtk4::Label::new(Some(&crm_txt));
        crm_lbl.set_xalign(0.0);
        crm_lbl.set_wrap(true);
        crm_lbl.set_wrap_mode(pango::WrapMode::WordChar);
        crm_lbl.add_css_class("pc-meta");
        crm_card.append(&crm_lbl);
        detail_box.append(&crm_card);

        // Notes Card
        if !c.notes.trim().is_empty() {
            let ncard = gtk4::Box::new(gtk4::Orientation::Vertical, 4);
            ncard.add_css_class("pc-card");
            let nh = gtk4::Label::new(Some("Notes"));
            nh.set_xalign(0.0);
            nh.add_css_class("heading");
            let nl = gtk4::Label::new(Some(&c.notes));
            nl.set_xalign(0.0);
            nl.set_wrap(true);
            nl.set_wrap_mode(pango::WrapMode::WordChar);
            ncard.append(&nh);
            ncard.append(&nl);
            detail_box.append(&ncard);
        }

        // AI-Searchable Metadata Context Card
        let m_gps = c
            .metadata
            .gps
            .map(|g| format!("{:.5}, {:.5}", g.lat, g.lon))
            .unwrap_or_else(|| "None".to_string());
        let ctx_card = gtk4::Box::new(gtk4::Orientation::Vertical, 4);
        ctx_card.add_css_class("pc-card");
        let ch = gtk4::Label::new(Some("AI Context Metadata"));
        ch.set_xalign(0.0);
        ch.add_css_class("heading");
        let cl = gtk4::Label::new(Some(&format!(
            "Added: {} {} ({} {})\nPlace: {}\nGPS: {}\nWeather: {}\nContext: {}",
            c.metadata.created_date,
            c.metadata.created_time_local,
            c.metadata.day_of_week,
            c.metadata.time_of_day,
            if c.metadata.location_place.is_empty() {
                "—"
            } else {
                &c.metadata.location_place
            },
            m_gps,
            if c.metadata.weather_summary.is_empty() {
                "—"
            } else {
                &c.metadata.weather_summary
            },
            if c.metadata.meeting_context.is_empty() {
                "—"
            } else {
                &c.metadata.meeting_context
            }
        )));
        cl.set_xalign(0.0);
        cl.set_wrap(true);
        cl.set_wrap_mode(pango::WrapMode::WordChar);
        cl.add_css_class("pc-meta");
        ctx_card.append(&ch);
        ctx_card.append(&cl);
        detail_box.append(&ctx_card);
    }

    fn verify_matrix_in_person(&self, is_bb: bool, cid: &str, sas: &str) {
        let s = self.clone();
        let id = cid.to_string();
        let sas_s = sas.to_string();
        glib::spawn_future_local(async move {
            let gps = gio::spawn_blocking(poll_current_gps).await.ok().flatten();
            if s.inner.borrow().cleaned_up {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                let mut saved_ok = false;
                if is_bb {
                    let pw = inner.master_password.clone();
                    if let (Some(ref mut bb), Some(ref p)) = (inner.blackbook.as_mut(), pw) {
                        if let Some(c) = bb.contacts.iter_mut().find(|x| x.id == id) {
                            c.matrix.verified_in_person = true;
                            c.matrix.sas_code = sas_s.clone();
                            c.matrix.verified_at_iso = now_iso_string();
                            c.matrix.verified_gps = gps;
                        }
                        saved_ok = save_blackbook(p, bb).is_ok();
                    }
                } else {
                    if let Some(c) = inner.normal_book.contacts.iter_mut().find(|x| x.id == id) {
                        c.matrix.verified_in_person = true;
                        c.matrix.sas_code = sas_s.clone();
                        c.matrix.verified_at_iso = now_iso_string();
                        c.matrix.verified_gps = gps;
                    }
                    saved_ok = save_normal_book(&inner.normal_book).is_ok();
                }
                let _ = saved_ok;
            }
            s.refresh_contact_detail(is_bb);
            s.show_toast("Matrix contact marked Verified In-Person");
        });
    }

    fn move_contact_between_books(&self, from_bb: bool, cid: &str) {
        let mut msg = String::new();
        {
            let mut inner = self.inner.borrow_mut();
            let Some(pw) = inner.master_password.clone() else {
                drop(inner);
                self.show_toast("Unlock Black Book vault first to transfer contacts");
                return;
            };
            if from_bb {
                let mut moved: Option<Contact> = None;
                if let Some(ref mut bb) = inner.blackbook {
                    if let Some(pos) = bb.contacts.iter().position(|x| x.id == cid) {
                        moved = Some(bb.contacts.remove(pos));
                    }
                    let _ = save_blackbook(&pw, bb);
                }
                if let Some(mut c) = moved {
                    // Decode embedded base64 photo back to file if present
                    if let Some(ref b64) = c.photo_b64.take() {
                        if let Some(bytes) = base64_decode(b64) {
                            let _ = fs::create_dir_all(photos_dir());
                            let pp = photos_dir().join(format!("{}.jpg", c.id));
                            if fs::write(&pp, bytes).is_ok() {
                                c.photo_path = Some(pp.display().to_string());
                            }
                        }
                    }
                    inner.normal_book.contacts.push(c);
                    let _ = save_normal_book(&inner.normal_book);
                    inner.selected_bb_id = None;
                    inner.bb_ui.stack.set_visible_child_name("list");
                    msg = "Moved contact to Normal Address Book".to_string();
                }
            } else {
                let pos_opt = inner
                    .normal_book
                    .contacts
                    .iter()
                    .position(|x| x.id == cid);
                if let Some(pos) = pos_opt {
                    let mut c = inner.normal_book.contacts.remove(pos);
                    if let Some(ref p) = c.photo_path.take() {
                        if let Ok(bytes) = fs::read(p) {
                            c.photo_b64 = Some(base64_encode(&bytes));
                        }
                    }
                    if let Some(ref mut bb) = inner.blackbook {
                        bb.contacts.push(c);
                        let _ = save_blackbook(&pw, bb);
                    }
                    let _ = save_normal_book(&inner.normal_book);
                    inner.selected_normal_id = None;
                    inner.normal_ui.stack.set_visible_child_name("list");
                    msg = "Encrypted & moved contact to Black Book".to_string();
                }
            }
        }
        self.refresh_contact_list(false);
        self.refresh_contact_list(true);
        if !msg.is_empty() {
            self.show_toast(&msg);
        }
    }

    fn delete_contact(&self, is_bb: bool, cid: &str) {
        let stack = {
            let mut inner = self.inner.borrow_mut();
            if is_bb {
                let pw = inner.master_password.clone();
                if let (Some(ref mut bb), Some(ref p)) = (inner.blackbook.as_mut(), pw) {
                    bb.contacts.retain(|c| c.id != cid);
                    let _ = save_blackbook(p, bb);
                }
                inner.selected_bb_id = None;
                inner.bb_ui.stack.clone()
            } else {
                inner.normal_book.contacts.retain(|c| c.id != cid);
                let _ = save_normal_book(&inner.normal_book);
                inner.selected_normal_id = None;
                inner.normal_ui.stack.clone()
            }
        };
        stack.set_visible_child_name("list");
        self.refresh_contact_list(is_bb);
        self.show_toast("Contact deleted");
    }

    pub fn open_contact_editor(
        &self,
        is_bb: bool,
        edit_id: Option<&str>,
        draft: Option<ParsedContactDraft>,
    ) {
        let (stack, existing_opt) = {
            let mut inner = self.inner.borrow_mut();
            let existing = edit_id.and_then(|id| {
                Self::contacts_slice(&inner, is_bb)
                    .iter()
                    .find(|c| c.id == id)
                    .cloned()
            });
            if is_bb {
                inner.editing_bb_id = edit_id.map(str::to_string);
            } else {
                inner.editing_normal_id = edit_id.map(str::to_string);
            }
            let meta = existing
                .as_ref()
                .map(|c| c.metadata.clone())
                .unwrap_or_else(|| {
                    let (iso, d, hm, dow, tod) = current_time_fields();
                    CaptureMetadata {
                        created_at_iso: iso,
                        created_date: d,
                        created_time_local: hm,
                        time_of_day: tod,
                        day_of_week: dow,
                        ..Default::default()
                    }
                });
            if is_bb {
                inner.editing_meta_bb = meta.clone();
                inner.editing_photo_b64_bb = existing.as_ref().and_then(|c| c.photo_b64.clone());
            } else {
                inner.editing_meta_normal = meta.clone();
                inner.editing_photo_normal = existing.as_ref().and_then(|c| c.photo_path.clone());
            }

            let ui = if is_bb {
                inner.bb_ui.clone()
            } else {
                inner.normal_ui.clone()
            };
            ui.ed_title_lbl.set_label(if existing.is_some() {
                "Edit Contact"
            } else if is_bb {
                "New Black Book Contact"
            } else {
                "New Contact"
            });

            if let Some(ref c) = existing {
                ui.ed_name.set_text(&c.full_name);
                ui.ed_company.set_text(&c.company);
                ui.ed_job_title.set_text(&c.job_title);
                ui.ed_phone.set_text(&c.phone);
                ui.ed_phone_alt.set_text(&c.phone_alt);
                ui.ed_email.set_text(&c.email);
                ui.ed_website.set_text(&c.website);
                ui.ed_address.set_text(&c.address);
                ui.ed_whatsapp.set_text(&c.whatsapp);
                ui.ed_wechat.set_text(&c.wechat_id);
                ui.ed_linkedin.set_text(&c.linkedin);
                ui.ed_instagram.set_text(&c.instagram);
                ui.ed_matrix_id.set_text(&c.matrix.matrix_id);
                ui.ed_matrix_fp.set_text(&c.matrix.device_fingerprint);
                ui.ed_matrix_verified.set_active(c.matrix.verified_in_person);
                ui.ed_marketing.set_active(c.marketing_opt_in);
                ui.ed_crm_tags.set_text(&c.crm_tags.join(", "));
                ui.ed_notes.buffer().set_text(&c.notes);
                ui.ed_place.set_text(&c.metadata.location_place);
                ui.ed_weather.set_text(&c.metadata.weather_summary);
                ui.ed_tod.set_text(&c.metadata.time_of_day);
                ui.ed_context.set_text(&c.metadata.meeting_context);
                let has_p = c.photo_path.is_some() || c.photo_b64.is_some();
                ui.ed_photo_lbl.set_label(if has_p {
                    "Photo: Attached"
                } else {
                    "Photo: None"
                });
            } else {
                for e in [
                    &ui.ed_name,
                    &ui.ed_company,
                    &ui.ed_job_title,
                    &ui.ed_phone,
                    &ui.ed_phone_alt,
                    &ui.ed_email,
                    &ui.ed_website,
                    &ui.ed_address,
                    &ui.ed_whatsapp,
                    &ui.ed_wechat,
                    &ui.ed_linkedin,
                    &ui.ed_instagram,
                    &ui.ed_matrix_id,
                    &ui.ed_matrix_fp,
                    &ui.ed_crm_tags,
                    &ui.ed_place,
                    &ui.ed_weather,
                    &ui.ed_context,
                ] {
                    e.set_text("");
                }
                ui.ed_tod.set_text(&meta.time_of_day);
                ui.ed_matrix_verified.set_active(false);
                ui.ed_marketing.set_active(false);
                ui.ed_notes.buffer().set_text("");
                ui.ed_photo_lbl.set_label("Photo: None");
            }
            (ui.stack, existing)
        };

        if let Some(d) = draft {
            self.apply_draft_to_editor(is_bb, &d, true);
        }
        stack.set_visible_child_name("editor");

        // Auto-capture live GPS/place/weather metadata asynchronously on new contacts
        if existing_opt.is_none()
            && std::env::var("PINECONTACTS_OFFLINE_TEST").as_deref() != Ok("1")
        {
            self.refresh_editor_context(is_bb);
        }
    }

    fn apply_draft_to_editor(
        &self,
        is_bb: bool,
        d: &ParsedContactDraft,
        overwrite_empty_only: bool,
    ) {
        let inner = self.inner.borrow();
        let ui = if is_bb { &inner.bb_ui } else { &inner.normal_ui };
        let set_if = |entry: &gtk4::Entry, val: &str| {
            if !val.trim().is_empty() && (!overwrite_empty_only || entry.text().trim().is_empty()) {
                entry.set_text(val.trim());
            }
        };
        set_if(&ui.ed_name, &d.full_name);
        set_if(&ui.ed_company, &d.company);
        set_if(&ui.ed_job_title, &d.job_title);
        set_if(&ui.ed_phone, &d.phone);
        set_if(&ui.ed_email, &d.email);
        set_if(&ui.ed_website, &d.website);
        set_if(&ui.ed_whatsapp, &d.whatsapp);
        set_if(&ui.ed_wechat, &d.wechat_id);
        set_if(&ui.ed_linkedin, &d.linkedin);
        set_if(&ui.ed_instagram, &d.instagram);
        set_if(&ui.ed_matrix_id, &d.matrix_id);
        set_if(&ui.ed_place, &d.location_place);
        set_if(&ui.ed_weather, &d.weather_summary);
        if d.marketing_opt_in {
            ui.ed_marketing.set_active(true);
        }
        if !d.notes.trim().is_empty() {
            let buf = ui.ed_notes.buffer();
            let cur = buf.text(&buf.start_iter(), &buf.end_iter(), true).to_string();
            if cur.trim().is_empty() {
                buf.set_text(d.notes.trim());
            } else if !cur.contains(d.notes.trim()) {
                buf.set_text(&format!("{}\n{}", cur.trim(), d.notes.trim()));
            }
        }
    }

    fn go_contact_back_from_editor(&self, is_bb: bool) {
        let (st, has_sel) = {
            let inner = self.inner.borrow();
            if is_bb {
                (inner.bb_ui.stack.clone(), inner.selected_bb_id.is_some() && inner.editing_bb_id.is_some())
            } else {
                (
                    inner.normal_ui.stack.clone(),
                    inner.selected_normal_id.is_some() && inner.editing_normal_id.is_some(),
                )
            }
        };
        st.set_visible_child_name(if has_sel { "detail" } else { "list" });
    }

    fn save_contact_from_editor(&self, is_bb: bool) {
        let saved_id = {
            let mut inner = self.inner.borrow_mut();
            let ui = if is_bb {
                inner.bb_ui.clone()
            } else {
                inner.normal_ui.clone()
            };
            let full_name = ui.ed_name.text().trim().to_string();
            if full_name.is_empty() {
                drop(inner);
                self.show_toast("Full Name is required");
                return;
            }
            let edit_id = if is_bb {
                inner.editing_bb_id.clone()
            } else {
                inner.editing_normal_id.clone()
            };
            let existing = edit_id.as_deref().and_then(|id| {
                Self::contacts_slice(&inner, is_bb)
                    .iter()
                    .find(|c| c.id == id)
                    .cloned()
            });
            let cid = existing
                .as_ref()
                .map(|c| c.id.clone())
                .unwrap_or_else(|| new_id("ct"));

            let mut meta = if is_bb {
                inner.editing_meta_bb.clone()
            } else {
                inner.editing_meta_normal.clone()
            };
            meta.location_place = ui.ed_place.text().trim().to_string();
            meta.weather_summary = ui.ed_weather.text().trim().to_string();
            let tod = ui.ed_tod.text().trim().to_string();
            if !tod.is_empty() {
                meta.time_of_day = tod;
            }
            let ctx = ui.ed_context.text().trim().to_string();
            meta.meeting_context = if ctx.is_empty() {
                format!(
                    "{} {} ({}) {}",
                    meta.location_place, meta.weather_summary, meta.time_of_day, meta.created_date
                )
                .trim()
                .to_string()
            } else {
                ctx
            };

            let mid = ui.ed_matrix_id.text().trim().to_string();
            let m_verified = ui.ed_matrix_verified.is_active();
            let prev_mtx = existing.as_ref().map(|c| c.matrix.clone()).unwrap_or_default();
            let matrix = crate::models::MatrixInfo {
                matrix_id: mid.clone(),
                device_fingerprint: ui.ed_matrix_fp.text().trim().to_string(),
                verified_in_person: m_verified,
                verified_at_iso: if m_verified && prev_mtx.verified_at_iso.is_empty() {
                    now_iso_string()
                } else {
                    prev_mtx.verified_at_iso
                },
                verified_gps: prev_mtx.verified_gps,
                sas_code: if mid.is_empty() {
                    String::new()
                } else if !prev_mtx.sas_code.is_empty() {
                    prev_mtx.sas_code
                } else {
                    compute_sas_code("LocalDevice", &mid, &today_date_string())
                },
            };

            let opt_in = ui.ed_marketing.is_active();
            let prev_consent = existing.as_ref().and_then(|c| c.marketing_consent_date.clone());
            let buf = ui.ed_notes.buffer();
            let notes = buf.text(&buf.start_iter(), &buf.end_iter(), true).trim().to_string();
            let tags: Vec<String> = ui
                .ed_crm_tags
                .text()
                .split(',')
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
                .collect();

            let photo_path = if is_bb {
                None
            } else {
                inner.editing_photo_normal.clone()
            };
            let photo_b64 = if is_bb {
                inner.editing_photo_b64_bb.clone()
            } else {
                None
            };

            let contact = Contact {
                id: cid.clone(),
                full_name,
                company: ui.ed_company.text().trim().to_string(),
                job_title: ui.ed_job_title.text().trim().to_string(),
                phone: ui.ed_phone.text().trim().to_string(),
                phone_alt: ui.ed_phone_alt.text().trim().to_string(),
                email: ui.ed_email.text().trim().to_string(),
                website: ui.ed_website.text().trim().to_string(),
                address: ui.ed_address.text().trim().to_string(),
                photo_path,
                photo_b64,
                notes,
                whatsapp: ui.ed_whatsapp.text().trim().to_string(),
                wechat_id: ui.ed_wechat.text().trim().to_string(),
                linkedin: ui.ed_linkedin.text().trim().to_string(),
                instagram: ui.ed_instagram.text().trim().to_string(),
                matrix,
                marketing_opt_in: opt_in,
                marketing_consent_date: if opt_in {
                    prev_consent.or_else(|| Some(today_date_string()))
                } else {
                    None
                },
                crm_tags: tags,
                metadata: meta,
                updated_at_iso: now_iso_string(),
            };

            if is_bb {
                let pw = inner.master_password.clone();
                if let (Some(ref mut bb), Some(ref p)) = (inner.blackbook.as_mut(), pw) {
                    if let Some(pos) = bb.contacts.iter().position(|x| x.id == cid) {
                        bb.contacts[pos] = contact;
                    } else {
                        bb.contacts.push(contact);
                    }
                    if let Err(e) = save_blackbook(p, bb) {
                        drop(inner);
                        self.show_toast(&e);
                        return;
                    }
                    inner.selected_bb_id = Some(cid.clone());
                    inner.editing_bb_id = None;
                }
            } else {
                if let Some(pos) = inner
                    .normal_book
                    .contacts
                    .iter()
                    .position(|x| x.id == cid)
                {
                    inner.normal_book.contacts[pos] = contact;
                } else {
                    inner.normal_book.contacts.push(contact);
                }
                let _ = save_normal_book(&inner.normal_book);
                inner.selected_normal_id = Some(cid.clone());
                inner.editing_normal_id = None;
            }
            cid
        };

        self.refresh_contact_list(is_bb);
        self.open_contact_detail(is_bb, &saved_id);
        self.show_toast("Contact saved");
    }

    fn refresh_editor_context(&self, is_bb: bool) {
        let s = self.clone();
        glib::spawn_future_local(async move {
            let meta = gio::spawn_blocking(capture_full_metadata)
                .await
                .unwrap_or_default();
            if s.inner.borrow().cleaned_up {
                return;
            }
            {
                let mut inner = s.inner.borrow_mut();
                let ui = if is_bb {
                    inner.editing_meta_bb = meta.clone();
                    inner.bb_ui.clone()
                } else {
                    inner.editing_meta_normal = meta.clone();
                    inner.normal_ui.clone()
                };
                if ui.ed_place.text().trim().is_empty() && !meta.location_place.is_empty() {
                    ui.ed_place.set_text(&meta.location_place);
                }
                if ui.ed_weather.text().trim().is_empty() && !meta.weather_summary.is_empty() {
                    ui.ed_weather.set_text(&meta.weather_summary);
                }
                if ui.ed_tod.text().trim().is_empty() && !meta.time_of_day.is_empty() {
                    ui.ed_tod.set_text(&meta.time_of_day);
                }
                if ui.ed_context.text().trim().is_empty() && !meta.meeting_context.is_empty() {
                    ui.ed_context.set_text(&meta.meeting_context);
                }
            }
            if meta.gps.is_some() {
                s.show_toast("Captured GPS, location & weather context");
            }
        });
    }

    fn run_editor_autofill(&self, is_bb: bool) {
        let (name, comp) = {
            let inner = self.inner.borrow();
            let ui = if is_bb { &inner.bb_ui } else { &inner.normal_ui };
            (ui.ed_name.text().to_string(), ui.ed_company.text().to_string())
        };
        if name.trim().len() < 2 {
            self.show_toast("Enter person's name first");
            return;
        }
        self.show_toast("Searching public profiles…");
        let s = self.clone();
        glib::spawn_future_local(async move {
            let res = gio::spawn_blocking(move || autofill_public_profile(&name, &comp))
                .await
                .unwrap_or_else(|_| Err("Auto-fill failed".to_string()));
            if s.inner.borrow().cleaned_up {
                return;
            }
            match res {
                Ok(fill) => {
                    let draft = ParsedContactDraft {
                        company: fill.company,
                        job_title: fill.job_title,
                        website: fill.website,
                        linkedin: fill.linkedin,
                        instagram: fill.instagram,
                        notes: fill.notes_summary,
                        ..Default::default()
                    };
                    s.apply_draft_to_editor(is_bb, &draft, true);
                    s.show_toast(&format!("Auto-filled public info ({})", fill.source_note));
                }
                Err(e) => s.show_toast(&e),
            }
        });
    }

    fn capture_photo_into_editor(&self, is_bb: bool) {
        self.show_toast("Capturing photo from rear camera…");
        let tmp_path = std::env::temp_dir().join(format!("pc_photo_{}.jpg", new_id("p")));
        let p_clone = tmp_path.clone();
        let s = self.clone();
        glib::spawn_future_local(async move {
            let res = gio::spawn_blocking(move || capture_camera_photo(&p_clone))
                .await
                .unwrap_or_else(|_| Err("Camera failed".to_string()));
            if s.inner.borrow().cleaned_up {
                return;
            }
            match res {
                Ok(()) => {
                    s.attach_photo_file(is_bb, &tmp_path);
                    let _ = fs::remove_file(&tmp_path);
                }
                Err(e) => s.show_toast(&e),
            }
        });
    }

    fn pick_photo_into_editor(&self, is_bb: bool) {
        let win = self.inner.borrow().window.clone();
        let dlg = gtk4::FileDialog::builder().title("Choose Contact Photo").build();
        let s = self.clone();
        dlg.open(Some(&win), gio::Cancellable::NONE, move |res| {
            if let Ok(file) = res {
                if let Some(p) = file.path() {
                    s.attach_photo_file(is_bb, &p);
                }
            }
        });
    }

    fn attach_photo_file(&self, is_bb: bool, src_path: &PathBuf) {
        let Ok(bytes) = fs::read(src_path) else {
            self.show_toast("Failed to read photo");
            return;
        };
        let mut inner = self.inner.borrow_mut();
        if is_bb {
            inner.editing_photo_b64_bb = Some(base64_encode(&bytes));
            inner.bb_ui.ed_photo_lbl.set_label("Photo: Encrypted in Vault");
        } else {
            let _ = fs::create_dir_all(photos_dir());
            let dst = photos_dir().join(format!("{}.jpg", new_id("ph")));
            if fs::write(&dst, &bytes).is_ok() {
                inner.editing_photo_normal = Some(dst.display().to_string());
                inner.normal_ui.ed_photo_lbl.set_label(&format!("Photo: {}", dst.display()));
            }
        }
        drop(inner);
        self.show_toast("Photo attached");
    }

    fn scan_card_flow(&self, is_bb: bool, open_new_editor: bool) {
        self.show_toast("Scanning business card (rear camera + Tesseract OCR)…");
        let tmp_img = std::env::temp_dir().join(format!("pc_card_{}.jpg", new_id("c")));
        let img_clone = tmp_img.clone();
        let s = self.clone();
        glib::spawn_future_local(async move {
            let res = gio::spawn_blocking(move || {
                capture_camera_photo(&img_clone)?;
                scan_business_card_image(&img_clone)
            })
            .await
            .unwrap_or_else(|_| Err("Scan failed".to_string()));
            let _ = fs::remove_file(&tmp_img);
            if s.inner.borrow().cleaned_up {
                return;
            }
            match res {
                Ok(draft) => {
                    let src = draft.source_label.clone();
                    if open_new_editor {
                        s.open_contact_editor(is_bb, None, Some(draft));
                    } else {
                        s.apply_draft_to_editor(is_bb, &draft, true);
                    }
                    s.show_toast(&format!("Scanned business card ({src})"));
                }
                Err(e) => {
                    // Fallback: let user pick a card image file if camera isn't present
                    let win = s.inner.borrow().window.clone();
                    let dlg = gtk4::FileDialog::builder()
                        .title("Camera Unavailable — Select Business Card Image")
                        .build();
                    let s2 = s.clone();
                    dlg.open(Some(&win), gio::Cancellable::NONE, move |fres| {
                        if let Ok(file) = fres {
                            if let Some(p) = file.path() {
                                let s3 = s2.clone();
                                glib::spawn_future_local(async move {
                                    let r2 = gio::spawn_blocking(move || scan_business_card_image(&p))
                                        .await
                                        .unwrap_or_else(|_| Err("OCR failed".to_string()));
                                    match r2 {
                                        Ok(d) => {
                                            if open_new_editor {
                                                s3.open_contact_editor(is_bb, None, Some(d));
                                            } else {
                                                s3.apply_draft_to_editor(is_bb, &d, true);
                                            }
                                            s3.show_toast("Scanned card image");
                                        }
                                        Err(e2) => s3.show_toast(&e2),
                                    }
                                });
                            }
                        } else {
                            s2.show_toast(&e);
                        }
                    });
                }
            }
        });
    }

    fn toggle_voice_capture(&self, is_bb: bool) {
        let (was_rec, rec_arc, btn_norm, btn_bb) = {
            let inner = self.inner.borrow();
            let r = inner.voice_rec.lock().map(|g| g.is_recording()).unwrap_or(false);
            (
                r,
                inner.voice_rec.clone(),
                inner.voice_btn_normal.clone(),
                inner.voice_btn_bb.clone(),
            )
        };
        if !was_rec {
            let started = rec_arc
                .lock()
                .map(|mut g| g.start())
                .unwrap_or_else(|_| Err("Recorder lock error".to_string()));
            match started {
                Ok(_) => {
                    btn_norm.set_label("Stop Rec");
                    btn_bb.set_label("Stop Rec");
                    self.show_toast("Recording voice contact note… tap Stop Rec when done");
                }
                Err(e) => self.show_toast(&e),
            }
        } else {
            btn_norm.set_label("Voice");
            btn_bb.set_label("Voice");
            let wav_opt = rec_arc.lock().ok().and_then(|mut g| g.stop());
            let Some(wav) = wav_opt else {
                self.show_toast("No audio captured");
                return;
            };
            self.show_toast("Processing voice recording…");
            let s = self.clone();
            glib::spawn_future_local(async move {
                let draft = gio::spawn_blocking(move || transcribe_voice_file(&wav))
                    .await
                    .unwrap_or_default();
                if s.inner.borrow().cleaned_up {
                    return;
                }
                let src = draft.source_label.clone();
                s.open_contact_editor(is_bb, None, Some(draft));
                s.show_toast(&src);
            });
        }
    }

    // ==================== PASSWORD MANAGER ====================

    pub fn refresh_password_list(&self) {
        let (lb, q, cat_idx, entries) = {
            let inner = self.inner.borrow();
            let list = inner
                .passwords
                .as_ref()
                .map(|v| v.entries.clone())
                .unwrap_or_default();
            (
                inner.pw_listbox.clone(),
                inner.pw_search.text().trim().to_ascii_lowercase(),
                inner.pw_cat_dd.selected(),
                list,
            )
        };

        while let Some(c) = lb.first_child() {
            lb.remove(&c);
        }

        let mut shown = 0usize;
        for e in entries {
            if cat_idx > 0 && e.category.to_index() + 1 != cat_idx {
                continue;
            }
            if !q.is_empty() {
                let hay = format!(
                    "{} {} {} {}",
                    e.title, e.username, e.url, e.notes
                )
                .to_ascii_lowercase();
                if !hay.contains(&q) {
                    continue;
                }
            }
            shown += 1;
            let star = if e.favorite { "★ " } else { "" };
            let row = adw::ActionRow::builder()
                .use_markup(false)
                .title(glib::markup_escape_text(&format!("{star}{}", e.title)))
                .subtitle(glib::markup_escape_text(e.category.label()))
                .activatable(true)
                .build();
            row.add_suffix(&gtk4::Image::from_icon_name("go-next-symbolic"));
            let pid = e.id.clone();
            let s = self.clone();
            row.connect_activated(move |_| {
                s.open_password_detail(&pid);
            });
            lb.append(&row);
        }

        if shown == 0 {
            let empty = adw::ActionRow::builder()
                .use_markup(false)
                .title("No vault entries")
                .subtitle("Tap + Add to save an encrypted login, SSH key, Wi-Fi or card")
                .build();
            lb.append(&empty);
        }
    }

    fn open_password_detail(&self, id: &str) {
        let stack = {
            let mut inner = self.inner.borrow_mut();
            inner.selected_pw_id = Some(id.to_string());
            inner.pw_reveal_secret = false;
            inner.pw_stack.clone()
        };
        self.refresh_password_detail();
        stack.set_visible_child_name("detail");
    }

    fn refresh_password_detail(&self) {
        let (box_d, entry_opt, reveal) = {
            let inner = self.inner.borrow();
            let found = inner.selected_pw_id.as_deref().and_then(|id| {
                inner
                    .passwords
                    .as_ref()
                    .and_then(|v| v.entries.iter().find(|e| e.id == id).cloned())
            });
            (inner.pw_detail_box.clone(), found, inner.pw_reveal_secret)
        };

        while let Some(c) = box_d.first_child() {
            box_d.remove(&c);
        }
        let Some(e) = entry_opt else {
            return;
        };

        let top = gtk4::Box::new(gtk4::Orientation::Horizontal, 4);
        let back = gtk4::Button::with_label("Back");
        back.add_css_class("pc-btn");
        let sb = self.clone();
        back.connect_clicked(move |_| {
            sb.inner.borrow().pw_stack.set_visible_child_name("list");
        });
        let edit = gtk4::Button::with_label("Edit");
        edit.add_css_class("pc-btn");
        edit.add_css_class("suggested-action");
        let eid = e.id.clone();
        let se = self.clone();
        edit.connect_clicked(move |_| {
            se.open_password_editor(Some(&eid));
        });
        let del = gtk4::Button::with_label("Del");
        del.add_css_class("pc-btn");
        del.add_css_class("destructive-action");
        let did = e.id.clone();
        let sd = self.clone();
        del.connect_clicked(move |_| {
            sd.delete_password(&did);
        });
        let sp = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
        sp.set_hexpand(true);
        top.append(&back);
        top.append(&sp);
        top.append(&edit);
        top.append(&del);
        box_d.append(&top);

        let hdr = gtk4::Box::new(gtk4::Orientation::Vertical, 4);
        hdr.add_css_class("pc-card");
        let tl = gtk4::Label::new(Some(&e.title));
        tl.set_xalign(0.0);
        tl.set_wrap(true);
        tl.set_wrap_mode(pango::WrapMode::WordChar);
        tl.add_css_class("title-3");
        let cat_lbl = gtk4::Label::new(Some(&format!(
            "{}{}",
            e.category.label(),
            if e.favorite { " · ★ Favorite" } else { "" }
        )));
        cat_lbl.set_xalign(0.0);
        cat_lbl.add_css_class("pc-meta");
        hdr.append(&tl);
        hdr.append(&cat_lbl);
        box_d.append(&hdr);

        if !e.username.is_empty() {
            let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
            row.add_css_class("pc-card");
            let ul = gtk4::Label::new(Some(&format!("User: {}", e.username)));
            ul.set_hexpand(true);
            ul.set_xalign(0.0);
            ul.set_wrap(true);
            ul.set_wrap_mode(pango::WrapMode::WordChar);
            let cp = gtk4::Button::with_label("Copy");
            cp.add_css_class("pc-btn");
            let uval = e.username.clone();
            let su = self.clone();
            cp.connect_clicked(move |_| {
                su.copy_text(&uval, "Username", false);
            });
            row.append(&ul);
            row.append(&cp);
            box_d.append(&row);
        }

        // Password card with Reveal & Auto-Clearing Copy
        let pw_card = gtk4::Box::new(gtk4::Orientation::Vertical, 6);
        pw_card.add_css_class("pc-card");
        let pw_txt = if reveal {
            e.password.clone()
        } else {
            "••••••••••••••••".to_string()
        };
        let p_lbl = gtk4::Label::new(Some(&pw_txt));
        p_lbl.set_xalign(0.0);
        p_lbl.set_wrap(true);
        p_lbl.set_wrap_mode(pango::WrapMode::Char);
        p_lbl.add_css_class("pc-mono");
        pw_card.append(&p_lbl);

        let p_acts = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
        p_acts.set_homogeneous(true);
        let rev_btn = gtk4::Button::with_label(if reveal { "Hide" } else { "Reveal" });
        rev_btn.add_css_class("pc-btn");
        let sr = self.clone();
        rev_btn.connect_clicked(move |_| {
            {
                let mut inner = sr.inner.borrow_mut();
                inner.pw_reveal_secret = !inner.pw_reveal_secret;
            }
            sr.refresh_password_detail();
        });
        let cp_pw = gtk4::Button::with_label("Copy (30s wipe)");
        cp_pw.add_css_class("pc-btn");
        cp_pw.add_css_class("suggested-action");
        let pval = e.password.clone();
        let scp = self.clone();
        cp_pw.connect_clicked(move |_| {
            scp.copy_text(&pval, "Password", true);
        });
        p_acts.append(&rev_btn);
        p_acts.append(&cp_pw);
        pw_card.append(&p_acts);
        box_d.append(&pw_card);

        // Live TOTP 2FA card
        if !e.totp_secret.trim().is_empty() {
            let unix = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_secs())
                .unwrap_or(0);
            if let Some((code, rem)) = generate_totp(&e.totp_secret, unix) {
                let tcard = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
                tcard.add_css_class("pc-card");
                let tc_left = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
                tc_left.set_hexpand(true);
                let th = gtk4::Label::new(Some(&format!("2FA TOTP · {rem}s")));
                th.set_xalign(0.0);
                th.add_css_class("pc-meta");
                let code_lbl = gtk4::Label::new(Some(&code));
                code_lbl.set_xalign(0.0);
                code_lbl.add_css_class("pc-totp");
                tc_left.append(&th);
                tc_left.append(&code_lbl);
                let tcp = gtk4::Button::with_label("Copy");
                tcp.add_css_class("pc-btn");
                tcp.set_valign(gtk4::Align::Center);
                let st = self.clone();
                tcp.connect_clicked(move |_| {
                    st.copy_text(&code, "TOTP code", true);
                });
                tcard.append(&tc_left);
                tcard.append(&tcp);
                box_d.append(&tcard);
            }
        }

        if !e.url.is_empty() {
            let uc = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
            uc.add_css_class("pc-card");
            let ul = gtk4::Label::new(Some(&format!("URL: {}", e.url)));
            ul.set_hexpand(true);
            ul.set_xalign(0.0);
            ul.set_wrap(true);
            ul.set_wrap_mode(pango::WrapMode::WordChar);
            uc.append(&ul);
            box_d.append(&uc);
        }

        if !e.notes.is_empty() {
            let nc = gtk4::Box::new(gtk4::Orientation::Vertical, 4);
            nc.add_css_class("pc-card");
            let nl = gtk4::Label::new(Some(&e.notes));
            nl.set_xalign(0.0);
            nl.set_wrap(true);
            nl.set_wrap_mode(pango::WrapMode::WordChar);
            nc.append(&nl);
            box_d.append(&nc);
        }
    }

    pub fn open_password_editor(&self, edit_id: Option<&str>) {
        let stack = {
            let mut inner = self.inner.borrow_mut();
            let existing = edit_id.and_then(|id| {
                inner
                    .passwords
                    .as_ref()
                    .and_then(|v| v.entries.iter().find(|e| e.id == id).cloned())
            });
            inner.editing_pw_id = edit_id.map(str::to_string);
            if let Some(ref e) = existing {
                inner.pw_ed_title.set_text(&e.title);
                inner.pw_ed_cat.set_selected(e.category.to_index());
                inner.pw_ed_user.set_text(&e.username);
                inner.pw_ed_pass.set_text(&e.password);
                inner.pw_ed_url.set_text(&e.url);
                inner.pw_ed_totp.set_text(&e.totp_secret);
                inner.pw_ed_fav.set_active(e.favorite);
                inner.pw_ed_notes.buffer().set_text(&e.notes);
            } else {
                inner.pw_ed_title.set_text("");
                inner.pw_ed_cat.set_selected(0);
                inner.pw_ed_user.set_text("");
                inner.pw_ed_pass.set_text("");
                inner.pw_ed_url.set_text("");
                inner.pw_ed_totp.set_text("");
                inner.pw_ed_fav.set_active(false);
                inner.pw_ed_notes.buffer().set_text("");
            }
            inner.pw_stack.clone()
        };
        stack.set_visible_child_name("editor");
    }

    fn save_password_from_editor(&self) {
        let saved_id = {
            let mut inner = self.inner.borrow_mut();
            let title = inner.pw_ed_title.text().trim().to_string();
            if title.is_empty() {
                drop(inner);
                self.show_toast("Title is required");
                return;
            }
            let Some(pw_master) = inner.master_password.clone() else {
                drop(inner);
                self.show_toast("Unlock vault first");
                return;
            };
            let eid = inner
                .editing_pw_id
                .clone()
                .unwrap_or_else(|| new_id("pw"));
            let buf = inner.pw_ed_notes.buffer();
            let notes = buf.text(&buf.start_iter(), &buf.end_iter(), true).trim().to_string();
            let now = now_iso_string();
            let entry = PasswordEntry {
                id: eid.clone(),
                title,
                category: PasswordCategory::from_index(inner.pw_ed_cat.selected()),
                username: inner.pw_ed_user.text().trim().to_string(),
                password: inner.pw_ed_pass.text().to_string(),
                url: inner.pw_ed_url.text().trim().to_string(),
                totp_secret: inner.pw_ed_totp.text().trim().to_string(),
                notes,
                favorite: inner.pw_ed_fav.is_active(),
                created_at_iso: now.clone(),
                updated_at_iso: now,
            };
            if let Some(ref mut vault) = inner.passwords {
                if let Some(pos) = vault.entries.iter().position(|x| x.id == eid) {
                    vault.entries[pos] = entry;
                } else {
                    vault.entries.push(entry);
                }
                if let Err(e) = save_passwords(&pw_master, vault) {
                    drop(inner);
                    self.show_toast(&e);
                    return;
                }
            }
            inner.selected_pw_id = Some(eid.clone());
            inner.editing_pw_id = None;
            eid
        };
        self.refresh_password_list();
        self.open_password_detail(&saved_id);
        self.show_toast("Password saved & encrypted");
    }

    fn delete_password(&self, id: &str) {
        let stack = {
            let mut inner = self.inner.borrow_mut();
            let mpw = inner.master_password.clone();
            if let (Some(ref mut v), Some(ref p)) = (inner.passwords.as_mut(), mpw) {
                v.entries.retain(|e| e.id != id);
                let _ = save_passwords(p, v);
            }
            inner.selected_pw_id = None;
            inner.pw_stack.clone()
        };
        stack.set_visible_child_name("list");
        self.refresh_password_list();
        self.show_toast("Vault entry deleted");
    }

    fn copy_text(&self, text: &str, label: &str, auto_clear: bool) {
        if let Some(disp) = gdk::Display::default() {
            let cb = disp.clipboard();
            cb.set_text(text);
            if auto_clear {
                let secret_copy = text.to_string();
                glib::timeout_add_local_once(Duration::from_secs(30), move || {
                    let cb2 = cb.clone();
                    cb.read_text_async(gio::Cancellable::NONE, move |res| {
                        if let Ok(Some(cur)) = res {
                            if cur == secret_copy {
                                cb2.set_text("");
                            }
                        }
                    });
                });
            }
        }
        self.show_toast(&if auto_clear {
            format!("{label} copied (auto-clears in 30s)")
        } else {
            format!("{label} copied")
        });
    }

    pub fn show_toast(&self, msg: &str) {
        let toast = adw::Toast::new(msg);
        self.inner.borrow().toast_overlay.add_toast(toast);
    }

    /// Headless Phoc smoke test verifying Contacts UI, AI natural search, Black Book & Password AEAD
    /// encryption/lock/unlock, TOTP, SD card backup, and <= 360px portrait layout across all screens.
    pub fn start_smoke_test(&self, app: &adw::Application) {
        let (win, view_stack, norm_stack, bb_out, bb_stack, pw_out, pw_stack) = {
            let inner = self.inner.borrow();
            (
                inner.window.clone(),
                inner.view_stack.clone(),
                inner.normal_ui.stack.clone(),
                inner.bb_outer_stack.clone(),
                inner.bb_ui.stack.clone(),
                inner.pw_outer_stack.clone(),
                inner.pw_ui_stack_name_or_pw(),
            )
        };
        let mut max_w = 0;

        // 1. Add Normal contact met at Hilton on a stormy night + verify AI search
        self.open_contact_editor(false, None, None);
        {
            let inner = self.inner.borrow();
            inner.normal_ui.ed_name.set_text("Victor Sterling");
            inner.normal_ui.ed_company.set_text("Orbital Dynamics");
            inner.normal_ui.ed_phone.set_text("+44 7700 900123");
            inner.normal_ui.ed_whatsapp.set_text("+44 7700 900123");
            inner.normal_ui.ed_wechat.set_text("vsterling_orb");
            inner.normal_ui.ed_linkedin.set_text("https://linkedin.com/in/vsterling");
            inner.normal_ui.ed_instagram.set_text("@vsterling");
            inner.normal_ui.ed_matrix_id.set_text("@victor:matrix.org");
            inner.normal_ui.ed_marketing.set_active(true);
            inner.normal_ui.ed_place.set_text("Hilton London Metropole");
            inner.normal_ui.ed_weather.set_text("Stormy (Thunderstorm), 11°C");
            inner.normal_ui.ed_tod.set_text("night");
        }
        view_stack.set_visible_child_name("contacts");
        norm_stack.set_visible_child_name("editor");
        let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        max_w = max_w.max(mw);
        assert!(mw <= 360, "Contacts editor width {mw} > 360px");

        self.save_contact_from_editor(false);
        assert_eq!(norm_stack.visible_child_name().as_deref(), Some("detail"));
        let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        max_w = max_w.max(mw);
        assert!(mw <= 360, "Contacts detail width {mw} > 360px");

        // Verify AI natural language query on search bar
        norm_stack.set_visible_child_name("list");
        self.inner
            .borrow()
            .normal_ui
            .search_entry
            .set_text("I want to contact the guy I met at Hilton on that stormy night");
        let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        max_w = max_w.max(mw);
        assert!(mw <= 360, "Contacts list width {mw} > 360px");
        {
            let inner = self.inner.borrow();
            let hits = search_contacts_natural(
                &inner.normal_book.contacts,
                "I want to contact the guy I met at Hilton on that stormy night",
            );
            assert_eq!(hits.len(), 1);
            assert_eq!(inner.normal_book.contacts[hits[0].0].full_name, "Victor Sterling");
        }

        // 2. Measure locked vaults, create vaults, add Black Book & Password entries
        for tab in ["blackbook", "passwords"] {
            view_stack.set_visible_child_name(tab);
            let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
            max_w = max_w.max(mw);
            assert!(mw <= 360, "Locked '{tab}' width {mw} > 360px");
        }

        self.try_unlock_vaults("SmokeVault#2026", "SmokeVault#2026");
        assert_eq!(bb_out.visible_child_name().as_deref(), Some("unlocked"));
        assert_eq!(pw_out.visible_child_name().as_deref(), Some("unlocked"));

        self.open_contact_editor(true, None, None);
        self.inner.borrow().bb_ui.ed_name.set_text("Shadow Agent X");
        self.save_contact_from_editor(true);
        view_stack.set_visible_child_name("blackbook");
        bb_stack.set_visible_child_name("detail");
        let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        max_w = max_w.max(mw);
        assert!(mw <= 360, "Black Book detail width {mw} > 360px");

        self.open_password_editor(None);
        {
            let inner = self.inner.borrow();
            inner.pw_ed_title.set_text("Matrix Homeserver");
            inner.pw_ed_user.set_text("mobian");
            inner.pw_ed_pass.set_text(&generate_password(20, true, true, true, true));
            inner.pw_ed_totp.set_text("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ");
        }
        view_stack.set_visible_child_name("passwords");
        pw_stack.set_visible_child_name("editor");
        let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        max_w = max_w.max(mw);
        assert!(mw <= 360, "Password editor width {mw} > 360px");
        self.save_password_from_editor();
        pw_stack.set_visible_child_name("detail");
        let (mw, _, _, _) = win.measure(gtk4::Orientation::Horizontal, -1);
        max_w = max_w.max(mw);
        assert!(mw <= 360, "Password detail width {mw} > 360px");

        // 3. Verify Lock + Wrong Password rejection + Correct Unlock + SD Daily Backup
        self.lock_all_vaults();
        assert_eq!(bb_out.visible_child_name().as_deref(), Some("locked"));
        self.try_unlock_vaults("WrongPass", "");
        assert_eq!(bb_out.visible_child_name().as_deref(), Some("locked"));
        self.try_unlock_vaults("SmokeVault#2026", "");
        assert_eq!(bb_out.visible_child_name().as_deref(), Some("unlocked"));

        let sd_msg = run_daily_sd_backup(true).expect("SD backup smoke");
        assert!(sd_msg.contains("Backed up 3 files"));

        println!(
            "PINECONTACTS_RUST_SMOKE_OK ai_search=ok blackbook=ok passwords=ok sd_backup=ok max_min_w={max_w}"
        );
        self.inner.borrow_mut().cleaned_up = true;
        win.close();
        app.quit();
    }
}

impl PineContactsInner {
    fn pw_ui_stack_name_or_pw(&self) -> gtk4::Stack {
        self.pw_stack.clone()
    }
}

fn load_contact_picture_widget(c: &Contact) -> Option<gtk4::Image> {
    let pb = if let Some(ref b64) = c.photo_b64 {
        let bytes = base64_decode(b64)?;
        let loader = gdk_pixbuf::PixbufLoader::new();
        loader.write(&bytes).ok()?;
        loader.close().ok()?;
        loader.pixbuf()?
    } else if let Some(ref p) = c.photo_path {
        gdk_pixbuf::Pixbuf::from_file_at_scale(p, 56, 56, true).ok()?
    } else {
        return None;
    };
    let scaled = pb
        .scale_simple(56, 56, gdk_pixbuf::InterpType::Bilinear)
        .unwrap_or(pb);
    let tex = gdk::Texture::for_pixbuf(&scaled);
    let img = gtk4::Image::from_paintable(Some(&tex));
    img.set_pixel_size(56);
    Some(img)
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
