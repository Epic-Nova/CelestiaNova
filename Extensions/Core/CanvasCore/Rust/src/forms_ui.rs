// Controls share a focus rail. The adjacent pane contains the current notice
// and selection details. Short terminals stack both panes vertically.
use unicode_width::{UnicodeWidthChar, UnicodeWidthStr};

fn clipped(line: &str, width: usize) -> String {
    if line.width() <= width {
        return line.to_owned();
    }
    let mut budget = width.saturating_sub(1);
    let mut out = String::new();
    for ch in line.chars() {
        let span = ch.width().unwrap_or(0);
        if span > budget {
            break;
        }
        out.push(ch);
        budget -= span;
    }
    if width > 0 {
        out.push('…');
    }
    out
}

// Keep the insertion point visible. Neither the masked text nor its cursor
// position reveals how many bytes the underlying characters occupy.
fn edit_window(item: &Value, cursor: usize, width: usize) -> (String, usize) {
    let source = string(item, "value");
    let offset = if source.is_char_boundary(cursor) {
        cursor
    } else {
        source.len()
    };
    let display = |c: char| match c {
        _ if item["secret"] == true => '•',
        '\n' => '↵',
        '\t' => '→',
        _ if c.is_control() => ' ',
        _ => c,
    };
    let mut budget = width.saturating_sub(1);
    let mut before = Vec::new();
    let mut shifted = false;
    for ch in source[..offset].chars().rev().map(display) {
        let span = ch.width().unwrap_or(0);
        if span > budget {
            shifted = true;
            break;
        }
        before.push(ch);
        budget -= span;
    }
    if shifted && !before.is_empty() {
        before.pop();
        before.push('…');
    }
    let mut line: String = before.into_iter().rev().collect();
    let caret = line.width();
    line.extend(source[offset..].chars().take(width).map(display));
    (clipped(&line, width), caret)
}

// Keep the same line breaks for the overflow cue and for scrolling. Long
// paths may wrap between characters, but never between UTF-8 bytes.
fn detail_rows(text: &str, width: usize) -> Vec<&str> {
    let mut rows = Vec::new();
    for mut line in text.lines() {
        while line.len() > width {
            let mut used = 0;
            let mut separator = None;
            let mut end = line.len();
            for (i, ch) in line.char_indices() {
                used += ch.width().unwrap_or(0);
                if used > width {
                    end = separator.unwrap_or(i);
                    break;
                }
                if ch.is_whitespace() {
                    separator = Some(i + ch.len_utf8());
                }
            }
            if end == line.len() || end == 0 {
                break;
            }
            rows.push(&line[..end]);
            line = &line[end..];
        }
        rows.push(line);
    }
    rows
}

impl Paint<'_> {
    fn control(&mut self, f: &Form, index: usize, y: usize, w: usize, rows: usize) {
        let item = &f.items[index];
        let kind = string(item, "type");
        let label = string(item, "label");
        let value = string(item, "value");
        let disabled = item["disabled"] == true;
        let active = index == f.index && !disabled && kind != "text";
        let tone = if string(item, "id") == "confirm" {
            NOTICE
        } else {
            FOCUS
        };
        let row_ink = if active {
            INK
        } else if disabled {
            MUTED
        } else {
            ICE
        };
        let group = string(item, "group");
        let row_bg = if active { tone } else { INK };
        let style = if active {
            Style::from(row_ink).bg(row_bg).bold()
        } else {
            Style::from(row_ink)
        };
        let head = if active { "› " } else { "  " };
        let x = 2;
        if active {
            self.fill(1, y, w - 2, 1, tone);
        }
        if !disabled && kind != "text" {
            for dy in 0..rows {
                self.hit(1, y + dy, w - 2, Target::Row(index));
            }
        }
        let name_width = (w / 3).clamp(12, 26);
        match kind {
            "text" => {
                self.at(
                    x,
                    y,
                    &clipped(label, if value.is_empty() { w - 4 } else { name_width }),
                    Style::from(ACCENT).bold(),
                );
                if !value.is_empty() && item["secret"] != true {
                    self.at(
                        x + name_width + 1,
                        y,
                        &clipped(value, w - name_width - 5),
                        MUTED,
                    );
                }
            }
            "toggle" => {
                let mark = if value == "true" { "[x]" } else { "[ ]" };
                self.at(
                    x,
                    y,
                    &clipped(&format!("{head}{mark} {label}"), w - 4),
                    style,
                );
            }
            "input" | "select" => {
                let stacked = rows > 1;
                self.at(
                    x,
                    y,
                    &clipped(
                        &format!("{head}{label}"),
                        if stacked { w - 4 } else { name_width },
                    ),
                    style,
                );
                if stacked && !group.is_empty() && w > label.width() + group.width() + 12 {
                    self.at(
                        w - group.width() - 4,
                        y,
                        group,
                        if active { INK } else { MUTED },
                    );
                    self.at(
                        w - 3,
                        y,
                        if value.is_empty() { "○" } else { "◆" },
                        if active {
                            INK
                        } else if value.is_empty() {
                            NOTICE
                        } else {
                            GOOD
                        },
                    );
                }
                let vx = if stacked { x + 2 } else { x + name_width + 1 };
                let vy = if stacked { y + 1 } else { y };
                let vw = w - vx - 3;
                let bg = if active { RAISED } else { SURFACE };
                self.fill(vx - 1, vy, vw + 2, 1, bg);
                if kind == "select" {
                    let display = if item["secret"] == true {
                        "••••"
                    } else {
                        value
                    };
                    let choice = clipped(display, vw - 4);
                    if !disabled {
                        self.hit(vx, vy, 2, Target::Select(index, Key::Left));
                        self.hit(
                            vx + 2 + choice.width(),
                            vy,
                            2,
                            Target::Select(index, Key::Right),
                        );
                    }
                    self.at(
                        vx,
                        vy,
                        &format!("‹ {choice} ›"),
                        if active { FOCUS } else { ACCENT },
                    );
                } else {
                    let (line, caret) = edit_window(item, if active { f.cursor } else { 0 }, vw);
                    if value.is_empty() {
                        self.at(vx, vy, &clipped(string(item, "placeholder"), vw), MUTED);
                    } else {
                        self.at(vx, vy, &line, if disabled { MUTED } else { ICE });
                    }
                    if active {
                        self.buf[((vx + caret) as u16, vy as u16)]
                            .set_fg(INK)
                            .set_bg(FOCUS);
                    }
                }
            }
            _ => {
                self.at(x, y, &clipped(&format!("{head}{label}"), w - 6), style);
                self.at(w - 4, y, "›", if active { INK } else { RULE });
            }
        }
    }

    fn form_keys(&mut self, model: &Value, item: &Value, message: bool) {
        let y = self.h - 1;
        self.band(y, SURFACE);
        let mut x = 1;
        let de = model["language"] == "de";
        let mut add = |hint: &str, key: Key, ink: Color| {
            let hint = if de {
                match hint {
                    "Esc Back" => "Esc Zurück",
                    "Esc Close" => "Esc Schließen",
                    "Enter Toggle" => "Enter Umschalten",
                    "Enter Select" => "Enter Auswählen",
                    "Tab Move" => "Tab Weiter",
                    "←→ Choose" => "←→ Wahl",
                    "Ctrl+J New line" => "Ctrl+J Neue Zeile",
                    "F2 Service map" => "F2 Dienstkarte",
                    _ => hint,
                }
            } else {
                hint
            };
            let width = hint.width();
            if x + width < self.w {
                self.at(x, y, hint, Style::from(ink).bold());
                self.hit(x, y, width, Target::Key(key));
                x += width + 3;
            }
        };
        for code in model["keys"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
        {
            let (key, caption) = match code {
                "f2" => (Key::F(2), "Topology"),
                "f3" => (Key::F(3), "Pin Git"),
                "f6" => (Key::F(6), "Switch view"),
                "tab" => (Key::Tab, "Complete"),
                _ => continue,
            };
            let text = model["keyLabels"][code].as_str().unwrap_or(caption);
            let name = if code == "tab" {
                "Tab".to_string()
            } else {
                code.to_ascii_uppercase()
            };
            add(&format!("{name} {text}"), key, FOCUS);
        }
        add(
            if message { "Esc Close" } else { "Esc Back" },
            Key::Esc,
            ICE,
        );
        if !message {
            add("F1 Info", Key::F(1), ACCENT);
            if string(item, "type") == "select" {
                add("←→ Choose", Key::Right, FOCUS);
            }
            if item["multiline"] == true {
                add("Ctrl+J New line", Key::Char('\n'), ACCENT);
            }
            if !model["keys"]
                .as_array()
                .is_some_and(|k| k.iter().any(|v| v == "tab"))
            {
                add("Tab Move", Key::Tab, MUTED);
            }
            add(
                if string(item, "type") == "toggle" {
                    "Enter Toggle"
                } else {
                    "Enter Select"
                },
                Key::Enter,
                FOCUS,
            );
        }
    }

    fn form(&mut self, model: &Value, f: &Form, scroll: usize) {
        let (w, h) = (self.w, self.h);
        if w < 40 || h < 16 {
            return;
        }
        let item = f.items.get(f.index).unwrap_or(&Value::Null);
        let message = model["kind"] == "message" || f.items.is_empty();
        let confirmation = f.items.iter().any(|v| v["id"] == "confirm");
        let (heading, tint) = match model["severity"].as_u64() {
            Some(1) => ("Success", GOOD),
            Some(2) => ("Warning", NOTICE),
            Some(3) => ("Error", ROSE),
            Some(4) => ("Critical", ROSE),
            _ if confirmation => ("Review changes", NOTICE),
            _ if !string(model, "notice").is_empty() => ("Status", FOCUS),
            _ => ("Details", ACCENT),
        };
        let heading = if model["language"] == "de" {
            match heading {
                "Error" => "Fehler",
                "Success" => "Erfolg",
                "Critical" => "Kritisch",
                "Warning" => "Warnung",
                "Review changes" => "Änderungen prüfen",
                _ => heading,
            }
        } else {
            heading
        };
        let title = string(model, "title");
        let stats = string(model, "stats");
        let position = if message {
            String::new()
        } else {
            format!("{}/{}", f.index + 1, f.items.len())
        };
        self.header(title, &position);
        self.trace(1);
        self.at(2, 2, &clipped(string(model, "subtitle"), w - 4), ACCENT);
        let service = model["layout"] == "service";
        if service && w >= 80 {
            let inputs: Vec<_> = f.items.iter().filter(|v| v["type"] == "input").collect();
            let done = inputs
                .iter()
                .filter(|v| !string(v, "value").is_empty())
                .count();
            self.at(w - 30, 2, &format!("{done}/{} entered", inputs.len()), ICE);
            for (i, v) in inputs.iter().take(7).enumerate() {
                self.at(
                    w - 16 + i * 2,
                    2,
                    "━",
                    if string(v, "value").is_empty() {
                        RULE
                    } else {
                        GOOD
                    },
                );
            }
        }
        let mut top = 4;
        if let Some(percent) = model["percent"].as_u64() {
            let percent = percent.min(100) as usize;
            let track = w - 11;
            let filled = track * percent / 100;
            self.at(2, 3, &"━".repeat(track), RULE);
            for x in 0..filled {
                self.at(2 + x, 3, "━", mix(BRAND, FOCUS, x as f64 / track as f64));
            }
            if let Some(steps) = model["stages"]
                .as_array()
                .filter(|s| !s.is_empty() && w >= 92 && h >= 22)
            {
                let current = model["stage"].as_u64().unwrap_or(1) as usize;
                let stride = (w - 4) / steps.len();
                for (i, name) in steps.iter().enumerate() {
                    let (glyph, color) = if i + 1 < current {
                        ("✓", GOOD)
                    } else if i + 1 == current {
                        ("◆", FOCUS)
                    } else {
                        ("○", MUTED)
                    };
                    self.at(
                        2 + stride * i,
                        5,
                        &clipped(
                            &format!("{glyph} {}", name.as_str().unwrap_or("")),
                            stride.saturating_sub(1),
                        ),
                        color,
                    );
                }
                top += 2;
            }
            self.right(3, &format!("{percent}%"), tint);
            top += 1;
        }
        let mut bottom = h - 2;
        if !stats.is_empty() {
            self.at(2, bottom, &clipped(stats, w - 4), MUTED);
            bottom -= 1;
        }
        let room = bottom - top + 1;
        let split = !message && w >= 93 && f.items.len() > 1;
        let pane_w = if split { (w * 41 / 100).min(60) } else { w };
        let pane_h = if split || message {
            room
        } else if f.items.len() <= 3 {
            room.saturating_sub(5)
        } else {
            (room / 3).clamp(4, 8)
        };
        let pane_x = w - pane_w;
        let pane_y = bottom + 1 - pane_h;
        if !message {
            let max_rows = if split { room } else { room - pane_h };
            let rail = if split { pane_x - 1 } else { w };
            let required = f.items.len()
                + f.items
                    .iter()
                    .filter(|v| v["type"] == "input" || v["type"] == "select")
                    .count();
            let expanded = required <= max_rows;
            let airy = expanded && required + f.items.len().saturating_sub(1) <= max_rows;
            let first = (f.index + max_rows / 2)
                .saturating_sub(max_rows - 1)
                .min(f.items.len().saturating_sub(max_rows));
            let mut y = top;
            let mut last = first;
            for (i, field) in f.items.iter().enumerate().skip(first) {
                let n = if expanded && (field["type"] == "input" || field["type"] == "select") {
                    2
                } else {
                    1
                };
                if y + n > top + max_rows {
                    break;
                }
                self.control(f, i, y, rail, n);
                y += n + usize::from(airy);
                last = i + 1;
            }
            if last - first < f.items.len() {
                let pos = top + f.index * (max_rows - 1) / (f.items.len() - 1);
                for y in top..top + max_rows {
                    self.at(
                        rail - 1,
                        y,
                        if y == pos { "█" } else { "│" },
                        if y == pos { FOCUS } else { RULE },
                    );
                }
            }
        }
        self.fill(pane_x, pane_y, pane_w, pane_h, SURFACE);
        let decorated = pane_h >= 10;
        if decorated {
            self.fill(pane_x, pane_y, pane_w, 1, RAISED);
            for y in 0..pane_h {
                self.at(
                    pane_x,
                    pane_y + y,
                    "▌",
                    mix(tint, BRAND, y as f64 / pane_h as f64),
                );
            }
        }
        self.at(pane_x + 2, pane_y, heading, Style::from(tint).bold());
        let display_value;
        let mut context = String::new();
        if service && item["type"] == "input" && item["secret"] != true {
            display_value = string(item, "value");
            context = format!(
                "{}   /   {}\n{}",
                string(item, "group"),
                string(item, "label"),
                if display_value.is_empty() {
                    "○  Not entered"
                } else {
                    display_value
                }
            );
        }
        let mut lines = Vec::new();
        let notice = string(model, "notice");
        if !notice.is_empty() {
            lines.push(notice);
        }
        if !context.is_empty() {
            lines.push(&context);
        }
        let description = string(item, "description");
        if !description.is_empty() && item["secret"] != true {
            lines.push(description);
        }
        if item["multiline"] == true && item["secret"] != true {
            lines.push(string(item, "value"));
        }
        for field in &f.items {
            if field["type"] == "text"
                && field["secret"] != true
                && !string(field, "value").is_empty()
            {
                lines.push(string(field, "label"));
                lines.push(string(field, "value"));
            }
        }
        if lines.is_empty() && !message {
            lines.push(match string(item, "type") {
                "input" => "Enter a value. Tab moves to the next field.",
                "toggle" => "Press Space to switch this option on or off.",
                "select" => "Use the arrow keys to choose a value, then Tab to continue.",
                _ => "Enter selects this action. Esc returns to the previous screen.",
            });
        }
        let detail = lines.join("\n\n");
        let inner_w = pane_w - 4;
        let inset = if decorated { 2 } else { 1 };
        let inner_h = pane_h - inset;
        let rows = detail_rows(&detail, inner_w);
        let last = rows.len().saturating_sub(inner_h);
        if last > 0 && pane_w >= 38 {
            self.at(
                pane_x + pane_w - 16,
                pane_y,
                if message {
                    "↑↓ Scroll"
                } else {
                    "Ctrl+↑↓ Scroll"
                },
                MUTED,
            );
        }
        for (dy, line) in rows.iter().skip(scroll.min(last)).take(inner_h).enumerate() {
            self.at(
                pane_x + 2,
                pane_y + inset + dy,
                line,
                if dy == 0 && scroll == 0 { tint } else { ICE },
            );
        }
        // Keep the overview below the inspector. Long validation messages take priority.
        if service && pane_w >= 36 && inner_h >= rows.len() + 11 {
            let x = pane_x + 2;
            let y = pane_y + pane_h - 9;
            self.at(x, y, "DEPLOYMENT PATH", Style::from(ACCENT).bold());
            for (i, group) in ["Git", "Build", "Runtime", "Network"].iter().enumerate() {
                let fields = f.items.iter().filter(|v| string(v, "group") == *group);
                let total = fields.clone().count();
                let filled = fields.filter(|v| !string(v, "value").is_empty()).count();
                let row = y + 2 + i * 2;
                let active = string(item, "group") == *group;
                let ink = if active { FOCUS } else { ICE };
                let dot = if filled == total { GOOD } else { NOTICE };
                self.at(
                    x,
                    row,
                    if active { "◆" } else { "●" },
                    if active { ink } else { dot },
                );
                self.at(x + 3, row, group, Style::from(ink).bold());
                if i < 3 {
                    self.at(x, row + 1, "│", RULE);
                }
                self.at(x + inner_w - 12, row, &format!("{filled}/{total}"), dot);
                for k in 0..8 {
                    self.at(
                        x + inner_w - 8 + k,
                        row,
                        "━",
                        if k * total < 8 * filled { dot } else { RULE },
                    );
                }
            }
        }
        self.form_keys(model, item, message);
    }
}

#[cfg(test)]
mod form_layout_tests {
    use super::*;
    use serde_json::json;

    fn draw(model: &Value, w: usize, h: usize, scroll: usize) -> String {
        let f = Form::new(model);
        let mut buf = Buffer::empty(Rect::new(0, 0, w as u16, h as u16));
        let mut hits = vec![];
        Paint {
            buf: &mut buf,
            hits: &mut hits,
            w,
            h,
            time: 0.,
            mode: Mode::Rgb,
            motion: false,
        }
        .form(model, &f, scroll);
        for (area, _) in hits {
            assert!(area.right() <= w as u16 && area.bottom() <= h as u16);
        }
        buf.content
            .chunks(w)
            .map(|row| row.iter().map(|cell| cell.symbol()).collect::<String>())
            .collect::<Vec<_>>()
            .join("\n")
    }

    #[test]
    fn focus_and_secrets_on_compact_and_split_forms() {
        let mut model = json!({"kind":"form","title":"Plan","keys":["f2","f3"],
            "keyLabels":{"f2":"Service map","f3":"Pin Git"},
            "items":[{"type":"input","label":"Password","secret":true,"value":"hidden123",
            "description":"hidden123","multiline":true},
            {"type":"input","label":"Name","value":"月".repeat(90)},
            {"type":"select","label":"Mode","value":"Plan"},
            {"type":"toggle","label":"Enabled","value":"true"},
            {"id":"confirm","label":"Apply"}]});
        for (w, h) in [(40, 16), (58, 28), (80, 24), (96, 16), (132, 38)] {
            for i in 0..5 {
                model["index"] = json!(i);
                let text = draw(&model, w, h, 0);
                assert!(text.contains("Review changes"));
                assert!(text.contains("› "));
                assert!(text.contains("F2 Service map"));
                assert!(text.contains("F3 Pin Git"));
                assert!(!text.contains("hidden123"));
            }
        }
        let mut list = Vec::new();
        for i in 0..48 {
            list.push(json!({"id":"open","label":format!("Action {i}")}));
        }
        let mut model = json!({"kind":"form","items":list});
        for i in 0..48 {
            model["index"] = json!(i);
            assert!(draw(&model, 40, 16, 0).contains(&format!("› Action {i}")));
        }
    }

    #[test]
    fn messages_include_severity_and_scrollable_progress() {
        let text = (1..30)
            .map(|n| format!("Line {n}"))
            .collect::<Vec<_>>()
            .join("\n");
        let model = json!({"kind":"message","notice":text,"percent":73,"severity":2});
        let top = draw(&model, 80, 24, 0);
        assert!(top.contains("Warning") && top.contains("73%") && !top.contains("Line 29"));
        assert!(draw(&model, 80, 24, usize::MAX).contains("Line 29"));
        let wrapped = detail_rows("左右 / service.example.test", 6);
        assert!(wrapped.iter().all(|row| row.width() <= 6));
        assert_eq!(wrapped.concat(), "左右 / service.example.test");
    }
}
