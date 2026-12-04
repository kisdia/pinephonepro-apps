//! Wireshark (`tshark`) backend: interface discovery, PCAP reading/filtering,
//! live non-promiscuous capture, protocol stats, and packet tree/hex inspection.

use gtk4::glib;
use serde::{Deserialize, Serialize};
use std::cell::RefCell;
use std::collections::HashMap;
use std::env;
use std::ffi::c_long;
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PacketRow {
    pub number: u32,
    pub time_rel: String,
    pub src: String,
    pub dst: String,
    pub protocol: String,
    pub length: u32,
    pub info: String,
}

#[derive(Debug, Clone)]
pub struct PacketDetail {
    pub tree_text: String,
    pub hex_text: String,
}

#[derive(Debug, Clone)]
pub struct CaptureStats {
    pub total_packets: usize,
    pub total_bytes: u64,
    pub protocols: Vec<(String, usize)>,
    pub top_hosts: Vec<(String, usize)>,
}

#[derive(Debug, Clone)]
pub struct SavedCapture {
    pub path: PathBuf,
    pub name: String,
    pub size_bytes: u64,
}

pub enum CaptureEvent {
    Packet(PacketRow),
    Stopped {
        path: PathBuf,
        error: Option<String>,
    },
}

type UiHandler = Box<dyn FnMut(CaptureEvent) + 'static>;

thread_local! {
    static CAP_DISPATCHER: RefCell<Option<UiHandler>> = const { RefCell::new(None) };
}

pub fn set_capture_event_handler(cb: impl FnMut(CaptureEvent) + 'static) {
    CAP_DISPATCHER.with(|slot| {
        *slot.borrow_mut() = Some(Box::new(cb));
    });
}

pub fn clear_capture_event_handler() {
    CAP_DISPATCHER.with(|slot| {
        *slot.borrow_mut() = None;
    });
}

fn dispatch_ui(ev: CaptureEvent) {
    glib::MainContext::default().invoke(move || {
        CAP_DISPATCHER.with(|slot| {
            if let Some(ref mut cb) = *slot.borrow_mut() {
                cb(ev);
            }
        });
    });
}

pub fn get_captures_dir() -> PathBuf {
    if let Ok(over) = env::var("PINESHARK_CAPTURES_DIR") {
        if !over.is_empty() {
            return PathBuf::from(over);
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| "/home/mobian".to_string());
    PathBuf::from(home).join("Captures").join("PineShark")
}

pub fn new_capture_path() -> PathBuf {
    let dir = get_captures_dir();
    let _ = fs::create_dir_all(&dir);
    let stamp = local_timestamp_compact();
    let mut cand = dir.join(format!("CAP_{stamp}.pcapng"));
    let mut idx = 1usize;
    while cand.exists() {
        cand = dir.join(format!("CAP_{stamp}_{idx}.pcapng"));
        idx += 1;
    }
    cand
}

fn local_timestamp_compact() -> String {
    #[repr(C)]
    struct Tm {
        tm_sec: i32,
        tm_min: i32,
        tm_hour: i32,
        tm_mday: i32,
        tm_mon: i32,
        tm_year: i32,
        tm_wday: i32,
        tm_yday: i32,
        tm_isdst: i32,
        tm_gmtoff: c_long,
        tm_zone: *const i8,
    }
    extern "C" {
        fn time(tloc: *mut c_long) -> c_long;
        fn localtime_r(timep: *const c_long, result: *mut Tm) -> *mut Tm;
    }
    unsafe {
        let mut now: c_long = 0;
        time(&mut now);
        let mut tm = std::mem::zeroed::<Tm>();
        if localtime_r(&now, &mut tm).is_null() {
            return format!("{now}");
        }
        format!(
            "{:04}{:02}{:02}_{:02}{:02}{:02}",
            tm.tm_year + 1900,
            tm.tm_mon + 1,
            tm.tm_mday,
            tm.tm_hour,
            tm.tm_min,
            tm.tm_sec
        )
    }
}

pub fn list_interfaces() -> Vec<String> {
    let mut found = Vec::new();
    if let Ok(entries) = fs::read_dir("/sys/class/net") {
        for ent in entries.filter_map(|e| e.ok()) {
            let name = ent.file_name().to_string_lossy().into_owned();
            if !name.is_empty() {
                found.push(name);
            }
        }
    }
    let mut ordered = vec!["any".to_string()];
    for preferred in ["wlan0", "wwu1i4", "wwan0", "usb0", "lo"] {
        if let Some(pos) = found.iter().position(|x| x == preferred) {
            ordered.push(found.remove(pos));
        }
    }
    found.sort();
    ordered.extend(found);
    ordered
}

pub fn list_saved_captures() -> Vec<SavedCapture> {
    let dir = get_captures_dir();
    let Ok(entries) = fs::read_dir(&dir) else {
        return Vec::new();
    };
    let mut caps: Vec<SavedCapture> = entries
        .filter_map(|e| e.ok())
        .filter_map(|ent| {
            let p = ent.path();
            let is_cap = p.is_file()
                && p.extension()
                    .and_then(|s| s.to_str())
                    .is_some_and(|e| e.eq_ignore_ascii_case("pcap") || e.eq_ignore_ascii_case("pcapng"));
            if !is_cap {
                return None;
            }
            let size_bytes = fs::metadata(&p).map(|m| m.len()).unwrap_or(0);
            let name = p
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_default();
            Some(SavedCapture {
                path: p,
                name,
                size_bytes,
            })
        })
        .collect();
    caps.sort_by(|a, b| b.name.cmp(&a.name));
    caps
}

pub fn parse_tshark_field_line(line: &str) -> Option<PacketRow> {
    let cols: Vec<&str> = line.split('\t').collect();
    if cols.len() < 6 {
        return None;
    }
    let number: u32 = cols[0].trim().parse().ok()?;
    let time_rel = cols[1].trim().to_string();
    let src = cols[2].trim().to_string();
    let dst = cols[3].trim().to_string();
    let protocol = cols[4].trim().to_string();
    let length: u32 = cols[5].trim().parse().unwrap_or(0);
    let info = if cols.len() > 6 {
        cols[6..].join(" ").trim().to_string()
    } else {
        String::new()
    };
    Some(PacketRow {
        number,
        time_rel,
        src,
        dst,
        protocol,
        length,
        info,
    })
}

pub fn read_pcap_packets(
    path: &Path,
    display_filter: &str,
    max_packets: usize,
) -> Result<Vec<PacketRow>, String> {
    let mut cmd = Command::new("/usr/bin/tshark");
    cmd.arg("-r").arg(path).arg("-n").args(["-c", &max_packets.to_string()]);
    let flt = display_filter.trim();
    if !flt.is_empty() {
        cmd.arg("-Y").arg(flt);
    }
    cmd.args([
        "-T",
        "fields",
        "-E",
        "separator=\t",
        "-e",
        "frame.number",
        "-e",
        "frame.time_relative",
        "-e",
        "_ws.col.Source",
        "-e",
        "_ws.col.Destination",
        "-e",
        "_ws.col.Protocol",
        "-e",
        "frame.len",
        "-e",
        "_ws.col.Info",
    ]);

    let out = cmd
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .map_err(|e| format!("Failed running tshark: {e}"))?;
    if !out.status.success() {
        let err_s = String::from_utf8_lossy(&out.stderr).trim().to_string();
        return Err(if err_s.is_empty() {
            "tshark filter/read failed".to_string()
        } else {
            err_s
        });
    }

    let stdout = String::from_utf8_lossy(&out.stdout);
    let packets = stdout.lines().filter_map(parse_tshark_field_line).collect();
    Ok(packets)
}

pub fn inspect_packet_detail(path: &Path, frame_no: u32) -> Result<PacketDetail, String> {
    let flt = format!("frame.number == {frame_no}");
    let tree_out = Command::new("/usr/bin/tshark")
        .arg("-r")
        .arg(path)
        .args(["-n", "-Y", &flt, "-V"])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .map_err(|e| format!("tshark -V failed: {e}"))?;
    if !tree_out.status.success() {
        return Err(String::from_utf8_lossy(&tree_out.stderr).trim().to_string());
    }

    let hex_out = Command::new("/usr/bin/tshark")
        .arg("-r")
        .arg(path)
        .args(["-n", "-Y", &flt, "-x"])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .map_err(|e| format!("tshark -x failed: {e}"))?;

    Ok(PacketDetail {
        tree_text: String::from_utf8_lossy(&tree_out.stdout).trim().to_string(),
        hex_text: String::from_utf8_lossy(&hex_out.stdout).trim().to_string(),
    })
}

pub fn compute_stats(packets: &[PacketRow]) -> CaptureStats {
    let mut proto_map: HashMap<String, usize> = HashMap::new();
    let mut host_map: HashMap<String, usize> = HashMap::new();
    let mut total_bytes: u64 = 0;

    for p in packets {
        total_bytes += u64::from(p.length);
        let proto = if p.protocol.is_empty() {
            "OTHER".to_string()
        } else {
            p.protocol.clone()
        };
        *proto_map.entry(proto).or_insert(0) += 1;
        if !p.src.is_empty() {
            *host_map.entry(p.src.clone()).or_insert(0) += 1;
        }
        if !p.dst.is_empty() && p.dst != p.src {
            *host_map.entry(p.dst.clone()).or_insert(0) += 1;
        }
    }

    let mut protocols: Vec<(String, usize)> = proto_map.into_iter().collect();
    protocols.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));

    let mut top_hosts: Vec<(String, usize)> = host_map.into_iter().collect();
    top_hosts.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    top_hosts.truncate(12);

    CaptureStats {
        total_packets: packets.len(),
        total_bytes,
        protocols,
        top_hosts,
    }
}

pub struct LiveCaptureHandle {
    pid: u32,
    stopping: Arc<AtomicBool>,
    join_handle: Option<thread::JoinHandle<()>>,
}

impl LiveCaptureHandle {
    /// Start non-promiscuous (`-p`) local interface capture via `tshark`, saving to `out_path`
    /// while streaming parsed packet rows to the UI event dispatcher.
    pub fn start(iface: &str, out_path: PathBuf) -> Result<Self, String> {
        if let Some(parent) = out_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let mut child: Child = Command::new("/usr/bin/tshark")
            .args([
                "-l",
                "-n",
                "-p",
                "-i",
                iface,
                "-w",
            ])
            .arg(&out_path)
            .args([
                "-P",
                "-T",
                "fields",
                "-E",
                "separator=\t",
                "-e",
                "frame.number",
                "-e",
                "frame.time_relative",
                "-e",
                "_ws.col.Source",
                "-e",
                "_ws.col.Destination",
                "-e",
                "_ws.col.Protocol",
                "-e",
                "frame.len",
                "-e",
                "_ws.col.Info",
            ])
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("Failed starting tshark: {e}"))?;

        let pid = child.id();
        let stdout = child.stdout.take().ok_or("Missing tshark stdout")?;
        let stderr = child.stderr.take();
        let stopping = Arc::new(AtomicBool::new(false));
        let stop_flag = stopping.clone();

        let jh = thread::spawn(move || {
            let err_holder = Arc::new(std::sync::Mutex::new(String::new()));
            let err_c = err_holder.clone();
            let err_thread = stderr.map(|se| {
                thread::spawn(move || {
                    let r = BufReader::new(se);
                    let mut buf = String::new();
                    for l in r.lines().map_while(Result::ok) {
                        if !l.trim().is_empty() {
                            if !buf.is_empty() {
                                buf.push('\n');
                            }
                            buf.push_str(&l);
                        }
                    }
                    *err_c.lock().unwrap() = buf;
                })
            });

            let reader = BufReader::new(stdout);
            for line in reader.lines().map_while(Result::ok) {
                if let Some(row) = parse_tshark_field_line(&line) {
                    dispatch_ui(CaptureEvent::Packet(row));
                }
            }

            let status = child.wait();
            if let Some(et) = err_thread {
                let _ = et.join();
            }
            let err_txt = err_holder.lock().unwrap().clone();
            let user_stopped = stop_flag.load(Ordering::Relaxed);
            let error = match status {
                Ok(st) if !st.success() && !user_stopped => {
                    if err_txt.contains("permission") || err_txt.contains("Permission") {
                        Some("Live capture needs wireshark group active (re-login/reboot), or open/inspect any .pcap file now.".to_string())
                    } else if err_txt.trim().is_empty() {
                        Some(format!("tshark exited with status {st}"))
                    } else {
                        Some(err_txt.trim().to_string())
                    }
                }
                _ => None,
            };
            dispatch_ui(CaptureEvent::Stopped {
                path: out_path,
                error,
            });
        });

        Ok(Self {
            pid,
            stopping,
            join_handle: Some(jh),
        })
    }

    pub fn stop(&mut self) {
        self.stopping.store(true, Ordering::Relaxed);
        let _ = Command::new("/bin/kill")
            .args(["-INT", &self.pid.to_string()])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        if let Some(jh) = self.join_handle.take() {
            let _ = jh.join();
        }
    }
}

impl Drop for LiveCaptureHandle {
    fn drop(&mut self) {
        if self.join_handle.is_some() {
            self.stop();
        }
    }
}

fn ipv4_header_checksum(hdr: &[u8]) -> u16 {
    let mut sum = 0u32;
    for chunk in hdr.chunks_exact(2) {
        sum += u32::from(u16::from_be_bytes([chunk[0], chunk[1]]));
    }
    while (sum >> 16) != 0 {
        sum = (sum & 0xFFFF) + (sum >> 16);
    }
    !(sum as u16)
}

fn wrap_eth_ipv4(proto: u8, src_ip: [u8; 4], dst_ip: [u8; 4], payload: &[u8]) -> Vec<u8> {
    let mut frame = Vec::with_capacity(14 + 20 + payload.len());
    // Ethernet header: dst MAC, src MAC, EtherType IPv4 (0x0800)
    frame.extend_from_slice(&[0x02, 0x00, 0x00, 0x00, 0x00, 0x02]);
    frame.extend_from_slice(&[0x02, 0x00, 0x00, 0x00, 0x00, 0x01]);
    frame.extend_from_slice(&[0x08, 0x00]);

    let total_len = (20 + payload.len()) as u16;
    let mut ip = [0u8; 20];
    ip[0] = 0x45; // IPv4, IHL=5
    ip[2..4].copy_from_slice(&total_len.to_be_bytes());
    ip[4..6].copy_from_slice(&0x1234u16.to_be_bytes());
    ip[8] = 64; // TTL
    ip[9] = proto;
    ip[12..16].copy_from_slice(&src_ip);
    ip[16..20].copy_from_slice(&dst_ip);
    let csum = ipv4_header_checksum(&ip);
    ip[10..12].copy_from_slice(&csum.to_be_bytes());

    frame.extend_from_slice(&ip);
    frame.extend_from_slice(payload);
    frame
}

/// Write a valid sample `.pcap` file containing 3 diagnostic Ethernet+IPv4 packets (DNS, TCP, ICMP).
pub fn write_sample_pcap(path: &Path) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }

    // 1. DNS standard query A for pinephone.org
    let dns_payload: &[u8] = &[
        0xAA, 0xBB, 0x01, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 9, b'p', b'i',
        b'n', b'e', b'p', b'h', b'o', b'n', b'e', 3, b'o', b'r', b'g', 0x00, 0x00, 0x01, 0x00, 0x01,
    ];
    let mut udp_dns = Vec::with_capacity(8 + dns_payload.len());
    udp_dns.extend_from_slice(&53531u16.to_be_bytes());
    udp_dns.extend_from_slice(&53u16.to_be_bytes());
    udp_dns.extend_from_slice(&((8 + dns_payload.len()) as u16).to_be_bytes());
    udp_dns.extend_from_slice(&0u16.to_be_bytes()); // checksum optional on IPv4 UDP
    udp_dns.extend_from_slice(dns_payload);
    let pkt1 = wrap_eth_ipv4(17, [10, 0, 0, 15], [1, 1, 1, 1], &udp_dns);

    // 2. TCP SYN to port 443
    let mut tcp_syn = [0u8; 20];
    tcp_syn[0..2].copy_from_slice(&49152u16.to_be_bytes());
    tcp_syn[2..4].copy_from_slice(&443u16.to_be_bytes());
    tcp_syn[4..8].copy_from_slice(&1000u32.to_be_bytes());
    tcp_syn[12] = 0x50; // data offset = 5 (20 bytes)
    tcp_syn[13] = 0x02; // SYN flag
    tcp_syn[14..16].copy_from_slice(&64240u16.to_be_bytes());
    let pkt2 = wrap_eth_ipv4(6, [10, 0, 0, 15], [93, 184, 216, 34], &tcp_syn);

    // 3. ICMP Echo Request
    let mut icmp = [0u8; 12];
    icmp[0] = 8; // Echo request
    icmp[4..6].copy_from_slice(&1u16.to_be_bytes());
    icmp[6..8].copy_from_slice(&1u16.to_be_bytes());
    icmp[8..12].copy_from_slice(b"PING");
    let pkt3 = wrap_eth_ipv4(1, [10, 0, 0, 15], [8, 8, 8, 8], &icmp);

    // Little-endian classic libpcap header
    let mut file_bytes = Vec::with_capacity(512);
    file_bytes.extend_from_slice(&0xA1B2C3D4u32.to_le_bytes());
    file_bytes.extend_from_slice(&2u16.to_le_bytes()); // major
    file_bytes.extend_from_slice(&4u16.to_le_bytes()); // minor
    file_bytes.extend_from_slice(&0i32.to_le_bytes()); // thiszone
    file_bytes.extend_from_slice(&0u32.to_le_bytes()); // sigfigs
    file_bytes.extend_from_slice(&65535u32.to_le_bytes()); // snaplen
    file_bytes.extend_from_slice(&1u32.to_le_bytes()); // linktype Ethernet

    for (idx, pkt) in [&pkt1, &pkt2, &pkt3].iter().enumerate() {
        let sec = 1_700_000_000u32 + idx as u32;
        let len = pkt.len() as u32;
        file_bytes.extend_from_slice(&sec.to_le_bytes());
        file_bytes.extend_from_slice(&0u32.to_le_bytes());
        file_bytes.extend_from_slice(&len.to_le_bytes());
        file_bytes.extend_from_slice(&len.to_le_bytes());
        file_bytes.extend_from_slice(pkt);
    }

    fs::write(path, file_bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn sample_pcap_parsed_and_filtered_by_real_tshark() {
        let ns = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let dir = env::temp_dir().join(format!("pineshark_test_{}_{}", std::process::id(), ns));
        let pcap = dir.join("sample.pcap");
        write_sample_pcap(&pcap).expect("write sample pcap");

        let all = read_pcap_packets(&pcap, "", 50).expect("tshark read all");
        assert_eq!(all.len(), 3, "Expected 3 packets, got {all:?}");
        assert_eq!(all[0].protocol, "DNS");
        assert_eq!(all[1].protocol, "TCP");
        assert_eq!(all[2].protocol, "ICMP");

        let dns_only = read_pcap_packets(&pcap, "dns", 50).expect("tshark dns filter");
        assert_eq!(dns_only.len(), 1);
        assert!(dns_only[0].info.contains("pinephone.org"));

        let det = inspect_packet_detail(&pcap, 1).expect("inspect packet 1");
        assert!(
            det.tree_text.contains("Domain Name System"),
            "Expected DNS dissection tree, got: {}",
            det.tree_text
        );
        assert!(!det.hex_text.is_empty(), "Expected hex dump");

        let stats = compute_stats(&all);
        assert_eq!(stats.total_packets, 3);
        assert!(stats.total_bytes > 100);
        assert_eq!(stats.protocols.len(), 3);

        let _ = fs::remove_dir_all(&dir);
    }
}
