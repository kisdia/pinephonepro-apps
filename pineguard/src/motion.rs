//! Stationary background motion detector with AE brightness compensation and persistence filter.

use crate::config::Sensitivity;

const GRID_W: usize = 160;
const GRID_H: usize = 90;

#[derive(Debug, Clone, Copy)]
pub struct MotionBBox {
    pub x0: f64,
    pub y0: f64,
    pub x1: f64,
    pub y1: f64,
}

#[derive(Debug, Clone)]
pub struct MotionResult {
    pub warmup_left: u32,
    pub changed_pct: f64,
    pub triggered: bool,
    pub bbox: Option<MotionBBox>,
}

/// Fast stationary-camera motion detector operating on a 160x90 luma grid.
pub struct MotionDetector {
    bg: Vec<f32>,
    sample: Vec<u8>,
    initialized: bool,
    warmup_frames: u32,
    consecutive_hits: u32,
    required_hits: u32,
}

impl MotionDetector {
    pub fn new(warmup_frames: u32) -> Self {
        Self {
            bg: vec![0.0; GRID_W * GRID_H],
            sample: vec![0; GRID_W * GRID_H],
            initialized: false,
            warmup_frames,
            consecutive_hits: 0,
            required_hits: 2,
        }
    }

    /// Analyze a BGRA frame against the stationary EMA background model.
    pub fn analyze(
        &mut self,
        bgra: &[u8],
        width: usize,
        height: usize,
        stride: usize,
        sensitivity: Sensitivity,
        min_area_pct: f64,
        armed: bool,
    ) -> MotionResult {
        if width == 0 || height == 0 || stride < width * 4 {
            return MotionResult {
                warmup_left: self.warmup_frames,
                changed_pct: 0.0,
                triggered: false,
                bbox: None,
            };
        }

        // Downsample BGRA frame into 160x90 Rec.601 luma buffer
        for gy in 0..GRID_H {
            let sy = (gy * height) / GRID_H;
            let row_off = sy * stride;
            for gx in 0..GRID_W {
                let sx = (gx * width) / GRID_W;
                let px = row_off + sx * 4;
                if px + 2 >= bgra.len() {
                    continue;
                }
                let b = bgra[px] as u32;
                let g = bgra[px + 1] as u32;
                let r = bgra[px + 2] as u32;
                let y = ((r * 77 + g * 150 + b * 29) >> 8) as u8;
                self.sample[gy * GRID_W + gx] = y;
            }
        }

        let total_cells = GRID_W * GRID_H;
        if !self.initialized {
            for i in 0..self.sample.len() {
                self.bg[i] = self.sample[i] as f32;
            }
            self.initialized = true;
            self.consecutive_hits = 0;
            return MotionResult {
                warmup_left: self.warmup_frames,
                changed_pct: 0.0,
                triggered: false,
                bbox: None,
            };
        }

        // Compute median signed delta across grid in O(N) so global AE shifts are ignored
        // even when a large foreground subject occupies part of the frame.
        let mut hist = [0u32; 511];
        for i in 0..total_cells {
            let d = (self.sample[i] as i32 - self.bg[i].round() as i32).clamp(-255, 255);
            hist[(d + 255) as usize] += 1;
        }
        let target_rank = (total_cells / 2) as u32;
        let mut acc = 0u32;
        let mut med_bin = 255usize;
        for (bin, &cnt) in hist.iter().enumerate() {
            acc += cnt;
            if acc >= target_rank {
                med_bin = bin;
                break;
            }
        }
        let ae_shift = (med_bin as i32 - 255) as f32;

        let diff_f = f32::from(sensitivity.pixel_diff_threshold());
        let min_area = min_area_pct.clamp(0.5, 95.0);

        let mut changed_count = 0usize;
        let mut min_gx = GRID_W;
        let mut max_gx = 0usize;
        let mut min_gy = GRID_H;
        let mut max_gy = 0usize;

        for gy in 0..GRID_H {
            let row = gy * GRID_W;
            for gx in 0..GRID_W {
                let idx = row + gx;
                let cur = self.sample[idx] as f32;
                let expected = (self.bg[idx] + ae_shift).clamp(0.0, 255.0);
                if (cur - expected).abs() > diff_f {
                    changed_count += 1;
                    min_gx = min_gx.min(gx);
                    max_gx = max_gx.max(gx);
                    min_gy = min_gy.min(gy);
                    max_gy = max_gy.max(gy);
                }
            }
        }

        let changed_pct = (changed_count as f64 / total_cells as f64) * 100.0;

        if self.warmup_frames > 0 {
            self.warmup_frames -= 1;
            // Faster settle during initial 3s camera AE stabilization
            for i in 0..self.sample.len() {
                let s = self.sample[i] as f32;
                self.bg[i] = self.bg[i] * 0.72 + s * 0.28;
            }
            return MotionResult {
                warmup_left: self.warmup_frames,
                changed_pct,
                triggered: false,
                bbox: None,
            };
        }

        // Update background slowly when still, freeze/crawl when large motion is present
        let alpha: f32 = if changed_pct >= min_area { 0.01 } else { 0.06 };
        let keep = 1.0 - alpha;
        for i in 0..self.sample.len() {
            self.bg[i] = self.bg[i] * keep + (self.sample[i] as f32) * alpha;
        }

        let hit_now = armed && changed_pct >= min_area;
        if hit_now {
            self.consecutive_hits = self.consecutive_hits.saturating_add(1);
        } else {
            self.consecutive_hits = 0;
        }

        let bbox = if changed_pct >= min_area && max_gx >= min_gx && max_gy >= min_gy {
            Some(MotionBBox {
                x0: min_gx as f64 / GRID_W as f64,
                y0: min_gy as f64 / GRID_H as f64,
                x1: (max_gx + 1) as f64 / GRID_W as f64,
                y1: (max_gy + 1) as f64 / GRID_H as f64,
            })
        } else {
            None
        };

        MotionResult {
            warmup_left: 0,
            changed_pct,
            triggered: armed && self.consecutive_hits >= self.required_hits,
            bbox,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_bgra_frame(w: usize, h: usize, luma: u8, rect: Option<(usize, usize, usize, usize, u8)>) -> Vec<u8> {
        let mut buf = vec![luma; w * h * 4];
        for px in buf.chunks_exact_mut(4) {
            px[3] = 255;
        }
        if let Some((x0, y0, x1, y1, val)) = rect {
            for y in y0.min(h)..y1.min(h) {
                for x in x0.min(w)..x1.min(w) {
                    let i = (y * w + x) * 4;
                    buf[i] = val;
                    buf[i + 1] = val;
                    buf[i + 2] = val;
                }
            }
        }
        buf
    }

    #[test]
    fn static_and_ae_shift_do_not_trigger_but_moving_object_does() {
        let mut det = MotionDetector::new(2);
        let calm = make_bgra_frame(320, 180, 70, None);
        // Init + 2 warmup frames
        assert!(!det.analyze(&calm, 320, 180, 320 * 4, Sensitivity::Medium, 2.0, true).triggered);
        assert!(!det.analyze(&calm, 320, 180, 320 * 4, Sensitivity::Medium, 2.0, true).triggered);
        assert!(!det.analyze(&calm, 320, 180, 320 * 4, Sensitivity::Medium, 2.0, true).triggered);

        // Steady calm scene
        let r_calm = det.analyze(&calm, 320, 180, 320 * 4, Sensitivity::Medium, 2.0, true);
        assert!(!r_calm.triggered && r_calm.changed_pct < 0.1);

        // Global AE brightness jump (+45 luma everywhere) stays ignored
        let bright = make_bgra_frame(320, 180, 115, None);
        assert!(!det.analyze(&bright, 320, 180, 320 * 4, Sensitivity::Medium, 2.0, true).triggered);

        // Moving intruder rectangle triggers after 2 consecutive frames
        let intruder = make_bgra_frame(320, 180, 70, Some((100, 40, 220, 140, 230)));
        let r1 = det.analyze(&intruder, 320, 180, 320 * 4, Sensitivity::Medium, 2.0, true);
        assert!(!r1.triggered, "Single-frame persistence guard should hold");
        let r2 = det.analyze(&intruder, 320, 180, 320 * 4, Sensitivity::Medium, 2.0, true);
        assert!(r2.triggered, "Second motion frame must trigger recording");
        let bbox = r2.bbox.expect("Expected motion bounding box");
        assert!(bbox.x0 > 0.25 && bbox.x1 < 0.75);
    }

    #[test]
    fn threshold_percent_gates_motion_trigger() {
        let mut det = MotionDetector::new(2);
        let calm = make_bgra_frame(320, 180, 70, None);
        // Init + 2 warmup frames
        for _ in 0..3 {
            assert!(!det.analyze(&calm, 320, 180, 320 * 4, Sensitivity::Medium, 20.0, true).triggered);
        }

        // 100x58 rectangle = 5800 / 57600 ~= 10.1% area -> below 20% threshold, never triggers
        let small_motion = make_bgra_frame(320, 180, 70, Some((10, 10, 110, 68, 230)));
        for _ in 0..4 {
            let res = det.analyze(&small_motion, 320, 180, 320 * 4, Sensitivity::Medium, 20.0, true);
            assert!(
                res.changed_pct > 8.0 && res.changed_pct < 15.0,
                "Unexpected changed_pct for small rect: {}",
                res.changed_pct
            );
            assert!(!res.triggered, "Motion below 20% threshold must not trigger");
        }

        // 150x100 rectangle = 15000 / 57600 ~= 26.0% area -> above 20% threshold
        let large_motion = make_bgra_frame(320, 180, 70, Some((60, 30, 210, 130, 230)));
        let r1 = det.analyze(&large_motion, 320, 180, 320 * 4, Sensitivity::Medium, 20.0, true);
        assert!(!r1.triggered, "Single-frame persistence guard should hold");
        let r2 = det.analyze(&large_motion, 320, 180, 320 * 4, Sensitivity::Medium, 20.0, true);
        assert!(r2.triggered && r2.changed_pct >= 20.0, "Large motion >=20% must trigger");
    }
}
