//! Shared keyboard state for schema menus and forms. A view can request an
//! action by id, but its owner still authorizes the operation and validates
//! every submitted value.
use crossterm::event::{KeyCode as Key, KeyModifiers};
use serde_json::{Value, json};

pub(super) struct Form {
    pub items: Vec<Value>,
    pub index: usize,
    /// UTF-8 byte position, not a screen column.
    pub cursor: usize,
    home: bool,
    keys: Vec<String>,
}

fn kind(item: &Value) -> &str {
    item["type"].as_str().unwrap_or("action")
}

fn focusable(item: &Value) -> bool {
    item["disabled"] != true && matches!(kind(item), "action" | "input" | "select" | "toggle")
}

impl Form {
    pub fn new(model: &Value) -> Self {
        let mut items = model["items"].as_array().cloned().unwrap_or_default();
        for field in &mut items {
            match kind(field) {
                "input" if !field["value"].is_string() => field["value"] = "".into(),
                "toggle" => {
                    let enabled = field["value"] == true || field["value"] == "true";
                    field["value"] = enabled.to_string().into();
                }
                "select" if !field["value"].is_string() => {
                    field["value"] = field["options"][0].as_str().unwrap_or("").into();
                }
                _ => {}
            }
        }
        let mut form = Self {
            items,
            index: 0,
            cursor: 0,
            home: model["kind"] == "home",
            keys: model["keys"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|s| s.as_str().map(str::to_owned))
                .collect(),
        };
        let start = model["index"].as_u64().unwrap_or(0) as usize;
        form.seek(start.min(form.items.len().saturating_sub(1)), false);
        form
    }

    pub fn event(&self, id: &str) -> Value {
        let mut values = json!({});
        for item in &self.items {
            if !(item["secret"] == true
                && matches!(id, "tick" | "esc" | "cancel" | "quit" | "back"))
                && matches!(kind(item), "input" | "toggle" | "select")
                && let Some(key) = item["id"].as_str()
            {
                values[key] = item["value"].clone();
            }
        }
        json!({"id": id, "index": self.index, "values": values})
    }

    pub fn focus(&mut self, index: usize) {
        if let Some(item) = self.items.get(index).filter(|item| focusable(item)) {
            self.index = index;
            self.cursor = item["value"].as_str().map_or(0, str::len);
        }
    }

    fn seek(&mut self, start: usize, backwards: bool) {
        let len = self.items.len();
        for n in 0..len {
            let at = if backwards {
                start + len - n
            } else {
                start + n
            } % len;
            if focusable(&self.items[at]) {
                self.focus(at);
                break;
            }
        }
    }

    fn step(&mut self, backwards: bool) {
        let len = self.items.len();
        if len > 0 {
            self.seek(
                if backwards {
                    self.index + len - 1
                } else {
                    self.index + 1
                },
                backwards,
            );
        }
    }

    /// Paste never doubles as a key sequence. In particular a trailing newline
    /// in a pasted URL must not activate the next field or start a deployment.
    pub fn paste(&mut self, text: &str) {
        let Some(item) = self
            .items
            .get_mut(self.index)
            .filter(|i| focusable(i) && kind(i) == "input")
        else {
            return;
        };
        let multiline = item["multiline"] == true;
        let Value::String(value) = &mut item["value"] else {
            return;
        };
        let mut insert = String::new();
        for ch in text.chars() {
            if !multiline && matches!(ch, '\r' | '\n') {
                break;
            }
            if !ch.is_control() || multiline && matches!(ch, '\n' | '\t') {
                insert.push(ch);
            }
        }
        if value.len() + insert.len() <= 1024 * 1024 && value.is_char_boundary(self.cursor) {
            value.insert_str(self.cursor, &insert);
            self.cursor += insert.len();
        }
    }

    fn edit(&mut self, code: Key, ctrl: bool) {
        let item = &mut self.items[self.index];
        let Value::String(value) = &mut item["value"] else {
            return;
        };
        // A live value refresh must not leave the cursor inside a UTF-8 sequence.
        if !value.is_char_boundary(self.cursor) {
            self.cursor = value.len();
        }
        let previous = value[..self.cursor]
            .char_indices()
            .next_back()
            .map_or(0, |(pos, _)| pos);
        let next = value[self.cursor..]
            .chars()
            .next()
            .map_or(self.cursor, |c| self.cursor + c.len_utf8());
        match (code, ctrl) {
            (Key::Home, _) | (Key::Char('a'), true) => self.cursor = 0,
            (Key::End, _) | (Key::Char('e'), true) => self.cursor = value.len(),
            (Key::Left, _) | (Key::Char('b'), true) => self.cursor = previous,
            (Key::Right, _) | (Key::Char('f'), true) => self.cursor = next,
            (Key::Backspace, _) | (Key::Char('h'), true) => {
                value.replace_range(previous..self.cursor, "");
                self.cursor = previous;
            }
            (Key::Delete, _) | (Key::Char('d'), true) => value.replace_range(self.cursor..next, ""),
            (Key::Char('u'), true) => {
                value.replace_range(..self.cursor, "");
                self.cursor = 0;
            }
            (Key::Char('k'), true) => value.truncate(self.cursor),
            (Key::Char('j'), true) | (Key::Char('\n'), false) => self.paste("\n"),
            (Key::Char(ch), false) if !ch.is_control() => self.paste(ch.encode_utf8(&mut [0; 4])),
            _ => {}
        }
    }

    fn change(&mut self, backwards: bool) -> Option<String> {
        let item = &mut self.items[self.index];
        let next = match kind(item) {
            "toggle" => Value::from((item["value"] != "true").to_string()),
            "select" => {
                let options = item["options"].as_array().filter(|v| !v.is_empty())?;
                let n = options.len();
                let pos = options.iter().position(|v| *v == item["value"]);
                let next = match pos {
                    Some(i) if backwards => (i + n - 1) % n,
                    Some(i) => (i + 1) % n,
                    None if backwards => n - 1,
                    None => 0,
                };
                Value::from(options[next].as_str()?)
            }
            _ => return None,
        };
        if next == item["value"] {
            return None;
        }
        item["value"] = next;
        if item["notify"] == true {
            item["id"].as_str().map(str::to_owned)
        } else {
            None
        }
    }

    pub fn key(&mut self, code: Key, modifiers: KeyModifiers) -> Option<String> {
        if code == Key::Esc {
            return Some("esc".into());
        }
        let ctrl = modifiers.contains(KeyModifiers::CONTROL);
        let entry = self.items.get(self.index).filter(|item| focusable(item));
        let input = entry.is_some_and(|item| kind(item) == "input");
        let shortcut = match code {
            Key::F(n) => Some(format!("f{n}")),
            Key::Tab if !modifiers.contains(KeyModifiers::SHIFT) => Some("tab".to_owned()),
            Key::Char(c) if ctrl => Some(format!("ctrl+{c}")),
            Key::Char(c) if !input => Some(c.to_string()),
            _ => None,
        };
        if let Some(name) = shortcut
            && self.keys.contains(&name)
        {
            return Some(name);
        }
        if self.items.is_empty() {
            return None;
        }
        let select = entry.is_some_and(|item| kind(item) == "select");
        let before = self.index;
        match code {
            Key::BackTab => self.step(true),
            Key::Tab => self.step(modifiers.contains(KeyModifiers::SHIFT)),
            Key::PageUp => self.seek(self.index.saturating_sub(8), true),
            Key::PageDown => self.seek((self.index + 8).min(self.items.len() - 1), false),
            Key::Enter => {
                let item = entry?;
                if kind(item) == "toggle" {
                    return self.change(false);
                }
                if kind(item) == "action" || item["submit"] == true {
                    return item["id"].as_str().map(str::to_owned);
                }
                self.step(false);
            }
            Key::Up | Key::Left if select => return self.change(true),
            Key::Down | Key::Right if select => return self.change(false),
            Key::Up => self.step(true),
            Key::Down => self.step(false),
            _ if input => self.edit(code, ctrl),
            Key::Home => self.seek(0, false),
            Key::End => self.seek(self.items.len() - 1, true),
            Key::Left => self.step(true),
            Key::Right => self.step(false),
            Key::Char(' ') if !ctrl => return self.change(false),
            Key::Char(c @ '1'..='9') if self.home && !ctrl => self.focus(c as usize - '1' as usize),
            _ => {}
        }
        // Recompute schema-dependent fields after leaving an input, never in
        // the middle of typing or pasting a partial path.
        if self.index != before && input && self.items[before]["notify"] == true {
            return self.items[before]["id"].as_str().map(str::to_owned);
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const NONE: KeyModifiers = KeyModifiers::NONE;
    const CTRL: KeyModifiers = KeyModifiers::CONTROL;

    #[test]
    fn disabled_and_readonly_rows_never_activate() {
        let mut f = Form::new(&json!({"kind":"home","items":[
            {"id":"readonly","type":"text"}, {"id":"first"},
            {"id":"disabled","disabled":true}, {"id":"last"}]}));
        assert_eq!(f.index, 1);
        f.key(Key::Char('3'), NONE);
        assert_eq!(f.index, 1);
        f.key(Key::BackTab, NONE);
        assert_eq!(f.key(Key::Enter, NONE).as_deref(), Some("last"));
        f.key(Key::Tab, NONE);
        assert_eq!(f.index, 1);
        f.key(Key::Char('4'), NONE);
        assert_eq!(f.index, 3);
        let mut f = Form::new(&json!({"kind":"message", "keys":["q"]}));
        assert_eq!(f.key(Key::Enter, NONE), None);
        assert_eq!(f.key(Key::Char('q'), NONE).as_deref(), Some("q"));
        assert_eq!(f.key(Key::Esc, NONE).as_deref(), Some("esc"));
    }

    #[test]
    fn editing_preserves_utf8_and_paste_never_submits() {
        let mut f = Form::new(&json!({"keys":["tab","s"], "items":[
            {"id":"command","type":"input","value":"💫ä","submit":true}]}));
        f.key(Key::Left, NONE);
        f.key(Key::Backspace, NONE);
        f.paste("naïve\r\nunexpected");
        f.key(Key::Char('s'), NONE);
        assert_eq!(f.event("")["values"]["command"], "naïvesä");
        f.key(Key::Char('a'), CTRL);
        f.key(Key::Delete, NONE);
        f.key(Key::Char('e'), CTRL);
        f.key(Key::Backspace, NONE);
        assert_eq!(f.key(Key::Tab, NONE).as_deref(), Some("tab"));
        assert_eq!(f.key(Key::Enter, NONE).as_deref(), Some("command"));
        assert_eq!(f.event("")["values"]["command"], "aïves");
    }

    #[test]
    fn select_notify_preserves_fields_until_explicit_save() {
        let mut f = Form::new(&json!({"keys":["f2"], "items":[
            {"type":"select","id":"service","options":["web","api"],"notify":true},
            {"type":"toggle","id":"enabled","value":true},
            {"type":"input","id":"notes","multiline":true},
            {"id":"save"}]}));
        f.key(Key::Enter, NONE);
        f.key(Key::Char(' '), NONE);
        f.key(Key::Tab, NONE);
        f.paste("one\r\ntwo");
        f.key(Key::Char('j'), CTRL);
        f.paste("three");
        f.key(Key::BackTab, NONE);
        f.key(Key::BackTab, NONE);
        assert_eq!(f.key(Key::Down, NONE).as_deref(), Some("service"));
        assert_eq!(
            f.event("service"),
            json!({"index":0,"id":"service","values":{
                "service":"api","enabled":"false","notes":"one\ntwo\nthree"
            }})
        );
        f.key(Key::BackTab, NONE);
        assert_eq!(f.key(Key::Enter, NONE).as_deref(), Some("save"));
        assert_eq!(f.key(Key::F(2), NONE).as_deref(), Some("f2"));
    }
}
