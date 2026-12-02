//! Entrypoint for PineGuard: stationary motion-detection security camera in Rust.

mod camera;
mod config;
mod motion;
mod ui;
mod wakelock;

use adw::prelude::*;
use gtk4::glib;
use libadwaita as adw;
use std::cell::RefCell;
use std::env;
use std::rc::Rc;

use crate::camera::init_gstreamer;
use crate::ui::{load_css, PineGuardState, APP_ID};

fn main() -> glib::ExitCode {
    if env::var_os("GDK_BACKEND").is_none() {
        unsafe { env::set_var("GDK_BACKEND", "wayland,x11") };
    }
    init_gstreamer();

    let raw_args: Vec<String> = env::args().collect();
    let smoke_test = raw_args.iter().any(|a| a == "--smoke-test");
    if smoke_test {
        unsafe {
            env::set_var("PINEGUARD_TEST_SOURCE", "1");
            env::set_var("PINEGUARD_SKIP_WAKELOCK", "1");
            env::set_var("PINEGUARD_SILENT_TEST", "1");
        }
    }

    let app_id = if smoke_test {
        "org.pinephone.PineGuard.SmokeTest"
    } else {
        APP_ID
    };

    let app = adw::Application::builder().application_id(app_id).build();
    let state_slot: Rc<RefCell<Option<PineGuardState>>> = Rc::new(RefCell::new(None));

    app.connect_startup(|_| {
        adw::StyleManager::default().set_color_scheme(adw::ColorScheme::ForceDark);
        load_css();
    });

    let slot_act = state_slot.clone();
    app.connect_activate(move |app| {
        let existing = slot_act.borrow().clone();
        let state = if let Some(st) = existing {
            st
        } else {
            let st = PineGuardState::new(app);
            *slot_act.borrow_mut() = Some(st.clone());
            st
        };
        state.present();

        if smoke_test {
            state.start_smoke_test(app);
        }
    });

    let filtered_args: Vec<String> = raw_args
        .into_iter()
        .filter(|a| a != "--smoke-test")
        .collect();
    app.run_with_args(&filtered_args)
}
