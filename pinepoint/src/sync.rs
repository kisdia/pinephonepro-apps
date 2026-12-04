//! Local GPS-proximity cell-to-cell P2P sync (`<= 150m` physical Haversine gate over LAN/Hotspot TCP).

use crate::geo::{haversine_meters, GeoPoint};
use crate::state::{CellState, Operative};
use serde::{Deserialize, Serialize};
use std::io::{BufRead, BufReader, Write};
use std::net::{TcpListener, TcpStream};
use std::time::Duration;

pub const DEFAULT_SYNC_PORT: u16 = 47719;
pub const MAX_PROXIMITY_METERS: f64 = 150.0;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SyncPayload {
    pub cell_name: String,
    pub gps: GeoPoint,
    pub discovered_regions: Vec<String>,
    pub gift_salvage: u32,
    pub gift_alloys: u32,
    pub transfer_operative: Option<Operative>,
}

#[derive(Debug, Clone)]
pub struct SyncOutcome {
    pub peer: SyncPayload,
    pub distance_m: f64,
}

impl SyncPayload {
    pub fn from_cell(
        cell: &CellState,
        gift_salvage: u32,
        gift_alloys: u32,
        transfer_operative: Option<Operative>,
    ) -> Self {
        Self {
            cell_name: cell.cell_name.clone(),
            gps: cell.current_gps,
            discovered_regions: cell.discovered_regions.clone(),
            gift_salvage: gift_salvage.min(cell.resources.salvage),
            gift_alloys: gift_alloys.min(cell.resources.alloys),
            transfer_operative,
        }
    }
}

fn exchange_over_stream(mut stream: TcpStream, local: &SyncPayload) -> Result<SyncOutcome, String> {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(10)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(10)));

    let mut line_out = serde_json::to_string(local).map_err(|e| format!("Encode failed: {e}"))?;
    line_out.push('\n');
    stream
        .write_all(line_out.as_bytes())
        .map_err(|e| format!("Send failed: {e}"))?;
    let _ = stream.flush();

    let mut reader = BufReader::new(stream);
    let mut line_in = String::new();
    reader
        .read_line(&mut line_in)
        .map_err(|e| format!("Read peer failed: {e}"))?;
    if line_in.trim().is_empty() {
        return Err("Peer disconnected without payload".to_string());
    }

    let peer: SyncPayload =
        serde_json::from_str(line_in.trim()).map_err(|e| format!("Invalid peer data: {e}"))?;
    let dist = haversine_meters(local.gps, peer.gps);
    if dist > MAX_PROXIMITY_METERS {
        return Err(format!(
            "Proximity check failed: peer is {:.0}m away (must be <= {:.0}m).",
            dist, MAX_PROXIMITY_METERS
        ));
    }
    Ok(SyncOutcome {
        peer,
        distance_m: dist,
    })
}

pub fn host_sync_once(bind_addr: &str, local: SyncPayload) -> Result<SyncOutcome, String> {
    let listener =
        TcpListener::bind(bind_addr).map_err(|e| format!("Bind {bind_addr} failed: {e}"))?;
    let (stream, _addr) = listener
        .accept()
        .map_err(|e| format!("Accept failed: {e}"))?;
    exchange_over_stream(stream, &local)
}

pub fn connect_sync_peer(peer_addr: &str, local: SyncPayload) -> Result<SyncOutcome, String> {
    let stream =
        TcpStream::connect(peer_addr).map_err(|e| format!("Connect {peer_addr} failed: {e}"))?;
    exchange_over_stream(stream, &local)
}

/// Apply synced world knowledge, resources, and operative exchange into `cell`.
pub fn apply_sync_outcome(
    cell: &mut CellState,
    outcome: &SyncOutcome,
    sent_salvage: u32,
    sent_alloys: u32,
    sent_op_id: Option<&str>,
) -> String {
    let mut new_regions = 0u32;
    for reg in &outcome.peer.discovered_regions {
        if !cell.discovered_regions.iter().any(|r| r == reg) {
            cell.discovered_regions.push(reg.clone());
            new_regions += 1;
        }
    }
    let intel_bonus = new_regions * 4 + 2;
    cell.resources.intel += intel_bonus;

    let actual_sent_s = sent_salvage.min(cell.resources.salvage);
    let actual_sent_a = sent_alloys.min(cell.resources.alloys);
    cell.resources.salvage = cell.resources.salvage - actual_sent_s + outcome.peer.gift_salvage;
    cell.resources.alloys = cell.resources.alloys - actual_sent_a + outcome.peer.gift_alloys;

    if let Some(op_id) = sent_op_id {
        if cell.operatives.len() > 1 {
            cell.operatives.retain(|o| o.id != op_id);
        }
    }
    let mut op_note = String::new();
    if let Some(ref incoming) = outcome.peer.transfer_operative {
        if cell.operatives.len() < 8 {
            let mut copy = incoming.clone();
            copy.id = format!("op_{}", cell.next_op_seq);
            cell.next_op_seq += 1;
            op_note = format!(" · Received operative {}", copy.name);
            cell.operatives.push(copy);
        }
    }

    format!(
        "Synced with {} ({:.0}m): +{new_regions} regions (+{intel_bonus} Intel), +{} Salvage, +{} Alloys{op_note}",
        outcome.peer.cell_name,
        outcome.distance_m,
        outcome.peer.gift_salvage,
        outcome.peer.gift_alloys
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geo::offset_point;
    use std::thread;

    #[test]
    fn proximity_sync_succeeds_within_150m_and_rejects_beyond() {
        let mut cell_a = CellState::default();
        cell_a.cell_name = "AlphaCell".to_string();
        let initial_ops = cell_a.operatives.len();
        let mut cell_b = CellState::default();
        cell_b.cell_name = "BetaCell".to_string();
        cell_b.discovered_regions.push("Japan".to_string());
        cell_b.current_gps = offset_point(cell_a.current_gps, 45.0, 0.0); // 45m -> allowed!

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap().to_string();
        let pay_a = SyncPayload::from_cell(&cell_a, 5, 1, None);
        let op_transfer = cell_b.operatives[0].clone();
        let pay_b = SyncPayload::from_cell(&cell_b, 6, 2, Some(op_transfer));

        let srv = thread::spawn(move || {
            let (s, _) = listener.accept().unwrap();
            exchange_over_stream(s, &pay_a)
        });
        let res_b = connect_sync_peer(&addr, pay_b).expect("Expected <=150m sync success");
        let res_a = srv.join().unwrap().expect("Host should succeed <=150m");

        let msg = apply_sync_outcome(&mut cell_a, &res_a, 5, 1, None);
        assert!(msg.contains("BetaCell"));
        assert!(cell_a.discovered_regions.contains(&"Japan".to_string()));
        assert_eq!(cell_a.operatives.len(), initial_ops + 1);
        assert_eq!(res_b.peer.cell_name, "AlphaCell");

        // Now test >150m rejection (250m apart)
        cell_b.current_gps = offset_point(cell_a.current_gps, 250.0, 0.0);
        let listener2 = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr2 = listener2.local_addr().unwrap().to_string();
        let pay_a2 = SyncPayload::from_cell(&cell_a, 0, 0, None);
        let pay_b2 = SyncPayload::from_cell(&cell_b, 0, 0, None);
        let srv2 = thread::spawn(move || {
            let (s, _) = listener2.accept().unwrap();
            exchange_over_stream(s, &pay_a2)
        });
        let rej_b = connect_sync_peer(&addr2, pay_b2);
        let rej_a = srv2.join().unwrap();
        assert!(rej_b.is_err() && rej_a.is_err(), "Sync >150m must be rejected");
    }
}
