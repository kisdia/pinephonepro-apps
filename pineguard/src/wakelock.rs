//! Keep-awake inhibitor (GTK inhibit + systemd-inhibit) so PineGuard stays open monitoring motion.

use gtk4::prelude::*;
use libadwaita as adw;
use std::env;
use std::process::{Child, Command, Stdio};

pub struct WakeLock {
    app: adw::Application,
    gtk_cookie: Option<u32>,
    inhibit_child: Option<Child>,
    active: bool,
}

impl WakeLock {
    pub fn new(app: &adw::Application) -> Self {
        Self {
            app: app.clone(),
            gtk_cookie: None,
            inhibit_child: None,
            active: false,
        }
    }

    pub fn acquire(&mut self, window: &adw::ApplicationWindow) {
        if self.active {
            return;
        }
        self.active = true;
        if env::var("PINEGUARD_SKIP_WAKELOCK").is_ok_and(|v| v == "1") {
            return;
        }

        let flags = gtk4::ApplicationInhibitFlags::IDLE | gtk4::ApplicationInhibitFlags::SUSPEND;
        let cookie = self
            .app
            .inhibit(Some(window), flags, Some("PineGuard motion monitoring"));
        if cookie != 0 {
            self.gtk_cookie = Some(cookie);
        }

        if let Ok(child) = Command::new("systemd-inhibit")
            .args([
                "--what=idle:sleep:handle-lid-switch",
                "--who=PineGuard",
                "--why=Security camera motion detection",
                "--mode=block",
                "cat",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        {
            self.inhibit_child = Some(child);
        }
    }

    pub fn release(&mut self) {
        self.active = false;
        if let Some(cookie) = self.gtk_cookie.take() {
            self.app.uninhibit(cookie);
        }
        if let Some(mut ch) = self.inhibit_child.take() {
            let _ = ch.kill();
            let _ = ch.wait();
        }
    }
}

impl Drop for WakeLock {
    fn drop(&mut self) {
        self.release();
    }
}
