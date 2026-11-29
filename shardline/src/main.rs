//! Entry point for SHARDLINE native Wayland game (and optional `--relay` P2P server).

use eframe::egui;
use shardline::identity::PlayerIdentity;
use shardline::net::{DEFAULT_RELAY_PORT, run_relay_server};
use shardline::sim::{WorldState, verify_event_chain};
use shardline::tcg::{BattleState, EncounterKind};
use shardline::ui::ShardlineApp;

fn run_engine_self_check() {
    let id = PlayerIdentity::from_seed_label("smoke-check");
    let mut w = WorldState::new_genesis();
    w.bind_identity(&id);
    w.scan_current_sector(Some(&id));
    w.build_outpost(Some(&id), 1, 1).expect("automaton outpost build");
    w.advance_tick();
    assert!(verify_event_chain(&w.event_chain), "event chain invalid");
    let bonuses = w.ship_combat_bonuses();
    let deck = w.active_deck();
    let enc = w.sample_wild_encounter();
    let mut b = BattleState::new_with_bonuses(deck, enc, 42, w.next_uid, bonuses);
    let _ = b.use_hero_power();
    b.end_turn();
    assert_eq!(b.turn, 2);
    let bounds = ShardlineApp::verify_layout_bounds();
    println!("LAYOUT_BOUNDS_OK {:?}", bounds);
    let _ = EncounterKind::ArenaSkirmish;
}

fn main() -> eframe::Result<()> {
    let args: Vec<String> = std::env::args().collect();

    if args.iter().any(|a| a == "--relay") {
        let port = args
            .windows(2)
            .find(|w| w[0] == "--port")
            .and_then(|w| w[1].parse::<u16>().ok())
            .unwrap_or(DEFAULT_RELAY_PORT);
        if let Err(err) = run_relay_server(port) {
            eprintln!("{err}");
            std::process::exit(1);
        }
        return Ok(());
    }

    let smoke_test = args.iter().any(|a| a == "--smoke-test");
    if smoke_test {
        run_engine_self_check();
    }

    let viewport = egui::ViewportBuilder::default()
        .with_app_id("org.pinephone.Shardline")
        .with_title("SHARDLINE")
        .with_decorations(false)
        .with_maximized(true)
        .with_resizable(true);

    let options = eframe::NativeOptions {
        viewport,
        hardware_acceleration: eframe::HardwareAcceleration::Preferred,
        ..Default::default()
    };

    eframe::run_native(
        "SHARDLINE",
        options,
        Box::new(move |_cc| Ok(Box::new(ShardlineApp::new(smoke_test)))),
    )
}
