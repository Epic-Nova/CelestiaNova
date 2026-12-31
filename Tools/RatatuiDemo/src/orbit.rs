//! Braille subpixels keep the four orbital layers crisp in small terminals.
use super::{Graph, Target, ui::*};
use ratatui::{
    buffer::Buffer,
    style::{Color, Style},
};
use std::f64::consts::TAU;

struct Dots<'a> {
    buf: &'a mut Buffer,
    x: u16,
    y: u16,
    w: i32,
    h: i32,
}
impl<'a> Dots<'a> {
    fn new(buf: &'a mut Buffer, x: usize, y: usize, w: usize, h: usize) -> Self {
        Self {
            buf,
            x: x as u16,
            y: y as u16,
            w: w as i32 * 2,
            h: h as i32 * 4,
        }
    }
    fn dot(&mut self, x: i32, y: i32, color: Color) {
        if !(0..self.w).contains(&x) || !(0..self.h).contains(&y) {
            return;
        }
        let cell = &mut self.buf[(self.x + (x / 2) as u16, self.y + (y / 4) as u16)];
        let mask = [[1, 2, 4, 64], [8, 16, 32, 128]][x as usize % 2][y as usize % 4];
        let old = cell.symbol().chars().next().unwrap_or(' ') as u32;
        let dots = if (0x2800..=0x28ff).contains(&old) {
            old
        } else {
            0x2800
        };
        cell.set_char(char::from_u32(dots | mask).expect("Braille pattern"))
            .set_fg(color);
    }
}
#[derive(Clone, Copy)]
struct Spot {
    id: usize,
    layer: usize,
    x: i32,
    y: i32,
}

pub(super) fn map(
    p: &mut Paint,
    g: &Graph,
    id: usize,
    groups: &[Vec<usize>; 4],
    w: usize,
    y: usize,
    h: usize,
) {
    let (cx, cy) = (w as i32 / 2, h as i32 / 2);
    // Expand wide maps horizontally to leave room for the innermost labels.
    let aspect = (w as f64 / (h as f64 * 2.) * 0.8).clamp(1., 1.43);
    let active = g.layer(id);
    let mut spots = Vec::with_capacity(g.visible.len());
    let mut dots = Dots::new(p.buf, 0, y, w, h);
    for l in (0..4).rev() {
        let group = &groups[l];
        let r = (w - 6).min(h * 2 - 4) as f64 * (l + 1) as f64 / 4.;
        let limit = group.len().min(2.max((r * 0.63) as usize));
        let offset = group.iter().position(|&i| i == id).unwrap_or_default();
        let start = offset.saturating_sub(limit / 2).min(group.len() - limit);
        for (i, &j) in group.iter().skip(start).take(limit).enumerate() {
            let a = TAU * i as f64 / limit as f64 - 0.39 - 0.88 * l as f64;
            spots.push(Spot {
                id: j,
                layer: l,
                x: cx + (0.5 * aspect * r * a.cos()).round() as i32,
                y: cy + (0.25 * r * a.sin()).round() as i32,
            });
        }
        let samples = 52.max((r * 9.) as usize);
        let tint = LAYERS[l];
        let spark = (p.time * (0.18 + l as f64 * 0.06) + 1.57 * l as f64).rem_euclid(TAU);
        for i in 0..samples {
            let a = TAU * i as f64 / samples as f64;
            let mut point = |d: f64, c| {
                dots.dot(
                    cx * 2 + 1 + (a.cos() * aspect * d).round() as i32,
                    cy * 4 + 2 + (a.sin() * d).round() as i32,
                    c,
                )
            };
            let distance = (a - spark).abs();
            if distance.min(TAU - distance) < 0.14 {
                point(r, ICE);
                point(r - 1., tint);
            } else if l == active {
                point(r, tint);
                if i % 3 == 0 {
                    point(r - 2., tint);
                }
                if i % 11 == 0 {
                    point(r + 2., tint);
                }
            } else if i % 3 != 1 {
                point(
                    r,
                    if i % 16 < 5 {
                        tint
                    } else {
                        mix(RULE, tint, 0.46)
                    },
                );
            }
            if l == 3 && i % 7 == 0 {
                point(r + 3., RULE);
            }
        }
    }
    // Draw only the selected service's actual dependencies and dependants.
    let pulse = (p.time / 2.8).fract();
    if let Some(s) = spots.iter().find(|s| s.id == id) {
        for other in spots
            .iter()
            .filter(|v| g.nodes[id].adjacent(&g.nodes[v.id]))
        {
            let dx = 2 * (other.x - s.x);
            let dy = 4 * (other.y - s.y);
            let steps = dx.abs().max(dy.abs());
            for i in (1..steps).step_by(2) {
                let outgoing = g.nodes[id].links.contains(&g.nodes[other.id].id);
                let progress = if outgoing { pulse } else { 1. - pulse };
                let bright = (i as f64 - progress * steps as f64).abs() < 2.;
                dots.dot(
                    s.x * 2 + 1 + dx * i / steps,
                    s.y * 4 + 2 + dy * i / steps,
                    if bright {
                        ICE
                    } else if outgoing {
                        FOCUS
                    } else {
                        ROSE
                    },
                );
            }
        }
    }
    p.at(cx as usize, y + cy as usize, "✦", ICE);
    if w >= 49 && h >= 14 {
        p.at(2, y, "→", FOCUS);
        p.at(4, y, if g.mesh { "Parent" } else { "Requires" }, MUTED);
        p.at(2, y + 1, "←", ROSE);
        p.at(4, y + 1, if g.mesh { "Contains" } else { "Used by" }, MUTED);
    }
    spots.sort_by_key(|s| (s.id != id, s.layer != active, s.layer));
    let mut reserved = vec![(cx, cx, cy), (0, 12, 0), (0, 12, 1)];
    for s in spots.iter().rev() {
        let n = &g.nodes[s.id];
        let (label, tint) = if s.id == id {
            ("◉", LAYERS[active])
        } else {
            (
                symbol(n),
                if n.state == "Missing" {
                    NOTICE
                } else {
                    LAYERS[s.layer]
                },
            )
        };
        p.at(s.x as usize, y + s.y as usize, label, tint);
        p.hit(s.x as usize, y + s.y as usize, 1, Target::Node(s.id));
        reserved.push((s.x, s.x, s.y));
    }
    for s in spots {
        if s.layer != active && h < 17 {
            continue;
        }
        let label = fit(
            g.nodes[s.id].name,
            (w / 3).min(if s.id == id { 22 } else { 14 }),
        );
        let len = label.chars().count() as i32 + 2;
        for left in if s.x < cx {
            [s.x - len, s.x + 1]
        } else {
            [s.x + 1, s.x - len]
        } {
            let right = left + len - 1;
            if left < 0
                || right >= w as i32
                || reserved
                    .iter()
                    .any(|&(a, b, row)| row == s.y && left <= b && right >= a)
            {
                continue;
            }
            let tint = if s.id == id {
                Style::from(INK).bold().bg(LAYERS[active])
            } else {
                Style::from(if s.layer == active { ICE } else { MUTED }).bg(INK)
            };
            p.at(left as usize, y + s.y as usize, &format!(" {label} "), tint);
            p.hit(
                left as usize,
                y + s.y as usize,
                len as usize,
                Target::Node(s.id),
            );
            reserved.push((left, right, s.y));
            break;
        }
    }
}
