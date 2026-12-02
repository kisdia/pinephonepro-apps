//! Entrypoint for PinePDF: fast native Rust + Poppler PDF viewer for PinePhone Pro.

mod config;
mod pdf;
mod ui;
mod worker;

use adw::prelude::*;
use gtk4::gio;
use gtk4::glib;
use libadwaita as adw;
use std::cell::RefCell;
use std::env;
use std::path::PathBuf;
use std::rc::Rc;

use crate::ui::{load_css, PinePdfState, APP_ID};

fn main() -> glib::ExitCode {
    if env::var_os("GDK_BACKEND").is_none() {
        unsafe { env::set_var("GDK_BACKEND", "wayland,x11") };
    }

    let raw_args: Vec<String> = env::args().collect();
    let smoke_test = raw_args.iter().any(|a| a == "--smoke-test");

    let app_id = if smoke_test {
        "org.pinephone.PinePDF.SmokeTest"
    } else {
        APP_ID
    };

    let app = adw::Application::builder()
        .application_id(app_id)
        .flags(gio::ApplicationFlags::HANDLES_OPEN)
        .build();

    let state_slot: Rc<RefCell<Option<PinePdfState>>> = Rc::new(RefCell::new(None));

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
            let st = PinePdfState::new(app, None);
            *slot_act.borrow_mut() = Some(st.clone());
            st
        };
        state.present();

        if smoke_test {
            state.start_smoke_test(app);
        }
    });

    let slot_open = state_slot.clone();
    app.connect_open(move |app, files, _hint| {
        let first_path: Option<PathBuf> = files.iter().find_map(|f| f.path());
        let existing = slot_open.borrow().clone();
        let state = match existing {
            Some(st) => {
                if let Some(ref p) = first_path {
                    st.open_file(p.clone(), None);
                }
                st
            }
            None => {
                let st = PinePdfState::new(app, first_path);
                *slot_open.borrow_mut() = Some(st.clone());
                st
            }
        };
        state.present();
    });

    let filtered_args: Vec<String> = raw_args
        .into_iter()
        .filter(|a| a != "--smoke-test")
        .collect();
    app.run_with_args(&filtered_args)
}
