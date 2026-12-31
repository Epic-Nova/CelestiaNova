use super::*;
use ratatui::{
    buffer::Buffer,
    style::{Color, Style},
    widgets::{Paragraph, Widget, Wrap},
};

pub(super) use crate::palette::*;
pub(super) fn fit(s: &str, n: usize) -> String {
    if s.chars().count() <= n {
        s.into()
    } else if n == 0 {
        String::new()
    } else {
        s.chars().take(n - 1).chain(['…']).collect()
    }
}
fn state(n: &Node) -> Color {
    match n.state {
        "Missing" => NOTICE,
        "Configured" | "healthy" => GOOD,
        _ => MUTED,
    }
}
pub(super) fn symbol(n: &Node) -> Text {
    match n.state {
        "Missing" => "!",
        "unknown" => "○",
        _ => "◆",
    }
}

pub(super) struct Paint<'a> {
    pub buf: &'a mut Buffer,
    pub hits: &'a mut Vec<(Rect, Target)>,
    w: usize,
    h: usize,
    pub time: f64,
    pub mode: Mode,
    motion: bool,
}
impl Paint<'_> {
    pub fn hit(&mut self, x: usize, y: usize, len: usize, t: Target) {
        self.hits
            .push((Rect::new(x as u16, y as u16, len as u16, 1), t));
    }
    pub fn at(&mut self, x: usize, y: usize, s: &str, style: impl Into<Style>) {
        if x < self.w && y < self.h {
            self.buf
                .set_stringn(x as u16, y as u16, s, self.w - x, style);
        }
    }
    fn right(&mut self, y: usize, s: &str, style: impl Into<Style>) {
        self.at(self.w.saturating_sub(s.chars().count() + 2), y, s, style);
    }
    fn band(&mut self, y: usize, bg: Color) {
        self.buf.set_style(
            Rect::new(0, y as u16, self.w as u16, 1),
            Style::new().bg(bg),
        );
    }
    fn rule(&mut self, y: usize) {
        self.at(0, y, &"─".repeat(self.w), RULE);
    }
    fn fill(&mut self, x: usize, y: usize, w: usize, h: usize, bg: Color) {
        let w = w.min(self.w.saturating_sub(x));
        let h = h.min(self.h.saturating_sub(y));
        if w > 0 && h > 0 {
            self.buf.set_style(
                Rect::new(x as u16, y as u16, w as u16, h as u16),
                Style::new().bg(bg),
            );
        }
    }

    fn trace(&mut self, y: usize) {
        let cols = self.w;
        for x in 0..cols {
            let t = x as f64 / cols as f64;
            let col = if t < 0.5 {
                mix(FOCUS, BRAND, t * 2.)
            } else {
                mix(BRAND, ROSE, t * 2. - 1.)
            };
            self.at(x, y, "▔", col);
        }
    }

    fn header(&mut self, title: &str, _mode: &str) {
        let w = self.w;
        self.band(0, SURFACE);
        self.at(2, 0, "✦", FOCUS);
        let x = if w >= 65 {
            self.at(5, 0, "CELESTIA", Style::from(ICE).bold());
            self.at(14, 0, "NOVA", Style::from(ACCENT).bold());
            self.at(20, 0, "╱", RULE);
            23
        } else {
            5
        };
        self.at(
            x,
            0,
            &fit(title, w.saturating_sub(x + 15)),
            Style::from(ICE).bold(),
        );
        self.right(0, "◌  OFFLINE", GOOD);
    }

    fn keys(&mut self, keys: &[(&str, &str, Key)]) {
        let y = self.h - 1;
        self.band(y, SURFACE);
        let mut x = 1;
        for &(key, label, k) in keys {
            let n = key.chars().count() + 2;
            let len = n + 1 + label.chars().count();
            if x + len > self.w - 1 {
                continue;
            }
            self.at(
                x,
                y,
                &format!(" {key} "),
                Style::from(FOCUS).bold().bg(RAISED),
            );
            self.at(x + n + 1, y, label, ICE);
            self.hit(x, y, len, Target::Key(k));
            x += len + 2;
        }
    }

    fn logo(&mut self, x: usize, y: usize) {
        let rows = [
            "██▄  ██ ▄████▄ ██   ██ ▄████▄",
            "██▀█▄██ ██  ██ ▐█   █▌ ██  ██",
            "██  ▀██ ██  ██  ▀█▄█▀  ██████",
            "██   ██ ▀████▀   ▀█▀   ██  ██",
        ];
        for (dy, line) in rows.iter().enumerate() {
            for (dx, ch) in line.chars().enumerate() {
                let t = dx as f64 / 28. * 0.84 + dy as f64 * 0.05;
                let ink = if t < 0.56 {
                    mix(FOCUS, ACCENT, t / 0.56)
                } else {
                    mix(ACCENT, ROSE, (t - 0.56) / 0.44)
                };
                self.at(x + dx, y + dy, &ch.to_string(), ink);
            }
        }
    }

    fn menu(&mut self, page: Page, sel: usize, prefs: &[bool; 3]) -> usize {
        let (w, h) = (self.w, self.h);
        let (title, mode, items) = page.menu();
        let home = page == Page::Home;
        let split = w >= 65;
        let roomy = h >= 22;
        let left = if !split {
            w
        } else if home {
            (w * 36 / 100).clamp(34, 46)
        } else {
            (w * 41 / 100).clamp(32, 49)
        };
        let right = w - left;
        let big = home && ((split && h >= 22) || (!split && h >= 26));
        let colors = [FOCUS, ACCENT, ROSE, GOOD, NOTICE];
        let tint = if home { colors[sel] } else { FOCUS };
        let footer = h - 1;
        if split {
            self.fill(0, 0, left, footer, SURFACE);
            self.fill(left, 0, 1, footer, RAISED);
        }
        let inset = if left >= 39 { 4 } else { 2 };
        if big {
            self.at(inset, 1, "✦", FOCUS);
            self.at(inset + 3, 1, "C E L E S T I A", Style::from(ICE).bold());
            self.logo(inset, 3);
            self.at(inset, 8, "Local workspace", Style::from(MUTED).bold());
            if split {
                self.right(1, "◌  OFFLINE DEMO", GOOD)
            }
        } else {
            self.header(title, mode);
            self.trace(1);
        }
        let start = if big { 10 } else { 3 };
        let end = if split {
            footer - usize::from(roomy && home) * 2 - 1
        } else {
            footer - 6
        };
        let height = end - start;
        let step = if height >= 3 * items.len() && home && roomy {
            3
        } else if height >= 2 * items.len() {
            2
        } else {
            1
        };
        let count = (height / step).max(1).min(items.len());
        let top = (sel + 1).saturating_sub(count);
        let offset = if big { (height - step * count) / 2 } else { 0 };
        for i in top..top + count {
            let row = start + offset + step * (i - top);
            let name = items[i].0;
            let focus = sel == i;
            let col = if home { colors[i] } else { tint };
            let fill = if focus { col } else { SURFACE };
            let style = if focus {
                Style::from(INK).bold().bg(fill)
            } else {
                Style::from(ICE)
            };
            let tall = step == 3;
            if focus {
                self.fill(1, row, left - 2, if tall { 2 } else { 1 }, fill);
            }
            let key = if page == Page::Options && i < 3 {
                if prefs[i] {
                    "●".to_owned()
                } else {
                    "○".to_owned()
                }
            } else if page == Page::Extensions {
                format!("{:02}", i + 1)
            } else {
                (i + 1).to_string()
            };
            self.at(
                inset,
                row,
                &key,
                if focus {
                    style
                } else {
                    Style::from(col).bold()
                },
            );
            self.at(inset + 4, row, &fit(name, left - inset - 8), style);
            if focus {
                self.at(left - 4, row, "›", style);
            }
            if tall {
                self.at(
                    inset + 4,
                    row + 1,
                    [
                        "Mesh",
                        "Local library",
                        "Infrastructure Boot",
                        "Device preferences",
                        "Leave preview",
                    ][i],
                    if focus { INK } else { MUTED },
                );
            }
            for y in row..row + step {
                self.hit(1, y, left - 2, Target::Row(i));
            }
        }
        if home && roomy && split {
            self.at(inset, h - 3, "12 extensions   ·   2 networks", MUTED);
        }
        let (x, width) = if split {
            (left + 3, right - 6)
        } else {
            (2, w - 4)
        };
        let mut y = if split { 3 } else { h - 7 };
        if split && home {
            let under = if h >= 26 { 7 } else { 6 };
            let top = 2;
            let height = h - under - top;
            scene::planet(self, left + 1, top, right - 1, height, sel, self.time);
            y = top + height;
        } else if split {
            let group = match page {
                Page::Extensions => "EXTENSION LIBRARY",
                Page::Options => "DEVICE SETTINGS",
                Page::Networks => "NETWORK DIRECTORY",
                _ => "PLAN CONTROLS",
            };
            self.at(x, y, group, Style::from(BRAND).bold());
            self.right(y, &format!("{:02} / {:02}", sel + 1, items.len()), MUTED);
            y += 2;
        } else {
            self.rule(y);
            y += 1;
        }
        let (label, desc) = items[sel];
        let (small, desc) = if page == Page::Extensions {
            let (meta, desc) = desc.rsplit_once("  ·  ").unwrap_or(("", desc));
            (meta, desc)
        } else {
            ("", desc)
        };
        self.at(x, y, "◆", tint);
        self.at(x + 3, y, &fit(label, width - 3), Style::from(tint).bold());
        y += 1;
        if !small.is_empty() && split {
            self.at(x, y, &fit(small, width), MUTED);
            y += 1;
        }
        if !home && split && h >= 22 {
            y += 1;
        }
        let desc = if home {
            [
                "Explore two sample networks and their hosts in Mesh mode.",
                "Browse 12 extensions and inspect their capabilities.",
                "Map 22 services and 40 connections in the Ubuntu plan.",
                "Try login retention, pointer navigation and confirmations.",
                "Return to the terminal. Changes stay in this session.",
            ][sel]
        } else {
            desc
        };
        Paragraph::new(desc)
            .style(MUTED)
            .wrap(Wrap { trim: true })
            .render(
                Rect::new(x as u16, y as u16, width as u16, (footer - y - 1) as u16),
                self.buf,
            );
        if split && !home && h >= 21 {
            let action = match page {
                Page::Options if sel < 3 => {
                    if prefs[sel] {
                        "●   Enabled"
                    } else {
                        "○   Disabled"
                    }
                }
                Page::Extensions => "Enter   Inspect extension",
                Page::Networks if sel < 2 => "Enter   Open example",
                _ => "Enter   Select",
            };
            self.at(x, h - 4, &fit(action, width), Style::from(GOOD).bold());
        }
        let motion = if self.motion { "Pause" } else { "Animate" };
        self.keys(&[
            ("↑↓", "Move", Key::Down),
            (
                "Enter",
                if page == Page::Options {
                    "Change"
                } else {
                    "Open"
                },
                Key::Enter,
            ),
            ("Esc", if home { "Quit" } else { "Back" }, Key::Esc),
            ("C", self.mode.label(), Key::Char('c')),
            ("M", motion, Key::Char('m')),
            ("?", "Info", Key::F(1)),
        ]);
        count
    }
    fn help(&mut self, page: Page, index: usize) {
        let map = page == Page::Graph;
        let (title, desc) = if map {
            ("Topology controls", "")
        } else {
            page.menu().2[index]
        };
        self.header(if map { "Plan" } else { title }, "Offline demo");
        self.band(1, SURFACE);
        self.at(
            2,
            1,
            if map { title } else { "Information" },
            Style::from(ACCENT).bold(),
        );
        if map {
            for (i, (key, label)) in [
                ("↑ ↓", "Move through entries. Click to inspect."),
                ("← →", "Switch layers."),
                ("Tab", "Switch between map and list."),
                ("Space", "Isolate direct connections."),
                ("/", "Find by name, layer, type, host or state."),
                ("!", "Show items needing attention."),
                ("Enter", "Inspect the selected entry."),
                ("↑ ↓  →", "Follow a link. Left retraces your steps."),
                ("R", "Reset filters."),
                ("Esc", "Close details, clear filters or go back."),
            ]
            .iter()
            .enumerate()
            {
                self.at(2, i + 3, key, Style::from(FOCUS).bold());
                self.at(13, i + 3, &fit(label, self.w - 14), ICE);
            }
        } else {
            Paragraph::new(desc).wrap(Wrap { trim: true }).render(
                Rect::new(3, 3, (self.w - 6) as u16, (self.h - 9) as u16),
                self.buf,
            );
        }
        self.at(
            2,
            self.h - 4,
            &fit("Offline preview. Changes stay in memory.", self.w - 3),
            NOTICE,
        );

        self.keys(&[
            ("Esc", "Back", Key::Esc),
            ("C", self.mode.label(), Key::Char('c')),
            (
                "M",
                if self.motion { "Pause" } else { "Animate" },
                Key::Char('m'),
            ),
        ]);
    }
    fn table(&mut self, g: &Graph, id: usize, x: usize, y: usize, rows: usize) {
        let selected_color = LAYERS[g.layer(id)];
        let w = self.w - x;
        self.buf.set_style(
            Rect::new(x as u16, y as u16, w as u16, rows as u16),
            Style::new().bg(SURFACE),
        );
        self.buf.set_style(
            Rect::new(x as u16, y as u16, w as u16, 1),
            Style::new().bg(RAISED),
        );
        let wide = x == 0;
        let state_width = if w < 32 { 0 } else { 13 };
        let layer = if wide && w >= 58 { 16 } else { 0 };
        let kind = if wide && w >= 106 { 16 } else { 0 };
        let host = if wide && w >= 76 { 30.min(w / 4) } else { 0 };
        let widths = [
            w - 5 - state_width - layer - kind - host,
            layer,
            kind,
            host,
            state_width,
        ];
        let columns =
            |paint: &mut Self, row: usize, texts: [&str; 5], colors: [Color; 5], focus: bool| {
                let mut px = x + 5;
                for ((width, s), color) in widths.into_iter().zip(texts).zip(colors) {
                    if width > 0 {
                        paint.at(
                            px,
                            row,
                            &fit(s, width - 1),
                            if focus {
                                Style::from(INK).bold()
                            } else {
                                color.into()
                            },
                        );
                        px += width;
                    }
                }
            };
        if wide {
            columns(
                self,
                y,
                ["NAME", "LAYER", "TYPE", "HOST", "STATE"],
                [MUTED; 5],
                false,
            );
        } else {
            self.at(
                x + 2,
                y,
                if g.mesh { "INVENTORY" } else { "SERVICES" },
                Style::from(ICE).bold(),
            );
            self.right(y, &format!("{}/{}", g.cursor + 1, g.visible.len()), MUTED);
        }
        for (r, &i) in g.visible.iter().skip(g.top).take(rows - 1).enumerate() {
            let row = y + 1 + r;
            let n = &g.nodes[i];
            let layer = LAYERS[g.layer(i)];
            let focus = id == i;
            if focus {
                self.buf.set_style(
                    Rect::new(x as u16, row as u16, w as u16, 1),
                    Style::from(INK).bold().bg(selected_color),
                );
                self.at(x + 1, row, "›", INK);
            }
            self.at(
                x + 3,
                row,
                symbol(n),
                if focus {
                    INK
                } else if n.state == "Missing" {
                    state(n)
                } else {
                    layer
                },
            );
            columns(
                self,
                row,
                [n.name, n.layer, n.kind, n.host, n.state],
                [ICE, layer, MUTED, MUTED, state(n)],
                focus,
            );
            self.hit(x, row, w, Target::Node(i));
        }
    }
    fn details(&mut self, g: &Graph, id: usize) -> usize {
        let (w, h) = (self.w, self.h);
        let n = &g.nodes[id];
        let tint = LAYERS[g.layer(id)];
        let links = g.neighbors(id);
        let split = w >= 78 && h >= 19;
        let left = if split {
            (w * 40 / 100).clamp(35, 52)
        } else {
            0
        };
        let area = if split { left } else { w };
        let main = if split { 3 } else { 2 };
        if split {
            self.fill(0, 1, left, h - 2, SURFACE);
            self.fill(left, 1, 1, h - 2, RAISED);
        }
        let title = if split { 3 } else { 2 };
        self.at(
            main,
            title - 1,
            &format!("{}  /  {}", if g.mesh { "Mesh" } else { "Plan" }, n.layer),
            tint,
        );
        self.at(
            main,
            title,
            &fit(n.name, area - 2 * main),
            Style::from(ICE).bold(),
        );
        self.at(
            main,
            title + 1,
            &format!("{}  {}", symbol(n), n.state),
            state(n),
        );
        if split {
            for (j, (field, value)) in [("Type", n.kind), ("Host", n.host), ("ID", n.id)]
                .into_iter()
                .enumerate()
            {
                self.at(main, 6 + j, field, MUTED);
                self.at(main + 7, 6 + j, &fit(value, left - main - 9), ICE);
            }
            Paragraph::new(n.detail)
                .style(ACCENT)
                .wrap(Wrap { trim: true })
                .render(
                    Rect::new(main as u16, 10, (left - 2 * main) as u16, 3),
                    self.buf,
                );
            let rows = if h >= 26 { h - 10 } else { h - 6 };
            for (idx, count) in [n.links.len(), links.len().saturating_sub(n.links.len())]
                .into_iter()
                .enumerate()
            {
                let req = idx == 0;
                let typ = if g.mesh {
                    if req { "Parent" } else { "Contains" }
                } else if req {
                    "Requires"
                } else {
                    "Used by"
                };
                let color = if req { FOCUS } else { ROSE };
                let row = rows + idx * if h >= 26 { 3 } else { 1 };
                self.at(main, row, &format!("{count:02}"), Style::from(color).bold());
                self.at(main + 4, row, typ, ICE);
                let len = left - 2 * main - 14;
                for i in 0..len {
                    self.at(
                        main + 14 + i,
                        row,
                        "━",
                        if i * links.len().max(1) < count * len {
                            color
                        } else {
                            RULE
                        },
                    );
                }
            }
        } else {
            self.at(
                main,
                4,
                &fit(&format!("{}   {}   {}", n.kind, n.host, n.id), w - 4),
                MUTED,
            );
            self.at(main, 5, &fit(n.detail, w - 4), ACCENT);
        }
        let x = left + 2;
        let title_row = if split { 2 } else { 7 };
        let top = title_row + 2;
        let rows = h - top - 2;
        if links.is_empty() {
            self.at(x, title_row, "No direct connections", MUTED);
        } else {
            self.at(
                x,
                title_row,
                &format!("Related  {}/{}", g.related + 1, links.len()),
                Style::from(ICE).bold(),
            );
            self.right(title_row, "→  Follow", tint);
            let step = if split && rows >= 2 * links.len() {
                2
            } else {
                1
            };
            let count = rows / step;
            let first = g
                .related
                .saturating_sub(count / 2)
                .min(links.len().saturating_sub(count));
            for (pos, &j) in links.iter().enumerate().skip(first).take(count) {
                let other = &g.nodes[j];
                let row = top + (pos - first) * step;
                let active = g.related == pos;
                let req = n.links.contains(&other.id);
                let dir = if req { FOCUS } else { ROSE };
                let layer = LAYERS[g.layer(j)];
                let wide = w - x >= 50;
                if active {
                    self.fill(x, row, w - x - 1, 1, layer)
                }
                self.at(
                    x + 1,
                    row,
                    if req { "→" } else { "←" },
                    if active { INK } else { dir },
                );
                let kind = match (g.mesh, req) {
                    (true, true) => "Parent",
                    (true, false) => "Contains",
                    (false, true) => "Requires",
                    (false, false) => "Used by",
                };
                self.at(x + 3, row, kind, if active { INK } else { MUTED });
                let room = w - x - 15 - if wide { 15 } else { 0 };
                self.at(
                    x + 13,
                    row,
                    &fit(other.name, room),
                    if active {
                        Style::from(INK).bold()
                    } else {
                        ICE.into()
                    },
                );
                if wide {
                    self.right(row, other.layer, if active { INK } else { layer });
                }
                self.hit(x, row, w - x - 1, Target::Link(pos));
            }
        }
        let mut keys = vec![
            ("↑↓", "Select", Key::Down),
            ("→", "Follow", Key::Right),
            ("←", "Return", Key::Left),
            ("Esc", "Back", Key::Esc),
        ];
        if !g.mesh {
            keys.push((
                "Enter",
                if g.draft {
                    "Controls"
                } else {
                    "Import example"
                },
                Key::Enter,
            ));
        }
        keys.push(("?", "Help", Key::F(1)));
        self.keys(&keys);
        rows
    }

    fn graph(&mut self, g: &mut Graph) -> usize {
        let (w, h) = (self.w, self.h);
        self.header(
            if g.details {
                "Service details"
            } else if g.mesh {
                "Mesh"
            } else {
                "Plan"
            },
            "",
        );
        if let Some(id) = g.current().filter(|_| g.details) {
            return self.details(g, id);
        }
        let (title, context) = if g.mesh {
            ("Network topology", "Development")
        } else if g.draft {
            ("Ubuntu owner plan", "In-memory demo")
        } else {
            ("Ubuntu owner example", "Preview only")
        };
        self.at(2, 1, title, Style::from(ICE).bold());
        if w >= 57 {
            self.at(25, 1, context, MUTED);
        }
        if w >= 88 {
            let count = g.nodes.iter().filter(|n| n.state == "Missing").count();
            self.at(
                45,
                1,
                &format!(
                    "{} {}",
                    g.nodes.len(),
                    if g.mesh { "entries" } else { "services" }
                ),
                GOOD,
            );
            if count != 0 {
                self.at(60, 1, &format!("! {count} missing"), NOTICE);
                self.hit(60, 1, 11, Target::Key(Key::Char('!')));
            }
        }
        self.at(w - 13, 1, " F2 ", Style::from(INK).bold().bg(ACCENT));
        self.at(w - 8, 1, if g.mesh { "Help" } else { "Actions" }, ICE);
        self.hit(w - 13, 1, 13, Target::Key(Key::F(2)));
        let extra = usize::from(g.filtered());
        if g.filtered() {
            let filter = format!(
                "/ {}{}{}{}",
                g.origin
                    .map(|i| format!("Links · {}  ", g.nodes[i].name))
                    .unwrap_or_default(),
                if g.missing { "Missing  " } else { "" },
                g.query,
                if g.typing { "▏" } else { "" }
            );
            self.band(2, RAISED);
            self.at(2, 2, &fit(&filter, w - 26), ICE);
            self.right(
                2,
                &format!(
                    "{} result{}   Esc Clear",
                    g.visible.len(),
                    if g.visible.len() == 1 { "" } else { "s" }
                ),
                FOCUS,
            );
            self.hit(w - 12, 2, 12, Target::Key(Key::Esc));
        }
        let rows = h - 7 - extra;
        let list = g.list || w < 63;
        if let Some(id) = g.current() {
            let n = &g.nodes[id];
            let groups = g.layers.map(|layer| {
                g.visible
                    .iter()
                    .copied()
                    .filter(|&j| g.nodes[j].layer == layer)
                    .collect::<Vec<_>>()
            });
            for (l, group) in groups.iter().enumerate() {
                let active = g.layer(id) == l;
                let x = w * l / 4;
                let width = w * (l + 1) / 4 - x;
                let color = if group.is_empty() { MUTED } else { LAYERS[l] };
                let title = fit(&format!("{} {}", g.layers[l], group.len()), width - 2);
                self.fill(
                    x,
                    2 + extra,
                    width - 1,
                    1,
                    if active { color } else { SURFACE },
                );
                self.at(
                    x + (width - title.chars().count()) / 2,
                    2 + extra,
                    &title,
                    if active {
                        Style::from(INK).bold()
                    } else {
                        color.into()
                    },
                );
                if let Some(&j) = group.first() {
                    self.hit(x, 2 + extra, width - 1, Target::Layer(j))
                }
            }
            let mw = if list {
                0
            } else {
                w - (w * 36 / 100).clamp(30, 52)
            };
            g.top = g
                .top
                .clamp((g.cursor + 2).saturating_sub(rows), g.cursor)
                .min((g.visible.len() + 1).saturating_sub(rows));
            if !list {
                orbit::map(self, g, id, &groups, mw, 3 + extra, rows);
            }
            self.table(g, id, mw, 3 + extra, rows);
            self.band(h - 4, RAISED);
            let name = fit(n.name, w / 3);
            self.at(2, h - 4, &name, Style::from(ICE).bold());
            let start = 5 + name.chars().count();
            self.at(
                start,
                h - 4,
                &fit(&format!("{}   {}", n.kind, n.host), w - start - 14),
                MUTED,
            );
            self.right(h - 4, n.state, state(n));
            self.at(2, h - 3, &fit(n.detail, w - 4), MUTED);
            if w >= 90 {
                self.right(
                    h - 3,
                    &format!("{} direct links", g.neighbors(id).len()),
                    LAYERS[g.layer(id)],
                );
            }
        } else {
            self.at(2, h / 2, "Nothing matches this filter.", MUTED);
        }
        self.keys(&[
            ("Enter", "Info", Key::Enter),
            ("Tab", if list { "Map" } else { "List" }, Key::Tab),
            ("/", "Find", Key::Char('/')),
            ("Esc", "Back", Key::Esc),
            (
                "Space",
                if g.origin.is_some() { "All" } else { "Links" },
                Key::Char(' '),
            ),
            ("←→", "Layer", Key::Right),
            ("!", "Missing", Key::Char('!')),
            ("?", "Help", Key::F(1)),
            ("C", self.mode.label(), Key::Char('c')),
        ]);
        rows - 1
    }
}
pub(super) fn render(a: &mut App, buf: &mut Buffer) {
    let (w, h) = (buf.area.width as usize, buf.area.height as usize);
    a.hits.clear();
    buf.set_style(buf.area, Style::from(ICE).bg(INK));
    let time = a.animation_time().as_secs_f64();
    let mut p = Paint {
        buf,
        hits: &mut a.hits,
        w,
        h,
        time,
        mode: a.colors,
        motion: a.running_since.is_some(),
    };
    if w < 40 || h < 16 {
        p.at(0, 0, "Resize to 40 × 16 or larger", NOTICE);
    } else if a.help {
        p.help(a.page, a.index);
    } else if a.page == Page::Graph {
        a.rows = p.graph(&mut a.graph);
    } else {
        a.rows = p.menu(a.page, a.index, &a.options);
    }
    a.colors.apply(buf);
}
