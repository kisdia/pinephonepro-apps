//! PipeWire camera discovery, GStreamer watch/record pipelines, and motion recording state machine.

use crate::config::{
    get_videos_dir, new_clip_path_for, new_timelapse_photo_path_for, prune_old_clips_for,
    sanitize_phone_number, CameraFacing, PineGuardConfig, Sensitivity, StorageLocation,
};
use crate::motion::{MotionBBox, MotionDetector};
use gtk4::glib;
use serde_json::Value;
use std::cell::RefCell;
use std::env;
use std::ffi::{c_char, c_void, CStr, CString};
use std::fs;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::ptr;
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

#[derive(Debug, Clone)]
pub struct CameraDevice {
    pub facing: CameraFacing,
    pub node_name: String,
    pub flip_method: &'static str,
}

#[derive(Debug, Clone)]
pub struct LiveFrame {
    pub width: i32,
    pub height: i32,
    pub stride: usize,
    pub bgra: Vec<u8>,
    pub changed_pct: f64,
    pub bbox: Option<MotionBBox>,
    pub armed: bool,
    pub warmup_left: u32,
    pub recording: bool,
    pub status_text: String,
}

pub enum CameraEvent {
    Frame(LiveFrame),
    RecordingStarted(PathBuf),
    RecordingSaved { path: PathBuf, clips_pruned: usize },
    TimelapseSaved { path: PathBuf },
    SmsStatus(String),
    Error(String),
}

enum PineGuardGstPipelineOpaque {}

type FrameCb = extern "C" fn(*const u8, i32, i32, i32, *mut c_void);

extern "C" {
    fn pineguard_free_str(s: *mut c_char);
    fn pineguard_gst_init();
    fn pineguard_gst_start(
        pipeline_desc: *const c_char,
        cb: FrameCb,
        user_data: *mut c_void,
        out_err: *mut *mut c_char,
    ) -> *mut PineGuardGstPipelineOpaque;
    fn pineguard_gst_stop(pipe: *mut PineGuardGstPipelineOpaque, send_eos: i32);
    fn pineguard_gst_capture_jpeg(
        pipeline_desc: *const c_char,
        out_path: *const c_char,
        skip_frames: i32,
        out_err: *mut *mut c_char,
    ) -> i32;
}

pub fn init_gstreamer() {
    unsafe { pineguard_gst_init() };
}

pub fn discover_cameras() -> Vec<CameraDevice> {
    let mut cams = Vec::new();
    if let Ok(out) = Command::new("pw-dump")
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
    {
        if out.status.success() {
            if let Ok(Value::Array(nodes)) = serde_json::from_slice::<Value>(&out.stdout) {
                for node in nodes {
                    let is_node = node.get("type").and_then(|v| v.as_str())
                        == Some("PipeWire:Interface:Node");
                    if !is_node {
                        continue;
                    }
                    let Some(props) = node.pointer("/info/props") else {
                        continue;
                    };
                    let mc = props
                        .get("media.class")
                        .and_then(|v| v.as_str())
                        .unwrap_or("");
                    if !mc.contains("Video") {
                        continue;
                    }
                    let Some(node_name) = props.get("node.name").and_then(|v| v.as_str()) else {
                        continue;
                    };
                    let desc = props
                        .get("node.description")
                        .and_then(|v| v.as_str())
                        .unwrap_or(node_name);
                    let sensor = props
                        .get("device.product.name")
                        .or_else(|| props.get("node.nick"))
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_ascii_lowercase();
                    let loc = props
                        .get("api.libcamera.location")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_ascii_lowercase();
                    let rotation = props
                        .get("api.libcamera.rotation")
                        .and_then(|v| v.as_i64())
                        .unwrap_or(if loc == "front" { 90 } else { 270 });
                    let desc_low = desc.to_ascii_lowercase();
                    let name_low = node_name.to_ascii_lowercase();
                    let is_front = loc == "front"
                        || desc_low.contains("front")
                        || name_low.contains("camera_36")
                        || name_low.contains("ov8858")
                        || sensor.contains("ov8858")
                        || sensor.contains("imx371");
                    let facing = if is_front {
                        CameraFacing::Front
                    } else {
                        CameraFacing::Rear
                    };
                    let flip_method = if rotation == 90 {
                        "rotate-180"
                    } else {
                        "none"
                    };
                    cams.push(CameraDevice {
                        facing,
                        node_name: node_name.to_string(),
                        flip_method,
                    });
                }
            }
        }
    }
    // Order rear cameras first; prefer imx376/imx258 over imx519 for reliable startup on OnePlus 6
    cams.sort_by_key(|c| {
        let low = c.node_name.to_ascii_lowercase();
        let face_rank = match c.facing {
            CameraFacing::Rear => 0,
            CameraFacing::Front => 1,
        };
        let sensor_rank = if low.contains("i2c-bus_1_camera_10") {
            0
        } else if low.contains("camera_1a") && low.contains("ff110000") {
            0
        } else {
            1
        };
        (face_rank, sensor_rank)
    });

    // Fallback defaults verified for Mobian PinePhone Pro libcamera PipeWire nodes
    if cams.is_empty() {
        cams.push(CameraDevice {
            facing: CameraFacing::Rear,
            node_name: "libcamera_input._base_i2c_ff110000_camera_1a".to_string(),
            flip_method: "none",
        });
        cams.push(CameraDevice {
            facing: CameraFacing::Front,
            node_name: "libcamera_input._base_i2c_ff110000_camera_36".to_string(),
            flip_method: "rotate-180",
        });
    }
    cams
}

type UiHandler = Box<dyn FnMut(CameraEvent) + 'static>;

thread_local! {
    static CAM_DISPATCHER: RefCell<Option<UiHandler>> = const { RefCell::new(None) };
}

pub fn set_camera_event_handler(cb: impl FnMut(CameraEvent) + 'static) {
    CAM_DISPATCHER.with(|slot| {
        *slot.borrow_mut() = Some(Box::new(cb));
    });
}

pub fn clear_camera_event_handler() {
    CAM_DISPATCHER.with(|slot| {
        *slot.borrow_mut() = None;
    });
}

fn dispatch_ui(ev: CameraEvent) {
    glib::MainContext::default().invoke(move || {
        CAM_DISPATCHER.with(|slot| {
            if let Some(ref mut cb) = *slot.borrow_mut() {
                cb(ev);
            }
        });
    });
}

#[derive(Clone)]
struct SharedMonitorState {
    facing: CameraFacing,
    sensitivity: Sensitivity,
    motion_threshold_pct: f64,
    record_audio: bool,
    post_motion_secs: u16,
    max_clip_secs: u16,
    max_clips: usize,
    notify_on_motion: bool,
    voice_alert: bool,
    sms_alert_enabled: bool,
    sms_phone_number: String,
    sms_cooldown_secs: u16,
    storage: StorageLocation,
    armed: bool,
    recording: bool,
    manual_recording: bool,
    rec_started_at: Option<Instant>,
    last_motion_at: Option<Instant>,
    active_clip_path: Option<PathBuf>,
    last_notify_at: Option<Instant>,
    last_sms_at: Option<Instant>,
}

impl From<&PineGuardConfig> for SharedMonitorState {
    fn from(c: &PineGuardConfig) -> Self {
        Self {
            facing: c.facing,
            sensitivity: c.sensitivity,
            motion_threshold_pct: c.motion_threshold_pct,
            record_audio: c.record_audio,
            post_motion_secs: c.post_motion_secs,
            max_clip_secs: c.max_clip_secs,
            max_clips: c.max_clips,
            notify_on_motion: c.notify_on_motion,
            voice_alert: c.voice_alert,
            sms_alert_enabled: c.sms_alert_enabled,
            sms_phone_number: c.sms_phone_number.clone(),
            sms_cooldown_secs: c.sms_cooldown_secs,
            storage: c.storage,
            armed: false,
            recording: false,
            manual_recording: false,
            rec_started_at: None,
            last_motion_at: None,
            active_clip_path: None,
            last_notify_at: None,
            last_sms_at: None,
        }
    }
}

enum WorkerCmd {
    StartWatch,
    StartManualRecord,
    TriggerMotionRecord,
    CaptureTimelapsePhoto,
    StopRecordResumeWatch,
    RestartWatch,
    Shutdown,
}

struct FrameCallbackCtx {
    shared: Arc<Mutex<SharedMonitorState>>,
    detector: Mutex<MotionDetector>,
    tx: mpsc::Sender<WorkerCmd>,
}

extern "C" fn on_gst_frame(
    data: *const u8,
    width: i32,
    height: i32,
    stride: i32,
    user_data: *mut c_void,
) {
    if data.is_null() || user_data.is_null() || width <= 0 || height <= 0 || stride <= 0 {
        return;
    }
    let ctx = unsafe { &*(user_data as *const FrameCallbackCtx) };
    let byte_len = (stride as usize) * (height as usize);
    let bgra = unsafe { std::slice::from_raw_parts(data, byte_len) };

    let (
        sensitivity,
        motion_threshold_pct,
        armed,
        recording,
        manual_rec,
        rec_secs,
        prev_motion,
        post_secs,
        max_secs,
    ) = {
        let g = ctx.shared.lock().unwrap();
        let secs = g
            .rec_started_at
            .map(|t| t.elapsed().as_secs())
            .unwrap_or(0);
        (
            g.sensitivity,
            g.motion_threshold_pct,
            g.armed,
            g.recording,
            g.manual_recording,
            secs,
            g.last_motion_at,
            u64::from(g.post_motion_secs),
            u64::from(g.max_clip_secs),
        )
    };

    let res = {
        let mut det = ctx.detector.lock().unwrap();
        det.analyze(
            bgra,
            width as usize,
            height as usize,
            stride as usize,
            sensitivity,
            motion_threshold_pct,
            armed,
        )
    };

    let now = Instant::now();
    if res.triggered {
        let mut g = ctx.shared.lock().unwrap();
        g.last_motion_at = Some(now);
        if g.armed && !g.recording {
            let _ = ctx.tx.send(WorkerCmd::TriggerMotionRecord);
        }
    } else if recording {
        let should_stop_auto = !manual_rec
            && prev_motion.is_some_and(|t| now.duration_since(t).as_secs() >= post_secs);
        let hit_max_len = rec_secs >= max_secs;
        if should_stop_auto || hit_max_len {
            let _ = ctx.tx.send(WorkerCmd::StopRecordResumeWatch);
        }
    }

    let status_text = if recording {
        format!("REC {:02}:{:02} · Motion {:.1}%", rec_secs / 60, rec_secs % 60, res.changed_pct)
    } else if armed && res.warmup_left > 0 {
        format!("Settling… ({})", res.warmup_left)
    } else if armed {
        format!("Armed · {:.1}% / {:.0}%", res.changed_pct, motion_threshold_pct)
    } else {
        format!("Preview · {:.1}% / {:.0}%", res.changed_pct, motion_threshold_pct)
    };

    dispatch_ui(CameraEvent::Frame(LiveFrame {
        width,
        height,
        stride: stride as usize,
        bgra: bgra.to_vec(),
        changed_pct: res.changed_pct,
        bbox: res.bbox,
        armed,
        warmup_left: res.warmup_left,
        recording,
        status_text,
    }));
}

pub struct CameraController {
    shared: Arc<Mutex<SharedMonitorState>>,
    tx: mpsc::Sender<WorkerCmd>,
    join_handle: Option<thread::JoinHandle<()>>,
}

impl CameraController {
    pub fn spawn(cfg: &PineGuardConfig) -> Self {
        let cameras = discover_cameras();
        let shared = Arc::new(Mutex::new(SharedMonitorState::from(cfg)));
        let (tx, rx) = mpsc::channel::<WorkerCmd>();

        let shared_bg = shared.clone();
        let tx_bg = tx.clone();
        let jh = thread::Builder::new()
            .name("pineguard-cam".to_string())
            .spawn(move || controller_loop(rx, tx_bg, shared_bg, cameras))
            .expect("spawn pineguard camera thread");

        let _ = tx.send(WorkerCmd::StartWatch);
        Self {
            shared,
            tx,
            join_handle: Some(jh),
        }
    }

    pub fn update_config(&self, cfg: &PineGuardConfig) {
        let need_restart = {
            let mut g = self.shared.lock().unwrap();
            let facing_changed = g.facing != cfg.facing;
            g.facing = cfg.facing;
            g.sensitivity = cfg.sensitivity;
            g.motion_threshold_pct = cfg.motion_threshold_pct;
            g.record_audio = cfg.record_audio;
            g.post_motion_secs = cfg.post_motion_secs;
            g.max_clip_secs = cfg.max_clip_secs;
            g.max_clips = cfg.max_clips;
            g.notify_on_motion = cfg.notify_on_motion;
            g.voice_alert = cfg.voice_alert;
            g.sms_alert_enabled = cfg.sms_alert_enabled;
            g.sms_phone_number = cfg.sms_phone_number.clone();
            g.sms_cooldown_secs = cfg.sms_cooldown_secs;
            g.storage = cfg.storage;
            facing_changed && !g.recording
        };
        if need_restart {
            let _ = self.tx.send(WorkerCmd::RestartWatch);
        }
    }

    pub fn capture_timelapse_photo(&self) {
        let _ = self.tx.send(WorkerCmd::CaptureTimelapsePhoto);
    }

    pub fn set_armed(&self, armed: bool) {
        let stop_rec = {
            let mut g = self.shared.lock().unwrap();
            g.armed = armed;
            if !armed {
                g.last_motion_at = None;
                g.recording && !g.manual_recording
            } else {
                false
            }
        };
        if stop_rec {
            let _ = self.tx.send(WorkerCmd::StopRecordResumeWatch);
        }
    }

    pub fn toggle_manual_record(&self) {
        let is_rec = self.shared.lock().unwrap().recording;
        if is_rec {
            self.shared.lock().unwrap().manual_recording = false;
            let _ = self.tx.send(WorkerCmd::StopRecordResumeWatch);
        } else {
            self.shared.lock().unwrap().manual_recording = true;
            let _ = self.tx.send(WorkerCmd::StartManualRecord);
        }
    }

    pub fn shutdown(&mut self) {
        let _ = self.tx.send(WorkerCmd::Shutdown);
        if let Some(jh) = self.join_handle.take() {
            let _ = jh.join();
        }
    }
}

impl Drop for CameraController {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn select_camera<'a>(cameras: &'a [CameraDevice], facing: CameraFacing) -> &'a CameraDevice {
    cameras
        .iter()
        .find(|c| c.facing == facing)
        .unwrap_or(&cameras[0])
}

fn build_watch_pipeline(cam: &CameraDevice) -> String {
    if env::var("PINEGUARD_TEST_SOURCE").is_ok_and(|v| v == "1") {
        return "videotestsrc is-live=true pattern=ball ! \
            video/x-raw,width=320,height=180,framerate=8/1 ! \
            videoconvert ! video/x-raw,format=BGRA ! \
            appsink name=sink emit-signals=false drop=true max-buffers=1 sync=false"
            .to_string();
    }
    let src_caps = if cam.node_name.contains("cci_ac4a000") {
        "video/x-raw,format=RGBA,width=[1264,1280],height=[712,720]"
    } else {
        "video/x-raw,width=1280,height=720"
    };
    format!(
        "pipewiresrc target-object=\"{}\" do-timestamp=true ! \
         {src_caps} ! \
         videorate drop-only=true ! {src_caps},framerate=6/1 ! \
         videoflip method={} ! \
         videoscale ! video/x-raw,width=320,height=180 ! \
         videoconvert ! video/x-raw,format=BGRA ! \
         appsink name=sink emit-signals=false drop=true max-buffers=1 sync=false",
        cam.node_name, cam.flip_method
    )
}

fn build_record_pipeline(cam: &CameraDevice, out_path: &PathBuf, with_audio: bool) -> String {
    let out_str = out_path.to_string_lossy();
    let is_test = env::var("PINEGUARD_TEST_SOURCE").is_ok_and(|v| v == "1");

    let audio_branch = if !with_audio {
        String::new()
    } else if is_test {
        "audiotestsrc is-live=true wave=sine freq=440 volume=0.05 ! \
         audioconvert ! audioresample ! \
         avenc_aac bitrate=64000 ! aacparse ! queue ! mux. "
            .to_string()
    } else {
        "pulsesrc do-timestamp=true ! \
         audioconvert ! audioresample ! \
         avenc_aac bitrate=96000 ! aacparse ! queue ! mux. "
            .to_string()
    };

    if is_test {
        return format!(
            "videotestsrc is-live=true pattern=ball ! \
             video/x-raw,width=640,height=360,framerate=15/1 ! \
             tee name=t \
             t. ! queue leaky=downstream max-size-buffers=2 ! videoscale ! video/x-raw,width=320,height=180 ! videoconvert ! video/x-raw,format=BGRA ! appsink name=sink emit-signals=false drop=true max-buffers=1 sync=false \
             t. ! queue max-size-buffers=20 leaky=downstream ! videoconvert ! video/x-raw,format=I420 ! \
             x264enc tune=zerolatency speed-preset=ultrafast bitrate=1200 key-int-max=15 ! \
             video/x-h264,profile=baseline ! h264parse ! queue ! mux. \
             {audio_branch}\
             mp4mux name=mux faststart=true ! filesink location=\"{out_str}\""
        );
    }

    let src_caps = if cam.node_name.contains("cci_ac4a000") {
        "video/x-raw,format=RGBA,width=[1264,1280],height=[712,720]"
    } else {
        "video/x-raw,width=1280,height=720"
    };
    format!(
        "pipewiresrc target-object=\"{}\" do-timestamp=true ! \
         {src_caps} ! \
         videorate drop-only=true ! {src_caps},framerate=15/1 ! \
         videoflip method={} ! \
         tee name=t \
         t. ! queue leaky=downstream max-size-buffers=2 ! videoscale ! video/x-raw,width=320,height=180 ! videoconvert ! video/x-raw,format=BGRA ! appsink name=sink emit-signals=false drop=true max-buffers=1 sync=false \
         t. ! queue max-size-buffers=24 leaky=downstream ! videoconvert ! video/x-raw,format=I420 ! \
         x264enc tune=zerolatency speed-preset=ultrafast bitrate=2200 key-int-max=30 ! \
         video/x-h264,profile=baseline ! h264parse ! queue ! mux. \
         {audio_branch}\
         mp4mux name=mux faststart=true ! filesink location=\"{out_str}\"",
        cam.node_name, cam.flip_method
    )
}

fn start_pipe(
    desc: &str,
    shared: &Arc<Mutex<SharedMonitorState>>,
    tx: &mpsc::Sender<WorkerCmd>,
    warmup_frames: u32,
) -> Result<(*mut PineGuardGstPipelineOpaque, *const FrameCallbackCtx), String> {
    let ctx = Arc::new(FrameCallbackCtx {
        shared: shared.clone(),
        detector: Mutex::new(MotionDetector::new(warmup_frames)),
        tx: tx.clone(),
    });
    let raw_ctx = Arc::into_raw(ctx);
    let c_desc = CString::new(desc).map_err(|_| "Invalid pipeline string".to_string())?;
    let mut err_ptr: *mut c_char = ptr::null_mut();
    let pipe = unsafe {
        pineguard_gst_start(c_desc.as_ptr(), on_gst_frame, raw_ctx as *mut c_void, &mut err_ptr)
    };
    if pipe.is_null() {
        let msg = if err_ptr.is_null() {
            "GStreamer failed to start".to_string()
        } else {
            let s = unsafe { CStr::from_ptr(err_ptr).to_string_lossy().into_owned() };
            unsafe { pineguard_free_str(err_ptr) };
            s
        };
        unsafe { drop(Arc::from_raw(raw_ctx)) };
        return Err(msg);
    }
    Ok((pipe, raw_ctx))
}

fn stop_pipe(
    active: &mut Option<(*mut PineGuardGstPipelineOpaque, *const FrameCallbackCtx)>,
    send_eos: bool,
) {
    if let Some((pipe, raw_ctx)) = active.take() {
        unsafe {
            pineguard_gst_stop(pipe, i32::from(send_eos));
            drop(Arc::from_raw(raw_ctx));
        }
    }
}

/// Create and send an SMS alert via ModemManager (`mmcli`).
pub fn send_sms_alert(raw_number: &str, message: &str) -> Result<String, String> {
    let num = sanitize_phone_number(raw_number);
    let digit_count = num.chars().filter(|c| c.is_ascii_digit()).count();
    if digit_count < 3 {
        return Err("Enter a valid phone number".to_string());
    }
    if env::var("PINEGUARD_SILENT_TEST").is_ok_and(|v| v == "1") {
        return Ok(format!("Test mode: SMS to {num} skipped"));
    }

    let clean_msg: String = message
        .chars()
        .filter(|&c| {
            c.is_ascii_alphanumeric()
                || matches!(c, ' ' | '.' | ':' | '-' | '_' | '(' | ')' | '!' | '%' | '/')
        })
        .take(160)
        .collect();
    let final_msg = if clean_msg.trim().is_empty() {
        "PineGuard Alert: Motion detected.".to_string()
    } else {
        clean_msg
    };

    let create_arg = format!("text='{final_msg}',number='{num}'");
    let create_out = Command::new("mmcli")
        .args(["-m", "any", "--messaging-create-sms", &create_arg])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .map_err(|e| format!("mmcli unavailable: {e}"))?;

    let stdout_s = String::from_utf8_lossy(&create_out.stdout);
    let stderr_s = String::from_utf8_lossy(&create_out.stderr);
    if !create_out.status.success() {
        let detail = if stderr_s.trim().is_empty() {
            stdout_s.trim()
        } else {
            stderr_s.trim()
        };
        return Err(format!("SMS create failed: {detail}"));
    }

    let sms_path = stdout_s
        .split_whitespace()
        .find(|tok| tok.contains("/org/freedesktop/ModemManager1/SMS/"))
        .map(|tok| tok.trim_end_matches(|c: char| !c.is_ascii_digit()))
        .filter(|tok| tok.starts_with("/org/freedesktop/ModemManager1/SMS/"))
        .ok_or_else(|| format!("SMS path missing: {}", stdout_s.trim()))?;

    let send_out = Command::new("mmcli")
        .args(["-s", sms_path, "--send"])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .map_err(|e| format!("mmcli send failed: {e}"))?;

    if send_out.status.success() {
        Ok(format!("Alert SMS sent to {num}"))
    } else {
        let s_out = String::from_utf8_lossy(&send_out.stdout);
        let s_err = String::from_utf8_lossy(&send_out.stderr);
        let detail = if s_err.trim().is_empty() {
            s_out.trim()
        } else {
            s_err.trim()
        };
        Err(format!("SMS send failed: {detail}"))
    }
}

fn trigger_motion_alerts(
    notify: bool,
    voice_alert: bool,
    sms_target: Option<(String, String)>,
) {
    if let Some((num, msg)) = sms_target {
        thread::spawn(move || {
            let status = match send_sms_alert(&num, &msg) {
                Ok(s) => s,
                Err(e) => e,
            };
            dispatch_ui(CameraEvent::SmsStatus(status));
        });
    }
    if env::var("PINEGUARD_SILENT_TEST").is_ok_and(|v| v == "1") {
        return;
    }
    if notify {
        let _ = Command::new("gdbus")
            .args([
                "call",
                "--session",
                "--dest",
                "org.freedesktop.Notifications",
                "--object-path",
                "/org/freedesktop/Notifications",
                "--method",
                "org.freedesktop.Notifications.Notify",
                "PineGuard",
                "0",
                "org.pinephone.PineGuard",
                "PineGuard Motion Detected",
                "Recording video and voice audio.",
                "[]",
                "{'urgency': <byte 2>}",
                "8000",
            ])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn();
    }
    if voice_alert {
        thread::spawn(|| {
            let wav = get_videos_dir().join(".alert_voice.wav");
            let piper = "/home/mobian/.local/bin/piper";
            let model = "/home/mobian/.local/share/piper-voices/en_US-ryan-medium.onnx";
            let ok = if fs::metadata(piper).is_ok() && fs::metadata(model).is_ok() {
                if !wav.exists() {
                    if let Ok(mut ch) = Command::new(piper)
                        .args(["-m", model, "-f"])
                        .arg(&wav)
                        .stdin(Stdio::piped())
                        .stdout(Stdio::null())
                        .stderr(Stdio::null())
                        .spawn()
                    {
                        if let Some(mut st) = ch.stdin.take() {
                            use std::io::Write;
                            let _ = st.write_all(b"Motion detected. Recording in progress.\n");
                        }
                        ch.wait().map(|s| s.success()).unwrap_or(false)
                    } else {
                        false
                    }
                } else {
                    true
                }
            } else {
                false
            };
            if ok && wav.exists() {
                let _ = Command::new("pw-play")
                    .arg(&wav)
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .status();
            }
        });
    }
}

fn controller_loop(
    rx: mpsc::Receiver<WorkerCmd>,
    tx: mpsc::Sender<WorkerCmd>,
    shared: Arc<Mutex<SharedMonitorState>>,
    cameras: Vec<CameraDevice>,
) {
    let mut active: Option<(*mut PineGuardGstPipelineOpaque, *const FrameCallbackCtx)> = None;
    let is_test = env::var("PINEGUARD_TEST_SOURCE").is_ok_and(|v| v == "1");
    let warmup_cnt = if is_test { 3 } else { 15 }; // ~2.5s real camera AE settle

    while let Ok(cmd) = rx.recv() {
        match cmd {
            WorkerCmd::Shutdown => {
                let was_rec = shared.lock().unwrap().recording;
                stop_pipe(&mut active, was_rec);
                let (saved_path, storage, max_c) = {
                    let mut g = shared.lock().unwrap();
                    g.recording = false;
                    g.manual_recording = false;
                    (g.active_clip_path.take(), g.storage, g.max_clips)
                };
                if was_rec {
                    if let Some(p) = saved_path {
                        let _ = prune_old_clips_for(storage, max_c);
                        let _ = p;
                    }
                }
                break;
            }
            WorkerCmd::StartWatch | WorkerCmd::RestartWatch => {
                let was_rec = shared.lock().unwrap().recording;
                stop_pipe(&mut active, was_rec);
                let facing = {
                    let mut g = shared.lock().unwrap();
                    g.recording = false;
                    g.rec_started_at = None;
                    g.active_clip_path = None;
                    g.facing
                };
                let cam = select_camera(&cameras, facing);
                let desc = build_watch_pipeline(cam);
                match start_pipe(&desc, &shared, &tx, warmup_cnt) {
                    Ok(p) => active = Some(p),
                    Err(e) => dispatch_ui(CameraEvent::Error(e)),
                }
            }
            WorkerCmd::CaptureTimelapsePhoto => {
                let (is_rec, facing, storage) = {
                    let g = shared.lock().unwrap();
                    (g.recording, g.facing, g.storage)
                };
                if is_rec {
                    continue;
                }
                stop_pipe(&mut active, false);
                let cam = select_camera(&cameras, facing);
                let photo_path = new_timelapse_photo_path_for(storage, "jpg");
                let tl_desc = if is_test {
                    "videotestsrc pattern=ball num-buffers=3 ! \
                     video/x-raw,width=640,height=360 ! videoconvert ! \
                     jpegenc quality=90 ! appsink name=jsink emit-signals=false sync=false"
                        .to_string()
                } else {
                    let tl_caps = if cam.node_name.contains("cci_ac4a000") {
                        "video/x-raw,format=RGBA,width=[1264,1280],height=[712,720]"
                    } else {
                        "video/x-raw,width=1280,height=720"
                    };
                    format!(
                        "pipewiresrc target-object=\"{}\" num-buffers=7 ! \
                         {tl_caps} ! videoflip method={} ! \
                         videoconvert ! jpegenc quality=90 ! \
                         appsink name=jsink emit-signals=false sync=false",
                        cam.node_name, cam.flip_method
                    )
                };
                let skip_frames = if is_test { 1 } else { 4 };
                match (CString::new(tl_desc), CString::new(photo_path.to_string_lossy().as_ref())) {
                    (Ok(c_desc), Ok(c_out)) => {
                        let mut err_ptr: *mut c_char = ptr::null_mut();
                        let ok = unsafe {
                            pineguard_gst_capture_jpeg(
                                c_desc.as_ptr(),
                                c_out.as_ptr(),
                                skip_frames,
                                &mut err_ptr,
                            )
                        };
                        if ok != 0 {
                            dispatch_ui(CameraEvent::TimelapseSaved { path: photo_path });
                        } else {
                            let msg = if err_ptr.is_null() {
                                "Timelapse capture failed".to_string()
                            } else {
                                let s = unsafe { CStr::from_ptr(err_ptr).to_string_lossy().into_owned() };
                                unsafe { pineguard_free_str(err_ptr) };
                                s
                            };
                            dispatch_ui(CameraEvent::Error(msg));
                        }
                    }
                    _ => dispatch_ui(CameraEvent::Error("Invalid timelapse path".to_string())),
                }
                let watch_desc = build_watch_pipeline(cam);
                match start_pipe(&watch_desc, &shared, &tx, warmup_cnt) {
                    Ok(p) => active = Some(p),
                    Err(e) => dispatch_ui(CameraEvent::Error(e)),
                }
            }
            WorkerCmd::TriggerMotionRecord | WorkerCmd::StartManualRecord => {
                let is_already_rec = shared.lock().unwrap().recording;
                if is_already_rec {
                    continue;
                }
                stop_pipe(&mut active, false);

                let is_motion_trigger = matches!(cmd, WorkerCmd::TriggerMotionRecord);
                let storage = shared.lock().unwrap().storage;
                let clip_path = new_clip_path_for(storage);
                let fname = clip_path
                    .file_name()
                    .map(|n| n.to_string_lossy().into_owned())
                    .unwrap_or_else(|| "clip.mp4".to_string());
                let (facing, with_audio, notify, voice_alert, sms_target) = {
                    let mut g = shared.lock().unwrap();
                    let now = Instant::now();
                    let do_notify = is_motion_trigger
                        && g.notify_on_motion
                        && g.last_notify_at
                            .is_none_or(|prev| now.duration_since(prev) >= Duration::from_secs(20));
                    if do_notify {
                        g.last_notify_at = Some(now);
                    }
                    let do_voice = is_motion_trigger && g.voice_alert;
                    let sms_target = if is_motion_trigger
                        && g.sms_alert_enabled
                        && !g.sms_phone_number.is_empty()
                        && g.last_sms_at.is_none_or(|prev| {
                            now.duration_since(prev)
                                >= Duration::from_secs(u64::from(g.sms_cooldown_secs))
                        }) {
                        g.last_sms_at = Some(now);
                        Some((
                            g.sms_phone_number.clone(),
                            format!("PineGuard Alert: Motion detected. Recording {fname}."),
                        ))
                    } else {
                        None
                    };
                    g.recording = true;
                    g.rec_started_at = Some(now);
                    if g.last_motion_at.is_none() {
                        g.last_motion_at = Some(now);
                    }
                    g.active_clip_path = Some(clip_path.clone());
                    (g.facing, g.record_audio, do_notify, do_voice, sms_target)
                };

                trigger_motion_alerts(notify, voice_alert, sms_target);

                let cam = select_camera(&cameras, facing);
                let desc = build_record_pipeline(cam, &clip_path, with_audio);
                match start_pipe(&desc, &shared, &tx, 3) {
                    Ok(p) => {
                        active = Some(p);
                        dispatch_ui(CameraEvent::RecordingStarted(clip_path));
                    }
                    Err(e) => {
                        {
                            let mut g = shared.lock().unwrap();
                            g.recording = false;
                            g.manual_recording = false;
                            g.rec_started_at = None;
                            g.active_clip_path = None;
                        }
                        dispatch_ui(CameraEvent::Error(format!("Record failed: {e}")));
                        let watch_desc = build_watch_pipeline(cam);
                        if let Ok(p) = start_pipe(&watch_desc, &shared, &tx, warmup_cnt) {
                            active = Some(p);
                        }
                    }
                }
            }
            WorkerCmd::StopRecordResumeWatch => {
                let (was_rec, clip_opt, facing, max_c, storage) = {
                    let g = shared.lock().unwrap();
                    (
                        g.recording,
                        g.active_clip_path.clone(),
                        g.facing,
                        g.max_clips,
                        g.storage,
                    )
                };
                if !was_rec {
                    continue;
                }
                stop_pipe(&mut active, true);
                {
                    let mut g = shared.lock().unwrap();
                    g.recording = false;
                    g.manual_recording = false;
                    g.rec_started_at = None;
                    g.last_motion_at = None;
                    g.active_clip_path = None;
                }
                if let Some(saved_path) = clip_opt {
                    let pruned = prune_old_clips_for(storage, max_c);
                    dispatch_ui(CameraEvent::RecordingSaved {
                        path: saved_path,
                        clips_pruned: pruned,
                    });
                }

                let cam = select_camera(&cameras, facing);
                let watch_desc = build_watch_pipeline(cam);
                match start_pipe(&watch_desc, &shared, &tx, warmup_cnt) {
                    Ok(p) => active = Some(p),
                    Err(e) => dispatch_ui(CameraEvent::Error(e)),
                }
            }
        }
    }
}
