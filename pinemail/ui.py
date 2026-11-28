"""GTK4 + Libadwaita UI for PineMail."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from .config import (
    PRESET_NAMES,
    PROVIDER_PRESETS,
    MailAccount,
    load_accounts,
    save_accounts,
)
from .db import MailDatabase
from .mail_client import MailClient

APP_ID = "org.pinephone.PineMail"


class PineMailWindow(Adw.ApplicationWindow):
    """Main PineMail mobile-first email window."""

    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="PineMail")
        self.set_default_size(360, 680)

        self.db = MailDatabase()
        self.accounts, self.active_account_id = load_accounts()
        self.current_folder = "INBOX"
        self.search_query = ""
        self.selected_uid: Optional[int] = None
        self.editing_account_id: Optional[str] = None
        self.compose_attachments: List[Path] = []
        self.reply_in_reply_to = ""
        self.reply_references = ""
        self._busy = False
        self._preset_updating = False

        self._install_actions()
        self._build_ui()

        if not self.accounts:
            self._reset_setup_form(None)
            self.stack.set_visible_child_name("setup")
        else:
            self._load_cached_view()
            self.stack.set_visible_child_name("list")
            GLib.idle_add(self._trigger_sync, True)

    def _install_actions(self) -> None:
        act_folder = Gio.SimpleAction.new("select-folder", GLib.VariantType.new("s"))
        act_folder.connect("activate", lambda _a, param: self._switch_folder(param.get_string()))
        self.add_action(act_folder)

        act_acct = Gio.SimpleAction.new("switch-account", GLib.VariantType.new("s"))
        act_acct.connect("activate", lambda _a, param: self._switch_account(param.get_string()))
        self.add_action(act_acct)

        act_add_acct = Gio.SimpleAction.new("add-account", None)
        act_add_acct.connect("activate", lambda *_: self._open_setup(None))
        self.add_action(act_add_acct)

        act_edit_acct = Gio.SimpleAction.new("edit-account", None)
        act_edit_acct.connect("activate", lambda *_: self._open_setup(self.active_account()))
        self.add_action(act_edit_acct)

        act_sync = Gio.SimpleAction.new("sync-now", None)
        act_sync.connect("activate", lambda *_: self._trigger_sync(True))
        self.add_action(act_sync)

    def active_account(self) -> Optional[MailAccount]:
        for acct in self.accounts:
            if acct.id == self.active_account_id:
                return acct
        return self.accounts[0] if self.accounts else None

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.toast_overlay.set_child(self.stack)

        self.stack.add_named(self._build_setup_page(), "setup")
        self.stack.add_named(self._build_list_page(), "list")
        self.stack.add_named(self._build_reader_page(), "reader")
        self.stack.add_named(self._build_compose_page(), "compose")

    # ── Setup Page ──────────────────────────────────────────────────────

    def _build_setup_page(self) -> Gtk.Widget:
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.setup_cancel_btn = Gtk.Button(label="Cancel")
        self.setup_cancel_btn.connect("clicked", self._on_setup_cancel)
        header.pack_start(self.setup_cancel_btn)

        self.setup_title = Adw.WindowTitle(title="Add Email Account", subtitle="IMAP + SMTP")
        header.set_title_widget(self.setup_title)
        view.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(480)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12)
        box.set_margin_bottom(24)
        box.set_margin_start(12)
        box.set_margin_end(12)

        grp_acct = Adw.PreferencesGroup(title="Account")
        self.preset_row = Adw.ComboRow(title="Provider Preset")
        self.preset_row.set_model(Gtk.StringList.new(PRESET_NAMES))
        self.preset_row.connect("notify::selected", self._on_preset_changed)
        grp_acct.add(self.preset_row)

        self.entry_name = Adw.EntryRow(title="Display Name")
        self.entry_email = Adw.EntryRow(title="Email Address")
        self.entry_email.connect("changed", self._on_email_changed)
        self.entry_user = Adw.EntryRow(title="Username")
        self.entry_pass = Adw.PasswordEntryRow(title="Password / App Password")
        grp_acct.add(self.entry_name)
        grp_acct.add(self.entry_email)
        grp_acct.add(self.entry_user)
        grp_acct.add(self.entry_pass)
        box.append(grp_acct)

        grp_imap = Adw.PreferencesGroup(title="Incoming Mail (IMAP)")
        self.entry_imap_host = Adw.EntryRow(title="IMAP Server")
        self.entry_imap_port = Adw.EntryRow(title="IMAP Port")
        self.combo_imap_sec = Adw.ComboRow(title="IMAP Security")
        self.combo_imap_sec.set_model(Gtk.StringList.new(["SSL/TLS (993)", "STARTTLS (143)"]))
        grp_imap.add(self.entry_imap_host)
        grp_imap.add(self.entry_imap_port)
        grp_imap.add(self.combo_imap_sec)
        box.append(grp_imap)

        grp_smtp = Adw.PreferencesGroup(title="Outgoing Mail (SMTP)")
        self.entry_smtp_host = Adw.EntryRow(title="SMTP Server")
        self.entry_smtp_port = Adw.EntryRow(title="SMTP Port")
        self.combo_smtp_sec = Adw.ComboRow(title="SMTP Security")
        self.combo_smtp_sec.set_model(Gtk.StringList.new(["STARTTLS (587)", "SSL/TLS (465)"]))
        grp_smtp.add(self.entry_smtp_host)
        grp_smtp.add(self.entry_smtp_port)
        grp_smtp.add(self.combo_smtp_sec)
        box.append(grp_smtp)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_box.set_margin_top(6)

        self.setup_spinner = Gtk.Spinner()
        self.setup_spinner.set_visible(False)
        btn_box.append(self.setup_spinner)

        self.btn_test_save = Gtk.Button(label="Test & Save Account")
        self.btn_test_save.add_css_class("suggested-action")
        self.btn_test_save.add_css_class("pill")
        self.btn_test_save.set_hexpand(True)
        self.btn_test_save.connect("clicked", self._on_save_account_clicked)
        btn_box.append(self.btn_test_save)
        box.append(btn_box)

        self.btn_delete_acct = Gtk.Button(label="Remove This Account")
        self.btn_delete_acct.add_css_class("destructive-action")
        self.btn_delete_acct.set_visible(False)
        self.btn_delete_acct.connect("clicked", self._on_delete_account_clicked)
        box.append(self.btn_delete_acct)

        clamp.set_child(box)
        scroll.set_child(clamp)
        view.set_content(scroll)
        return view

    def _on_preset_changed(self, combo: Adw.ComboRow, _pspec: object) -> None:
        if self._preset_updating:
            return
        idx = combo.get_selected()
        if idx == Gtk.INVALID_LIST_POSITION or idx >= len(PRESET_NAMES):
            return
        preset_name = PRESET_NAMES[idx]
        cfg = PROVIDER_PRESETS[preset_name]
        if cfg["imap_host"]:
            self.entry_imap_host.set_text(str(cfg["imap_host"]))
        self.entry_imap_port.set_text(str(cfg["imap_port"]))
        self.combo_imap_sec.set_selected(0 if cfg["imap_security"] == "ssl" else 1)
        if cfg["smtp_host"]:
            self.entry_smtp_host.set_text(str(cfg["smtp_host"]))
        self.entry_smtp_port.set_text(str(cfg["smtp_port"]))
        self.combo_smtp_sec.set_selected(0 if cfg["smtp_security"] == "starttls" else 1)

    def _on_email_changed(self, entry: Adw.EntryRow) -> None:
        email_val = entry.get_text().strip()
        if not self.entry_user.get_text().strip() and "@" in email_val:
            self.entry_user.set_text(email_val)

    def _reset_setup_form(self, account: Optional[MailAccount]) -> None:
        self._preset_updating = True
        self.editing_account_id = account.id if account else None
        self.setup_cancel_btn.set_visible(bool(self.accounts))
        self.btn_delete_acct.set_visible(account is not None and len(self.accounts) > 0)

        if account is None:
            self.setup_title.set_title("Add Email Account")
            self.preset_row.set_selected(0)
            self.entry_name.set_text("")
            self.entry_email.set_text("")
            self.entry_user.set_text("")
            self.entry_pass.set_text("")
            self.entry_imap_host.set_text("")
            self.entry_imap_port.set_text("993")
            self.combo_imap_sec.set_selected(0)
            self.entry_smtp_host.set_text("")
            self.entry_smtp_port.set_text("587")
            self.combo_smtp_sec.set_selected(0)
        else:
            self.setup_title.set_title("Edit Account")
            preset_idx = PRESET_NAMES.index(account.preset) if account.preset in PRESET_NAMES else 0
            self.preset_row.set_selected(preset_idx)
            self.entry_name.set_text(account.name)
            self.entry_email.set_text(account.email)
            self.entry_user.set_text(account.username)
            self.entry_pass.set_text(account.password)
            self.entry_imap_host.set_text(account.imap_host)
            self.entry_imap_port.set_text(str(account.imap_port))
            self.combo_imap_sec.set_selected(0 if account.imap_security == "ssl" else 1)
            self.entry_smtp_host.set_text(account.smtp_host)
            self.entry_smtp_port.set_text(str(account.smtp_port))
            self.combo_smtp_sec.set_selected(0 if account.smtp_security == "starttls" else 1)
        self._preset_updating = False

    def _open_setup(self, account: Optional[MailAccount]) -> None:
        self._reset_setup_form(account)
        self.stack.set_visible_child_name("setup")

    def _on_setup_cancel(self, _btn: Gtk.Button) -> None:
        if self.accounts:
            self.stack.set_visible_child_name("list")

    def _collect_setup_account(self) -> MailAccount:
        email_addr = self.entry_email.get_text().strip()
        imap_host = self.entry_imap_host.get_text().strip()
        smtp_host = self.entry_smtp_host.get_text().strip()
        password = self.entry_pass.get_text()
        if not email_addr or "@" not in email_addr:
            raise ValueError("Enter a valid email address.")
        if not imap_host:
            raise ValueError("Enter the IMAP server hostname.")
        if not smtp_host:
            raise ValueError("Enter the SMTP server hostname.")
        if not password:
            raise ValueError("Enter your password or app password.")

        try:
            imap_port = int(self.entry_imap_port.get_text().strip() or "993")
            smtp_port = int(self.entry_smtp_port.get_text().strip() or "587")
        except ValueError as exc:
            raise ValueError("Ports must be valid numbers.") from exc

        preset_idx = self.preset_row.get_selected()
        preset_name = PRESET_NAMES[preset_idx] if preset_idx < len(PRESET_NAMES) else PRESET_NAMES[0]

        kwargs: Dict[str, Any] = {
            "name": self.entry_name.get_text().strip() or email_addr.split("@", 1)[0],
            "email": email_addr,
            "username": self.entry_user.get_text().strip() or email_addr,
            "password": password,
            "imap_host": imap_host,
            "imap_port": imap_port,
            "imap_security": "ssl" if self.combo_imap_sec.get_selected() == 0 else "starttls",
            "smtp_host": smtp_host,
            "smtp_port": smtp_port,
            "smtp_security": "starttls" if self.combo_smtp_sec.get_selected() == 0 else "ssl",
            "preset": preset_name,
        }
        if self.editing_account_id:
            kwargs["id"] = self.editing_account_id
        return MailAccount(**kwargs)

    def _on_save_account_clicked(self, _btn: Gtk.Button) -> None:
        try:
            acct = self._collect_setup_account()
        except ValueError as exc:
            self._show_toast(str(exc))
            return

        self.btn_test_save.set_sensitive(False)
        self.setup_spinner.set_visible(True)
        self.setup_spinner.start()

        def worker() -> None:
            try:
                MailClient.test_connection(acct)
                GLib.idle_add(self._on_account_verified, acct, None)
            except Exception as exc:
                GLib.idle_add(self._on_account_verified, acct, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_account_verified(self, acct: MailAccount, error: Optional[str]) -> bool:
        self.btn_test_save.set_sensitive(True)
        self.setup_spinner.stop()
        self.setup_spinner.set_visible(False)

        if error:
            self._show_toast(f"Connection failed: {error}")
            return False

        replaced = False
        for idx, existing in enumerate(self.accounts):
            if existing.id == acct.id:
                self.accounts[idx] = acct
                replaced = True
                break
        if not replaced:
            self.accounts.append(acct)

        self.active_account_id = acct.id
        save_accounts(self.accounts, self.active_account_id)
        self.current_folder = "INBOX"
        self._load_cached_view()
        self.stack.set_visible_child_name("list")
        self._show_toast(f"Saved {acct.email}")
        self._trigger_sync(True)
        return False

    def _on_delete_account_clicked(self, _btn: Gtk.Button) -> None:
        if not self.editing_account_id:
            return
        self.accounts = [a for a in self.accounts if a.id != self.editing_account_id]
        self.active_account_id = self.accounts[0].id if self.accounts else None
        save_accounts(self.accounts, self.active_account_id)
        if not self.accounts:
            self._reset_setup_form(None)
        else:
            self._load_cached_view()
            self.stack.set_visible_child_name("list")
        self._show_toast("Account removed.")

    # ── Message List Page ───────────────────────────────────────────────

    def _build_list_page(self) -> Gtk.Widget:
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()

        self.folder_menu_btn = Gtk.MenuButton()
        self.folder_btn_label = Gtk.Label(label="INBOX")
        self.folder_btn_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.folder_btn_label.set_max_width_chars(14)
        folder_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        folder_btn_box.append(self.folder_btn_label)
        folder_btn_box.append(Gtk.Image.new_from_icon_name("pan-down-symbolic"))
        self.folder_menu_btn.set_child(folder_btn_box)
        self.folder_menu_btn.add_css_class("flat")
        header.set_title_widget(self.folder_menu_btn)

        self.sync_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self.sync_btn.set_tooltip_text("Sync folder")
        self.sync_btn.connect("clicked", lambda *_: self._trigger_sync(True))
        header.pack_start(self.sync_btn)

        self.sync_spinner = Gtk.Spinner()
        self.sync_spinner.set_visible(False)
        header.pack_start(self.sync_spinner)

        compose_btn = Gtk.Button.new_from_icon_name("mail-message-new-symbolic")
        compose_btn.set_tooltip_text("Compose")
        compose_btn.add_css_class("suggested-action")
        compose_btn.connect("clicked", lambda *_: self._open_compose())
        header.pack_end(compose_btn)

        self.search_toggle = Gtk.ToggleButton()
        self.search_toggle.set_icon_name("system-search-symbolic")
        self.search_toggle.set_tooltip_text("Search")
        header.pack_end(self.search_toggle)

        self.acct_menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic")
        self.acct_menu_btn.set_tooltip_text("Accounts & Options")
        header.pack_end(self.acct_menu_btn)

        view.add_top_bar(header)

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self.search_bar = Gtk.SearchBar()
        self.search_entry = Gtk.SearchEntry(placeholder_text="Search sender, subject, body...")
        self.search_entry.set_hexpand(True)
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_bar.set_child(self.search_entry)
        self.search_bar.connect_entry(self.search_entry)
        self.search_toggle.bind_property(
            "active",
            self.search_bar,
            "search-mode-enabled",
            0x02,  # BIDIRECTIONAL
        )
        content_box.append(self.search_bar)

        self.list_stack = Gtk.Stack()
        self.list_stack.set_vexpand(True)

        self.empty_status = Adw.StatusPage(
            icon_name="mail-unread-symbolic",
            title="No Messages",
            description="Tap Refresh to sync this folder.",
        )
        self.list_stack.add_named(self.empty_status, "empty")

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.msg_listbox = Gtk.ListBox()
        self.msg_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.msg_listbox.add_css_class("boxed-list")
        self.msg_listbox.set_margin_top(6)
        self.msg_listbox.set_margin_bottom(12)
        self.msg_listbox.set_margin_start(8)
        self.msg_listbox.set_margin_end(8)
        self.msg_listbox.connect("row-activated", self._on_message_activated)
        scroll.set_child(self.msg_listbox)
        self.list_stack.add_named(scroll, "messages")

        content_box.append(self.list_stack)
        view.set_content(content_box)
        return view

    def _rebuild_menus(self) -> None:
        acct = self.active_account()
        folder_menu = Gio.Menu()
        if acct:
            folders = self.db.get_folders(acct.id)
            if not folders:
                folders = [{"name": "INBOX", "display_name": "INBOX", "unread_count": 0}]
            for f in folders:
                label = f["display_name"]
                if f.get("unread_count"):
                    label = f"{label} ({f['unread_count']})"
                item = Gio.MenuItem.new(label, None)
                item.set_action_and_target_value("win.select-folder", GLib.Variant("s", f["name"]))
                folder_menu.append_item(item)
        self.folder_menu_btn.set_menu_model(folder_menu)

        acct_menu = Gio.Menu()
        if self.accounts:
            sec_sw = Gio.Menu()
            for a in self.accounts:
                prefix = "✓ " if acct and a.id == acct.id else ""
                item = Gio.MenuItem.new(f"{prefix}{a.email}", None)
                item.set_action_and_target_value("win.switch-account", GLib.Variant("s", a.id))
                sec_sw.append_item(item)
            acct_menu.append_section("Accounts", sec_sw)

        sec_ops = Gio.Menu()
        sec_ops.append("Sync Now", "win.sync-now")
        sec_ops.append("Edit Current Account", "win.edit-account")
        sec_ops.append("Add Account", "win.add-account")
        acct_menu.append_section(None, sec_ops)
        self.acct_menu_btn.set_menu_model(acct_menu)

    def _load_cached_view(self) -> None:
        acct = self.active_account()
        self._rebuild_menus()
        if not acct:
            return
        nice_name = self.current_folder.rsplit("/", 1)[-1]
        self.folder_btn_label.set_text(f"{nice_name} — {acct.email.split('@', 1)[0]}")

        rows = self.db.get_messages(acct.id, self.current_folder, query=self.search_query)
        self._populate_message_list(rows)

    def _populate_message_list(self, messages: List[Dict[str, Any]]) -> None:
        while True:
            child = self.msg_listbox.get_first_child()
            if child is None:
                break
            self.msg_listbox.remove(child)

        if not messages:
            self.list_stack.set_visible_child_name("empty")
            return

        self.list_stack.set_visible_child_name("messages")
        for msg in messages:
            row = Gtk.ListBoxRow()
            row._mail_uid = int(msg["uid"])  # type: ignore[attr-defined]
            outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            outer.add_css_class("mail-row")

            dot = Gtk.Box()
            dot.set_valign(Gtk.Align.CENTER)
            dot.add_css_class("unread-dot")
            if not msg.get("unread"):
                dot.add_css_class("read")
            outer.append(dot)

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            col.set_hexpand(True)

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            sender_lbl = Gtk.Label(label=msg.get("sender") or msg.get("sender_email") or "Unknown")
            sender_lbl.set_halign(Gtk.Align.START)
            sender_lbl.set_hexpand(True)
            sender_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            if msg.get("unread"):
                sender_lbl.add_css_class("sender-unread")
            top.append(sender_lbl)

            if msg.get("has_attachments"):
                clip = Gtk.Image.new_from_icon_name("mail-attachment-symbolic")
                clip.set_pixel_size(13)
                top.append(clip)

            date_txt = (msg.get("date_str") or "")[5:16] or (msg.get("date_str") or "")
            date_lbl = Gtk.Label(label=date_txt)
            date_lbl.add_css_class("meta-label")
            top.append(date_lbl)
            col.append(top)

            subj_lbl = Gtk.Label(label=msg.get("subject") or "(No subject)")
            subj_lbl.set_halign(Gtk.Align.START)
            subj_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            if msg.get("unread"):
                subj_lbl.add_css_class("subject-unread")
            col.append(subj_lbl)

            snippet_txt = msg.get("snippet") or ""
            if snippet_txt:
                snip_lbl = Gtk.Label(label=snippet_txt)
                snip_lbl.set_halign(Gtk.Align.START)
                snip_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                snip_lbl.add_css_class("snippet-label")
                col.append(snip_lbl)

            outer.append(col)
            row.set_child(outer)
            self.msg_listbox.append(row)

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self.search_query = entry.get_text()
        self._load_cached_view()

    def _switch_folder(self, folder_name: str) -> None:
        self.current_folder = folder_name
        self._load_cached_view()
        self._trigger_sync(False)

    def _switch_account(self, account_id: str) -> None:
        self.active_account_id = account_id
        save_accounts(self.accounts, self.active_account_id)
        self.current_folder = "INBOX"
        self._load_cached_view()
        self._trigger_sync(True)

    def _trigger_sync(self, fetch_folder_list: bool = True) -> bool:
        acct = self.active_account()
        if not acct or self._busy:
            return False
        self._busy = True
        self.sync_btn.set_visible(False)
        self.sync_spinner.set_visible(True)
        self.sync_spinner.start()
        folder = self.current_folder

        def worker() -> None:
            try:
                if fetch_folder_list:
                    MailClient.fetch_folders(acct, self.db)
                MailClient.sync_folder(acct, folder, self.db, limit=60)
                GLib.idle_add(self._on_sync_done, None)
            except Exception as exc:
                GLib.idle_add(self._on_sync_done, str(exc))

        threading.Thread(target=worker, daemon=True).start()
        return False

    def _on_sync_done(self, error: Optional[str]) -> bool:
        self._busy = False
        self.sync_spinner.stop()
        self.sync_spinner.set_visible(False)
        self.sync_btn.set_visible(True)
        self._load_cached_view()
        if error:
            self._show_toast(f"Sync failed: {error}")
        return False

    # ── Message Reader Page ─────────────────────────────────────────────

    def _build_reader_page(self) -> Gtk.Widget:
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()

        back_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        back_btn.set_tooltip_text("Back to list")
        back_btn.connect("clicked", lambda *_: self._back_to_list())
        header.pack_start(back_btn)

        reply_btn = Gtk.Button.new_from_icon_name("mail-reply-sender-symbolic")
        reply_btn.set_tooltip_text("Reply")
        reply_btn.connect("clicked", lambda *_: self._reply_current(reply_all=False))
        header.pack_end(reply_btn)

        reply_all_btn = Gtk.Button.new_from_icon_name("mail-reply-all-symbolic")
        reply_all_btn.set_tooltip_text("Reply All")
        reply_all_btn.connect("clicked", lambda *_: self._reply_current(reply_all=True))
        header.pack_end(reply_all_btn)

        fwd_btn = Gtk.Button.new_from_icon_name("mail-forward-symbolic")
        fwd_btn.set_tooltip_text("Forward")
        fwd_btn.connect("clicked", lambda *_: self._forward_current())
        header.pack_end(fwd_btn)

        unread_btn = Gtk.Button.new_from_icon_name("mail-mark-unread-symbolic")
        unread_btn.set_tooltip_text("Mark Unread")
        unread_btn.connect("clicked", lambda *_: self._mark_current_unread())
        header.pack_end(unread_btn)

        del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        del_btn.set_tooltip_text("Delete message")
        del_btn.connect("clicked", lambda *_: self._delete_current())
        header.pack_end(del_btn)

        view.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(10)
        box.set_margin_bottom(18)
        box.set_margin_start(10)
        box.set_margin_end(10)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("reader-card")

        self.reader_subject = Gtk.Label()
        self.reader_subject.set_wrap(True)
        self.reader_subject.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.reader_subject.set_halign(Gtk.Align.START)
        self.reader_subject.set_selectable(True)
        self.reader_subject.add_css_class("reader-subject")
        card.append(self.reader_subject)

        self.reader_from = Gtk.Label()
        self.reader_from.set_wrap(True)
        self.reader_from.set_halign(Gtk.Align.START)
        self.reader_from.set_selectable(True)
        card.append(self.reader_from)

        self.reader_to = Gtk.Label()
        self.reader_to.set_wrap(True)
        self.reader_to.set_halign(Gtk.Align.START)
        self.reader_to.add_css_class("meta-label")
        card.append(self.reader_to)

        self.reader_date = Gtk.Label()
        self.reader_date.set_halign(Gtk.Align.START)
        self.reader_date.add_css_class("meta-label")
        card.append(self.reader_date)

        box.append(card)

        self.reader_attach_flow = Gtk.FlowBox()
        self.reader_attach_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.reader_attach_flow.set_row_spacing(4)
        self.reader_attach_flow.set_column_spacing(6)
        self.reader_attach_flow.set_visible(False)
        box.append(self.reader_attach_flow)

        self.reader_spinner = Gtk.Spinner()
        self.reader_spinner.set_visible(False)
        box.append(self.reader_spinner)

        self.reader_body = Gtk.TextView()
        self.reader_body.set_editable(False)
        self.reader_body.set_cursor_visible(False)
        self.reader_body.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.reader_body.add_css_class("reader-body")
        self.reader_body.set_vexpand(True)
        box.append(self.reader_body)

        scroll.set_child(box)
        view.set_content(scroll)
        return view

    def _on_message_activated(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        uid = getattr(row, "_mail_uid", None)
        acct = self.active_account()
        if uid is None or not acct:
            return
        self.selected_uid = int(uid)
        msg = self.db.get_message(acct.id, self.current_folder, self.selected_uid)
        if not msg:
            return
        self._render_reader(msg)
        self.stack.set_visible_child_name("reader")

        if not msg.get("body_fetched") or msg.get("unread"):
            self.reader_spinner.set_visible(True)
            self.reader_spinner.start()
            folder = self.current_folder

            def worker() -> None:
                try:
                    full_msg = MailClient.fetch_message_body(acct, folder, int(uid), self.db, mark_seen=True)
                    GLib.idle_add(self._on_body_loaded, full_msg, None)
                except Exception as exc:
                    GLib.idle_add(self._on_body_loaded, None, str(exc))

            threading.Thread(target=worker, daemon=True).start()

    def _on_body_loaded(self, msg: Optional[Dict[str, Any]], error: Optional[str]) -> bool:
        self.reader_spinner.stop()
        self.reader_spinner.set_visible(False)
        if error:
            self._show_toast(f"Load body failed: {error}")
            return False
        if msg and self.selected_uid == int(msg["uid"]):
            self._render_reader(msg)
        self._load_cached_view()
        return False

    def _render_reader(self, msg: Dict[str, Any]) -> None:
        self.reader_subject.set_text(msg.get("subject") or "(No subject)")
        sender = msg.get("sender") or ""
        s_email = msg.get("sender_email") or ""
        self.reader_from.set_text(f"From: {sender} <{s_email}>" if s_email and s_email != sender else f"From: {sender or s_email}")
        to_line = f"To: {msg.get('recipients', '')}"
        if msg.get("cc"):
            to_line += f"\nCc: {msg['cc']}"
        self.reader_to.set_text(to_line)
        self.reader_date.set_text(msg.get("date_str") or "")

        buf = self.reader_body.get_buffer()
        buf.set_text(msg.get("body_text") or ("Loading body..." if not msg.get("body_fetched") else "(Empty message)"))

        while True:
            c = self.reader_attach_flow.get_first_child()
            if c is None:
                break
            self.reader_attach_flow.remove(c)

        atts = msg.get("attachments") or []
        self.reader_attach_flow.set_visible(bool(atts))
        for att in atts:
            size_kb = max(1, int(att.get("size", 0) // 1024))
            btn = Gtk.Button(label=f"📎 {att.get('filename', 'file')} ({size_kb} KB)")
            btn.add_css_class("attach-chip")
            part_idx = int(att.get("index", 0))
            btn.connect("clicked", lambda _b, idx=part_idx: self._download_attachment(idx))
            self.reader_attach_flow.append(btn)

    def _download_attachment(self, part_index: int) -> None:
        acct = self.active_account()
        if not acct or self.selected_uid is None:
            return
        uid = self.selected_uid
        folder = self.current_folder
        downloads = Path.home() / "Downloads"
        self._show_toast("Downloading attachment...")

        def worker() -> None:
            try:
                saved = MailClient.save_attachment(acct, folder, uid, part_index, downloads)
                GLib.idle_add(self._show_toast, f"Saved to {saved}")
            except Exception as exc:
                GLib.idle_add(self._show_toast, f"Download failed: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _back_to_list(self) -> None:
        self._load_cached_view()
        self.stack.set_visible_child_name("list")

    def _mark_current_unread(self) -> None:
        acct = self.active_account()
        if not acct or self.selected_uid is None:
            return
        uid = self.selected_uid
        folder = self.current_folder

        def worker() -> None:
            try:
                MailClient.set_seen(acct, folder, uid, False, self.db)
                GLib.idle_add(self._after_reader_mutation, "Marked unread")
            except Exception as exc:
                GLib.idle_add(self._show_toast, f"Failed: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _delete_current(self) -> None:
        acct = self.active_account()
        if not acct or self.selected_uid is None:
            return
        uid = self.selected_uid
        folder = self.current_folder

        def worker() -> None:
            try:
                MailClient.delete_message(acct, folder, uid, self.db)
                GLib.idle_add(self._after_reader_mutation, "Message deleted")
            except Exception as exc:
                GLib.idle_add(self._show_toast, f"Delete failed: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _after_reader_mutation(self, msg: str) -> bool:
        self._show_toast(msg)
        self._back_to_list()
        return False

    # ── Compose Page ────────────────────────────────────────────────────

    def _build_compose_page(self) -> Gtk.Widget:
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()

        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: self.stack.set_visible_child_name("list"))
        header.pack_start(cancel_btn)

        header.set_title_widget(Adw.WindowTitle(title="Compose", subtitle=""))

        attach_btn = Gtk.Button.new_from_icon_name("mail-attachment-symbolic")
        attach_btn.set_tooltip_text("Attach file")
        attach_btn.connect("clicked", self._on_pick_attachment)
        header.pack_end(attach_btn)

        self.send_btn = Gtk.Button(label="Send")
        self.send_btn.add_css_class("suggested-action")
        self.send_btn.connect("clicked", self._on_send_clicked)
        header.pack_end(self.send_btn)

        self.send_spinner = Gtk.Spinner()
        self.send_spinner.set_visible(False)
        header.pack_end(self.send_spinner)

        view.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(8)
        box.set_margin_bottom(16)
        box.set_margin_start(10)
        box.set_margin_end(10)

        grp = Adw.PreferencesGroup()
        self.compose_to = Adw.EntryRow(title="To")
        self.compose_cc = Adw.EntryRow(title="Cc")
        self.compose_subject = Adw.EntryRow(title="Subject")
        grp.add(self.compose_to)
        grp.add(self.compose_cc)
        grp.add(self.compose_subject)
        box.append(grp)

        self.compose_attach_flow = Gtk.FlowBox()
        self.compose_attach_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.compose_attach_flow.set_row_spacing(4)
        self.compose_attach_flow.set_column_spacing(6)
        self.compose_attach_flow.set_visible(False)
        box.append(self.compose_attach_flow)

        self.compose_body = Gtk.TextView()
        self.compose_body.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.compose_body.add_css_class("compose-editor")
        self.compose_body.set_vexpand(True)
        box.append(self.compose_body)

        scroll.set_child(box)
        view.set_content(scroll)
        return view

    def _open_compose(
        self,
        to_addr: str = "",
        cc_addr: str = "",
        subject: str = "",
        body: str = "",
        in_reply_to: str = "",
        references: str = "",
    ) -> None:
        self.compose_to.set_text(to_addr)
        self.compose_cc.set_text(cc_addr)
        self.compose_subject.set_text(subject)
        self.compose_body.get_buffer().set_text(body)
        self.compose_attachments = []
        self.reply_in_reply_to = in_reply_to
        self.reply_references = references
        self._refresh_compose_attachments()
        self.stack.set_visible_child_name("compose")

    def _reply_current(self, reply_all: bool = False) -> None:
        acct = self.active_account()
        if not acct or self.selected_uid is None:
            return
        msg = self.db.get_message(acct.id, self.current_folder, self.selected_uid)
        if not msg:
            return
        subj = msg.get("subject") or ""
        if not subj.lower().startswith("re:"):
            subj = f"Re: {subj}"
        to_addr = msg.get("sender_email") or msg.get("sender") or ""
        cc_addr = ""
        if reply_all:
            others = [
                part.strip()
                for part in f"{msg.get('recipients', '')},{msg.get('cc', '')}".split(",")
                if part.strip() and acct.email.lower() not in part.lower()
            ]
            cc_addr = ", ".join(others)
        quoted = "\n".join(f"> {line}" for line in (msg.get("body_text") or "").splitlines())
        body = f"\n\nOn {msg.get('date_str', '')}, {msg.get('sender', '')} wrote:\n{quoted}"
        mid = msg.get("message_id") or ""
        self._open_compose(to_addr, cc_addr, subj, body, in_reply_to=mid, references=mid)

    def _forward_current(self) -> None:
        acct = self.active_account()
        if not acct or self.selected_uid is None:
            return
        msg = self.db.get_message(acct.id, self.current_folder, self.selected_uid)
        if not msg:
            return
        subj = msg.get("subject") or ""
        if not subj.lower().startswith("fwd:"):
            subj = f"Fwd: {subj}"
        body = (
            f"\n\n---------- Forwarded message ---------\n"
            f"From: {msg.get('sender', '')} <{msg.get('sender_email', '')}>\n"
            f"Date: {msg.get('date_str', '')}\n"
            f"Subject: {msg.get('subject', '')}\n\n"
            f"{msg.get('body_text', '')}"
        )
        self._open_compose("", "", subj, body)

    def _on_pick_attachment(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title="Attach File")
        dialog.open_multiple(self, None, self._on_attachment_picked)

    def _on_attachment_picked(self, dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            files = dialog.open_multiple_finish(res)
        except Exception:
            return
        for idx in range(files.get_n_items()):
            f = files.get_item(idx)
            if f and f.get_path():
                p = Path(f.get_path())
                if p not in self.compose_attachments:
                    self.compose_attachments.append(p)
        self._refresh_compose_attachments()

    def _refresh_compose_attachments(self) -> None:
        while True:
            c = self.compose_attach_flow.get_first_child()
            if c is None:
                break
            self.compose_attach_flow.remove(c)
        self.compose_attach_flow.set_visible(bool(self.compose_attachments))
        for p in list(self.compose_attachments):
            btn = Gtk.Button(label=f"✕ {p.name}")
            btn.add_css_class("attach-chip")
            btn.connect("clicked", lambda _b, target=p: self._remove_compose_attachment(target))
            self.compose_attach_flow.append(btn)

    def _remove_compose_attachment(self, target: Path) -> None:
        self.compose_attachments = [p for p in self.compose_attachments if p != target]
        self._refresh_compose_attachments()

    def _on_send_clicked(self, _btn: Gtk.Button) -> None:
        acct = self.active_account()
        if not acct:
            return
        to_addr = self.compose_to.get_text().strip()
        if not to_addr:
            self._show_toast("Please enter a recipient.")
            return
        cc_addr = self.compose_cc.get_text().strip()
        subj = self.compose_subject.get_text().strip()
        buf = self.compose_body.get_buffer()
        start, end = buf.get_bounds()
        body = buf.get_text(start, end, True)
        atts = list(self.compose_attachments)
        irt = self.reply_in_reply_to
        refs = self.reply_references

        self.send_btn.set_sensitive(False)
        self.send_spinner.set_visible(True)
        self.send_spinner.start()

        def worker() -> None:
            try:
                MailClient.send_message(
                    acct,
                    to_addr,
                    subj,
                    body,
                    cc_addrs=cc_addr,
                    attachments=atts,
                    in_reply_to=irt,
                    references=refs,
                )
                GLib.idle_add(self._on_send_done, None)
            except Exception as exc:
                GLib.idle_add(self._on_send_done, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_send_done(self, error: Optional[str]) -> bool:
        self.send_btn.set_sensitive(True)
        self.send_spinner.stop()
        self.send_spinner.set_visible(False)
        if error:
            self._show_toast(f"Send failed: {error}")
            return False
        self._show_toast("Message sent")
        self.stack.set_visible_child_name("list")
        self._trigger_sync(False)
        return False

    def _show_toast(self, message: str) -> bool:
        self.toast_overlay.add_toast(Adw.Toast(title=message))
        return False


class PineMailApplication(Adw.Application):
    """Libadwaita application wrapper for PineMail."""

    def __init__(self, flags: Gio.ApplicationFlags = Gio.ApplicationFlags.FLAGS_NONE) -> None:
        super().__init__(application_id=APP_ID, flags=flags)
        self.window: Optional[PineMailWindow] = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).parent / "style.css"))
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_activate(self) -> None:
        if self.window is None:
            self.window = PineMailWindow(self)
        self.window.present()
