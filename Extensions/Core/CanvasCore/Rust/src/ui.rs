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
        _ if n.attention() => NOTICE,
        "Configured" | "healthy" => GOOD,
        _ => MUTED,
    }
}
pub(super) fn symbol(n: &Node) -> &'static str {
    match n.state {
        _ if n.attention() => "!",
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

    fn terminal(&mut self, model: &Value) {
        let (w, h) = (self.w, self.h);
        let de = string(model, "language") == "de";
        let pct = model["percent"].as_u64().unwrap_or(0).min(100) as usize;
        let tick = if self.motion {
            (self.time * 8.) as usize
        } else {
            0
        };
        self.band(0, RAISED);
        self.at(2, 0, "✦  CELESTIA", ICE);
        self.at(15, 0, "/  CONSOLE", ACCENT);
        self.right(0, "● LIVE", GOOD);
        self.trace(1);
        self.at(2, 3, &fit(string(model, "subtitle"), w - 12), FOCUS);
        self.right(3, &format!("{pct}%"), ACCENT);
        let filled = (w - 4) * pct / 100;
        self.at(2, 4, &"━".repeat(filled), BRAND);
        self.at(2 + filled, 4, &"─".repeat(w - 4 - filled), RULE);
        self.fill(1, 6, w - 2, h - 8, SURFACE);
        self.fill(1, 6, w - 2, 1, RAISED);
        self.at(3, 6, "● ● ●", BRAND);
        self.at(11, 6, &fit(string(model, "title"), w - 26), ICE);
        self.right(6, string(model, "stats"), MUTED);
        let lines: Vec<_> = string(model, "notice").lines().collect();
        let start = lines.len().saturating_sub(h - 11);
        for (row, line) in lines[start..].iter().enumerate() {
            let y = 8 + row;
            let active = start + row + 1 == lines.len();
            if active {
                self.fill(2, y, w - 4, 1, RAISED);
                self.at(
                    3,
                    y,
                    ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧"][tick % 8],
                    FOCUS,
                );
            } else {
                self.at(3, y, "✓", GOOD);
            }
            let (action, subject) = line.split_once("   /   ").unwrap_or((line, ""));
            let col = if w >= 76 { 30 } else { w / 2 };
            self.at(
                6,
                y,
                &fit(action, if subject.is_empty() { w - 9 } else { col - 7 }),
                if active { ICE } else { MUTED },
            );
            if !subject.is_empty() {
                self.at(
                    col,
                    y,
                    &fit(subject, w - col - 3),
                    if active { FOCUS } else { ACCENT },
                );
            }
        }
        self.at(3, h - 3, "❯", FOCUS);
        if tick % 8 < 5 {
            self.at(5, h - 3, "▌", ACCENT);
        }
        let status = if de {
            "Esc  Ausblenden · Vorgang läuft weiter"
        } else {
            "Esc  Hide · operation continues"
        };
        self.at(2, h - 1, &fit(status, w - 4), MUTED);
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
        self.right(0, &fit(_mode, 15), GOOD);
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
                ["Name", "Layer", "Type", "Host", "State"],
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
                } else if n.attention() {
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
        if !n.action.is_empty() {
            keys.insert(0, ("Enter", n.action, Key::Enter));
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
        let (title, context) = (g.title, g.subtitle);
        self.at(2, 1, title, Style::from(ICE).bold());
        if w >= 57 {
            self.at(
                25,
                1,
                &fit(context, if w >= 88 { 19 } else { w - 39 }),
                MUTED,
            );
        }
        if w >= 88 {
            let count = g.nodes.iter().filter(|n| n.attention()).count();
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
        self.at(w - 8, 1, if g.mesh { "Tools" } else { "Actions" }, ICE);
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
            let groups = [0, 1, 2, 3].map(|layer| {
                g.visible
                    .iter()
                    .copied()
                    .filter(|&j| g.layer(j) == layer)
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
            self.at(
                2,
                h - 3,
                &fit(n.detail, w - if w >= 90 { 24 } else { 4 }),
                MUTED,
            );
            if w >= 90 {
                let count = g.neighbors(id).len();
                let links = if count == 1 { "link" } else { "links" };
                self.right(
                    h - 3,
                    &format!("{count} direct {links}"),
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

impl Paint<'_> {
    fn picker(&mut self, model: &Value, f: &Form, scroll: usize) {
        let home = model["kind"] == "home";
        let de = model["language"] == "de";
        let (w, h) = (self.w, self.h);
        let split = w >= 65;
        let big = home && h >= 22;
        let left = if split {
            (w * 37 / 100).clamp(32, 55)
        } else {
            w
        };
        let pad = if left >= 39 { 4 } else { 2 };
        let n = f.items.len();
        let palettes = [FOCUS, ACCENT, ROSE, GOOD, NOTICE];
        let tint = palettes[f.index % 5];
        self.fill(0, 0, left, h - 1, SURFACE);
        if split {
            self.fill(left, 0, 1, h - 1, RAISED)
        }
        if big {
            self.at(pad, 1, "✦", FOCUS);
            self.at(pad + 3, 1, "C E L E S T I A", Style::from(ICE).bold());
            self.logo(pad, 3);
            self.at(
                pad,
                8,
                if de {
                    "Lokaler Arbeitsbereich"
                } else {
                    "Local workspace"
                },
                Style::from(MUTED).bold(),
            );
            if split {
                self.right(1, if de { "◌  LOKAL" } else { "◌  LOCAL" }, GOOD)
            }
        } else {
            self.header(string(model, "title"), string(model, "subtitle"));
            self.trace(1);
        }
        let start = if big { 10 } else { 3 };
        let end = if split {
            h - if home && h >= 25 { 4 } else { 2 }
        } else {
            h - 6
        };
        let height = end.saturating_sub(start).max(1);
        let step = if big && height >= n * 3 {
            3
        } else if height >= n * 2 {
            2
        } else {
            1
        };
        let count = (height / step).max(1).min(n);
        let top = (f.index + 1).saturating_sub(count);
        let offset = if big { (height - step * count) / 2 } else { 0 };
        for (i, item) in f.items.iter().enumerate().skip(top).take(count) {
            let row = start + offset + step * (i - top);
            let active = i == f.index;
            let col = if home { palettes[i % 5] } else { tint };
            let style = if active {
                Style::from(INK).bold().bg(col)
            } else {
                Style::from(ICE)
            };
            if active {
                self.fill(1, row, left - 2, if step == 3 { 2 } else { 1 }, col);
            }
            self.at(
                pad,
                row,
                &format!("{:02}", i + 1),
                if active { style } else { Style::from(col) },
            );
            let text = format!(
                "{} {}",
                if active { "›" } else { " " },
                string(item, "label")
            );
            self.at(pad + 3, row, &fit(&text, left - pad - 4), style);
            if step == 3 {
                let tag = match string(item, "id") {
                    "connect" => "Mesh",
                    "extensions" => "Local library",
                    "plan" => "Infrastructure Boot",
                    "options" => "Device preferences",
                    "quit" => "Exit Celestia",
                    _ => "",
                };
                self.at(pad + 5, row + 1, tag, if active { INK } else { MUTED });
            }
            for y in row..row + step {
                self.hit(1, y, left - 2, Target::Row(i));
            }
        }
        if split && home && h >= 25 {
            self.at(2, h - 3, &fit(string(model, "stats"), left - 3), MUTED);
        }
        let x = if split { left + 3 } else { 2 };
        let mut y = if split { 3 } else { h - 6 };
        let width = w - x - 2;
        let note = string(model, "notice");
        if split && home {
            let height = h - if note.is_empty() { 9 } else { 11 };
            scene::planet(
                self,
                left + 1,
                2,
                w - left - 1,
                height,
                f.index % 5,
                self.time,
            );
            y = height + 2;
        } else if split {
            let caption = match string(model, "title") {
                "Erweiterungen" => "ERWEITERUNGEN",
                "Optionen" => "GERÄTEEINSTELLUNGEN",
                "Netzwerk verbinden" => "NETZWERKVERZEICHNIS",
                "Extensions" => "EXTENSION LIBRARY",
                "Options" => "DEVICE SETTINGS",
                "Connect to network" => "NETWORK DIRECTORY",
                _ => "INSPECTOR",
            };
            if h >= 22 && width >= 38 {
                self.fill(x - 1, y, width + 1, 5, SURFACE);
                self.at(x + 1, y + 1, caption, Style::from(ACCENT).bold());
                let count = format!("{:02} / {:02}", f.index + 1, n);
                self.right(y + 1, &count, tint);
                let slots = n.min(width - 2);
                for i in 0..slots {
                    let active = f.index * slots / n == i;
                    let a = i * (width - 2) / slots;
                    let b = (i + 1) * (width - 2) / slots;
                    self.at(
                        x + 1 + a,
                        y + 3,
                        &"━".repeat((b - a).saturating_sub(1).max(1)),
                        if active { tint } else { RULE },
                    );
                }
                y += 6;
            } else {
                self.at(x, y, caption, Style::from(BRAND).bold());
                y += 2;
            }
        }
        if let Some(item) = f.items.get(f.index) {
            self.at(x, y, "◆", tint);
            self.at(
                x + 2,
                y,
                &fit(string(item, "label"), width - 2),
                Style::from(tint).bold(),
            );
            y += 1;
            let available = h - y - 1;
            let note_rows = if note.is_empty() {
                0
            } else {
                (available / 2).max(1)
            };
            if note_rows > 0 {
                self.fill(x - 1, y, width + 1, note_rows, RAISED);
                self.fill(x - 1, y, 1, note_rows, NOTICE);
                Paragraph::new(note)
                    .style(NOTICE)
                    .wrap(Wrap { trim: true })
                    .scroll((scroll as u16, 0))
                    .render(
                        Rect::new(
                            (x + 1) as u16,
                            y as u16,
                            (width - 1) as u16,
                            note_rows as u16,
                        ),
                        self.buf,
                    );
                y += note_rows;
            }
            Paragraph::new(string(item, "description"))
                .style(MUTED)
                .wrap(Wrap { trim: true })
                .scroll((scroll as u16, 0))
                .render(
                    Rect::new(x as u16, y as u16, width as u16, (h - y - 1) as u16),
                    self.buf,
                );
        }
        let footer = format!(
            "Esc {}    {}/{}",
            match (de, home) {
                (true, true) => "Beenden",
                (true, false) => "Zurück",
                (false, true) => "Quit",
                _ => "Back",
            },
            (f.index + 1).min(n),
            n
        );
        self.band(h - 1, RAISED);
        self.at(
            1,
            h - 1,
            if de {
                "↑↓ Wahl   Enter Öffnen"
            } else {
                "↑↓ Move   Enter Open"
            },
            ICE,
        );
        if w >= 72 {
            self.at(
                25,
                h - 1,
                &format!(
                    "C {}   M {}   ? Info",
                    self.mode.label(),
                    if self.motion {
                        "Pause"
                    } else if de {
                        "Start"
                    } else {
                        "Animate"
                    }
                ),
                FOCUS,
            );
        }
        self.right(h - 1, &footer, ICE);
        self.hit(11, h - 1, 10, Target::Key(Key::Enter));
        self.hit(w - footer.len() - 2, h - 1, 8, Target::Key(Key::Esc));
    }

    fn guide(&mut self, v: &View) {
        self.header(
            if v.graph.is_some() {
                "Topology controls"
            } else {
                "Quick guide"
            },
            "F1",
        );
        self.trace(1);
        let help = string(&v.model, "help");
        let text = if v.graph.is_some() {
            "← →     Switch layers\n↑ ↓     Select a service\nTab     Switch between map and table\nEnter   Inspect a service, then open its available action\n→ / ←   Follow a link or return in details\n/       Search by name, layer, host or status\nSpace   Trace direct connections\n!       Show entries needing attention\nR       Refresh the snapshot\nEsc     Close details, clear filter or return"
        } else if !help.is_empty() {
            help
        } else {
            "Use ↑ ↓ or Tab to select. Enter opens an action. Esc returns.\n\nIn forms use Shift+Tab to move back. Use Ctrl+↑ or Ctrl+↓ to scroll long messages."
        };
        Paragraph::new(format!(
            "{text}\n\nC   Palette     M   Motion     Esc   Return"
        ))
        .style(ICE)
        .wrap(Wrap { trim: true })
        .scroll((v.scroll as u16, 0))
        .render(
            Rect::new(3, 3, (self.w - 6) as u16, (self.h - 5) as u16),
            self.buf,
        );
        self.keys(&[("Esc", "Return", Key::Esc), ("↑↓", "Scroll", Key::Down)]);
    }
}
pub(super) fn render(v: &mut View, buf: &mut Buffer) {
    let (w, h) = (buf.area.width as usize, buf.area.height as usize);
    let mut hits = vec![];
    buf.set_style(buf.area, Style::from(ICE).bg(INK));
    let mode = COLORS.get();
    let mut p = Paint {
        buf,
        hits: &mut hits,
        w,
        h,
        time: v.time,
        mode,
        motion: MOTION.get(),
    };
    v.too_small = w < 40 || h < 16;
    if v.too_small {
        p.at(0, 0, "Resize to 40 × 16 or larger", NOTICE);
    } else if v.help {
        p.guide(v);
    } else if v.model["terminal"] == true {
        p.terminal(&v.model);
    } else if let Some(g) = v.graph.as_mut() {
        v.rows = p.graph(g);
        let note = string(&v.model, "notice");
        if !note.is_empty() && !g.details {
            p.band(h - 2, RAISED);
            p.at(2, h - 2, &fit(note, w - 4), NOTICE);
        }
    } else if matches!(string(&v.model, "kind"), "home" | "menu") {
        p.picker(&v.model, &v.form, v.scroll);
    } else {
        p.form(&v.model, &v.form, v.scroll);
    }
    v.hits = hits;
    // Untrusted service data must never inject terminal commands.
    for cell in &mut buf.content {
        if cell.symbol().chars().any(char::is_control) {
            cell.set_symbol(" ");
        }
    }
    mode.apply(buf);
}
include!("forms_ui.rs");
