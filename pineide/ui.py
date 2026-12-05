"""Mobile-first GTK4 + Libadwaita UI for PineIDE (Gemini + Voice + Camera + Editor + VTE + Root)."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("GtkSource", "5")
gi.require_version("Vte", "3.91")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, GtkSource, Pango, Vte

from . import APP_ID, APP_NAME
from .audio import PushToTalkRecorder
from .camera_capture import CameraCaptureDialog
from .config import (
    AVAILABLE_MODELS,
    MAX_SAVED_MESSAGES,
    clear_conversation,
    get_effective_api_key,
    load_config,
    load_conversation,
    save_config,
    save_conversation,
)
from .gemini_client import GeminiSession
from .sudo_manager import SudoSession


class PineIDEWindow(Adw.ApplicationWindow):
    """Responsive mobile Gemini IDE window."""

    def __init__(self, app: Adw.Application, initial_path: Optional[str] = None) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.config = load_config()
        if initial_path and os.path.isdir(initial_path):
            self.config["workspace"] = os.path.abspath(initial_path)
            save_config(self.config)

        self.sudo = SudoSession()
        self.recorder = PushToTalkRecorder()
        self.gemini = GeminiSession(self.sudo)

        self._chat_messages: List[Dict[str, Any]] = []
        self._attachments: List[Tuple[bytes, str]] = []  # (jpeg_bytes, label)
        self._current_dir = Path(self.config["workspace"])
        self._open_file: Optional[Path] = None
        self._suppress_dirty = False
        self._dirty = False
        self._busy = False
        self._send_pending = False
        self._cancel_event: Optional[threading.Event] = None
        self._ptt_timer_id: Optional[int] = None
        self._ptt_active: bool = False
        self._ptt_stopping: bool = False
        self._vte_pid: int = -1
        self._cleaned_up = False

        self.set_default_size(360, 680)
        self.set_resizable(True)
        self.add_css_class("pineide-window")

        self._build_ui()
        self._setup_shortcuts()
        self.connect("close-request", self._on_close_request)

        self._refresh_header_state()
        self._refresh_files()
        self._spawn_terminal(self.config["workspace"])

        if initial_path and os.path.isfile(initial_path):
            self._open_file_in_editor(Path(initial_path))
            self.view_stack.set_visible_child_name("editor")

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar_view)
        self.set_content(self.toast_overlay)

        self.view_stack = Adw.ViewStack()

        header = Adw.HeaderBar()
        header.set_show_title(False)

        self.ws_btn = Gtk.Button(tooltip_text="Change Workspace Folder")
        ws_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        ws_box.append(Gtk.Image.new_from_icon_name("folder-symbolic"))
        self.ws_label = Gtk.Label(label="", ellipsize=3, max_width_chars=11)
        ws_box.append(self.ws_label)
        self.ws_btn.set_child(ws_box)
        self.ws_btn.connect("clicked", lambda *_: self._on_choose_workspace())
        header.pack_start(self.ws_btn)

        self.model_btn = Gtk.Button(label="3.5 Lite", tooltip_text="Cycle Gemini Model")
        self.model_btn.add_css_class("model-pill")
        self.model_btn.connect("clicked", lambda *_: self._on_cycle_model())
        header.pack_start(self.model_btn)

        self.root_btn = Gtk.Button(tooltip_text="Unlock or Lock Root (sudo) Access")
        root_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.root_icon = Gtk.Image.new_from_icon_name("channel-insecure-symbolic")
        self.root_lbl = Gtk.Label(label="Root")
        root_box.append(self.root_icon)
        root_box.append(self.root_lbl)
        self.root_btn.set_child(root_box)
        self.root_btn.connect("clicked", lambda *_: self.open_root_dialog())
        header.pack_end(self.root_btn)

        settings_btn = Gtk.Button(icon_name="emblem-system-symbolic", tooltip_text="PineIDE Settings")
        settings_btn.connect("clicked", lambda *_: self.open_settings_dialog())
        header.pack_end(settings_btn)

        toolbar_view.add_top_bar(header)
        toolbar_view.set_content(self.view_stack)

        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.view_stack)
        self.switcher_bar.set_reveal(True)
        toolbar_view.add_bottom_bar(self.switcher_bar)

        self._build_gemini_tab()
        self._build_files_tab()
        self._build_editor_tab()
        self._build_terminal_tab()
        self.view_stack.connect("notify::visible-child-name", self._on_view_changed)

    def _build_gemini_tab(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)

        # Chat Feed
        self.chat_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.chat_scroll = Gtk.ScrolledWindow(vexpand=True)
        self.chat_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.chat_scroll.set_child(self.chat_box)
        outer.append(self.chat_scroll)

        self._restore_saved_conversation()

        # Live busy / tool step bar
        self.busy_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.busy_bar.set_visible(False)
        self.busy_spinner = Gtk.Spinner()
        self.busy_label = Gtk.Label(label="Thinking…", xalign=0, hexpand=True, ellipsize=3)
        self.busy_label.add_css_class("dim-label")
        cancel_btn = Gtk.Button(label="Stop")
        cancel_btn.add_css_class("destructive-action")
        cancel_btn.add_css_class("pill")
        cancel_btn.connect("clicked", lambda *_: self._cancel_active_turn())
        self.busy_bar.append(self.busy_spinner)
        self.busy_bar.append(self.busy_label)
        self.busy_bar.append(cancel_btn)
        outer.append(self.busy_bar)

        # PTT active recording indicator (also clickable as a manual stop fallback)
        self.ptt_banner = Gtk.Button(label="● Recording voice… release or tap to stop")
        self.ptt_banner.add_css_class("ptt-banner")
        self.ptt_banner.set_visible(False)
        self.ptt_banner.connect("clicked", lambda *_: GLib.idle_add(self._stop_ptt_recording))
        outer.append(self.ptt_banner)

        # Attachments & Open-file toggle strip
        self.attach_scroll = Gtk.ScrolledWindow()
        self.attach_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.attach_scroll.set_propagate_natural_height(True)
        self.attach_scroll.set_max_content_height(44)
        self.attach_scroll.set_vexpand(False)
        self.attach_scroll.set_visible(False)
        self.attach_strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        self.attach_file_btn = Gtk.ToggleButton(label="Attach open file")
        self.attach_file_btn.add_css_class("pill")
        self.attach_file_btn.set_active(bool(self.config.get("include_open_file", True)))
        self.attach_file_btn.set_visible(False)
        self.attach_strip.append(self.attach_file_btn)

        self.attach_scroll.set_child(self.attach_strip)
        outer.append(self.attach_scroll)

        # Compact single-line Composer Bar: [Camera] [Entry] [PTT Mic] [Send]
        self.composer = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=6,
            valign=Gtk.Align.END,
        )
        self.composer.set_vexpand(False)

        cam_btn = Gtk.Button(icon_name="camera-photo-symbolic", tooltip_text="Capture Camera Photo")
        cam_btn.add_css_class("circular")
        cam_btn.add_css_class("composer-btn")
        cam_btn.set_size_request(36, 36)
        cam_btn.set_valign(Gtk.Align.CENTER)
        cam_btn.set_vexpand(False)
        cam_btn.connect("clicked", lambda *_: self._on_open_camera())

        self.prompt_entry = Gtk.Entry(placeholder_text="Ask Gemini…", hexpand=True)
        self.prompt_entry.add_css_class("composer-entry")
        self.prompt_entry.set_valign(Gtk.Align.CENTER)
        self.prompt_entry.set_vexpand(False)
        self.prompt_entry.connect("activate", lambda *_: self._on_send_text())

        self.ptt_btn = Adw.Bin(
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            tooltip_text="Hold to Talk (Push-to-Talk)",
        )
        self.ptt_btn.set_size_request(36, 36)
        self.ptt_btn.set_vexpand(False)
        self.ptt_btn.set_hexpand(False)
        self.ptt_btn.add_css_class("ptt-btn")
        ptt_icon = Gtk.Image.new_from_icon_name("audio-input-microphone-symbolic")
        ptt_icon.set_pixel_size(16)
        ptt_icon.set_halign(Gtk.Align.CENTER)
        ptt_icon.set_valign(Gtk.Align.CENTER)
        self.ptt_btn.set_child(ptt_icon)

        ptt_gesture = Gtk.GestureClick()
        ptt_gesture.connect("pressed", lambda *_a: GLib.idle_add(self._start_ptt_recording))
        ptt_gesture.connect("released", lambda *_a: GLib.idle_add(self._stop_ptt_recording))
        ptt_gesture.connect("cancel", lambda *_a: GLib.idle_add(self._stop_ptt_recording))
        ptt_gesture.connect("end", lambda *_a: GLib.idle_add(self._stop_ptt_recording))
        self.ptt_btn.add_controller(ptt_gesture)

        self.send_btn = Gtk.Button(icon_name="go-up-symbolic", tooltip_text="Send Prompt")
        self.send_btn.add_css_class("suggested-action")
        self.send_btn.add_css_class("circular")
        self.send_btn.add_css_class("send-btn")
        self.send_btn.set_size_request(36, 36)
        self.send_btn.set_valign(Gtk.Align.CENTER)
        self.send_btn.set_vexpand(False)
        self.send_btn.connect("clicked", lambda *_: self._on_send_text())

        for w in (cam_btn, self.prompt_entry, self.ptt_btn, self.send_btn):
            self.composer.append(w)
        outer.append(self.composer)

        self.view_stack.add_titled_with_icon(outer, "gemini", "Gemini", "user-available-symbolic")

    def _build_files_tab(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=8, margin_start=10, margin_end=10)

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        up_btn = Gtk.Button(icon_name="go-up-symbolic", tooltip_text="Parent Folder")
        up_btn.connect("clicked", lambda *_: self._cd_parent())
        self.files_path_lbl = Gtk.Label(label="", xalign=0, hexpand=True, ellipsize=1)
        self.files_path_lbl.add_css_class("dim-label")
        new_btn = Gtk.Button(icon_name="document-new-symbolic", tooltip_text="New File")
        new_btn.connect("clicked", lambda *_: self._on_new_file_dialog())
        ref_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh Files")
        ref_btn.connect("clicked", lambda *_: self._refresh_files())
        for w in (up_btn, self.files_path_lbl, new_btn, ref_btn):
            nav.append(w)
        outer.append(nav)

        self.files_list = Gtk.ListBox()
        self.files_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.files_list.add_css_class("boxed-list")
        self.files_list.connect("row-activated", self._on_file_row_activated)

        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scr.set_child(self.files_list)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "files", "Files", "folder-symbolic")

    def _build_editor_tab(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.editor_file_lbl = Gtk.Label(label="Untitled", xalign=0, hexpand=True, ellipsize=3)
        self.editor_file_lbl.add_css_class("heading")
        self.editor_dirty_lbl = Gtk.Label(label="●")
        self.editor_dirty_lbl.add_css_class("editor-dirty-dot")
        self.editor_dirty_lbl.set_visible(False)

        undo_btn = Gtk.Button(icon_name="edit-undo-symbolic", tooltip_text="Undo")
        undo_btn.connect("clicked", lambda *_: self.source_buffer.undo() if self.source_buffer.get_can_undo() else None)
        redo_btn = Gtk.Button(icon_name="edit-redo-symbolic", tooltip_text="Redo")
        redo_btn.connect("clicked", lambda *_: self.source_buffer.redo() if self.source_buffer.get_can_redo() else None)
        save_btn = Gtk.Button(icon_name="document-save-symbolic", tooltip_text="Save (Ctrl+S)")
        save_btn.add_css_class("suggested-action")
        save_btn.connect("clicked", lambda *_: self.save_current_file())

        ask_btn = Gtk.Button(label="Ask Gemini")
        ask_btn.add_css_class("pill")
        ask_btn.connect("clicked", lambda *_: self._on_ask_gemini_about_editor())

        for w in (self.editor_file_lbl, self.editor_dirty_lbl, undo_btn, redo_btn, save_btn, ask_btn):
            bar.append(w)
        outer.append(bar)

        self.lang_mgr = GtkSource.LanguageManager.get_default()
        self.scheme_mgr = GtkSource.StyleSchemeManager.get_default()
        self.source_buffer = GtkSource.Buffer()
        scheme = self.scheme_mgr.get_scheme("Adwaita-dark") or self.scheme_mgr.get_scheme("oblivion")
        if scheme is not None:
            self.source_buffer.set_style_scheme(scheme)
        self.source_buffer.connect("changed", self._on_editor_changed)

        self.source_view = GtkSource.View.new_with_buffer(self.source_buffer)
        self.source_view.set_show_line_numbers(True)
        self.source_view.set_auto_indent(True)
        self.source_view.set_indent_width(4)
        self.source_view.set_insert_spaces_instead_of_tabs(True)
        self.source_view.set_monospace(True)
        self.source_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.source_view.set_vexpand(True)
        self.source_view.set_hexpand(True)

        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_has_frame(True)
        scr.set_child(self.source_view)
        outer.append(scr)

        self.view_stack.add_titled_with_icon(outer, "editor", "Editor", "document-edit-symbolic")

    def _build_terminal_tab(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)

        self.terminal = Vte.Terminal()
        self.terminal.set_scrollback_lines(2000)
        self.terminal.set_vexpand(True)
        self.terminal.set_hexpand(True)
        bg = Gdk.RGBA()
        bg.parse("#0d0e14")
        fg = Gdk.RGBA()
        fg.parse("#eef0f8")
        self.terminal.set_colors(fg, bg, None)
        font = Pango.FontDescription.from_string("Monospace 10")
        self.terminal.set_font(font)

        scr = Gtk.ScrolledWindow(vexpand=True)
        scr.set_child(self.terminal)
        outer.append(scr)

        # Mobile accessory keys bar
        keys_scroll = Gtk.ScrolledWindow()
        keys_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        keys_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for label, seq in (
            ("Ctrl+C", b"\x03"),
            ("Tab", b"\t"),
            ("Esc", b"\x1b"),
            ("↑", b"\x1b[A"),
            ("↓", b"\x1b[B"),
            ("Ctrl+D", b"\x04"),
            ("Clear", b"clear\n"),
        ):
            b = Gtk.Button(label=label)
            b.add_css_class("term-key-btn")
            b.connect("clicked", lambda _btn, data=seq: (self.terminal.feed_child(data), self.terminal.grab_focus()))
            keys_box.append(b)
        keys_scroll.set_child(keys_box)
        outer.append(keys_scroll)

        self.view_stack.add_titled_with_icon(outer, "terminal", "Terminal", "utilities-terminal-symbolic")

    def _setup_shortcuts(self) -> None:
        ctrl = Gtk.EventControllerKey()
        ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(ctrl)

    def _on_key_pressed(self, _ctrl, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_s, Gdk.KEY_S):
            self.save_current_file()
            return True
        return False

    # ------------------------------------------------------------------
    # Header, Settings & Root (sudo) Dialog
    # ------------------------------------------------------------------
    def _refresh_header_state(self) -> None:
        ws = Path(self.config["workspace"]).name or self.config["workspace"]
        self.ws_label.set_text(ws)

        cur_model = self.config.get("model", AVAILABLE_MODELS[0][0])
        model_label = next((lbl for mid, lbl in AVAILABLE_MODELS if mid == cur_model), cur_model)
        self.model_btn.set_label(model_label)

        self.root_btn.remove_css_class("sudo-pill-locked")
        self.root_btn.remove_css_class("sudo-pill-unlocked")
        if self.sudo.is_unlocked:
            self.root_btn.add_css_class("sudo-pill-unlocked")
            self.root_icon.set_from_icon_name("channel-secure-symbolic")
            self.root_lbl.set_text("sudo ON")
        else:
            self.root_btn.add_css_class("sudo-pill-locked")
            self.root_icon.set_from_icon_name("channel-insecure-symbolic")
            self.root_lbl.set_text("Root")

    def _on_cycle_model(self) -> None:
        ids = [m[0] for m in AVAILABLE_MODELS]
        cur = self.config.get("model", ids[0])
        nxt = ids[(ids.index(cur) + 1) % len(ids)] if cur in ids else ids[0]
        self.config["model"] = nxt
        self.gemini.reset_interaction_chain()
        save_config(self.config)
        self._refresh_header_state()

    def _on_choose_workspace(self) -> None:
        fd = Gtk.FileDialog(title="Select Project Workspace")
        fd.set_initial_folder(Gio.File.new_for_path(self.config["workspace"]))

        def on_res(dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                gf = dialog.select_folder_finish(res)
            except Exception:
                return
            path = gf.get_path() if gf else None
            if path and os.path.isdir(path):
                self.config["workspace"] = path
                save_config(self.config)
                self._current_dir = Path(path)
                self._refresh_header_state()
                self._refresh_files()
                self._spawn_terminal(path)
                self.toast_overlay.add_toast(Adw.Toast(title=f"Workspace: {path}"))

        fd.select_folder(self, None, on_res)

    def open_root_dialog(self) -> None:
        if self.sudo.is_unlocked:
            dlg = Adw.AlertDialog.new(
                "Root (sudo) Session Unlocked",
                "Gemini tools and sudo actions can run with elevated privileges during this session. Root password is kept in memory only.",
            )
            dlg.add_response("keep", "Keep Unlocked")
            dlg.add_response("lock", "Lock Now")
            dlg.set_default_response("keep")
            dlg.set_close_response("keep")
            dlg.set_response_appearance("lock", Adw.ResponseAppearance.DESTRUCTIVE)

            def on_choice(_d, resp: str) -> None:
                if resp == "lock":
                    self.sudo.lock()
                    self._refresh_header_state()
                    self.toast_overlay.add_toast(Adw.Toast(title="Root session locked"))

            dlg.connect("response", on_choice)
            dlg.present(self)
            return

        dlg = Adw.Dialog(title="Unlock Root (sudo)", content_width=320, content_height=250)
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: dlg.close())
        hb.pack_start(cancel_btn)
        tv.add_top_bar(hb)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=14, margin_start=14, margin_end=14)
        desc = Gtk.Label(
            label="Enter your sudo / root password. It is verified via `sudo -v`, kept strictly in memory, never saved to disk, and never sent to Gemini.",
            wrap=True,
            xalign=0,
        )
        desc.add_css_class("dim-label")
        box.append(desc)

        grp = Adw.PreferencesGroup()
        pw_row = Adw.PasswordEntryRow(title="Root / sudo password")
        grp.add(pw_row)
        box.append(grp)

        err_lbl = Gtk.Label(label="", wrap=True, xalign=0.5)
        err_lbl.set_visible(False)
        box.append(err_lbl)

        unlock_btn = Gtk.Button(label="Unlock Root Access")
        unlock_btn.add_css_class("suggested-action")
        unlock_btn.add_css_class("pill")
        unlock_btn.set_halign(Gtk.Align.CENTER)
        box.append(unlock_btn)

        tv.set_content(box)
        dlg.set_child(tv)

        def do_unlock(*_a) -> None:
            pw = pw_row.get_text()
            unlock_btn.set_sensitive(False)

            def work() -> None:
                ok, msg = self.sudo.unlock(pw)
                GLib.idle_add(finish_unlock, ok, msg)

            def finish_unlock(ok: bool, msg: str) -> bool:
                unlock_btn.set_sensitive(True)
                if ok:
                    pw_row.set_text("")
                    dlg.close()
                    self._refresh_header_state()
                    self.toast_overlay.add_toast(Adw.Toast(title="Root access unlocked (memory only)"))
                else:
                    err_lbl.set_text(msg)
                    err_lbl.set_visible(True)
                return False

            threading.Thread(target=work, daemon=True).start()

        pw_row.connect("entry-activated", do_unlock)
        unlock_btn.connect("clicked", do_unlock)
        dlg.present(self)

    def open_settings_dialog(self) -> None:
        self.config = load_config()
        dlg = Adw.PreferencesDialog(title="PineIDE Settings")
        page = Adw.PreferencesPage()

        api_group = Adw.PreferencesGroup(
            title="Gemini API",
            description="Stored locally at ~/.config/pineide/config.json (0600).",
        )
        key_row = Adw.PasswordEntryRow(title="Gemini API Key")
        key_row.set_text(self.config.get("api_key", ""))
        api_group.add(key_row)

        model_names = Gtk.StringList.new([lbl for _, lbl in AVAILABLE_MODELS])
        model_row = Adw.ComboRow(title="Model", model=model_names)
        ids = [mid for mid, _ in AVAILABLE_MODELS]
        cur_m = self.config.get("model", ids[0])
        model_row.set_selected(ids.index(cur_m) if cur_m in ids else 0)
        api_group.add(model_row)
        page.add(api_group)

        behavior_group = Adw.PreferencesGroup(title="Voice, Editor &amp; Root Controls")
        confirm_row = Adw.SwitchRow(
            title="Confirm before sudo commands",
            subtitle="Ask before Gemini runs elevated commands",
            active=bool(self.config.get("confirm_sudo", True)),
        )
        voice_row = Adw.SwitchRow(
            title="Send voice immediately on release",
            subtitle="When off, voice transcribes into the prompt box instead",
            active=bool(self.config.get("voice_auto_send", True)),
        )
        file_ctx_row = Adw.SwitchRow(
            title="Include open editor file",
            subtitle="Attach active file context when toggled on",
            active=bool(self.config.get("include_open_file", True)),
        )
        root_row = Adw.ActionRow(
            title="Root (sudo) Status",
            subtitle="Unlocked in memory" if self.sudo.is_unlocked else "Locked",
        )
        root_action_btn = Gtk.Button(
            label="Lock" if self.sudo.is_unlocked else "Unlock…",
            valign=Gtk.Align.CENTER,
        )
        root_action_btn.connect(
            "clicked",
            lambda *_: (dlg.close(), self.open_root_dialog()),
        )
        root_row.add_suffix(root_action_btn)

        for r in (confirm_row, voice_row, file_ctx_row, root_row):
            behavior_group.add(r)
        page.add(behavior_group)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.CENTER, margin_top=10)
        save_btn = Gtk.Button(label="Save")
        save_btn.add_css_class("suggested-action")
        save_btn.add_css_class("pill")

        clear_btn = Gtk.Button(label="Clear Chat")
        clear_btn.add_css_class("pill")

        btn_box.append(save_btn)
        btn_box.append(clear_btn)
        page.add(Adw.PreferencesGroup(title=""))
        behavior_group.add(btn_box)

        dlg.add(page)

        def on_save(*_a) -> None:
            old_model = self.config.get("model")
            self.config["api_key"] = key_row.get_text().strip()
            self.config["model"] = ids[model_row.get_selected()]
            if self.config["model"] != old_model:
                self.gemini.reset_interaction_chain()
            self.config["confirm_sudo"] = confirm_row.get_active()
            self.config["voice_auto_send"] = voice_row.get_active()
            self.config["include_open_file"] = file_ctx_row.get_active()
            save_config(self.config)
            self._refresh_header_state()
            dlg.close()
            self.toast_overlay.add_toast(Adw.Toast(title="Settings saved"))

        def on_clear(*_a) -> None:
            self.clear_chat_history()
            dlg.close()

        save_btn.connect("clicked", on_save)
        clear_btn.connect("clicked", on_clear)
        dlg.present(self)

    # ------------------------------------------------------------------
    # Chat, Voice PTT & Camera Input
    # ------------------------------------------------------------------
    def _add_welcome_banner(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.add_css_class("chat-tool-card")
        t = Gtk.Label(label="Gemini IDE Ready", xalign=0)
        t.add_css_class("heading")
        d = Gtk.Label(
            label="• Hold the mic button to speak (Push-to-Talk)\n• Tap Camera to snap & inspect hardware/screens\n• Tap Root in the bar above to unlock sudo tools",
            xalign=0,
            wrap=True,
        )
        d.add_css_class("dim-label")
        box.append(t)
        box.append(d)
        self.chat_box.append(box)

    def _persist_conversation(self) -> None:
        try:
            save_conversation(self._chat_messages, self.gemini.get_history_snapshot())
        except Exception:
            pass

    def _restore_saved_conversation(self) -> None:
        messages, history = load_conversation()
        self.gemini.load_history(history)
        self._chat_messages = list(messages)
        if self._chat_messages:
            for msg in self._chat_messages:
                self._append_chat_bubble(
                    msg["role"],
                    msg["text"],
                    badges=msg.get("badges") or None,
                    tool_logs=msg.get("tool_logs") or None,
                )
        else:
            self._add_welcome_banner()

    def _record_and_append_message(
        self,
        role: str,
        text: str,
        badges: Optional[List[str]] = None,
        tool_logs: Optional[List[str]] = None,
    ) -> None:
        self._append_chat_bubble(role, text, badges=badges, tool_logs=tool_logs)
        self._chat_messages.append(
            {
                "role": role,
                "text": text,
                "badges": list(badges or []),
                "tool_logs": list(tool_logs or []),
            }
        )
        if len(self._chat_messages) > MAX_SAVED_MESSAGES:
            self._chat_messages = self._chat_messages[-MAX_SAVED_MESSAGES:]
        self._persist_conversation()

    def clear_chat_history(self) -> None:
        """Clear active chat bubbles, LLM context, and persisted conversation."""
        self.gemini.clear()
        self._chat_messages.clear()
        clear_conversation()
        child = self.chat_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.chat_box.remove(child)
            child = nxt
        self._add_welcome_banner()
        self.toast_overlay.add_toast(Adw.Toast(title="Chat history cleared"))

    def _scroll_chat_bottom(self) -> bool:
        if self._cleaned_up:
            return False
        vadj = self.chat_scroll.get_vadjustment()
        if vadj is not None:
            vadj.set_value(max(0.0, vadj.get_upper() - vadj.get_page_size()))
        return False

    def _copy_text(self, text: str) -> None:
        if not text:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)
            self.toast_overlay.add_toast(Adw.Toast(title="Copied reply to clipboard"))

    def _append_chat_bubble(
        self,
        role: str,
        text: str,
        badges: Optional[List[str]] = None,
        tool_logs: Optional[List[str]] = None,
    ) -> None:
        if tool_logs:
            exp = Gtk.Expander(label=f"Ran {len(tool_logs)} tool action(s)")
            exp.add_css_class("chat-tool-card")
            exp.set_focusable(False)
            log_lbl = Gtk.Label(label="\n".join(tool_logs), xalign=0, wrap=True, selectable=False)
            log_lbl.set_focusable(False)
            log_lbl.add_css_class("dim-label")
            exp.set_child(log_lbl)
            self.chat_box.append(exp)

        bubble = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        bubble.add_css_class("chat-bubble-user" if role == "user" else "chat-bubble-model")

        if badges:
            b_lbl = Gtk.Label(label=" · ".join(badges), xalign=0, wrap=True)
            b_lbl.set_focusable(False)
            b_lbl.add_css_class("dim-label")
            bubble.append(b_lbl)

        if text:
            lbl = Gtk.Label(label=text, xalign=0, wrap=True, selectable=False)
            lbl.set_focusable(False)
            if role == "model":
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                lbl.set_hexpand(True)
                copy_btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy Reply")
                copy_btn.add_css_class("flat")
                copy_btn.set_valign(Gtk.Align.START)
                copy_btn.set_focusable(False)
                copy_btn.connect("clicked", lambda *_a, t=text: self._copy_text(t))
                row.append(lbl)
                row.append(copy_btn)
                bubble.append(row)
            else:
                bubble.append(lbl)

        self.chat_box.append(bubble)
        GLib.idle_add(self._scroll_chat_bottom)

    def add_camera_attachment(self, jpeg_bytes: bytes, label: str) -> None:
        """Attach a JPEG photo (from live camera or picker) to the next Gemini turn."""
        idx = len(self._attachments)
        self._attachments.append((jpeg_bytes, label))

        chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        chip.add_css_class("attach-chip")
        try:
            tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(jpeg_bytes))
            pic = Gtk.Picture.new_for_paintable(tex)
            pic.set_size_request(34, 34)
            pic.set_content_fit(Gtk.ContentFit.COVER)
            chip.append(pic)
        except Exception:
            pass
        lbl = Gtk.Label(label=label, ellipsize=3, max_width_chars=14)
        rm_btn = Gtk.Button(icon_name="window-close-symbolic")
        rm_btn.add_css_class("flat")

        def remove_me(_btn) -> None:
            self._attachments = [item for item in self._attachments if item != (jpeg_bytes, label)]
            self.attach_strip.remove(chip)
            self._sync_attach_strip_visibility()

        rm_btn.connect("clicked", remove_me)
        chip.append(lbl)
        chip.append(rm_btn)
        chip.set_name(f"attach-chip-{idx}")
        self.attach_strip.append(chip)
        self._sync_attach_strip_visibility()

    def _sync_attach_strip_visibility(self) -> None:
        has_content = bool(self._attachments) or self.attach_file_btn.get_visible()
        self.attach_scroll.set_visible(has_content)

    def _clear_attachment_chips(self) -> None:
        self._attachments.clear()
        child = self.attach_strip.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            if child is not self.attach_file_btn:
                self.attach_strip.remove(child)
            child = nxt
        self._sync_attach_strip_visibility()

    def _on_open_camera(self) -> None:
        dlg = CameraCaptureDialog(self, on_captured=self.add_camera_attachment)
        dlg.present(self)

    def _start_ptt_recording(self) -> bool:
        if self._cleaned_up or self._busy or self._ptt_active or self._ptt_stopping:
            return False
        if self.recorder.start():
            self._ptt_active = True
            self.ptt_btn.remove_css_class("ptt-btn")
            self.ptt_btn.add_css_class("ptt-btn-recording")
            self.ptt_banner.set_label("● Recording voice… 0.0s (release or tap to stop)")
            self.ptt_banner.set_visible(True)
            self._ptt_timer_id = GLib.timeout_add(150, self._update_ptt_timer)
        else:
            self.toast_overlay.add_toast(Adw.Toast(title="Microphone capture unavailable"))
        return False

    def _update_ptt_timer(self) -> bool:
        if self._cleaned_up or not self._ptt_active or not self.recorder.is_recording:
            self._ptt_timer_id = None
            return False
        sec = self.recorder.elapsed_seconds()
        if sec >= 60.0:
            self._stop_ptt_recording()
            return False
        self.ptt_banner.set_label(f"● Recording voice… {sec:.1f}s (release or tap to stop)")
        return True

    def _stop_ptt_recording(self) -> bool:
        if not self._ptt_active or self._ptt_stopping:
            return False
        self._ptt_active = False
        self._ptt_stopping = True
        if self._ptt_timer_id is not None:
            try:
                GLib.source_remove(self._ptt_timer_id)
            except Exception:
                pass
            self._ptt_timer_id = None
        self.ptt_btn.remove_css_class("ptt-btn-recording")
        self.ptt_btn.add_css_class("ptt-btn")
        self.ptt_banner.set_visible(False)

        def _stop_worker() -> None:
            captured = self.recorder.stop()
            GLib.idle_add(self._finish_ptt_recording, captured)

        threading.Thread(target=_stop_worker, daemon=True).start()
        return False

    def _finish_ptt_recording(self, captured: Optional[Tuple[bytes, float]]) -> bool:
        self._ptt_stopping = False
        if self._cleaned_up:
            return False
        if not captured:
            self.toast_overlay.add_toast(Adw.Toast(title="Hold mic button while speaking"))
            return False
        wav_bytes, dur = captured
        if not get_effective_api_key(self.config):
            self.toast_overlay.add_toast(Adw.Toast(title="Set Gemini API key in Settings first"))
            self.open_settings_dialog()
            return False

        if self.config.get("voice_auto_send", True):
            self._send_multimodal_turn(audio_wav=wav_bytes, audio_duration=dur)
        else:
            self._transcribe_voice_to_entry(wav_bytes)
        return False

    def _transcribe_voice_to_entry(self, wav_bytes: bytes) -> None:
        api_key = get_effective_api_key(self.config)
        model = self.config.get("model", "gemini-3.5-flash-lite")
        self._set_busy(True, "Transcribing voice…")

        def work() -> None:
            try:
                txt = self.gemini.transcribe_audio(api_key, model, wav_bytes)
                err = None
            except Exception as exc:
                txt = ""
                err = str(exc)
            GLib.idle_add(done, txt, err)

        def done(txt: str, err: Optional[str]) -> bool:
            if self._cleaned_up:
                return False
            self._set_busy(False)
            if err:
                self.toast_overlay.add_toast(Adw.Toast(title=err))
            elif txt:
                existing = self.prompt_entry.get_text().strip()
                self.prompt_entry.set_text(f"{existing} {txt}".strip() if existing else txt)
            return False

        threading.Thread(target=work, daemon=True).start()

    def _on_send_text(self) -> None:
        if self._busy or self._send_pending or self._cleaned_up:
            return
        self._send_pending = True
        # Flush/reset OSK IME context without focusing a button that will immediately be disabled
        delegate = self.prompt_entry.get_delegate()
        if delegate is not None and hasattr(delegate, "reset_im_context"):
            try:
                delegate.reset_im_context()
            except Exception:
                pass
        self.set_focus(None)
        GLib.idle_add(self._dispatch_text_turn)

    def _dispatch_text_turn(self) -> bool:
        self._send_pending = False
        if self._cleaned_up:
            return False
        self._send_multimodal_turn(audio_wav=None, audio_duration=0.0)
        return False

    def _set_busy(self, busy: bool, label: str = "Thinking…") -> None:
        self._busy = busy
        self.busy_bar.set_visible(busy)
        self.busy_label.set_text(label)
        if busy:
            self.busy_spinner.start()
            if self.get_focus() in (self.send_btn, self.prompt_entry):
                self.set_focus(None)
        else:
            self.busy_spinner.stop()
        self.send_btn.set_sensitive(not busy)

    def _cancel_active_turn(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()

    def _confirm_sudo_from_worker(self, cmd: str) -> bool:
        ev = threading.Event()
        decision = {"ok": False}

        def show() -> bool:
            dlg = Adw.AlertDialog.new(
                "Allow Root Command?",
                f"Gemini wants to run with sudo:\n\n{cmd}",
            )
            dlg.add_response("deny", "Deny")
            dlg.add_response("allow", "Run with sudo")
            dlg.set_default_response("deny")
            dlg.set_close_response("deny")
            dlg.set_response_appearance("allow", Adw.ResponseAppearance.DESTRUCTIVE)

            def on_resp(_d, resp: str) -> None:
                decision["ok"] = (resp == "allow")
                ev.set()

            dlg.connect("response", on_resp)
            dlg.present(self)
            return False

        GLib.idle_add(show)
        ev.wait()
        return decision["ok"]

    def _send_multimodal_turn(
        self,
        audio_wav: Optional[bytes],
        audio_duration: float,
    ) -> None:
        if self._busy:
            self.toast_overlay.add_toast(Adw.Toast(title="Still waiting for Gemini…"))
            return
        self.config = load_config()
        api_key = get_effective_api_key(self.config)
        if not api_key:
            self.toast_overlay.add_toast(Adw.Toast(title="Enter your Gemini API key in Settings"))
            self.open_settings_dialog()
            return

        text = self.prompt_entry.get_text().strip()
        imgs = [b for b, _lbl in self._attachments]
        img_labels = [_lbl for _b, _lbl in self._attachments]
        if not text and not imgs and audio_wav is None:
            self.toast_overlay.add_toast(Adw.Toast(title="Type a prompt, hold mic, or attach a photo"))
            self.prompt_entry.grab_focus()
            return

        open_ctx = None
        badges: List[str] = []
        if audio_wav is not None:
            badges.append(f"Voice {audio_duration:.1f}s")
        for lbl in img_labels:
            badges.append(f"Photo: {lbl}")
        if self._open_file is not None and self.attach_file_btn.get_active():
            start_it = self.source_buffer.get_start_iter()
            end_it = self.source_buffer.get_end_iter()
            fcontent = self.source_buffer.get_text(start_it, end_it, True)
            open_ctx = (str(self._open_file), fcontent)
            badges.append(f"File: {self._open_file.name}")

        user_parts = self.gemini.build_user_parts(
            prompt_text=text,
            images_jpeg=imgs,
            audio_wav=audio_wav,
            open_file_context=open_ctx,
        )

        self._record_and_append_message("user", text or "(Voice / Camera input)", badges=badges)
        self.prompt_entry.set_text("")
        self._clear_attachment_chips()

        model = self.config.get("model", "gemini-3.5-flash-lite")
        ws = self.config.get("workspace", str(Path.home()))
        confirm_sudo = bool(self.config.get("confirm_sudo", True))
        self._cancel_event = threading.Event()
        cancel_ev = self._cancel_event
        self._set_busy(True, f"Asking {model}…")

        def work() -> None:
            try:
                res = self.gemini.send_turn(
                    api_key=api_key,
                    model=model,
                    workspace=ws,
                    user_parts=user_parts,
                    confirm_sudo=confirm_sudo,
                    on_confirm_sudo=self._confirm_sudo_from_worker,
                    on_file_changed=lambda p: GLib.idle_add(self._on_external_file_changed, p),
                    on_tool_step=lambda line: GLib.idle_add(self._update_busy_step, line),
                    cancel_event=cancel_ev,
                )
                err = None
            except Exception as exc:
                res = None
                err = str(exc)
            GLib.idle_add(done, res, err)

        def done(res, err: Optional[str]) -> bool:
            if self._cleaned_up:
                return False
            self._set_busy(False)
            self._cancel_event = None
            if err:
                self._record_and_append_message("model", f"Error: {err}")
            elif res is not None:
                self._record_and_append_message("model", res.text, tool_logs=res.tool_logs)
            return False

        threading.Thread(target=work, daemon=True).start()

    def _update_busy_step(self, step_txt: str) -> bool:
        if self._cleaned_up:
            return False
        if self._busy:
            self.busy_label.set_text(step_txt[:80])
        return False

    def _on_external_file_changed(self, path_str: str) -> bool:
        if self._cleaned_up:
            return False
        p = Path(path_str)
        if self._open_file is not None and self._open_file.resolve() == p.resolve() and not self._dirty:
            self._open_file_in_editor(p, switch_tab=False)
        self._refresh_files()
        return False

    def _on_view_changed(self, *_args) -> None:
        if not self._cleaned_up and self.view_stack.get_visible_child_name() == "files":
            self._refresh_files()

    # ------------------------------------------------------------------
    # File Explorer & Code Editor
    # ------------------------------------------------------------------
    def _refresh_files(self) -> None:
        self.files_path_lbl.set_text(str(self._current_dir))
        child = self.files_list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.files_list.remove(child)
            child = nxt

        try:
            entries = sorted(
                self._current_dir.iterdir(),
                key=lambda p: (not p.is_dir(), p.name.startswith("."), p.name.lower()),
            )[:200]
        except Exception as exc:
            row = Adw.ActionRow(title="Cannot list directory", subtitle=str(exc))
            self.files_list.append(row)
            return

        for entry in entries:
            row = Adw.ActionRow(title=entry.name)
            row._pine_path = entry  # type: ignore[attr-defined]
            if entry.is_dir():
                row.add_prefix(Gtk.Image.new_from_icon_name("folder-symbolic"))
                row.set_activatable(True)
            else:
                try:
                    sz = entry.stat().st_size
                    row.set_subtitle(f"{sz} B" if sz < 1024 else f"{sz / 1024:.1f} KiB")
                except Exception:
                    pass
                row.add_prefix(Gtk.Image.new_from_icon_name("text-x-generic-symbolic"))
                row.set_activatable(True)
            self.files_list.append(row)

    def _cd_parent(self) -> None:
        parent = self._current_dir.parent
        if parent != self._current_dir:
            self._current_dir = parent
            self._refresh_files()

    def _on_file_row_activated(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        path: Optional[Path] = getattr(row, "_pine_path", None)
        if path is None:
            return
        if path.is_dir():
            self._current_dir = path
            self._refresh_files()
        else:
            self._open_file_in_editor(path, switch_tab=True)

    def _open_file_in_editor(self, path: Path, switch_tab: bool = False) -> None:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            self.toast_overlay.add_toast(Adw.Toast(title=f"Cannot open file: {exc}"))
            return

        self._open_file = path
        self._suppress_dirty = True
        try:
            lang = self.lang_mgr.guess_language(str(path), None)
            self.source_buffer.set_language(lang)
            self.source_buffer.set_text(text)
            self._dirty = False
            self.editor_file_lbl.set_text(path.name)
            self.editor_dirty_lbl.set_visible(False)
            self.attach_file_btn.set_label(f"Attach {path.name}")
            self.attach_file_btn.set_visible(True)
            self._sync_attach_strip_visibility()
        finally:
            self._suppress_dirty = False

        if switch_tab:
            self.view_stack.set_visible_child_name("editor")

    def _on_editor_changed(self, _buf) -> None:
        if self._suppress_dirty:
            return
        self._dirty = True
        self.editor_dirty_lbl.set_visible(True)

    def save_current_file(self) -> None:
        if self._open_file is None:
            self._on_new_file_dialog(save_existing=True)
            return
        start_it = self.source_buffer.get_start_iter()
        end_it = self.source_buffer.get_end_iter()
        text = self.source_buffer.get_text(start_it, end_it, True)
        try:
            self._open_file.write_text(text, encoding="utf-8")
            self._dirty = False
            self.editor_dirty_lbl.set_visible(False)
            self.toast_overlay.add_toast(Adw.Toast(title=f"Saved {self._open_file.name}"))
            self._refresh_files()
        except Exception as exc:
            self.toast_overlay.add_toast(Adw.Toast(title=f"Save failed: {exc}"))

    def _on_new_file_dialog(self, save_existing: bool = False) -> None:
        dlg = Adw.Dialog(title="New File", content_width=300, content_height=180)
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        c_btn = Gtk.Button(label="Cancel")
        c_btn.connect("clicked", lambda *_: dlg.close())
        hb.pack_start(c_btn)
        ok_btn = Gtk.Button(label="Create")
        ok_btn.add_css_class("suggested-action")
        hb.pack_end(ok_btn)
        tv.add_top_bar(hb)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        grp = Adw.PreferencesGroup()
        row = Adw.EntryRow(title="Filename (e.g. script.py)")
        grp.add(row)
        box.append(grp)
        tv.set_content(box)
        dlg.set_child(tv)

        def create(*_a) -> None:
            name = row.get_text().strip()
            if not name:
                return
            target = self._current_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if save_existing:
                self._open_file = target
                self.save_current_file()
            else:
                if not target.exists():
                    target.write_text("", encoding="utf-8")
                self._open_file_in_editor(target, switch_tab=True)
                self._refresh_files()
            dlg.close()

        row.connect("entry-activated", create)
        ok_btn.connect("clicked", create)
        dlg.present(self)

    def _on_ask_gemini_about_editor(self) -> None:
        if self._open_file is not None:
            self.attach_file_btn.set_active(True)
        self.view_stack.set_visible_child_name("gemini")
        self.prompt_entry.grab_focus()

    # ------------------------------------------------------------------
    # Embedded Terminal (VTE)
    # ------------------------------------------------------------------
    def _spawn_terminal(self, cwd: str) -> None:
        work_dir = cwd if os.path.isdir(cwd) else str(Path.home())

        def on_spawn(term: Vte.Terminal, pid: int, err: Optional[GLib.Error]) -> None:
            if err is None:
                self._vte_pid = pid

        try:
            self.terminal.spawn_async(
                Vte.PtyFlags.DEFAULT,
                work_dir,
                ["/bin/bash"],
                None,
                GLib.SpawnFlags.DEFAULT,
                None,
                -1,
                None,
                on_spawn,
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self._ptt_timer_id is not None:
            try:
                GLib.source_remove(self._ptt_timer_id)
            except Exception:
                pass
            self._ptt_timer_id = None
        self._cancel_active_turn()
        self.recorder.close()
        self.sudo.lock()

    def _on_close_request(self, *_args) -> bool:
        self.cleanup()
        return False


class PineIDEApp(Adw.Application):
    """Single-instance GTK4/Adwaita application for PineIDE."""

    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._initial_path: Optional[str] = None
        self._css_loaded = False

    def _ensure_css(self) -> None:
        if self._css_loaded:
            return
        css_path = Path(__file__).with_name("style.css")
        if css_path.exists():
            provider = Gtk.CssProvider()
            provider.load_from_path(str(css_path))
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(
                    display,
                    provider,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
                )
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        self._css_loaded = True

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        args = command_line.get_arguments()
        if len(args) > 1 and args[1].strip():
            self._initial_path = args[1].strip()
        self.activate()
        return 0

    def do_activate(self) -> None:
        self._ensure_css()
        win = self.get_active_window()
        if win is None:
            win = PineIDEWindow(self, initial_path=self._initial_path)
            self._initial_path = None
            win.present()
        else:
            win.present()

    def quit_cleanly(self) -> None:
        win = self.get_active_window()
        if isinstance(win, PineIDEWindow):
            win.cleanup()
        self.quit()
