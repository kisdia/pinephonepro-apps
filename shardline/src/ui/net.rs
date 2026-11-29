//! Phase 2 Serverless P2P Sync, LAN Peers, Relay Sync, Order Book, Colonies, & Merkle Chronicle.

use std::sync::mpsc::{self, Receiver};
use std::thread;

use eframe::egui::{self, Color32};

use crate::audio::{AudioEngine, SfxKind};
use crate::identity::PlayerIdentity;
use crate::net::{P2pNode, sync_with_relay, sync_with_tcp_peer};
use crate::sim::{SyncPayload, WorldState, verify_event_chain};

pub struct NetUiState {
    pub peer_addr: String,
    pub sync_rx: Option<Receiver<Result<(String, SyncPayload), String>>>,
    pub syncing: bool,
}

impl Default for NetUiState {
    fn default() -> Self {
        Self {
            peer_addr: "127.0.0.1:41732".to_string(),
            sync_rx: None,
            syncing: false,
        }
    }
}

pub fn render(
    ui: &mut egui::Ui,
    world: &mut WorldState,
    identity: &PlayerIdentity,
    p2p: &P2pNode,
    ui_state: &mut NetUiState,
    banner: &mut String,
    audio: &AudioEngine,
    dirty: &mut bool,
) {
    // Poll any completed background TCP/Relay sync call
    if let Some(rx) = &ui_state.sync_rx {
        if let Ok(res) = rx.try_recv() {
            ui_state.syncing = false;
            ui_state.sync_rx = None;
            match res {
                Ok((label, payload)) => {
                    let stats = world.merge_remote_sync(&payload);
                    *banner = format!(
                        "{label}: +{} events, +{} orders ({} rejected)",
                        stats.accepted_events, stats.accepted_orders, stats.rejected_events
                    );
                    audio.play(SfxKind::TradeChime);
                    *dirty = true;
                }
                Err(err) => {
                    audio.play(SfxKind::ErrorBuzz);
                    *banner = err;
                }
            }
        }
    }

    // Ed25519 Identity & P2P Node Status
    let time = ui.ctx().input(|i| i.time);
    egui::Frame::group(ui.style())
        .inner_margin(8.0)
        .show(ui, |ui| {
            let chain_ok = verify_event_chain(&world.event_chain);
            ui.horizontal_wrapped(|ui| {
                let (b_rect, _) = ui.allocate_exact_size(egui::Vec2::splat(10.0_f32), egui::Sense::hover());
                let pulse = 0.6_f32 + 0.4_f32 * ((time as f32 * 4.2_f32).sin());
                let dot_c = if ui_state.syncing {
                    Color32::from_rgba_unmultiplied(96, 225, 255, (pulse * 255.0_f32) as u8)
                } else {
                    Color32::from_rgba_unmultiplied(74, 222, 128, (pulse * 220.0_f32) as u8)
                };
                ui.painter().circle_filled(b_rect.center(), 3.4_f32, dot_c);
                ui.label(egui::RichText::new("Serverless P2P Mesh").strong());
                ui.colored_label(
                    if chain_ok { Color32::from_rgb(74, 222, 128) } else { Color32::from_rgb(248, 113, 113) },
                    if chain_ok {
                        format!("Ed25519+SHA256 Verified ({})", world.event_chain.len())
                    } else {
                        "Chain Corrupted!".to_string()
                    },
                );
            });
            ui.label(
                egui::RichText::new(format!(
                    "DID: {} · TCP Gossip :{} · Peers seen: {}",
                    identity.player_id,
                    p2p.tcp_port(),
                    world.remote_peers_seen.len()
                ))
                .small()
                .color(Color32::from_rgb(165, 180, 200)),
            );

            // Discovered LAN peers
            let lan_peers = p2p.discovered_peers();
            if !lan_peers.is_empty() {
                ui.horizontal_wrapped(|ui| {
                    ui.label(egui::RichText::new("LAN:").small());
                    for addr in lan_peers {
                        if ui.small_button(&addr).clicked() {
                            ui_state.peer_addr = addr;
                        }
                    }
                });
            }

            // Direct Peer Sync
            let edit_w = (ui.available_width() - 130.0_f32).clamp(80.0_f32, 160.0_f32);
            ui.horizontal_wrapped(|ui| {
                ui.label("Peer:");
                ui.add(egui::TextEdit::singleline(&mut ui_state.peer_addr).desired_width(edit_w));
                if ui.add_enabled(!ui_state.syncing, egui::Button::new("Sync Peer")).clicked() {
                    audio.play(SfxKind::ScanPing);
                    let addr = ui_state.peer_addr.clone();
                    let outbound = world.build_sync_payload();
                    let (tx, rx) = mpsc::channel();
                    ui_state.sync_rx = Some(rx);
                    ui_state.syncing = true;
                    thread::spawn(move || {
                        let res = sync_with_tcp_peer(&addr, &outbound)
                            .map(|p| (format!("Synced {addr}"), p));
                        let _ = tx.send(res);
                    });
                }
            });

            // Relay Sync
            ui.horizontal_wrapped(|ui| {
                ui.label("Relay:");
                ui.add(egui::TextEdit::singleline(&mut world.relay_url).desired_width(edit_w));
                if ui.add_enabled(!ui_state.syncing, egui::Button::new("Sync Relay")).clicked() {
                    audio.play(SfxKind::ScanPing);
                    let addr = world.relay_url.clone();
                    let outbound = world.build_sync_payload();
                    let (tx, rx) = mpsc::channel();
                    ui_state.sync_rx = Some(rx);
                    ui_state.syncing = true;
                    thread::spawn(move || {
                        let res = sync_with_relay(&addr, &outbound)
                            .map(|p| (format!("Relay {addr}"), p));
                        let _ = tx.send(res);
                    });
                }
                if ui.small_button("+1 Tick").clicked() {
                    world.advance_tick();
                    *banner = format!("Tick #{} simulated.", world.tick);
                    audio.play(SfxKind::TabClick);
                    *dirty = true;
                }
            });
        });

    ui.add_space(6.0);

    // Regional Order Book (Local + P2P Orders)
    let open_orders: Vec<_> = world.market_orders.iter().filter(|o| !o.filled).cloned().collect();
    egui::Frame::group(ui.style())
        .inner_margin(8.0)
        .show(ui, |ui| {
            ui.label(egui::RichText::new(format!("EVE Regional Order Book ({} open)", open_orders.len())).strong());
            if open_orders.is_empty() {
                ui.label(egui::RichText::new("No open orders. Post one in Cargo -> Resources.").small());
            } else {
                for ord in open_orders.iter().take(10) {
                    ui.horizontal_wrapped(|ui| {
                        let verb = if ord.is_buy { "BUY" } else { "SELL" };
                        ui.label(format!(
                            "{verb} {}x {} @ {}cr ({})",
                            ord.qty,
                            ord.resource.short(),
                            ord.unit_price,
                            ord.system_name
                        ));
                        if ui.small_button("Fill").clicked() {
                            match world.fill_market_order(Some(identity), &ord.id) {
                                Ok(m) => { *banner = m; audio.play(SfxKind::TradeChime); *dirty = true; }
                                Err(e) => { audio.play(SfxKind::ErrorBuzz); *banner = e; }
                            }
                        }
                    });
                }
            }
        });

    ui.add_space(6.0);

    // Transport Network & Automaton Colonies
    egui::Frame::group(ui.style())
        .inner_margin(8.0)
        .show(ui, |ui| {
            ui.label(egui::RichText::new(format!("Routes ({}) · Automaton Colonies ({})", world.routes.len(), world.outposts.len())).strong());
            for r in &world.routes {
                ui.label(format!(
                    "• {}: {} <-> {} [{}% · {} runs · +{}cr]",
                    r.kind.label(), r.from_name, r.to_name, r.progress, r.total_deliveries, r.total_tolls_earned
                ));
            }
            for o in &world.outposts {
                ui.label(format!(
                    "• {} · {} · {} automatons · {}% · Lab T{}",
                    o.name, o.resource.label(), o.automatons, o.morale, o.lab_level
                ));
            }
        });

    ui.add_space(6.0);

    // World Chronicle
    egui::Frame::group(ui.style())
        .inner_margin(8.0)
        .show(ui, |ui| {
            ui.label(egui::RichText::new("World Chronicle").strong());
            for entry in world.chronicle.iter().rev().take(24) {
                ui.label(egui::RichText::new(entry).small());
            }
        });
}
