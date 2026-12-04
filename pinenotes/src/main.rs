//! Ultra-fast single-page pure-Rust note pad for PinePhone Pro.

mod storage;
mod ui;

use adw::prelude::*;
use gtk4::gio;
use libadwaita as adw;
use std::env;
use std::process;

fn main() {
    let args: Vec<String> = env::args().collect();
    let smoke_p1 = args.iter().any(|a| a == "--smoke-test");
    let smoke_p2 = args.iter().any(|a| a == "--smoke-verify-reload");

    let app = adw::Application::builder()
        .application_id(ui::APP_ID)
        .flags(gio::ApplicationFlags::NON_UNIQUE)
        .build();

    app.connect_startup(|_| {
        adw::init().expect("libadwaita init");
        ui::load_css();
    });

    app.connect_activate(move |app| {
        let state = ui::PineNotesState::new(app);
        state.present();
        if smoke_p1 {
            state.start_smoke_phase1(app);
        } else if smoke_p2 {
            state.start_smoke_phase2(app);
        }
    });

    let exit = app.run_with_args::<&str>(&[]);
    process::exit(exit.into());
}
