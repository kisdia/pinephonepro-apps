//! Native Rust GTK4 + Libadwaita + WebKitGTK 6.0 entrypoint for PineBrowse.

mod adblock;
mod config;
mod ui;

use adw::prelude::*;
use gtk4::gio;
use gtk4::glib;
use libadwaita as adw;
use std::cell::RefCell;
use std::env;
use std::rc::Rc;

use crate::config::HOME_URI;
use crate::ui::{load_css, PineBrowseState, APP_ID};

fn main() -> glib::ExitCode {
    // Avoid RK3399 Panfrost + wlroots/phoc DMA-BUF compositor crashes in WebKitGTK 6.0
    if env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_none() {
        unsafe { env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1") };
    }
    if env::var_os("GDK_BACKEND").is_none() {
        unsafe { env::set_var("GDK_BACKEND", "wayland,x11") };
    }

    let raw_args: Vec<String> = env::args().collect();
    let smoke_test = raw_args.iter().any(|a| a == "--smoke-test");

    let app_id = if smoke_test {
        "org.pinephone.PineBrowse.SmokeTest"
    } else {
        APP_ID
    };

    let app = adw::Application::builder()
        .application_id(app_id)
        .flags(gio::ApplicationFlags::HANDLES_OPEN)
        .build();

    let state_slot: Rc<RefCell<Option<PineBrowseState>>> = Rc::new(RefCell::new(None));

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
            let st = PineBrowseState::new(app, None);
            *slot_act.borrow_mut() = Some(st.clone());
            st
        };
        state.present();

        if smoke_test {
            let st_check = state.clone();
            let app_quit = app.clone();
            glib::timeout_add_local_once(std::time::Duration::from_millis(250), move || {
                st_check.run_smoke_assertions();
                println!("PINEBROWSE_RUST_SMOKE_OK");
                st_check.close_cleanly();
                app_quit.quit();
            });
        }
    });

    let slot_open = state_slot.clone();
    app.connect_open(move |app, files, _hint| {
        let mut uris: Vec<String> = files.iter().map(|f| f.uri().to_string()).collect();
        let existing = slot_open.borrow().clone();
        let state = match existing {
            Some(st) => st,
            None => {
                let first = uris.first().map(String::as_str).or(Some(HOME_URI));
                let st = PineBrowseState::new(app, first);
                if !uris.is_empty() {
                    uris.remove(0);
                }
                *slot_open.borrow_mut() = Some(st.clone());
                st
            }
        };
        for uri in uris {
            state.open_new_tab(&uri, true);
        }
        state.present();
    });

    let filtered_args: Vec<String> = raw_args
        .into_iter()
        .filter(|a| a != "--smoke-test")
        .collect();
    app.run_with_args(&filtered_args)
}
