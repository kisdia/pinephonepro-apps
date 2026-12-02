//! Cute animated chibi anime character renderer in pure Cairo for each bodyweight exercise.

use crate::workout::AnimePose;
use gtk4::cairo::{self, LineCap, LineJoin};
use std::f64::consts::{PI, TAU};

#[derive(Clone, Copy)]
struct Point {
    x: f64,
    y: f64,
}

fn pt(x: f64, y: f64) -> Point {
    Point { x, y }
}

fn lerp(a: f64, b: f64, t: f64) -> f64 {
    a + (b - a) * t
}

fn draw_rounded_rect(cr: &cairo::Context, x: f64, y: f64, w: f64, h: f64, r: f64) {
    let r = r.min(w * 0.5).min(h * 0.5);
    cr.new_sub_path();
    cr.arc(x + w - r, y + r, r, -PI * 0.5, 0.0);
    cr.arc(x + w - r, y + h - r, r, 0.0, PI * 0.5);
    cr.arc(x + r, y + h - r, r, PI * 0.5, PI);
    cr.arc(x + r, y + r, r, PI, PI * 1.5);
    cr.close_path();
}

fn draw_capsule_limb(
    cr: &cairo::Context,
    a: Point,
    b: Point,
    width: f64,
    rgb: (f64, f64, f64),
) {
    cr.set_line_cap(LineCap::Round);
    cr.set_line_join(LineJoin::Round);
    cr.set_source_rgba(0.10, 0.09, 0.16, 0.55);
    cr.set_line_width(width + 3.0);
    cr.move_to(a.x, a.y);
    cr.line_to(b.x, b.y);
    let _ = cr.stroke();

    cr.set_source_rgb(rgb.0, rgb.1, rgb.2);
    cr.set_line_width(width);
    cr.move_to(a.x, a.y);
    cr.line_to(b.x, b.y);
    let _ = cr.stroke();
}

fn draw_joint_chain(
    cr: &cairo::Context,
    a: Point,
    b: Point,
    c: Point,
    width: f64,
    rgb: (f64, f64, f64),
) {
    draw_capsule_limb(cr, a, b, width, rgb);
    draw_capsule_limb(cr, b, c, width * 0.92, rgb);
}

fn draw_sneaker(cr: &cairo::Context, foot: Point, angle: f64, dir: f64) {
    let _ = cr.save();
    cr.translate(foot.x, foot.y);
    cr.rotate(angle);
    // Cute coral-white sneaker
    draw_rounded_rect(cr, if dir >= 0.0 { -6.0 } else { -12.0 }, -4.5, 18.0, 9.5, 4.5);
    cr.set_source_rgb(0.98, 0.42, 0.56);
    let _ = cr.fill_preserve();
    cr.set_source_rgb(0.14, 0.12, 0.22);
    cr.set_line_width(1.8);
    let _ = cr.stroke();
    // White sole stripe
    draw_rounded_rect(cr, if dir >= 0.0 { -5.0 } else { -11.0 }, 2.2, 16.0, 3.0, 1.5);
    cr.set_source_rgb(0.97, 0.98, 1.0);
    let _ = cr.fill();
    let _ = cr.restore();
}

fn quad_to(cr: &cairo::Context, cx: f64, cy: f64, x: f64, y: f64) {
    if let Ok((x0, y0)) = cr.current_point() {
        let c1x = x0 + (2.0 / 3.0) * (cx - x0);
        let c1y = y0 + (2.0 / 3.0) * (cy - y0);
        let c2x = x + (2.0 / 3.0) * (cx - x);
        let c2y = y + (2.0 / 3.0) * (cy - y);
        cr.curve_to(c1x, c1y, c2x, c2y, x, y);
    } else {
        cr.line_to(x, y);
    }
}

fn draw_sparkle(cr: &cairo::Context, cx: f64, cy: f64, r: f64, alpha: f64, rgb: (f64, f64, f64)) {
    let _ = cr.save();
    cr.translate(cx, cy);
    cr.set_source_rgba(rgb.0, rgb.1, rgb.2, alpha);
    cr.move_to(0.0, -r);
    quad_to(cr, 0.0, 0.0, r, 0.0);
    quad_to(cr, 0.0, 0.0, 0.0, r);
    quad_to(cr, 0.0, 0.0, -r, 0.0);
    quad_to(cr, 0.0, 0.0, 0.0, -r);
    cr.close_path();
    let _ = cr.fill();
    let _ = cr.restore();
}

/// Cute large chibi anime head: bouncing hair, coral ribbon, glossy catchlight eyes, blush, headband.
fn draw_chibi_head(
    cr: &cairo::Context,
    center: Point,
    tilt_rad: f64,
    phase: f64,
    is_rest: bool,
    effort: bool,
) {
    let _ = cr.save();
    cr.translate(center.x, center.y);
    cr.rotate(tilt_rad);

    // 1. Bouncing high ponytail behind head
    let tail_swing = (phase * TAU).sin() * 0.25 + 0.35;
    let _ = cr.save();
    cr.translate(15.0, -18.0);
    cr.rotate(tail_swing);
    cr.move_to(0.0, 0.0);
    cr.curve_to(26.0, -6.0, 32.0, 20.0, 16.0, 34.0);
    cr.curve_to(6.0, 24.0, 4.0, 12.0, -2.0, 4.0);
    cr.close_path();
    cr.set_source_rgb(0.29, 0.23, 0.45);
    let _ = cr.fill_preserve();
    cr.set_source_rgb(0.14, 0.11, 0.22);
    cr.set_line_width(2.0);
    let _ = cr.stroke();
    let _ = cr.restore();

    // Ribbon scrunchie
    cr.set_source_rgb(1.0, 0.42, 0.58);
    cr.arc(14.5, -17.5, 4.8, 0.0, TAU);
    let _ = cr.fill();

    // 2. Hair silhouette (soft violet-navy anime hair)
    cr.set_source_rgb(0.30, 0.24, 0.47);
    cr.arc(0.0, -2.0, 24.5, 0.0, TAU);
    let _ = cr.fill_preserve();
    cr.set_source_rgb(0.14, 0.11, 0.22);
    cr.set_line_width(2.0);
    let _ = cr.stroke();

    // 3. Soft warm peach chibi face
    cr.set_source_rgb(1.0, 0.87, 0.79);
    cr.arc(0.0, 2.0, 20.5, 0.0, TAU);
    let _ = cr.fill_preserve();
    cr.set_source_rgb(0.22, 0.16, 0.26);
    cr.set_line_width(1.8);
    let _ = cr.stroke();

    // 4. Rosy anime cheek blush
    cr.set_source_rgba(1.0, 0.48, 0.58, 0.42);
    for bx in [-11.5, 11.5] {
        let _ = cr.save();
        cr.translate(bx, 7.5);
        cr.scale(1.3, 0.75);
        cr.arc(0.0, 0.0, 3.6, 0.0, TAU);
        let _ = cr.fill();
        let _ = cr.restore();
    }

    // 5. Eyes (periodic quick cute blink + happy curved eyes during rest)
    let blink = (phase * 3.0).fract() > 0.94;
    if is_rest || blink {
        cr.set_source_rgb(0.18, 0.14, 0.26);
        cr.set_line_width(2.3);
        cr.set_line_cap(LineCap::Round);
        for ex in [-8.2, 8.2] {
            cr.arc(ex, 4.0, 4.5, PI * 1.12, PI * 1.88);
            let _ = cr.stroke();
        }
    } else {
        for ex in [-8.2, 8.2] {
            // White sclera oval
            let _ = cr.save();
            cr.translate(ex, 2.5);
            cr.scale(0.86, 1.15);
            cr.arc(0.0, 0.0, 5.2, 0.0, TAU);
            cr.set_source_rgb(1.0, 1.0, 1.0);
            let _ = cr.fill();

            // Rich violet-blue iris
            cr.arc(0.0, 0.4, 4.2, 0.0, TAU);
            cr.set_source_rgb(0.32, 0.36, 0.88);
            let _ = cr.fill();

            // Lower warm cyan-violet gradient tint
            cr.arc(0.0, 1.6, 2.8, 0.0, PI);
            cr.set_source_rgba(0.55, 0.76, 1.0, 0.65);
            let _ = cr.fill();

            // Dark pupil
            cr.arc(0.0, 0.3, 2.1, 0.0, TAU);
            cr.set_source_rgb(0.11, 0.10, 0.20);
            let _ = cr.fill();

            // Glossy anime catchlights
            cr.arc(-1.5, -1.6, 1.45, 0.0, TAU);
            cr.set_source_rgb(1.0, 1.0, 1.0);
            let _ = cr.fill();
            cr.arc(1.4, 1.8, 0.75, 0.0, TAU);
            let _ = cr.fill();
            let _ = cr.restore();

            // Crisp upper eyelash curve
            cr.set_source_rgb(0.14, 0.11, 0.22);
            cr.set_line_width(2.3);
            cr.arc(ex, 2.5, 5.4, PI * 1.12, PI * 1.88);
            let _ = cr.stroke();
        }
    }

    // 6. Mouth (big cheerful grin or cute open "o" / smile during effort)
    cr.set_source_rgb(0.75, 0.24, 0.35);
    cr.set_line_width(1.9);
    if effort {
        cr.arc(0.0, 11.2, 3.0, 0.0, PI);
        cr.close_path();
        cr.set_source_rgb(0.95, 0.46, 0.56);
        let _ = cr.fill_preserve();
        cr.set_source_rgb(0.35, 0.12, 0.20);
        let _ = cr.stroke();
    } else {
        cr.arc(0.0, 10.2, 3.4, 0.15, PI - 0.15);
        let _ = cr.stroke();
    }

    // 7. Anime front bangs + sporty mint headband
    cr.set_source_rgb(0.33, 0.27, 0.52);
    cr.move_to(-22.0, -5.0);
    quad_to(cr, -12.0, -23.0, 0.0, -22.5);
    quad_to(cr, 12.0, -23.0, 22.0, -5.0);
    cr.line_to(14.0, -6.5);
    cr.line_to(8.0, -13.0);
    cr.line_to(2.0, -4.5);
    cr.line_to(-5.0, -12.5);
    cr.line_to(-12.0, -5.0);
    cr.close_path();
    let _ = cr.fill_preserve();
    cr.set_source_rgb(0.14, 0.11, 0.22);
    cr.set_line_width(1.6);
    let _ = cr.stroke();

    // Coral-mint sporty headband
    cr.set_source_rgb(0.24, 0.84, 0.72);
    cr.set_line_width(4.2);
    cr.arc(0.0, -2.0, 21.8, PI * 1.15, PI * 1.85);
    let _ = cr.stroke();

    // Cute tiny sweat drop during intense work
    if effort && (phase * 2.0).fract() < 0.7 {
        cr.set_source_rgba(0.55, 0.88, 1.0, 0.9);
        cr.move_to(16.0, -10.0);
        quad_to(cr, 20.0, -4.0, 16.0, -1.5);
        quad_to(cr, 12.0, -4.0, 16.0, -10.0);
        let _ = cr.fill();
    }

    let _ = cr.restore();
}

/// Draw cute sporty torso capsule (mint-teal crop/jersey top + coral trim + dark navy shorts).
fn draw_torso(cr: &cairo::Context, shoulders: Point, hips: Point, torso_w: f64) {
    let dx = hips.x - shoulders.x;
    let dy = hips.y - shoulders.y;
    let len = (dx * dx + dy * dy).sqrt().max(1.0);
    let angle = dy.atan2(dx) - PI * 0.5;

    let _ = cr.save();
    cr.translate(shoulders.x, shoulders.y);
    cr.rotate(angle);

    // Top jersey
    draw_rounded_rect(cr, -torso_w * 0.5, -5.0, torso_w, len * 0.72, 9.0);
    cr.set_source_rgb(0.22, 0.76, 0.78);
    let _ = cr.fill_preserve();
    cr.set_source_rgb(0.14, 0.11, 0.22);
    cr.set_line_width(2.0);
    let _ = cr.stroke();

    // Cute star emblem on chest
    draw_sparkle(cr, 0.0, len * 0.28, 5.2, 0.92, (1.0, 0.92, 0.45));

    // Sporty shorts
    draw_rounded_rect(cr, -torso_w * 0.52, len * 0.62, torso_w * 1.04, len * 0.44, 7.0);
    cr.set_source_rgb(0.18, 0.21, 0.36);
    let _ = cr.fill_preserve();
    cr.set_source_rgb(0.12, 0.10, 0.20);
    cr.set_line_width(2.0);
    let _ = cr.stroke();

    let _ = cr.restore();
}

/// Main anime canvas draw function called by `gtk4::DrawingArea`.
pub fn draw_anime_character(
    cr: &cairo::Context,
    width: f64,
    height: f64,
    pose: AnimePose,
    phase: f64,
    is_rest: bool,
) {
    // 1. Pastel-dark gradient card backdrop
    let grad = cairo::LinearGradient::new(0.0, 0.0, width, height);
    if is_rest {
        grad.add_color_stop_rgb(0.0, 0.11, 0.17, 0.25);
        grad.add_color_stop_rgb(1.0, 0.15, 0.14, 0.26);
    } else {
        grad.add_color_stop_rgb(0.0, 0.18, 0.13, 0.27);
        grad.add_color_stop_rgb(1.0, 0.12, 0.16, 0.26);
    }
    draw_rounded_rect(cr, 0.0, 0.0, width, height, 18.0);
    let _ = cr.set_source(&grad);
    let _ = cr.fill();

    // Soft glowing halo behind character
    let halo = cairo::RadialGradient::new(
        width * 0.5,
        height * 0.48,
        12.0,
        width * 0.5,
        height * 0.48,
        width.min(height) * 0.55,
    );
    if is_rest {
        halo.add_color_stop_rgba(0.0, 0.30, 0.85, 0.72, 0.22);
    } else {
        halo.add_color_stop_rgba(0.0, 1.0, 0.42, 0.65, 0.22);
    }
    halo.add_color_stop_rgba(1.0, 0.0, 0.0, 0.0, 0.0);
    let _ = cr.set_source(&halo);
    cr.paint().ok();

    // Floating kawaii sparkles
    let bob1 = (phase * TAU).sin() * 5.0;
    let bob2 = (phase * TAU + 1.8).cos() * 6.0;
    draw_sparkle(cr, width * 0.16, height * 0.22 + bob1, 8.0, 0.75, (1.0, 0.88, 0.42));
    draw_sparkle(cr, width * 0.85, height * 0.26 + bob2, 6.5, 0.65, (0.45, 0.90, 1.0));
    draw_sparkle(cr, width * 0.80, height * 0.74 - bob1, 5.5, 0.55, (1.0, 0.52, 0.75));

    // Scale into a crisp 320x220 virtual stage centered in the DrawingArea
    let scale = (width / 320.0).min(height / 220.0);
    let _ = cr.save();
    cr.translate((width - 320.0 * scale) * 0.5, (height - 220.0 * scale) * 0.5);
    cr.scale(scale, scale);

    // Outdoor scenic horizon + moving clouds/path dashes when Outdoors
    let is_outdoor = matches!(pose, AnimePose::OutdoorWalk | AnimePose::OutdoorRun);
    if is_outdoor {
        // Soft distant twilight green hill silhouette
        cr.set_source_rgba(0.20, 0.58, 0.48, 0.35);
        cr.move_to(16.0, 188.0);
        quad_to(cr, 95.0, 132.0, 180.0, 168.0);
        quad_to(cr, 250.0, 140.0, 304.0, 188.0);
        cr.close_path();
        let _ = cr.fill();

        // Drifting pastel cloud
        let cloud_x = 260.0 - (phase * 180.0);
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.20);
        cr.arc(cloud_x, 42.0, 10.0, 0.0, TAU);
        cr.arc(cloud_x + 12.0, 39.0, 12.0, 0.0, TAU);
        cr.arc(cloud_x + 25.0, 42.0, 9.0, 0.0, TAU);
        let _ = cr.fill();
    }

    // Exercise floor mat shadow
    let floor_y = 188.0;
    draw_rounded_rect(cr, 52.0, floor_y - 3.0, 216.0, 11.0, 5.5);
    cr.set_source_rgba(0.24, 0.80, 0.76, 0.22);
    let _ = cr.fill();

    if is_outdoor {
        // Moving track dashes to convey forward walk/run motion
        cr.set_source_rgba(1.0, 0.96, 0.75, 0.45);
        for d in 0..4 {
            let dash_x = 240.0 - ((phase * 190.0 + d as f64 * 52.0) % 196.0);
            draw_rounded_rect(cr, dash_x, floor_y + 1.0, 18.0, 3.0, 1.5);
            let _ = cr.fill();
        }
    }

    let s = (phase * TAU).sin();
    let u = 0.5 - 0.5 * (phase * TAU).cos(); // smooth 0 -> 1 -> 0 cycle
    let skin = (1.0, 0.86, 0.78);
    let shoe_dark = (0.18, 0.21, 0.36);
    let limb_w = 10.5;
    let arm_w = 9.0;

    match pose {
        AnimePose::JumpingJacks => {
            let jump = u * 16.0;
            let spread = u * 26.0;
            let hip = pt(160.0, 134.0 - jump);
            let sh = pt(160.0, 92.0 - jump);
            let l_foot = pt(145.0 - spread, floor_y - jump * 0.65);
            let r_foot = pt(175.0 + spread, floor_y - jump * 0.65);
            draw_capsule_limb(cr, pt(hip.x - 9.0, hip.y), l_foot, limb_w, skin);
            draw_capsule_limb(cr, pt(hip.x + 9.0, hip.y), r_foot, limb_w, skin);
            draw_sneaker(cr, l_foot, -0.1, -1.0);
            draw_sneaker(cr, r_foot, 0.1, 1.0);

            let arm_y = lerp(122.0, 48.0, u) - jump;
            let arm_dx = lerp(24.0, 34.0, u);
            draw_capsule_limb(cr, pt(sh.x - 13.0, sh.y + 4.0), pt(sh.x - arm_dx, arm_y), arm_w, skin);
            draw_capsule_limb(cr, pt(sh.x + 13.0, sh.y + 4.0), pt(sh.x + arm_dx, arm_y), arm_w, skin);
            draw_torso(cr, sh, hip, 30.0);
            draw_chibi_head(cr, pt(160.0, sh.y - 22.0), s * 0.06, phase, false, true);
        }
        AnimePose::Squat | AnimePose::JumpSquat => {
            let is_jump = pose == AnimePose::JumpSquat;
            let lift = if is_jump && u < 0.35 { (0.35 - u) * 45.0 } else { 0.0 };
            let depth = if is_jump { (u * 1.1).min(1.0) } else { u };
            let dy = depth * 28.0 - lift;
            let hip = pt(154.0 - depth * 10.0, 132.0 + dy);
            let sh = pt(163.0 + depth * 4.0, 92.0 + dy);
            let knee_l = pt(172.0 + depth * 12.0, 158.0 + depth * 6.0 - lift * 0.6);
            let knee_r = pt(158.0 + depth * 10.0, 160.0 + depth * 6.0 - lift * 0.6);
            let f_l = pt(174.0, floor_y - lift * 0.8);
            let f_r = pt(148.0, floor_y - lift * 0.8);

            draw_joint_chain(cr, pt(hip.x - 6.0, hip.y), knee_r, f_r, limb_w, skin);
            draw_joint_chain(cr, pt(hip.x + 6.0, hip.y), knee_l, f_l, limb_w, skin);
            draw_sneaker(cr, f_r, 0.0, 1.0);
            draw_sneaker(cr, f_l, 0.0, 1.0);

            draw_capsule_limb(cr, pt(sh.x + 8.0, sh.y + 5.0), pt(sh.x + 36.0 + depth * 8.0, sh.y + 8.0 - depth * 6.0), arm_w, skin);
            draw_torso(cr, sh, hip, 28.0);
            draw_capsule_limb(cr, pt(sh.x - 6.0, sh.y + 5.0), pt(sh.x + 30.0 + depth * 8.0, sh.y + 12.0 - depth * 6.0), arm_w, skin);
            draw_chibi_head(cr, pt(sh.x + 3.0, sh.y - 22.0), depth * 0.10, phase, false, true);
        }
        AnimePose::WallSit => {
            // Back supported against cozy indigo wall on left
            draw_rounded_rect(cr, 88.0, 56.0, 14.0, 132.0, 4.0);
            cr.set_source_rgba(0.55, 0.62, 0.85, 0.35);
            let _ = cr.fill();

            let breathe = s * 2.0;
            let sh = pt(116.0, 108.0 + breathe);
            let hip = pt(116.0, 146.0 + breathe);
            let knee = pt(164.0, 148.0);
            let foot = pt(166.0, floor_y);
            draw_joint_chain(cr, hip, knee, foot, limb_w, skin);
            draw_sneaker(cr, foot, 0.0, 1.0);
            draw_torso(cr, sh, hip, 28.0);
            draw_capsule_limb(cr, pt(sh.x + 6.0, sh.y + 6.0), pt(156.0, 142.0), arm_w, skin);
            draw_chibi_head(cr, pt(120.0, sh.y - 22.0), 0.03, phase, false, true);
        }
        AnimePose::PushUp => {
            let dip = u * 16.0;
            let foot = pt(74.0, floor_y - 3.0);
            let hip = pt(132.0, 152.0 + dip * 0.6);
            let sh = pt(196.0, 134.0 + dip);
            let hand = pt(204.0, floor_y - 2.0);
            let elbow = pt(190.0 - dip * 0.6, 162.0 + dip * 0.3);

            draw_capsule_limb(cr, hip, foot, limb_w, skin);
            draw_sneaker(cr, foot, -0.4, -1.0);
            draw_joint_chain(cr, pt(sh.x - 4.0, sh.y + 4.0), elbow, hand, arm_w, skin);
            draw_torso(cr, sh, hip, 25.0);
            draw_chibi_head(cr, pt(sh.x + 14.0, sh.y - 16.0), 0.16, phase, false, true);
        }
        AnimePose::Plank | AnimePose::SidePlank => {
            let wobble = s * 2.0;
            let foot = pt(76.0, floor_y - 3.0);
            let hip = pt(136.0, 146.0 + wobble);
            let sh = pt(196.0, 136.0 + wobble);
            draw_capsule_limb(cr, hip, foot, limb_w, skin);
            draw_sneaker(cr, foot, -0.35, -1.0);
            if pose == AnimePose::SidePlank {
                draw_capsule_limb(cr, pt(sh.x, sh.y + 4.0), pt(196.0, floor_y - 2.0), arm_w, skin);
                draw_capsule_limb(cr, pt(sh.x, sh.y - 4.0), pt(196.0, sh.y - 36.0), arm_w, skin);
            } else {
                draw_joint_chain(cr, pt(sh.x, sh.y + 5.0), pt(198.0, floor_y - 4.0), pt(216.0, floor_y - 2.0), arm_w, skin);
            }
            draw_torso(cr, sh, hip, 25.0);
            draw_chibi_head(cr, pt(sh.x + 12.0, sh.y - 16.0), 0.12, phase, false, true);
        }
        AnimePose::MountainClimber => {
            let knee_fwd = lerp(96.0, 162.0, u);
            let knee_back = lerp(162.0, 96.0, u);
            let hip = pt(134.0, 140.0);
            let sh = pt(196.0, 128.0);
            draw_joint_chain(cr, hip, pt(knee_back, 165.0), pt(knee_back - 18.0, floor_y - 4.0), limb_w, skin);
            draw_joint_chain(cr, hip, pt(knee_fwd, 158.0), pt(knee_fwd - 10.0, floor_y - 8.0), limb_w, skin);
            draw_capsule_limb(cr, pt(sh.x, sh.y + 4.0), pt(204.0, floor_y - 2.0), arm_w, skin);
            draw_torso(cr, sh, hip, 25.0);
            draw_chibi_head(cr, pt(sh.x + 13.0, sh.y - 16.0), 0.18, phase, false, true);
        }
        AnimePose::Lunge => {
            let dip = u * 24.0;
            let hip = pt(156.0, 128.0 + dip);
            let sh = pt(160.0, 88.0 + dip);
            // Front leg bent forward, back leg trailing down
            let f_knee = pt(194.0, 146.0 + dip * 0.55);
            let f_foot = pt(196.0, floor_y);
            let b_knee = pt(126.0, 152.0 + dip * 0.8);
            let b_foot = pt(106.0, floor_y);

            draw_joint_chain(cr, pt(hip.x - 5.0, hip.y), b_knee, b_foot, limb_w, skin);
            draw_joint_chain(cr, pt(hip.x + 5.0, hip.y), f_knee, f_foot, limb_w, skin);
            draw_sneaker(cr, b_foot, 0.2, 1.0);
            draw_sneaker(cr, f_foot, 0.0, 1.0);

            draw_capsule_limb(cr, pt(sh.x - 10.0, sh.y + 5.0), pt(hip.x - 14.0, hip.y), arm_w, skin);
            draw_torso(cr, sh, hip, 28.0);
            draw_capsule_limb(cr, pt(sh.x + 10.0, sh.y + 5.0), pt(hip.x + 14.0, hip.y), arm_w, skin);
            draw_chibi_head(cr, pt(sh.x + 1.0, sh.y - 22.0), 0.04, phase, false, true);
        }
        AnimePose::HighKnees => {
            let bounce = (phase * TAU * 2.0).sin().abs() * 6.0;
            let hip = pt(160.0, 130.0 - bounce);
            let sh = pt(162.0, 90.0 - bounce);
            let left_up = (phase * TAU).sin();
            let t_k = left_up * 0.5 + 0.5;
            let l_knee = pt(176.0, lerp(160.0, 118.0, t_k));
            let l_foot = pt(172.0, lerp(floor_y, 146.0, t_k));
            let r_knee = pt(148.0, lerp(118.0, 160.0, t_k));
            let r_foot = pt(146.0, lerp(146.0, floor_y, t_k));

            draw_joint_chain(cr, pt(hip.x - 6.0, hip.y), r_knee, r_foot, limb_w, skin);
            draw_joint_chain(cr, pt(hip.x + 6.0, hip.y), l_knee, l_foot, limb_w, skin);
            draw_sneaker(cr, r_foot, 0.0, 1.0);
            draw_sneaker(cr, l_foot, 0.0, 1.0);

            draw_capsule_limb(cr, pt(sh.x - 12.0, sh.y + 4.0), pt(140.0, 116.0 - left_up * 12.0), arm_w, skin);
            draw_torso(cr, sh, hip, 28.0);
            draw_capsule_limb(cr, pt(sh.x + 12.0, sh.y + 4.0), pt(182.0, 116.0 + left_up * 12.0), arm_w, skin);
            draw_chibi_head(cr, pt(sh.x, sh.y - 22.0), left_up * 0.05, phase, false, true);
        }
        AnimePose::Burpee => {
            // Smooth 2-stage transition: athletic jump <-> squat/plank
            if phase < 0.45 {
                let t = (phase / 0.45 * PI).sin();
                let jump = t * 24.0;
                let hip = pt(160.0, 130.0 - jump);
                let sh = pt(160.0, 90.0 - jump);
                draw_capsule_limb(cr, pt(hip.x - 8.0, hip.y), pt(150.0, floor_y - jump * 0.8), limb_w, skin);
                draw_capsule_limb(cr, pt(hip.x + 8.0, hip.y), pt(170.0, floor_y - jump * 0.8), limb_w, skin);
                draw_sneaker(cr, pt(150.0, floor_y - jump * 0.8), 0.0, -1.0);
                draw_sneaker(cr, pt(170.0, floor_y - jump * 0.8), 0.0, 1.0);
                draw_capsule_limb(cr, pt(sh.x - 12.0, sh.y + 4.0), pt(142.0, sh.y - 36.0), arm_w, skin);
                draw_capsule_limb(cr, pt(sh.x + 12.0, sh.y + 4.0), pt(178.0, sh.y - 36.0), arm_w, skin);
                draw_torso(cr, sh, hip, 28.0);
                draw_chibi_head(cr, pt(160.0, sh.y - 22.0), 0.0, phase, false, true);
            } else {
                let sub = ((phase - 0.45) / 0.55 * PI).sin();
                let hip = pt(lerp(154.0, 128.0, sub), lerp(142.0, 152.0, sub));
                let sh = pt(lerp(168.0, 198.0, sub), lerp(110.0, 138.0, sub));
                let foot = pt(lerp(136.0, 76.0, sub), floor_y - 3.0);
                draw_capsule_limb(cr, hip, foot, limb_w, skin);
                draw_sneaker(cr, foot, -0.35, -1.0);
                draw_capsule_limb(cr, pt(sh.x, sh.y + 4.0), pt(198.0, floor_y - 2.0), arm_w, skin);
                draw_torso(cr, sh, hip, 26.0);
                draw_chibi_head(cr, pt(sh.x + 10.0, sh.y - 18.0), 0.18, phase, false, true);
            }
        }
        AnimePose::Crunch => {
            let curl = u;
            let hip = pt(156.0, floor_y - 10.0);
            let sh = pt(lerp(106.0, 126.0, curl), lerp(floor_y - 14.0, 134.0, curl));
            let knee = pt(lerp(196.0, 178.0, curl), 144.0);
            let foot = pt(220.0, lerp(floor_y - 4.0, 158.0, curl));
            draw_joint_chain(cr, hip, knee, foot, limb_w, skin);
            draw_sneaker(cr, foot, 0.2, 1.0);
            draw_torso(cr, sh, hip, 25.0);
            draw_capsule_limb(cr, pt(sh.x + 4.0, sh.y - 4.0), pt(sh.x + 12.0, sh.y - 20.0), arm_w, skin);
            draw_chibi_head(cr, pt(sh.x - 10.0, sh.y - 20.0), 0.22 - curl * 0.2, phase, false, true);
        }
        AnimePose::GluteBridge => {
            let lift = u * 26.0;
            let sh = pt(106.0, floor_y - 10.0);
            let hip = pt(156.0, floor_y - 12.0 - lift);
            let knee = pt(196.0, 148.0 - lift * 0.45);
            let foot = pt(212.0, floor_y);
            draw_joint_chain(cr, hip, knee, foot, limb_w, skin);
            draw_sneaker(cr, foot, 0.0, 1.0);
            draw_capsule_limb(cr, pt(sh.x + 4.0, sh.y), pt(154.0, floor_y - 4.0), arm_w, skin);
            draw_torso(cr, sh, hip, 25.0);
            draw_chibi_head(cr, pt(sh.x - 16.0, sh.y - 10.0), -0.45, phase, false, false);
        }
        AnimePose::Stretch => {
            let sway = s * 16.0;
            let hip = pt(160.0, 132.0);
            let sh = pt(160.0 + sway * 0.45, 92.0 + s.abs() * 3.0);
            draw_capsule_limb(cr, pt(hip.x - 8.0, hip.y), pt(146.0, floor_y), limb_w, skin);
            draw_capsule_limb(cr, pt(hip.x + 8.0, hip.y), pt(174.0, floor_y), limb_w, skin);
            draw_sneaker(cr, pt(146.0, floor_y), 0.0, -1.0);
            draw_sneaker(cr, pt(174.0, floor_y), 0.0, 1.0);
            draw_capsule_limb(cr, pt(sh.x - 12.0, sh.y + 3.0), pt(136.0 + sway * 0.9, 52.0), arm_w, skin);
            draw_capsule_limb(cr, pt(sh.x + 12.0, sh.y + 3.0), pt(184.0 + sway * 0.9, 52.0), arm_w, skin);
            draw_torso(cr, sh, hip, 28.0);
            draw_chibi_head(cr, pt(sh.x, sh.y - 22.0), sway * 0.008, phase, true, false);
        }
        AnimePose::Rest => {
            let bob = s * 3.5;
            let hip = pt(160.0, 134.0 + bob);
            let sh = pt(160.0, 94.0 + bob);
            draw_capsule_limb(cr, pt(hip.x - 8.0, hip.y), pt(150.0, floor_y), limb_w, skin);
            draw_capsule_limb(cr, pt(hip.x + 8.0, hip.y), pt(170.0, floor_y), limb_w, skin);
            draw_sneaker(cr, pt(150.0, floor_y), 0.0, -1.0);
            draw_sneaker(cr, pt(170.0, floor_y), 0.0, 1.0);
            // Cute cheer wave + hand on hip
            draw_capsule_limb(cr, pt(sh.x - 12.0, sh.y + 5.0), pt(138.0, 130.0 + bob), arm_w, skin);
            draw_capsule_limb(
                cr,
                pt(sh.x + 12.0, sh.y + 5.0),
                pt(194.0 + s * 6.0, 68.0 + bob),
                arm_w,
                skin,
            );
            draw_torso(cr, sh, hip, 28.0);
            draw_chibi_head(cr, pt(160.0, sh.y - 22.0), s * 0.05, phase, true, false);
        }
        AnimePose::OutdoorWalk | AnimePose::OutdoorRun => {
            let is_run = pose == AnimePose::OutdoorRun;
            let stride = if is_run { 24.0 } else { 15.0 };
            let bounce = if is_run { (phase * TAU * 2.0).sin().abs() * 10.0 } else { (phase * TAU * 2.0).sin().abs() * 3.5 };
            let lean = if is_run { 8.0 } else { 2.0 };
            let hip = pt(158.0, 132.0 - bounce);
            let sh = pt(158.0 + lean, 92.0 - bounce);
            let f_x = 160.0 + s * stride;
            let b_x = 160.0 - s * stride;
            let f_y = floor_y - (s.max(0.0)) * if is_run { 14.0 } else { 5.0 };
            let b_y = floor_y - ((-s).max(0.0)) * if is_run { 14.0 } else { 5.0 };

            draw_joint_chain(cr, pt(hip.x - 5.0, hip.y), pt((hip.x + b_x) * 0.5 + 4.0, 158.0 - bounce * 0.5), pt(b_x, b_y), limb_w, skin);
            draw_joint_chain(cr, pt(hip.x + 5.0, hip.y), pt((hip.x + f_x) * 0.5 + 6.0, 156.0 - bounce * 0.5), pt(f_x, f_y), limb_w, skin);
            draw_sneaker(cr, pt(b_x, b_y), if is_run { 0.25 } else { 0.05 }, 1.0);
            draw_sneaker(cr, pt(f_x, f_y), if is_run { -0.15 } else { 0.0 }, 1.0);

            draw_capsule_limb(cr, pt(sh.x - 10.0, sh.y + 5.0), pt(sh.x - s * 16.0 - 6.0, sh.y + 26.0), arm_w, skin);
            draw_torso(cr, sh, hip, 28.0);
            draw_capsule_limb(cr, pt(sh.x + 10.0, sh.y + 5.0), pt(sh.x + s * 16.0 + 10.0, sh.y + 24.0), arm_w, skin);
            draw_chibi_head(cr, pt(sh.x + 2.0, sh.y - 22.0), if is_run { 0.08 } else { 0.02 }, phase, !is_run, is_run);

            if is_run {
                // Speed lines trailing behind
                cr.set_source_rgba(0.55, 0.90, 1.0, 0.55);
                cr.set_line_width(2.2);
                for sy in [76.0, 96.0, 118.0] {
                    cr.move_to(78.0 - s.abs() * 14.0, sy);
                    cr.line_to(116.0 - s.abs() * 10.0, sy);
                    let _ = cr.stroke();
                }
            }
        }
        AnimePose::DumbbellPress => {
            let bob = u * 2.0;
            let hip = pt(160.0, 134.0 + bob);
            let sh = pt(160.0, 94.0 + bob);
            draw_capsule_limb(cr, pt(hip.x - 9.0, hip.y), pt(148.0, floor_y), limb_w, skin);
            draw_capsule_limb(cr, pt(hip.x + 9.0, hip.y), pt(172.0, floor_y), limb_w, skin);
            draw_sneaker(cr, pt(148.0, floor_y), 0.0, -1.0);
            draw_sneaker(cr, pt(172.0, floor_y), 0.0, 1.0);

            let hand_y = lerp(84.0, 42.0, u);
            let l_hand = pt(132.0, hand_y);
            let r_hand = pt(188.0, hand_y);
            draw_joint_chain(cr, pt(sh.x - 13.0, sh.y + 4.0), pt(126.0, 96.0), l_hand, arm_w, skin);
            draw_joint_chain(cr, pt(sh.x + 13.0, sh.y + 4.0), pt(194.0, 96.0), r_hand, arm_w, skin);

            // Cute pastel-teal dumbbells in both hands
            for h_pt in [l_hand, r_hand] {
                draw_rounded_rect(cr, h_pt.x - 11.0, h_pt.y - 3.0, 22.0, 6.0, 3.0);
                cr.set_source_rgb(0.75, 0.80, 0.90);
                let _ = cr.fill();
                for dx in [-11.0, 7.0] {
                    draw_rounded_rect(cr, h_pt.x + dx, h_pt.y - 6.5, 5.5, 13.0, 2.5);
                    cr.set_source_rgb(0.24, 0.84, 0.72);
                    let _ = cr.fill();
                }
            }
            draw_torso(cr, sh, hip, 28.0);
            draw_chibi_head(cr, pt(160.0, sh.y - 22.0), 0.0, phase, false, true);
        }
        AnimePose::DumbbellRow => {
            let pull = u * 18.0;
            let hip = pt(146.0, 128.0);
            let sh = pt(176.0, 102.0);
            draw_joint_chain(cr, hip, pt(154.0, 158.0), pt(148.0, floor_y), limb_w, skin);
            draw_sneaker(cr, pt(148.0, floor_y), 0.0, 1.0);

            let hand = pt(178.0 - pull * 0.4, 146.0 - pull);
            let elbow = pt(164.0 - pull * 0.6, 120.0 - pull * 0.5);
            draw_joint_chain(cr, pt(sh.x, sh.y + 5.0), elbow, hand, arm_w, skin);
            draw_rounded_rect(cr, hand.x - 12.0, hand.y - 4.0, 24.0, 8.0, 3.0);
            cr.set_source_rgb(0.24, 0.84, 0.72);
            let _ = cr.fill();

            draw_torso(cr, sh, hip, 27.0);
            draw_chibi_head(cr, pt(sh.x + 8.0, sh.y - 20.0), 0.14, phase, false, true);
        }
        AnimePose::BandPull => {
            let stretch = u * 24.0;
            let hip = pt(160.0, 134.0);
            let sh = pt(160.0, 94.0);
            draw_capsule_limb(cr, pt(hip.x - 8.0, hip.y), pt(148.0, floor_y), limb_w, skin);
            draw_capsule_limb(cr, pt(hip.x + 8.0, hip.y), pt(172.0, floor_y), limb_w, skin);
            draw_sneaker(cr, pt(148.0, floor_y), 0.0, -1.0);
            draw_sneaker(cr, pt(172.0, floor_y), 0.0, 1.0);

            let l_hand = pt(134.0 - stretch, 102.0);
            let r_hand = pt(186.0 + stretch, 102.0);
            draw_capsule_limb(cr, pt(sh.x - 13.0, sh.y + 4.0), l_hand, arm_w, skin);
            draw_capsule_limb(cr, pt(sh.x + 13.0, sh.y + 4.0), r_hand, arm_w, skin);
            draw_torso(cr, sh, hip, 28.0);

            // Vibrant coral-pink elastic resistance band across hands
            cr.set_source_rgb(1.0, 0.36, 0.62);
            cr.set_line_width(4.8 - u * 1.2);
            cr.set_line_cap(LineCap::Round);
            cr.move_to(l_hand.x, l_hand.y);
            cr.line_to(r_hand.x, r_hand.y);
            let _ = cr.stroke();
            draw_chibi_head(cr, pt(160.0, sh.y - 22.0), 0.0, phase, false, true);
        }
        AnimePose::Superman => {
            let arch = u * 18.0;
            let hip = pt(146.0, floor_y - 12.0);
            let sh = pt(186.0, floor_y - 14.0 - arch * 0.7);
            let foot = pt(86.0, floor_y - 8.0 - arch);
            let hand = pt(230.0, floor_y - 16.0 - arch * 1.1);
            draw_capsule_limb(cr, hip, foot, limb_w, skin);
            draw_sneaker(cr, foot, -0.35, -1.0);
            draw_torso(cr, sh, hip, 24.0);
            draw_capsule_limb(cr, pt(sh.x + 4.0, sh.y - 2.0), hand, arm_w, skin);
            draw_chibi_head(cr, pt(sh.x + 12.0, sh.y - 14.0), -0.1, phase, false, true);
        }
        AnimePose::ShadowBox => {
            let punch_r = s.max(0.0) * 26.0;
            let punch_l = (-s).max(0.0) * 26.0;
            let hip = pt(158.0, 134.0);
            let sh = pt(160.0 + s * 4.0, 94.0);
            draw_capsule_limb(cr, pt(hip.x - 8.0, hip.y), pt(140.0, floor_y), limb_w, skin);
            draw_capsule_limb(cr, pt(hip.x + 8.0, hip.y), pt(178.0, floor_y), limb_w, skin);
            draw_sneaker(cr, pt(140.0, floor_y), 0.0, 1.0);
            draw_sneaker(cr, pt(178.0, floor_y), 0.0, 1.0);

            draw_capsule_limb(cr, pt(sh.x - 10.0, sh.y + 4.0), pt(172.0 + punch_l, 96.0), arm_w, skin);
            draw_torso(cr, sh, hip, 28.0);
            draw_capsule_limb(cr, pt(sh.x + 10.0, sh.y + 4.0), pt(178.0 + punch_r, 92.0), arm_w, skin);
            if punch_r > 12.0 || punch_l > 12.0 {
                let px = 196.0 + punch_r.max(punch_l);
                draw_sparkle(cr, px, 94.0, 9.0, 0.85, (1.0, 0.85, 0.35));
            }
            draw_chibi_head(cr, pt(sh.x + 2.0, sh.y - 22.0), 0.05, phase, false, true);
        }
        AnimePose::CalfRaise => {
            let rise = u * 16.0;
            let hip = pt(160.0, 134.0 - rise);
            let sh = pt(160.0, 94.0 - rise);
            draw_capsule_limb(cr, pt(hip.x - 8.0, hip.y), pt(150.0, floor_y - rise * 0.7), limb_w, skin);
            draw_capsule_limb(cr, pt(hip.x + 8.0, hip.y), pt(170.0, floor_y - rise * 0.7), limb_w, skin);
            draw_sneaker(cr, pt(150.0, floor_y - rise * 0.7), 0.25 * u, -1.0);
            draw_sneaker(cr, pt(170.0, floor_y - rise * 0.7), -0.25 * u, 1.0);
            draw_capsule_limb(cr, pt(sh.x - 12.0, sh.y + 4.0), pt(140.0, 126.0 - rise), arm_w, skin);
            draw_capsule_limb(cr, pt(sh.x + 12.0, sh.y + 4.0), pt(180.0, 126.0 - rise), arm_w, skin);
            draw_torso(cr, sh, hip, 28.0);
            draw_chibi_head(cr, pt(160.0, sh.y - 22.0), 0.0, phase, false, false);
        }
    }

    // Touch of floor sneakers tint check (suppress unused warning if any variant omitted)
    let _ = shoe_dark;
    let _ = cr.restore();
}
