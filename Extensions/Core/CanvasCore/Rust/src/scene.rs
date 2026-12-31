//! The sky is rendered with two samples per terminal row, without image protocols.
use super::{palette::*, ui::Paint};
use ratatui::style::{Color, Style};

const SKY: Color = Color::Rgb(11, 10, 26);

fn noise(x: usize, y: usize) -> u32 {
    let v = (x as u32).wrapping_mul(0x9e3779b9) ^ (y as u32).wrapping_mul(0x43cf1341);
    let v = (v ^ (v >> 16)).wrapping_mul(0x85ebca6b);
    v ^ (v >> 13)
}

struct World {
    shade: Color,
    mid: Color,
    lit: Color,
    light: Color,
    clock: f64,
}
impl World {
    fn new(index: usize, clock: f64) -> Self {
        use Color::Rgb;
        let (shade, mid, lit, light) = [
            (
                Rgb(38, 13, 87),
                Rgb(119, 49, 222),
                Rgb(255, 98, 174),
                Rgb(255, 214, 150),
            ),
            (
                Rgb(16, 25, 84),
                Rgb(40, 64, 200),
                Rgb(80, 233, 251),
                Rgb(196, 255, 204),
            ),
            (
                Rgb(47, 17, 90),
                Rgb(156, 54, 208),
                Rgb(255, 126, 97),
                Rgb(255, 233, 140),
            ),
            (
                Rgb(13, 25, 71),
                Rgb(41, 104, 161),
                Rgb(60, 228, 179),
                Rgb(208, 255, 178),
            ),
            (
                Rgb(53, 15, 67),
                Rgb(174, 35, 110),
                Rgb(255, 90, 90),
                Rgb(255, 198, 134),
            ),
        ][index];
        Self {
            shade,
            mid,
            lit,
            light,
            clock,
        }
    }
    fn ramp(&self, s: f64) -> Color {
        if s < 0.33 {
            mix(self.shade, self.mid, s * 3.)
        } else if s < 0.72 {
            mix(self.mid, self.lit, (s - 0.33) / 0.39)
        } else {
            mix(self.lit, self.light, (s - 0.72) / 0.28)
        }
    }
    fn sample(&self, x: f64, y: f64) -> Color {
        // Tilt the equatorial plane. The front and rear halves occlude differently.
        let u = 0.949 * x - 0.316 * y;
        let v = 0.316 * x + 0.949 * y;
        let d2 = x * x + y * y;
        let rho = (u * u + (v * 3.94).powi(2)).sqrt();
        let ring = (1.16..2.14).contains(&rho) && (v > 0. || d2 > 1.);
        let sky = mix(SKY, self.shade, 0.54 * (2.4 - d2).max(0.) / 2.4);
        if ring {
            let streak = (rho * 85.).sin() * 0.1 + (rho * 39.).cos() * 0.16;
            let density = match rho {
                r if r < 1.28 => 0.27,
                r if r < 1.52 => 0.84,
                r if r < 1.59 => 0.08,
                r if r < 1.93 => 0.96,
                r if r < 2.02 => 0.18,
                _ => 0.5,
            };
            let rim = if u < 0. { self.light } else { FOCUS };
            let color = mix(self.lit, rim, 0.52 + 0.46 * (rho * 19.).sin());
            let shade = if u > 0. && v > 0. && u < 1.45 {
                0.52
            } else {
                1.
            };
            return mix(sky, color, (density + streak) * shade);
        }
        if d2 > 1. {
            return mix(sky, self.mid, 0.53 * (1. - (d2 - 1.) * 2.9).max(0.).powi(3));
        }
        let z = (1. - d2).sqrt();
        let lon = u.atan2(z) + 0.23 * self.clock;
        let lat = v - 0.23 * z;
        let waves =
            lat + 0.032 * (lon * 3. + lat * 9.).sin() + 0.014 * (lon * 6. - lat * 18.).cos();
        let clouds = 0.088 * (waves * 35.).sin()
            + 0.041 * (waves * 72.).cos()
            + 0.05 * (waves * 14. + lon).sin();
        let light = (-0.47 * x - 0.76 * y + 0.42 * z).clamp(-0.88, 1.);
        let shadow = if (0.26..0.38).contains(&(v - 0.22 * z)) {
            0.13
        } else {
            0.
        };
        let tone = 0.22 + light * 0.68 + clouds - shadow;
        let surface = if tone < 0. {
            mix(self.shade, SKY, -tone * 1.6)
        } else {
            self.ramp(tone)
        };
        let limb = if x > 0. { FOCUS } else { self.lit };
        mix(surface, limb, 0.85 * (1. - z).powi(3))
    }
}

pub(super) fn planet(
    p: &mut Paint,
    x: usize,
    y: usize,
    w: usize,
    h: usize,
    index: usize,
    time: f64,
) {
    let world = World::new(index, time);
    let radius = (h as f64 * 0.82).min(w as f64 * 0.222);
    let px = |j: usize| (j as f64 + 0.5 - w as f64 / 2.) / radius;
    let py = |i: usize| (i as f64 + 0.5 - h as f64) / radius;
    for i in 0..h {
        for j in 0..w {
            let (u, v) = (px(j), py(2 * i));
            let (a, b) = (world.sample(u, v), world.sample(u, py(2 * i + 1)));
            let r = noise(j, i);
            let edge = (w - j).min(j + 1).min(2 * (h - i).min((i + 1) * 2));
            let space = if edge <= 2 { INK } else { SKY };
            let is_star = r.is_multiple_of(19) && a == SKY && b == SKY && edge >= 2;
            if is_star {
                let t = 0.5 + 0.5 * (time * 1.8 + (r % 23) as f64).sin();
                let (glyph, tint) = match r % 15 {
                    0 => ("✦", FOCUS),
                    1 => ("+", world.light),
                    2..=6 => ("·", ACCENT),
                    _ => (".", RULE),
                };
                p.at(
                    x + j,
                    y + i,
                    glyph,
                    Style::from(mix(RULE, tint, 0.45 + 0.55 * t)).bg(space),
                );
            } else if p.mode == Mode::Plain {
                let luma = |c| match c {
                    Color::Rgb(r, g, b) => (3 * r as usize + 6 * g as usize + b as usize) / 10,
                    _ => 0,
                };
                let shades = [" ", ".", ":", "-", "=", "+", "*", "#", "%", "@"];
                p.at(x + j, y + i, shades[(luma(a) + luma(b)) / 52], ICE);
            } else if a == b {
                p.at(
                    x + j,
                    y + i,
                    " ",
                    Style::new().bg(if a == SKY { space } else { a }),
                );
            } else {
                p.at(x + j, y + i, "▀", Style::from(a).bg(b));
            }
        }
    }
    // A small satellite marks the current orbital phase.
    let phase = 0.42 * time + 3.45;
    let u = 1.77 * phase.cos();
    let v = 0.45 * phase.sin();
    if v >= 0. || u * u + v * v > 1.08 {
        let sx = (w as f64 * 0.5 + radius * (0.949 * u + 0.316 * v)) as usize;
        let sy = ((h as f64 + radius * (-0.316 * u + 0.949 * v)) * 0.5) as usize;
        if sx < w && sy < h {
            p.at(x + sx, y + sy, "✦", ICE)
        }
    }
}
