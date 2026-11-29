//! Serverless Phase 2 P2P networking: LAN UDP discovery, direct TCP Merkle gossip,
//! and optional lightweight TCP store-and-forward relay mode (`--relay`).

use std::collections::HashSet;
use std::io::{BufRead, BufReader, Write};
use std::net::{SocketAddr, TcpListener, TcpStream, UdpSocket};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::identity::verify_signature;
use crate::sim::{SyncPayload, verify_envelope_signature};

pub const DEFAULT_UDP_PORT: u16 = 41731;
pub const DEFAULT_TCP_PORT: u16 = 41732;
pub const DEFAULT_RELAY_PORT: u16 = 41733;

#[derive(Clone, Debug, Serialize, Deserialize)]
struct UdpBeacon {
    proto: String,
    player_id: String,
    tcp_port: u16,
    sector: (i32, i32),
}

pub struct P2pNode {
    tcp_port: u16,
    stop_flag: Arc<AtomicBool>,
    outbound: Arc<Mutex<SyncPayload>>,
    incoming: Arc<Mutex<Vec<SyncPayload>>>,
    peers: Arc<Mutex<Vec<String>>>,
}

impl P2pNode {
    pub fn start(initial: SyncPayload) -> Self {
        Self::start_on_port(DEFAULT_TCP_PORT, initial, true)
    }

    pub fn start_on_port(preferred_tcp_port: u16, initial: SyncPayload, enable_udp: bool) -> Self {
        let stop_flag = Arc::new(AtomicBool::new(false));
        let outbound = Arc::new(Mutex::new(initial));
        let incoming: Arc<Mutex<Vec<SyncPayload>>> = Arc::new(Mutex::new(Vec::new()));
        let peers: Arc<Mutex<Vec<String>>> = Arc::new(Mutex::new(Vec::new()));

        let listener = TcpListener::bind(("0.0.0.0", preferred_tcp_port))
            .or_else(|_| TcpListener::bind(("0.0.0.0", 0)));
        let tcp_port = match &listener {
            Ok(l) => l.local_addr().map(|a| a.port()).unwrap_or(0),
            Err(_) => 0,
        };

        if let Ok(listener) = listener {
            let _ = listener.set_nonblocking(true);
            let sf = Arc::clone(&stop_flag);
            let out_ref = Arc::clone(&outbound);
            let in_ref = Arc::clone(&incoming);
            let peers_ref = Arc::clone(&peers);
            thread::spawn(move || {
                while !sf.load(Ordering::Relaxed) {
                    match listener.accept() {
                        Ok((stream, addr)) => {
                            let peer_str = addr.ip().to_string();
                            if let Ok(mut pl) = peers_ref.lock() {
                                if !pl.iter().any(|p| p.starts_with(&peer_str)) && pl.len() < 32 {
                                    pl.push(format!("{}:{}", addr.ip(), preferred_tcp_port));
                                }
                            }
                            let reply = out_ref.lock().map(|g| g.clone()).ok();
                            if let Some(rep) = reply {
                                if let Some(remote) = exchange_on_accepted_stream(stream, &rep) {
                                    if let Ok(mut q) = in_ref.lock() {
                                        q.push(remote);
                                    }
                                }
                            }
                        }
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                            thread::sleep(Duration::from_millis(80));
                        }
                        Err(_) => {
                            thread::sleep(Duration::from_millis(120));
                        }
                    }
                }
            });
        }

        if enable_udp && tcp_port > 0 {
            let sf = Arc::clone(&stop_flag);
            let out_ref = Arc::clone(&outbound);
            let peers_ref = Arc::clone(&peers);
            thread::spawn(move || {
                run_udp_discovery(sf, tcp_port, out_ref, peers_ref);
            });
        }

        Self {
            tcp_port,
            stop_flag,
            outbound,
            incoming,
            peers,
        }
    }

    pub fn tcp_port(&self) -> u16 {
        self.tcp_port
    }

    pub fn update_outbound(&self, payload: SyncPayload) {
        if let Ok(mut g) = self.outbound.lock() {
            *g = payload;
        }
    }

    pub fn take_incoming(&self) -> Vec<SyncPayload> {
        if let Ok(mut q) = self.incoming.lock() {
            std::mem::take(&mut *q)
        } else {
            Vec::new()
        }
    }

    pub fn discovered_peers(&self) -> Vec<String> {
        self.peers.lock().map(|p| p.clone()).unwrap_or_default()
    }

    pub fn stop(&self) {
        self.stop_flag.store(true, Ordering::Relaxed);
    }
}

impl Drop for P2pNode {
    fn drop(&mut self) {
        self.stop();
    }
}

fn exchange_on_accepted_stream(mut stream: TcpStream, local_reply: &SyncPayload) -> Option<SyncPayload> {
    let _ = stream.set_nonblocking(false);
    let _ = stream.set_read_timeout(Some(Duration::from_secs(3)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(3)));
    let mut reader = BufReader::new(stream.try_clone().ok()?);
    let mut line = String::new();
    reader.read_line(&mut line).ok()?;
    let remote = serde_json::from_str::<SyncPayload>(line.trim()).ok()?;
    let out_json = serde_json::to_string(local_reply).ok()?;
    writeln!(stream, "{out_json}").ok()?;
    let _ = stream.flush();
    Some(remote)
}

pub fn sync_with_tcp_peer(addr: &str, outbound: &SyncPayload) -> Result<SyncPayload, String> {
    let trimmed = addr.trim();
    if trimmed.is_empty() {
        return Err("Enter peer address (e.g. 192.168.1.50:41732).".to_string());
    }
    let normalized = if trimmed.contains(':') {
        trimmed.to_string()
    } else {
        format!("{trimmed}:{DEFAULT_TCP_PORT}")
    };
    let sock_addr: SocketAddr = normalized
        .parse()
        .map_err(|e| format!("Invalid address '{normalized}': {e}"))?;
    let mut stream = TcpStream::connect_timeout(&sock_addr, Duration::from_secs(3))
        .map_err(|e| format!("Connect to {normalized} failed: {e}"))?;
    let _ = stream.set_read_timeout(Some(Duration::from_secs(4)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(4)));

    let out_json = serde_json::to_string(outbound).map_err(|e| format!("Serialize error: {e}"))?;
    writeln!(stream, "{out_json}").map_err(|e| format!("Send error: {e}"))?;
    stream.flush().map_err(|e| format!("Flush error: {e}"))?;

    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    reader
        .read_line(&mut line)
        .map_err(|e| format!("Read peer reply error: {e}"))?;
    serde_json::from_str::<SyncPayload>(line.trim())
        .map_err(|e| format!("Decode peer payload error: {e}"))
}

pub fn sync_with_relay(addr: &str, outbound: &SyncPayload) -> Result<SyncPayload, String> {
    let trimmed = addr.trim();
    if trimmed.is_empty() {
        return Err("Enter relay address (e.g. 127.0.0.1:41733).".to_string());
    }
    let normalized = if trimmed.contains(':') {
        trimmed.to_string()
    } else {
        format!("{trimmed}:{DEFAULT_RELAY_PORT}")
    };
    sync_with_tcp_peer(&normalized, outbound)
}

fn run_udp_discovery(
    stop: Arc<AtomicBool>,
    tcp_port: u16,
    outbound: Arc<Mutex<SyncPayload>>,
    peers: Arc<Mutex<Vec<String>>>,
) {
    let Ok(sock) = UdpSocket::bind(("0.0.0.0", DEFAULT_UDP_PORT))
        .or_else(|_| UdpSocket::bind(("0.0.0.0", 0)))
    else {
        return;
    };
    let _ = sock.set_broadcast(true);
    let _ = sock.set_read_timeout(Some(Duration::from_millis(300)));

    let mut last_bcast = Instant::now() - Duration::from_secs(10);
    let mut buf = [0u8; 1024];

    while !stop.load(Ordering::Relaxed) {
        if last_bcast.elapsed() >= Duration::from_secs(4) {
            if let Ok(out) = outbound.lock() {
                let beacon = UdpBeacon {
                    proto: "SHARDLINE_V2".to_string(),
                    player_id: out.player_id.clone(),
                    tcp_port,
                    sector: out.sector,
                };
                if let Ok(raw) = serde_json::to_vec(&beacon) {
                    let _ = sock.send_to(&raw, ("255.255.255.255", DEFAULT_UDP_PORT));
                }
            }
            last_bcast = Instant::now();
        }

        if let Ok((len, src)) = sock.recv_from(&mut buf) {
            if let Ok(beacon) = serde_json::from_slice::<UdpBeacon>(&buf[..len]) {
                let my_id = outbound
                    .lock()
                    .map(|g| g.player_id.clone())
                    .unwrap_or_default();
                if beacon.proto == "SHARDLINE_V2" && beacon.player_id != my_id && beacon.tcp_port > 0 {
                    let peer_addr = format!("{}:{}", src.ip(), beacon.tcp_port);
                    if let Ok(mut list) = peers.lock() {
                        if !list.contains(&peer_addr) && list.len() < 32 {
                            list.push(peer_addr);
                        }
                    }
                }
            }
        }
    }
}

/// Optional standalone lightweight store-and-forward relay for offline phone-to-phone sync.
pub fn run_relay_server(port: u16) -> Result<(), String> {
    let listener = TcpListener::bind(("0.0.0.0", port))
        .map_err(|e| format!("Relay bind 0.0.0.0:{port} failed: {e}"))?;
    println!("SHARDLINE Relay listening on 0.0.0.0:{port}");

    let mut store = SyncPayload {
        player_id: "relay".to_string(),
        pubkey_hex: String::new(),
        sector: (0, 0),
        events: Vec::new(),
        orders: Vec::new(),
    };
    let mut seen_events: HashSet<String> = HashSet::new();
    let mut seen_orders: HashSet<String> = HashSet::new();

    for conn in listener.incoming() {
        let Ok(mut stream) = conn else { continue };
        let _ = stream.set_read_timeout(Some(Duration::from_secs(4)));
        let _ = stream.set_write_timeout(Some(Duration::from_secs(4)));
        let Ok(cloned) = stream.try_clone() else { continue };
        let mut reader = BufReader::new(cloned);
        let mut line = String::new();
        if reader.read_line(&mut line).is_err() {
            continue;
        }
        if let Ok(incoming) = serde_json::from_str::<SyncPayload>(line.trim()) {
            for ev in incoming.events {
                if verify_envelope_signature(&ev) && seen_events.insert(ev.event_hash.clone()) {
                    store.events.push(ev);
                    if store.events.len() > 600 {
                        store.events.remove(0);
                    }
                }
            }
            for ord in incoming.orders {
                let sig_ok = ord.seller_pubkey.is_empty()
                    || verify_signature(&ord.seller_pubkey, ord.signable_bytes().as_bytes(), &ord.signature);
                if sig_ok {
                    if let Some(existing) = store.orders.iter_mut().find(|o| o.id == ord.id) {
                        if ord.filled {
                            existing.filled = true;
                        }
                    } else if seen_orders.insert(ord.id.clone()) {
                        store.orders.push(ord);
                        if store.orders.len() > 250 {
                            store.orders.remove(0);
                        }
                    }
                }
            }
            if let Ok(reply) = serde_json::to_string(&store) {
                let _ = writeln!(stream, "{reply}");
                let _ = stream.flush();
            }
        }
    }
    Ok(())
}
