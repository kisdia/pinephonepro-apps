//! Sci-fi visual theme, easing helpers, animated HUD painters, and floating combat FX.

use eframe::egui::{self, Align2, Color32, FontId, Pos2, Rect, Rounding, Stroke, Vec2};

use crate::ui::NavTab;

/// Cubic ease-out clamped to `[0.0, 1.0]`.
pub fn ease_out_cubic(t: f32) -> f32 {
    let clamped = t.clamp(0.0, 1.0);
    let inv = 1.0 - clamped;
    1.0 - inv * inv * inv
}

/// Linear interpolation between `a` and `b`.
pub fn lerp(a: f32, b: f32, t: f32) -> f32 {
    a + (b - a) * t
}

/// Tracks sliding navigation highlight position and smooth tab entrance progress.
pub struct TabTransition {
    pub active_idx: usize,
    pub pill_pos: f32,
    pub entrance: f32,
}

impl TabTransition {
    pub fn new(initial: NavTab) -> Self {
        let idx = Self::tab_index(initial);
        Self {
            active_idx: idx,
            pill_pos: idx as f32,
            entrance: 1.0,
        }
    }

    pub fn tab_index(tab: NavTab) -> usize {
        NavTab::ALL.iter().position(|t| *t == tab).unwrap_or(0)
    }

    /// Begin transitioning to `tab`, resetting the entrance curve when the tab actually changes.
    pub fn switch_to(&mut self, tab: NavTab) {
        let next = Self::tab_index(tab);
        if next != self.active_idx {
            self.active_idx = next;
            self.entrance = 0.0;
        }
    }

    /// Advance animation clocks by `dt` seconds.
    pub fn step(&mut self, dt: f32) {
        let dt = dt.clamp(0.0, 0.1);
        if self.entrance < 1.0 {
            self.entrance = (self.entrance + dt / 0.20).min(1.0);
        }
        let target = self.active_idx as f32;
        let diff = target - self.pill_pos;
        if diff.abs() < 0.002 {
            self.pill_pos = target;
        } else {
            let alpha = 1.0 - (-dt * 18.0).exp();
            self.pill_pos += diff * alpha;
        }
    }

    pub fn is_active(&self) -> bool {
        self.entrance < 1.0 || (self.pill_pos - self.active_idx as f32).abs() > 0.005
    }

    /// Eased entrance progress `[0.0, 1.0]` for subtle tab transitions.
    pub fn entrance_eased(&self) -> f32 {
        ease_out_cubic(self.entrance)
    }
}

/// Single floating text popup rendered over the battle or ship viewport.
pub struct FloatingFx {
    pub pos: Pos2,
    pub text: String,
    pub color: Color32,
    pub elapsed: f32,
    pub duration: f32,
}

/// Short-lived queue of floating combat/telemetry popups.
#[derive(Default)]
pub struct FxQueue {
    pub items: Vec<FloatingFx>,
}

impl FxQueue {
    pub fn push(&mut self, pos: Pos2, text: impl Into<String>, color: Color32, duration: f32) {
        self.items.push(FloatingFx {
            pos,
            text: text.into(),
            color,
            elapsed: 0.0,
            duration: duration.max(0.05),
        });
    }

    pub fn step(&mut self, dt: f32) {
        let dt = dt.clamp(0.0, 0.1);
        for item in &mut self.items {
            item.elapsed += dt;
        }
        self.items.retain(|item| item.elapsed < item.duration);
    }

    pub fn is_empty(&self) -> bool {
        self.items.is_empty()
    }

    pub fn paint(&self, painter: &egui::Painter) {
        for item in &self.items {
            let t = (item.elapsed / item.duration).clamp(0.0, 1.0);
            let alpha = ((1.0 - t * t) * 255.0) as u8;
            let lift = ease_out_cubic(t) * 22.0_f32;
            let p = Pos2::new(item.pos.x, item.pos.y - lift);
            let col = Color32::from_rgba_unmultiplied(item.color.r(), item.color.g(), item.color.b(), alpha);
            let shadow = Color32::from_rgba_unmultiplied(6, 10, 18, alpha);
            let font = FontId::proportional(13.0_f32);
            painter.text(p + Vec2::new(1.0_f32, 1.0_f32), Align2::CENTER_CENTER, &item.text, font.clone(), shadow);
            painter.text(p, Align2::CENTER_CENTER, &item.text, font, col);
        }
    }
}

/// Apply deep-space sci-fi colors, crisp bevel borders, and touch spacing.
pub fn apply_sci_fi_theme(ctx: &egui::Context) {
    let mut style = (*ctx.style()).clone();
    style.spacing.button_padding = Vec2::new(8.0_f32, 5.0_f32);
    style.spacing.item_spacing = Vec2::new(6.0_f32, 4.0_f32);
    let mut vis = egui::Visuals::dark();
    vis.window_fill = Color32::from_rgb(9, 13, 24);
    vis.panel_fill = Color32::from_rgb(8, 12, 22);
    vis.extreme_bg_color = Color32::from_rgb(4, 7, 14);
    vis.faint_bg_color = Color32::from_rgb(14, 21, 38);
    vis.window_stroke = Stroke::new(1.0_f32, Color32::from_rgb(38, 62, 102));
    vis.widgets.noninteractive.bg_fill = Color32::from_rgb(13, 19, 34);
    vis.widgets.noninteractive.bg_stroke = Stroke::new(1.0_f32, Color32::from_rgb(32, 50, 82));
    vis.widgets.noninteractive.rounding = Rounding::same(6.0_f32);
    vis.widgets.inactive.bg_fill = Color32::from_rgb(18, 28, 48);
    vis.widgets.inactive.bg_stroke = Stroke::new(1.0_f32, Color32::from_rgb(46, 78, 124));
    vis.widgets.inactive.rounding = Rounding::same(6.0_f32);
    vis.widgets.hovered.bg_fill = Color32::from_rgb(24, 40, 68);
    vis.widgets.hovered.bg_stroke = Stroke::new(1.2_f32, Color32::from_rgb(80, 175, 245));
    vis.widgets.hovered.rounding = Rounding::same(6.0_f32);
    vis.widgets.active.bg_fill = Color32::from_rgb(32, 56, 94);
    vis.widgets.active.bg_stroke = Stroke::new(1.5_f32, Color32::from_rgb(110, 225, 255));
    vis.widgets.active.rounding = Rounding::same(6.0_f32);
    vis.selection.bg_fill = Color32::from_rgb(28, 72, 118);
    vis.selection.stroke = Stroke::new(1.2_f32, Color32::from_rgb(96, 220, 255));
    style.visuals = vis;
    ctx.set_style(style);
}

/// Deterministic twinkling starfield backdrop with soft subtle nebula haze.
pub fn paint_starfield(painter: &egui::Painter, rect: Rect, time: f64, seed: u64) {
    painter.rect_filled(rect, Rounding::same(6.0_f32), Color32::from_rgb(6, 10, 20));
    // Soft deep-space nebula blooms.
    let neb1 = Pos2::new(rect.left() + rect.width() * 0.25_f32, rect.top() + rect.height() * 0.35_f32);
    let neb2 = Pos2::new(rect.left() + rect.width() * 0.78_f32, rect.top() + rect.height() * 0.68_f32);
    painter.circle_filled(neb1, rect.width() * 0.26_f32, Color32::from_rgba_unmultiplied(36, 72, 145, 22));
    painter.circle_filled(neb2, rect.width() * 0.24_f32, Color32::from_rgba_unmultiplied(110, 46, 140, 18));

    let mut s = seed ^ 0x9e37_79b9_7f4a_7c15;
    for i in 0..34 {
        s = s.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        let rx = ((s >> 16) & 0xffff) as f32 / 65535.0_f32;
        let ry = ((s >> 32) & 0xffff) as f32 / 65535.0_f32;
        let phase = ((s >> 48) & 0xff) as f32 * 0.05_f32;
        let x = rect.left() + 4.0_f32 + rx * (rect.width() - 8.0_f32).max(1.0_f32);
        let y = rect.top() + 4.0_f32 + ry * (rect.height() - 8.0_f32).max(1.0_f32);
        let twinkle = 0.55_f32 + 0.45_f32 * ((time as f32 * 1.9_f32 + phase).sin());
        let alpha = (twinkle * if i % 5 == 0 { 220.0_f32 } else { 130.0_f32 }) as u8;
        let radius = if i % 7 == 0 { 1.4_f32 } else { 0.9_f32 };
        let col = if i % 6 == 0 {
            Color32::from_rgba_unmultiplied(150, 215, 255, alpha)
        } else if i % 9 == 0 {
            Color32::from_rgba_unmultiplied(255, 215, 160, alpha)
        } else {
            Color32::from_rgba_unmultiplied(220, 232, 250, alpha)
        };
        painter.circle_filled(Pos2::new(x, y), radius, col);
    }
}

/// Smoothly animated segmented sci-fi HP gauge.
pub fn paint_hp_bar(
    ui: &mut egui::Ui,
    id_salt: &str,
    hp: i32,
    max_hp: i32,
    width: f32,
    height: f32,
    fill_color: Color32,
) {
    let (rect, _) = ui.allocate_exact_size(Vec2::new(width, height), egui::Sense::hover());
    let max_f = max_hp.max(1) as f32;
    let target = (hp.max(0) as f32 / max_f).clamp(0.0_f32, 1.0_f32);
    let anim_frac = ui
        .ctx()
        .animate_value_with_time(ui.make_persistent_id(id_salt), target, 0.22_f32);
    let p = ui.painter();
    p.rect_filled(rect, Rounding::same(3.0_f32), Color32::from_rgb(12, 17, 30));
    if anim_frac > 0.01_f32 {
        let fill_rect = Rect::from_min_size(
            rect.min,
            Vec2::new((rect.width() * anim_frac).max(3.0_f32), rect.height()),
        );
        p.rect_filled(fill_rect, Rounding::same(3.0_f32), fill_color);
        let top_sheen = Rect::from_min_size(fill_rect.min, Vec2::new(fill_rect.width(), (rect.height() * 0.35_f32).max(2.0_f32)));
        p.rect_filled(top_sheen, Rounding::same(2.0_f32), Color32::from_rgba_unmultiplied(255, 255, 255, 42));
    }
    p.rect_stroke(rect, Rounding::same(3.0_f32), Stroke::new(1.0_f32, Color32::from_rgb(48, 70, 108)));
    p.text(
        rect.center(),
        Align2::CENTER_CENTER,
        format!("{}/{}", hp.max(0), max_hp.max(1)),
        FontId::proportional((height - 2.0_f32).clamp(9.0_f32, 12.0_f32)),
        Color32::from_rgb(242, 248, 255),
    );
}

/// Paint glowing diamond energy crystals up to `max_e`, lighting up `current` active cells.
pub fn paint_energy_crystals(ui: &mut egui::Ui, current: i32, max_e: i32, time: f64) {
    let cap = max_e.clamp(1, 10);
    let w = cap as f32 * 9.5_f32 + 2.0_f32;
    let (rect, _) = ui.allocate_exact_size(Vec2::new(w, 12.0_f32), egui::Sense::hover());
    let p = ui.painter();
    let cy = rect.center().y;
    for i in 0..cap {
        let cx = rect.left() + 5.0_f32 + i as f32 * 9.5_f32;
        let active = i < current;
        let pulse = if active {
            0.85_f32 + 0.15_f32 * ((time as f32 * 4.5_f32 + i as f32 * 0.7_f32).sin())
        } else {
            1.0_f32
        };
        let r = 3.8_f32 * pulse;
        let pts = vec![
            Pos2::new(cx, cy - r),
            Pos2::new(cx + r * 0.85_f32, cy),
            Pos2::new(cx, cy + r),
            Pos2::new(cx - r * 0.85_f32, cy),
        ];
        if active {
            p.circle_filled(Pos2::new(cx, cy), r + 1.5_f32, Color32::from_rgba_unmultiplied(80, 210, 255, 38));
            p.add(egui::Shape::convex_polygon(
                pts,
                Color32::from_rgb(95, 225, 255),
                Stroke::new(1.0_f32, Color32::from_rgb(210, 248, 255)),
            ));
        } else {
            p.add(egui::Shape::convex_polygon(
                pts,
                Color32::from_rgb(18, 26, 44),
                Stroke::new(0.8_f32, Color32::from_rgb(48, 68, 102)),
            ));
        }
    }
}

/// Vector sci-fi icon painted inside bottom navigation tabs.
pub fn paint_nav_icon(painter: &egui::Painter, center: Pos2, tab: NavTab, color: Color32) {
    let s = 5.5_f32;
    let stroke = Stroke::new(1.3_f32, color);
    match tab {
        NavTab::Galaxy => {
            painter.circle_stroke(center, s, stroke);
            painter.circle_filled(center, 1.8_f32, color);
            painter.circle_filled(center + Vec2::new(s * 0.65_f32, -s * 0.45_f32), 1.3_f32, color);
        }
        NavTab::Planet => {
            painter.circle_stroke(center, s * 0.78_f32, stroke);
            painter.line_segment(
                [center + Vec2::new(-s * 1.15_f32, s * 0.35_f32), center + Vec2::new(s * 1.15_f32, -s * 0.35_f32)],
                stroke,
            );
        }
        NavTab::Ship => {
            let pts = vec![
                center + Vec2::new(0.0_f32, -s),
                center + Vec2::new(s * 0.8_f32, s * 0.85_f32),
                center + Vec2::new(0.0_f32, s * 0.4_f32),
                center + Vec2::new(-s * 0.8_f32, s * 0.85_f32),
            ];
            painter.add(egui::Shape::convex_polygon(pts, Color32::TRANSPARENT, stroke));
        }
        NavTab::Battle => {
            painter.line_segment([center + Vec2::new(-s * 0.85_f32, -s * 0.85_f32), center + Vec2::new(s * 0.85_f32, s * 0.85_f32)], stroke);
            painter.line_segment([center + Vec2::new(s * 0.85_f32, -s * 0.85_f32), center + Vec2::new(-s * 0.85_f32, s * 0.85_f32)], stroke);
            painter.circle_filled(center, 1.5_f32, color);
        }
        NavTab::Cargo => {
            let r = Rect::from_center_size(center, Vec2::splat(s * 1.55_f32));
            painter.rect_stroke(r, Rounding::same(2.0_f32), stroke);
            painter.line_segment([Pos2::new(r.left(), center.y - 1.0_f32), Pos2::new(r.right(), center.y - 1.0_f32)], stroke);
        }
        NavTab::Net => {
            let top = center + Vec2::new(0.0_f32, -s * 0.8_f32);
            let left = center + Vec2::new(-s * 0.8_f32, s * 0.7_f32);
            let right = center + Vec2::new(s * 0.8_f32, s * 0.7_f32);
            painter.line_segment([top, left], stroke);
            painter.line_segment([top, right], stroke);
            painter.line_segment([left, right], stroke);
            for pt in [top, left, right] {
                painter.circle_filled(pt, 1.6_f32, color);
            }
        }
    }
}

/// Animated corner-bracket target reticle overlaid on selected tiles, hardpoints, or attack targets.
pub fn paint_target_reticle(painter: &egui::Painter, rect: Rect, color: Color32, time: f64) {
    let pulse = 1.0_f32 + 1.4_f32 * ((time as f32 * 5.0_f32).sin());
    let r = rect.expand(pulse.max(0.0_f32));
    let arm = (r.width().min(r.height()) * 0.28_f32).clamp(4.0_f32, 9.0_f32);
    let stroke = Stroke::new(1.8_f32, color);
    // Top-left
    painter.line_segment([r.left_top(), r.left_top() + Vec2::new(arm, 0.0_f32)], stroke);
    painter.line_segment([r.left_top(), r.left_top() + Vec2::new(0.0_f32, arm)], stroke);
    // Top-right
    painter.line_segment([r.right_top(), r.right_top() + Vec2::new(-arm, 0.0_f32)], stroke);
    painter.line_segment([r.right_top(), r.right_top() + Vec2::new(0.0_f32, arm)], stroke);
    // Bottom-left
    painter.line_segment([r.left_bottom(), r.left_bottom() + Vec2::new(arm, 0.0_f32)], stroke);
    painter.line_segment([r.left_bottom(), r.left_bottom() + Vec2::new(0.0_f32, -arm)], stroke);
    // Bottom-right
    painter.line_segment([r.right_bottom(), r.right_bottom() + Vec2::new(-arm, 0.0_f32)], stroke);
    painter.line_segment([r.right_bottom(), r.right_bottom() + Vec2::new(0.0_f32, -arm)], stroke);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ease_out_cubic_bounds() {
        assert!((ease_out_cubic(-0.5) - 0.0).abs() < 1e-6);
        assert!((ease_out_cubic(0.0) - 0.0).abs() < 1e-6);
        assert!((ease_out_cubic(1.0) - 1.0).abs() < 1e-6);
        assert!((ease_out_cubic(1.5) - 1.0).abs() < 1e-6);
        assert!(ease_out_cubic(0.5) > 0.8);
    }

    #[test]
    fn tab_transition_steps_smoothly_to_target() {
        let mut t = TabTransition::new(NavTab::Galaxy);
        assert!(!t.is_active());
        t.switch_to(NavTab::Battle);
        assert_eq!(t.active_idx, 3);
        assert!(t.is_active());
        for _ in 0..30 {
            t.step(0.03);
        }
        assert!((t.pill_pos - 3.0).abs() < 0.01);
        assert!((t.entrance_eased() - 1.0).abs() < 1e-5);
    }

    #[test]
    fn fx_queue_expires_items() {
        let mut q = FxQueue::default();
        q.push(Pos2::new(10.0, 20.0), "-4", Color32::RED, 0.5);
        assert_eq!(q.items.len(), 1);
        q.step(0.08);
        assert_eq!(q.items.len(), 1);
        for _ in 0..10 {
            q.step(0.08);
        }
        assert!(q.is_empty());
    }
}
