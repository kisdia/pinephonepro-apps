//! Procedural 9x9 3-tone animated creature sprites + spaceship hull silhouette painters.

use eframe::egui::{self, Color32, Pos2, Rect, Rounding, Stroke, Vec2};

use crate::ship::ShipHull;

pub fn rgb(c: [u8; 3]) -> Color32 {
    Color32::from_rgb(c[0], c[1], c[2])
}

fn shade(c: Color32, mul: f32) -> Color32 {
    let clamp = |v: f32| v.round().clamp(0.0_f32, 255.0_f32) as u8;
    Color32::from_rgb(
        clamp(c.r() as f32 * mul),
        clamp(c.g() as f32 * mul),
        clamp(c.b() as f32 * mul),
    )
}

/// Crisp 9x9 symmetrical creature sprite convenience wrapper (static phase).
pub fn paint_creature_glyph(
    painter: &egui::Painter,
    rect: Rect,
    seed: u64,
    primary: Color32,
    border: Color32,
) {
    paint_creature_glyph_animated(painter, rect, seed, primary, border, 0.0, false);
}

/// Rich 9x9 3-tone shaded procedural creature sprite with ambient glow, breathing bob, and optional shimmer.
pub fn paint_creature_glyph_animated(
    painter: &egui::Painter,
    rect: Rect,
    seed: u64,
    primary: Color32,
    border: Color32,
    time: f64,
    shimmer: bool,
) {
    let phase = ((seed & 0xff) as f32) * 0.17_f32;
    let bob = ((time as f32 * 2.8_f32 + phase).sin()) * (rect.height() * 0.025_f32);

    // Dark cosmic plaque + radial ambient aura.
    painter.rect_filled(rect, Rounding::same(4.0_f32), Color32::from_rgb(10, 14, 24));
    let aura_alpha = if shimmer {
        (55.0_f32 + 25.0_f32 * ((time as f32 * 4.2_f32 + phase).sin())) as u8
    } else {
        36
    };
    painter.circle_filled(
        rect.center(),
        rect.width().min(rect.height()) * 0.42_f32,
        Color32::from_rgba_unmultiplied(primary.r(), primary.g(), primary.b(), aura_alpha),
    );

    let border_col = if shimmer {
        let s = 0.72_f32 + 0.28_f32 * ((time as f32 * 4.5_f32).sin());
        Color32::from_rgb(
            (border.r() as f32 * s + 255.0_f32 * (1.0_f32 - s) * 0.35_f32).min(255.0_f32) as u8,
            (border.g() as f32 * s + 235.0_f32 * (1.0_f32 - s) * 0.35_f32).min(255.0_f32) as u8,
            (border.b() as f32 * s + 180.0_f32 * (1.0_f32 - s) * 0.35_f32).min(255.0_f32) as u8,
        )
    } else {
        border
    };
    painter.rect_stroke(
        rect,
        Rounding::same(4.0_f32),
        Stroke::new(if shimmer { 1.8_f32 } else { 1.4_f32 }, border_col),
    );

    let inner = rect.shrink(3.0_f32);
    let cell = (inner.width().min(inner.height())) / 9.0_f32;
    let origin = Pos2::new(
        inner.center().x - cell * 4.5_f32,
        inner.center().y - cell * 4.5_f32 + bob,
    );

    let highlight = shade(primary, 1.38_f32);
    let shadow = shade(primary, 0.56_f32);
    let eye_col = Color32::from_rgb(245, 250, 255);

    // 9 rows x 5 half-columns (mirrored across col 4).
    let mut grid = [[0u8; 9]; 9];
    let mut s = seed.wrapping_mul(0x9e37_79b9_7f4a_7c15) ^ 0x517cc1b727220a95;
    for r in 1..8usize {
        for c in 1..=4usize {
            s = s.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            let center_bias = if c >= 3 && (2..=6).contains(&r) { 75 } else { 42 };
            if (s >> 24) % 100 < center_bias {
                let tone = if r <= 2 || (s >> 16) % 7 == 0 {
                    3 // highlight
                } else if r >= 6 {
                    2 // shadow
                } else {
                    1 // base
                };
                grid[r][c] = tone;
                grid[r][8 - c] = tone;
            }
        }
    }
    // Guarantee core torso & glowing eyes on row 3.
    grid[3][3] = 4;
    grid[3][5] = 4;
    grid[4][4] = 1;
    grid[5][4] = 1;

    for (r, row) in grid.iter().enumerate() {
        for (c, &cell_kind) in row.iter().enumerate() {
            if cell_kind == 0 {
                continue;
            }
            let px = Rect::from_min_size(
                Pos2::new(origin.x + c as f32 * cell, origin.y + r as f32 * cell),
                Vec2::splat(cell * 0.94_f32),
            );
            let col = match cell_kind {
                1 => primary,
                2 => shadow,
                3 => highlight,
                _ => eye_col,
            };
            painter.rect_filled(px, Rounding::same(1.0_f32), col);
        }
    }
}

/// Paint distinct sci-fi spaceship silhouettes with flickering ion thrusters and optional shield aura.
pub fn paint_ship_hull(
    painter: &egui::Painter,
    rect: Rect,
    hull: ShipHull,
    has_shield: bool,
    time: f64,
) {
    let c = rect.center();
    let w = rect.width();
    let h = rect.height();
    let bob = (time as f32 * 2.1_f32).sin() * 2.2_f32;
    let c = Pos2::new(c.x, c.y + bob);

    if has_shield {
        let pulse = 0.85_f32 + 0.15_f32 * ((time as f32 * 3.6_f32).sin());
        painter.circle_filled(
            c,
            (w.min(h) * 0.45_f32) * pulse,
            Color32::from_rgba_unmultiplied(64, 195, 255, 28),
        );
        painter.circle_stroke(
            c,
            w.min(h) * 0.45_f32,
            Stroke::new(1.4_f32, Color32::from_rgba_unmultiplied(96, 220, 255, 130)),
        );
    }

    // Flickering ion thruster plumes at the aft (-x) side, safely inside hull_rect.
    let flicker = 0.72_f32 + 0.28_f32 * ((time as f32 * 18.0_f32).sin());
    let flame_len = (w * 0.11_f32) * flicker;
    let nozzles: &[f32] = match hull {
        ShipHull::ProspectorSkiff => &[0.0_f32],
        ShipHull::AutomatonBarge => &[-h * 0.16_f32, h * 0.16_f32],
        ShipHull::ValkyrieCorvette => &[-h * 0.12_f32, h * 0.12_f32],
        ShipHull::NomadArk => &[-h * 0.22_f32, 0.0_f32, h * 0.22_f32],
    };
    let aft_x = c.x - w * 0.28_f32;
    for &dy in nozzles {
        let ny = c.y + dy;
        let outer = vec![
            Pos2::new(aft_x, ny - 5.0_f32),
            Pos2::new(aft_x - flame_len, ny),
            Pos2::new(aft_x, ny + 5.0_f32),
        ];
        painter.add(egui::Shape::convex_polygon(
            outer,
            Color32::from_rgba_unmultiplied(70, 200, 255, 210),
            Stroke::NONE,
        ));
        let core = vec![
            Pos2::new(aft_x, ny - 2.3_f32),
            Pos2::new(aft_x - flame_len * 0.55_f32, ny),
            Pos2::new(aft_x, ny + 2.3_f32),
        ];
        painter.add(egui::Shape::convex_polygon(core, Color32::from_rgb(225, 250, 255), Stroke::NONE));
    }

    let (body_fill, trim_col, outline) = match hull {
        ShipHull::ProspectorSkiff => (
            Color32::from_rgb(56, 86, 128),
            Color32::from_rgb(100, 205, 240),
            Color32::from_rgb(135, 220, 255),
        ),
        ShipHull::AutomatonBarge => (
            Color32::from_rgb(122, 82, 46),
            Color32::from_rgb(235, 175, 85),
            Color32::from_rgb(250, 200, 120),
        ),
        ShipHull::ValkyrieCorvette => (
            Color32::from_rgb(70, 56, 122),
            Color32::from_rgb(185, 130, 255),
            Color32::from_rgb(215, 175, 255),
        ),
        ShipHull::NomadArk => (
            Color32::from_rgb(44, 108, 96),
            Color32::from_rgb(115, 245, 200),
            Color32::from_rgb(160, 255, 225),
        ),
    };

    let hull_pts = match hull {
        ShipHull::ProspectorSkiff => vec![
            Pos2::new(c.x - w * 0.34_f32, c.y - h * 0.22_f32),
            Pos2::new(c.x + w * 0.14_f32, c.y - h * 0.20_f32),
            Pos2::new(c.x + w * 0.39_f32, c.y),
            Pos2::new(c.x + w * 0.14_f32, c.y + h * 0.20_f32),
            Pos2::new(c.x - w * 0.34_f32, c.y + h * 0.22_f32),
        ],
        ShipHull::AutomatonBarge => vec![
            Pos2::new(c.x - w * 0.36_f32, c.y - h * 0.32_f32),
            Pos2::new(c.x + w * 0.22_f32, c.y - h * 0.32_f32),
            Pos2::new(c.x + w * 0.36_f32, c.y - h * 0.14_f32),
            Pos2::new(c.x + w * 0.36_f32, c.y + h * 0.14_f32),
            Pos2::new(c.x + w * 0.22_f32, c.y + h * 0.32_f32),
            Pos2::new(c.x - w * 0.36_f32, c.y + h * 0.32_f32),
        ],
        ShipHull::ValkyrieCorvette => vec![
            Pos2::new(c.x - w * 0.34_f32, c.y - h * 0.36_f32),
            Pos2::new(c.x - w * 0.04_f32, c.y - h * 0.14_f32),
            Pos2::new(c.x + w * 0.42_f32, c.y),
            Pos2::new(c.x - w * 0.04_f32, c.y + h * 0.14_f32),
            Pos2::new(c.x - w * 0.34_f32, c.y + h * 0.36_f32),
            Pos2::new(c.x - w * 0.24_f32, c.y),
        ],
        ShipHull::NomadArk => vec![
            Pos2::new(c.x - w * 0.38_f32, c.y - h * 0.34_f32),
            Pos2::new(c.x + w * 0.16_f32, c.y - h * 0.30_f32),
            Pos2::new(c.x + w * 0.42_f32, c.y - h * 0.10_f32),
            Pos2::new(c.x + w * 0.42_f32, c.y + h * 0.10_f32),
            Pos2::new(c.x + w * 0.16_f32, c.y + h * 0.30_f32),
            Pos2::new(c.x - w * 0.38_f32, c.y + h * 0.34_f32),
        ],
    };

    painter.add(egui::Shape::convex_polygon(
        hull_pts,
        body_fill,
        Stroke::new(1.8_f32, outline),
    ));

    // Dorsal ridge + glowing cockpit bridge.
    painter.line_segment(
        [Pos2::new(c.x - w * 0.24_f32, c.y), Pos2::new(c.x + w * 0.28_f32, c.y)],
        Stroke::new(2.0_f32, trim_col),
    );
    let bridge = Rect::from_center_size(
        Pos2::new(c.x + w * 0.16_f32, c.y),
        Vec2::new(w * 0.11_f32, h * 0.14_f32),
    );
    painter.rect_filled(bridge, Rounding::same(3.0_f32), Color32::from_rgb(165, 240, 255));
}
