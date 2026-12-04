//! Entry point for PineNews: mobile RSS/Atom aggregator with bias, ownership & blindspots.

mod cluster;
mod feed;
mod sources;
mod ui;

use adw::prelude::*;
use gtk4::gio;
use libadwaita as adw;
use std::env;
use std::process;

fn run_dump_live() {
    let rep = feed::fetch_all_feeds();
    let stories = cluster::build_story_clusters(&rep.articles);
    let multi = stories.iter().filter(|s| s.articles.len() >= 2).count();
    let blind = stories.iter().filter(|s| s.blindspot.is_blindspot()).count();
    println!(
        "feeds_ok={}/{} articles={} clusters={} multi_source={} blindspots={}",
        rep.feeds_ok,
        rep.feeds_total,
        rep.articles.len(),
        stories.len(),
        multi,
        blind
    );
    for (i, st) in stories.iter().take(8).enumerate() {
        let badge = st.blindspot.badge_label().unwrap_or("Single/Center");
        println!(
            "  #{:02} [{} srcs | L:{}% C:{}% R:{}% | {}] {}",
            i + 1,
            st.articles.len(),
            st.bucket_pcts[0],
            st.bucket_pcts[1],
            st.bucket_pcts[2],
            badge,
            st.headline
        );
    }
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.iter().any(|a| a == "--dump-live") {
        run_dump_live();
        process::exit(0);
    }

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
        let state = ui::PineNewsState::new(app);
        state.present();
        if smoke_test {
            state.start_smoke_test(app);
        }
    });

    let exit = app.run_with_args::<&str>(&[]);
    process::exit(exit.into());
}
