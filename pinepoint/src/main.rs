//! Entry point for PinePoint: Location-Based X-COM Resistance Game for PinePhone Pro.

mod geo;
mod osm;
mod state;
mod sync;
mod tactical;
mod ui;

use adw::prelude::*;
use gtk4::gio;
use libadwaita as adw;
use std::env;
use std::process;

fn main() {
    let args: Vec<String> = env::args().collect();
    let smoke_test = args.iter().any(|a| a == "--smoke-test");

    let app = adw::Application::builder()
        .application_id(ui::APP_ID)
        .flags(gio::ApplicationFlags::NON_UNIQUE)
        .build();

    app.connect_startup(|_| {
        adw::init().expect("libadwaita init");
        ui::load_css();
    });

    app.connect_activate(move |app| {
        let state = ui::PinePointState::new(app);
        state.present();
        if smoke_test {
            state.start_smoke_test(app);
        }
    });

    let exit = app.run_with_args::<&str>(&[]);
    process::exit(exit.into());
}
