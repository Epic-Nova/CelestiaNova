use super::*;
use ratatui::{
    buffer::Buffer,
    style::{Color, Style},
    widgets::{Paragraph, Widget, Wrap},
};

pub(super) const INK: Color = Color::Rgb(18, 12, 27);
const SURFACE: Color = Color::Rgb(29, 20, 41);
const RAISED: Color = Color::Rgb(40, 27, 54);
pub(super) const RULE: Color = Color::Rgb(100, 73, 123);
pub(super) const ICE: Color = Color::Rgb(250, 247, 255);
const MUTED: Color = Color::Rgb(201, 193, 215);
const ACCENT: Color = Color::Rgb(223, 186, 255);
pub(super) const BRAND: Color = Color::Rgb(189, 118, 244);
pub(super) const FOCUS: Color = Color::Rgb(245, 203, 255);
pub(super) const NOTICE: Color = Color::Rgb(255, 202, 125);
const GOOD: Color = Color::Rgb(126, 224, 194);
pub(super) const LAYERS: [Color; 4] = [
    Color::Rgb(128, 222, 243),
    Color::Rgb(167, 146, 255),
    Color::Rgb(227, 139, 252),
    Color::Rgb(255, 140, 180),
];

fn indexed(c: Color) -> Color {
    Color::Indexed(match c {
        INK => 233,
        SURFACE => 234,
        RAISED => 236,
        RULE => 97,
        ICE => 255,
        MUTED => 251,
        ACCENT => 183,
        BRAND => 141,
        FOCUS => 225,
        NOTICE => 222,
        GOOD => 115,
        v if v == LAYERS[0] => 117,
        v if v == LAYERS[1] => 147,
        v if v == LAYERS[2] => 177,
        v if v == LAYERS[3] => 211,
        Color::Rgb(..) => 132,
        _ => return c,
    })
}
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
    fn header(&mut self, title: &str, mode: &str) {
        self.band(0, SURFACE);
        self.at(0, 0, "  ✦  ", BRAND);
        let x = if self.w > 57 {
            self.at(5, 0, "Celestia Nova", Style::from(ICE).bold());
            self.at(18, 0, "   /   ", RULE);
            25
        } else {
            5
        };
        self.at(x, 0, title, Style::from(ACCENT).bold());
        if self.w > 45 {
            self.right(0, mode, MUTED);
        }
    }
    fn menu(&mut self, page: Page, sel: usize, prefs: &[bool; 3]) -> usize {
        let (title, mode, items) = page.menu();
        let (w, h) = (self.w, self.h);
        let home = page == Page::Home;
        let narrow = w < 74;
        self.header(title, mode);
        self.rule(1);
        let room = h.saturating_sub(if narrow { 13 } else { 7 }).max(1);
        let step = if items.len() <= 8 && room >= 2 * items.len() {
            2
        } else {
            1
        };
        let count = items.len().min(room);
        let start = (sel + 1).saturating_sub(count);
        let left = if narrow {
            w
        } else {
            (if home { 38 } else { 46 }).min(w / 2)
        };
        if !narrow {
            self.buf.set_style(
                Rect::new(0, 3, left as u16, (h - 5) as u16),
                Style::new().bg(SURFACE),
            );
        }
        let label = |i: usize| {
            let text = items[i].0;
            if page == Page::Options && i < 3 {
                format!("[{}] {text}", if prefs[i] { 'x' } else { ' ' })
            } else {
                text.into()
            }
        };
        for i in start..start + count {
            let y = 3 + (i - start) * step;
            let focus = i == sel;
            let style = if focus {
                Style::from(INK).bold().bg(FOCUS)
            } else {
                ICE.into()
            };
            if focus {
                self.buf
                    .set_style(Rect::new(0, y as u16, left as u16, 1), style);
            }
            self.at(
                2,
                y,
                &format!(
                    "{} {}",
                    if focus { "›" } else { " " },
                    fit(&label(i), left - 7)
                ),
                style,
            );
            if home {
                self.at(left - 3, y, &(i + 1).to_string(), style);
            }
            self.hit(0, y, left, Target::Row(i));
        }
        let (x, mut y) = if narrow {
            let split = 4 + (count - 1) * step;
            self.rule(split);
            (2, split + 1)
        } else {
            (left + 3, 3)
        };
        let right = (w - x - 3).min(73);
        if home && !narrow && h >= 22 {
            let columns = (w - left - 7).min(76);
            let rows = 18.min(h - 14).min((w - left - 7) / 3);
            orbit::galaxy(
                self,
                x + (w - left - 6 - columns) / 2,
                y,
                columns,
                rows,
                sel,
            );
            y += rows + 1;
        }
        if home && !narrow && h >= 20 {
            self.at(2, h - 4, "12 extensions   ·   2 networks", MUTED);
        }
        self.at(x, y, &fit(&label(sel), right), Style::from(ACCENT).bold());
        y += if !narrow && h >= 20 { 2 } else { 1 };
        Paragraph::new(items[sel].1)
            .style(MUTED)
            .wrap(Wrap { trim: true })
            .render(
                Rect::new(
                    x as u16,
                    y as u16,
                    right as u16,
                    h.saturating_sub(y + 2) as u16,
                ),
                self.buf,
            );
        self.rule(h - 2);
        self.band(h - 1, SURFACE);
        let keys = if w < 52 {
            "↑↓ Move  Enter  Esc"
        } else if home && w >= 75 {
            "↑↓ or 1–5 Select    Enter Open    Esc"
        } else if page == Page::Options {
            "↑↓ Select    Enter Change    Esc"
        } else {
            "↑↓ Select    Enter Open    Esc"
        };
        let end = if home { "Quit" } else { "Back" };
        self.at(
            2,
            h - 1,
            &format!(
                "{keys} {end}    {}/{}{}",
                sel + 1,
                items.len(),
                if w >= 68 { "    F1 Info" } else { "" }
            ),
            MUTED,
        );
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
        self.band(self.h - 1, SURFACE);
        self.at(1, self.h - 1, "Esc Back", Style::from(FOCUS).bold());
        self.hit(0, self.h - 1, self.w, Target::Key(Key::Esc));
    }
    fn table(&mut self, g: &Graph, id: usize, x: usize, y: usize, rows: usize) {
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
                g.nodes[id].layer,
                Style::from(LAYERS[g.layer(id)]).bold(),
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
                    Style::from(INK).bold().bg(FOCUS),
                );
                self.at(x + 1, row, "›", INK);
            }
            self.at(
                x + 3,
                row,
                symbol(n),
                if focus {
                    INK
                } else if wide || n.state == "Missing" {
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
    fn details(&mut self, g: &Graph, id: usize) {
        let (w, h) = (self.w, self.h);
        let n = &g.nodes[id];
        let c = LAYERS[g.layer(id)];
        self.band(1, SURFACE);
        self.at(3, 1, "Details    /    ", MUTED);
        self.at(19, 1, n.layer, Style::from(c).bold());
        self.at(3, 3, n.name, Style::from(FOCUS).bold());
        self.at(3, 4, &format!("{}  {}", symbol(n), n.state), state(n));
        let tall = h >= 22;
        let mut row = if tall { 6 } else { 5 };
        for (key, s) in [("Type", n.kind), ("Host", n.host), ("Identifier", n.id)] {
            if s.is_empty() || (!tall && key == "Host") {
                continue;
            }
            self.at(3, row, key, MUTED);
            self.at(15, row, s, ICE);
            row += 1;
        }
        row += usize::from(tall);
        self.at(3, row, &fit(n.detail, w - 6), MUTED);
        row += if tall { 2 } else { 1 };
        let links = g.neighbors(id);
        if !links.is_empty() {
            self.at(
                3,
                row,
                &format!("Related  {}/{}", g.related + 1, links.len()),
                Style::from(c).bold(),
            );
            row += 1;
            let room = (h - 4).saturating_sub(row);
            let top = g
                .related
                .saturating_sub(room / 2)
                .min(links.len().saturating_sub(room));
            for (i, &j) in links.iter().enumerate().skip(top).take(room) {
                let other = &g.nodes[j];
                if i == g.related {
                    self.buf.set_style(
                        Rect::new(3, row as u16, (w - 6) as u16, 1),
                        Style::new().bg(RAISED),
                    );
                    self.at(4, row, "›", FOCUS);
                }
                let direct = n.links.contains(&other.id);
                let relation = match (g.mesh, direct) {
                    (true, true) => "Parent",
                    (true, false) => "Contains",
                    (_, true) => "Requires",
                    _ => "Used by",
                };
                self.at(6, row, relation, MUTED);
                self.at(
                    18,
                    row,
                    &fit(other.name, w - if w >= 59 { 35 } else { 21 }),
                    if i == g.related { FOCUS } else { ICE },
                );
                if w >= 59 {
                    self.at(
                        w - 3 - other.layer.len(),
                        row,
                        other.layer,
                        LAYERS[g.layer(j)],
                    );
                }
                self.hit(3, row, w - 6, Target::Link(i));
                row += 1;
            }
        }
        self.rule(h - 4);
        self.band(h - 3, SURFACE);
        let action = if g.mesh {
            ""
        } else if g.draft {
            "  Enter  Controls  "
        } else {
            "  Enter  Import example  "
        };
        self.at(0, h - 3, action, Style::from(INK).bold().bg(FOCUS));
        self.hit(0, h - 3, action.len(), Target::Key(Key::Enter));
        if w >= 62 {
            self.at(action.len() + 1, h - 3, "↑↓  → Follow", MUTED);
        }
        self.at(w - 9, h - 3, "Esc Back", FOCUS);
        self.hit(w - 10, h - 3, 10, Target::Key(Key::Esc));
    }
    fn graph(&mut self, g: &mut Graph) -> usize {
        let (w, h) = (self.w, self.h);
        self.header(
            if g.mesh { "Dashboard" } else { "Plan" },
            if g.mesh {
                "Mesh · Demo"
            } else {
                "Infrastructure Boot"
            },
        );
        self.rule(h - 1);
        self.at(
            2,
            h - 2,
            &fit(
                if g.mesh {
                    "Offline Mesh example    Esc Disconnect"
                } else {
                    "F2   Import .infraboot, create a plan or set up a server"
                },
                w - 4,
            ),
            MUTED,
        );
        self.hit(
            0,
            h - 2,
            w,
            Target::Key(if g.mesh { Key::Esc } else { Key::F(2) }),
        );
        if let Some(id) = g.current().filter(|_| g.details) {
            self.details(g, id);
            return h - 14;
        }
        self.band(1, SURFACE);
        let (title, description) = if g.mesh {
            ("Network topology", "development/testing   ·   demo")
        } else if g.draft {
            ("Ubuntu owner plan", "In-memory demo")
        } else {
            ("Ubuntu owner example", "Preview only")
        };
        self.at(2, 1, title, Style::from(ACCENT).bold());
        if w >= 52 {
            self.at(
                6 + title.len(),
                1,
                &fit(description, w - 19 - title.len()),
                MUTED,
            );
        }
        self.at(w - 12, 1, "F2", Style::from(FOCUS).bold());
        self.at(w - 9, 1, "Controls", MUTED);
        self.hit(w - 12, 1, 12, Target::Key(Key::F(2)));
        let extra = usize::from(g.filtered());
        if g.filtered() {
            let origin = g
                .origin
                .map(|i| format!("Links · {}  ", g.nodes[i].name))
                .unwrap_or_default();
            let filter = format!(
                "/ {origin}{}{}{}",
                if g.missing { "Missing  " } else { "" },
                g.query,
                if g.typing { "▏" } else { "" }
            );
            self.at(2, 2, &fit(&filter, w - 26), ICE);
            self.right(
                2,
                &format!(
                    "{} result{}   Esc Clear",
                    g.visible.len(),
                    if g.visible.len() == 1 { "" } else { "s" }
                ),
                MUTED,
            );
        }
        let rows = h - 8 - extra;
        let list = g.list || w < 63 || h < 16;
        if let Some(id) = g.current() {
            let n = &g.nodes[id];
            let mut x = 0;
            let groups = g.layers.map(|layer| {
                g.visible
                    .iter()
                    .copied()
                    .filter(|&j| g.nodes[j].layer == layer)
                    .collect::<Vec<_>>()
            });
            for (l, group) in groups.iter().enumerate() {
                let active = g.layer(id) == l;
                let caption = fit(
                    &format!(
                        " {} {} {}",
                        if active { "›" } else { " " },
                        g.layers[l],
                        group.len()
                    ),
                    w / 4 - 1,
                );
                let color = if group.is_empty() { MUTED } else { LAYERS[l] };
                self.at(
                    x,
                    2 + extra,
                    &caption,
                    if active {
                        Style::from(color).bold().bg(RAISED)
                    } else {
                        color.into()
                    },
                );
                let len = caption.chars().count();
                if let Some(&j) = group.first() {
                    self.hit(x, 2 + extra, len, Target::Layer(j));
                }
                x += len;
            }
            let map_width = if list {
                0
            } else {
                w - (w * 36 / 100).clamp(30, 52)
            };
            g.top = g
                .top
                .clamp((g.cursor + 2).saturating_sub(rows), g.cursor)
                .min((g.visible.len() + 1).saturating_sub(rows));
            if !list {
                orbit::map(self, g, id, &groups, map_width, 3 + extra, rows);
            }
            self.table(g, id, map_width, 3 + extra, rows);
            self.band(h - 5, RAISED);
            let name = fit(n.name, w / 3);
            self.at(2, h - 5, &name, Style::from(ICE).bold());
            let start = 5 + name.chars().count();
            self.at(
                start,
                h - 5,
                &fit(&format!("{}   {}", n.kind, n.host), w - start - 14),
                MUTED,
            );
            self.right(h - 5, n.state, state(n));
            self.at(2, h - 4, &fit(n.detail, w - 4), MUTED);
        } else {
            self.at(2, h / 2, "Nothing matches this filter.", MUTED);
        }
        self.band(h - 3, SURFACE);
        let mut x = 0;
        for (key, label, k, min) in [
            ("Enter", "Info", Key::Enter, 0),
            ("Tab", if list { "Map" } else { "List" }, Key::Tab, 63),
            ("/", "Find", Key::Char('/'), 0),
            ("R", "Reload", Key::Char('r'), 76),
            (
                "Space",
                if g.origin.is_some() { "All" } else { "Links" },
                Key::Char(' '),
                100,
            ),
        ] {
            if w < min {
                continue;
            }
            self.at(x + 1, h - 3, key, Style::from(FOCUS).bold());
            self.at(x + 2 + key.len(), h - 3, label, MUTED);
            let len = key.len() + label.len() + 3;
            self.hit(x, h - 3, len, Target::Key(k));
            x += len;
        }
        if w >= 81 {
            self.at(x + 2, h - 3, "↑↓ Move   ←→ Layer", MUTED);
        }
        self.at(w - 17, h - 3, "?", Style::from(FOCUS).bold());
        self.at(w - 15, h - 3, "Help", MUTED);
        self.at(w - 9, h - 3, "Esc", Style::from(FOCUS).bold());
        self.at(w - 5, h - 3, "Back", MUTED);
        self.hit(w - 18, h - 3, 8, Target::Key(Key::Char('?')));
        self.hit(w - 10, h - 3, 10, Target::Key(Key::Esc));
        rows - 1
    }
}

pub(super) fn render(a: &mut App, buf: &mut Buffer, ansi: bool) {
    let (w, h) = (buf.area.width as usize, buf.area.height as usize);
    a.hits.clear();
    buf.set_style(buf.area, Style::from(ICE).bg(INK));
    let mut p = Paint {
        buf,
        hits: &mut a.hits,
        w,
        h,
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
    if ansi {
        for cell in &mut buf.content {
            cell.fg = indexed(cell.fg);
            cell.bg = indexed(cell.bg);
        }
    }
}
