//! CanvasCore terminal runtime. Only JSON bytes cross the host ABI.
mod bridge;
mod collection;
mod form;
mod orbit;
mod palette;
mod scene;
mod ui;
use crossterm::{
    event::{
        self, Event, KeyCode as Key, KeyEventKind, KeyModifiers, MouseButton,
        MouseEventKind as Mouse,
    },
    execute, terminal,
};
use form::Form;
use ratatui::{Terminal, backend::CrosstermBackend, layout::Rect};
use serde_json::{Value, json};
use std::{
    cell::Cell,
    io::{self, IsTerminal},
    time::{Duration, Instant},
};
fn string<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
include!("graph.rs");
#[derive(Clone, Copy)]
enum Target {
    Row(usize),
    Select(usize, Key),
    Node(usize),
    Layer(usize),
    Link(usize),
    Key(Key),
}

thread_local! {
    static COLORS: Cell<palette::Mode> = Cell::new(palette::Mode::detect());
    static MOTION: Cell<bool> = Cell::new(std::env::var_os("CELESTIA_REDUCED_MOTION").is_none());
}
struct View<'a> {
    model: Value,
    graph: Option<Graph<'a>>,
    form: Form,
    hits: Vec<(Rect, Target)>,
    help: bool,
    too_small: bool,
    scroll: usize,
    rows: usize,
    time: f64,
}
impl<'a> View<'a> {
    fn new(model: &'a Value) -> Self {
        let mut display = model.clone();
        if let Some(fields) = display.as_object_mut() {
            fields.remove("nodes");
            fields.remove("items");
        }
        Self {
            model: display,
            graph: (model["kind"] == "graph").then(|| Graph::new(model)),
            form: Form::new(model),
            hits: vec![],
            help: false,
            too_small: false,
            scroll: 0,
            rows: 1,
            time: 0.,
        }
    }
    fn event(&self, id: &str) -> Value {
        let mut e = self.form.event(id);
        if let Some(g) = &self.graph {
            e["selected"] = json!(g.current().map_or("", |i| g.nodes[i].id));
            e["list"] = json!(g.list);
        }
        e
    }
    fn patch(&mut self, data: &Value) -> bool {
        let mut changed = false;
        for name in [
            "title", "notice", "severity", "stats", "subtitle", "percent", "help",
        ] {
            if let Some(v) = data.get(name)
                && self.model[name] != *v
            {
                self.model[name] = v.clone();
                changed = true;
            }
        }
        if let Some(map) = data["text"].as_object() {
            for item in &mut self.form.items {
                if item["type"] == "text"
                    && let Some(val) = map.get(string(item, "id"))
                    && item["value"] != *val
                {
                    item["value"] = val.clone();
                    changed = true;
                }
            }
        }
        changed
    }
    fn key(&mut self, k: Key, mods: KeyModifiers) -> Option<String> {
        let ctrl = mods.contains(KeyModifiers::CONTROL);
        if ctrl && k == Key::Char('c') {
            return Some("esc".into());
        }
        if self.too_small {
            return (k == Key::Esc).then(|| "esc".into());
        }
        if self.help {
            match k {
                Key::Esc | Key::Enter | Key::F(1) | Key::Char('?') => {
                    self.help = false;
                    self.scroll = 0;
                }
                Key::Down => self.scroll = self.scroll.saturating_add(1),
                Key::Up => self.scroll = self.scroll.saturating_sub(1),
                _ => {}
            }
            return None;
        }
        if (ctrl || self.model["kind"] == "message") && matches!(k, Key::Up | Key::Down) {
            self.scroll = if k == Key::Up {
                self.scroll.saturating_sub(1)
            } else {
                self.scroll.saturating_add(1)
            };
            return None;
        }
        self.scroll = 0;
        let input = self
            .form
            .items
            .get(self.form.index)
            .is_some_and(|x| x["type"] == "input")
            || self.graph.as_ref().is_some_and(|g| g.typing);
        let reserved = |name: &str| {
            self.model["keys"]
                .as_array()
                .is_some_and(|a| a.iter().any(|v| v == name))
        };
        match k {
            Key::F(1) if !reserved("f1") => {
                self.help = true;
                return None;
            }
            Key::Char('?') if !input && !reserved("?") => {
                self.help = true;
                return None;
            }
            Key::Char('c' | 'C') if !input && !reserved("c") => {
                COLORS.set(COLORS.get().next());
                return None;
            }
            Key::Char('m' | 'M') if !input && !reserved("m") => {
                MOTION.set(!MOTION.get());
                return None;
            }
            Key::Enter if self.model["kind"] == "message" => return Some("enter".into()),
            _ => {}
        }
        if let Some(g) = &mut self.graph {
            match k {
                Key::Esc if !g.details && !g.filtered() => return Some("esc".into()),
                Key::F(n) if n == 2 || reserved(&format!("f{n}")) => return Some(format!("f{n}")),
                Key::Enter
                    if g.details && g.current().is_some_and(|i| !g.nodes[i].action.is_empty()) =>
                {
                    return Some("open".into());
                }
                Key::Char('r' | 'R') if !g.typing && !g.details => return Some("refresh".into()),
                _ => g.navigate(k, self.rows),
            }
            return None;
        }
        self.form.key(k, mods)
    }
    fn mouse(&mut self, m: event::MouseEvent) -> Option<String> {
        if self.too_small || self.model["mouse"] == false {
            return None;
        }
        let click = match m.kind {
            Mouse::ScrollDown => return self.key(Key::Down, KeyModifiers::NONE),
            Mouse::ScrollUp => return self.key(Key::Up, KeyModifiers::NONE),
            Mouse::Down(MouseButton::Left) => true,
            Mouse::Moved => false,
            _ => return None,
        };
        let (_, target) = self
            .hits
            .iter()
            .rev()
            .find(|(r, _)| r.contains((m.column, m.row).into()))
            .copied()?;
        match target {
            Target::Select(i, direction) if click => {
                self.form.focus(i);
                if self.form.index == i {
                    return self.key(direction, KeyModifiers::NONE);
                }
            }
            Target::Row(i) if click || self.model["kind"] != "form" => {
                self.form.focus(i);
                if click && self.form.index == i && self.form.items[i]["type"] != "input" {
                    return self.key(Key::Enter, KeyModifiers::NONE);
                }
            }
            Target::Layer(i) if click => self.graph.as_mut()?.follow(i, false),
            Target::Node(i) => {
                let g = self.graph.as_mut()?;
                g.select(g.visible.iter().position(|&n| n == i)?);
                if click {
                    g.typing = false;
                    return self.key(Key::Enter, KeyModifiers::NONE);
                }
            }
            Target::Link(i) => {
                self.graph.as_mut()?.related = i;
                if click {
                    return self.key(Key::Right, KeyModifiers::NONE);
                }
            }
            Target::Key(k) if click => return self.key(k, KeyModifiers::NONE),
            _ => {}
        }
        None
    }
}
struct Restore;
impl Drop for Restore {
    fn drop(&mut self) {
        let _ = execute!(
            io::stdout(),
            event::DisableBracketedPaste,
            event::DisableMouseCapture,
            crossterm::cursor::Show,
            terminal::LeaveAlternateScreen
        );
        let _ = terminal::disable_raw_mode();
    }
}

fn screen(model: Value, tick: &mut dyn FnMut(&Value) -> Value) -> io::Result<Value> {
    if !io::stdin().is_terminal() || !io::stdout().is_terminal() {
        return Err(io::Error::other("Interactive terminal required"));
    }
    crossterm::style::force_color_output(true);
    terminal::enable_raw_mode()?;
    let _reset = Restore;
    execute!(
        io::stdout(),
        terminal::EnterAlternateScreen,
        event::EnableBracketedPaste
    )?;
    if model["mouse"] != false {
        execute!(io::stdout(), event::EnableMouseCapture)?;
    }
    let mut term = Terminal::new(CrosstermBackend::new(io::stdout()))?;
    let mut v = View::new(&model);
    let mut last = Instant::now();
    let mut refresh = last + Duration::from_millis(150);
    let mut dirty = true;
    loop {
        let now = Instant::now();
        if now >= refresh {
            let update = tick(&v.event("tick"));
            if let Some(id) = update["exit"].as_str() {
                return Ok(v.event(id));
            }
            dirty |= v.patch(&update);
            refresh = now + Duration::from_millis(150);
        }
        let anim = MOTION.get()
            && !v.help
            && (model["kind"] == "home" || v.graph.as_ref().is_some_and(|g| !g.list && !g.details));
        if dirty || (anim && now.duration_since(last) >= Duration::from_millis(100)) {
            if anim {
                v.time += now.duration_since(last).as_secs_f64().min(0.13);
            }
            last = now;
            term.draw(|frame| ui::render(&mut v, frame.buffer_mut()))?;
            dirty = false;
        }
        let next = if anim {
            refresh.min(last + Duration::from_millis(100))
        } else {
            refresh
        };
        if !event::poll(next.saturating_duration_since(Instant::now()))? {
            continue;
        }
        let action = match event::read()? {
            Event::Key(k) if k.kind != KeyEventKind::Release => v.key(k.code, k.modifiers),
            Event::Mouse(m) => v.mouse(m),
            Event::Paste(text) if !v.help && !v.too_small => {
                v.form.paste(&text);
                None
            }
            Event::Resize(..) => None,
            _ => continue,
        };
        if let Some(id) = action {
            return Ok(v.event(&id));
        }
        dirty = true;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::buffer::Buffer;

    fn frame(v: &mut View, w: u16, h: u16) -> String {
        let mut b = Buffer::empty(Rect::new(0, 0, w, h));
        ui::render(v, &mut b);
        b.content.iter().map(|c| c.symbol()).collect()
    }
    #[test]
    fn help_captures_focus_and_updates_keep_secret_inputs_private() {
        let model = json!({"kind":"form","items":[{"type":"input","id":"code","secret":true},{"type":"text","id":"status"}]});
        let mut v = View::new(&model);
        v.form.paste("protected");
        v.key(Key::F(1), KeyModifiers::NONE);
        v.key(Key::Char('x'), KeyModifiers::NONE);
        v.key(Key::Esc, KeyModifiers::NONE);
        assert!(v.patch(&json!({"text":{"code":"replacement","status":"Online"}})));
        for action in ["tick", "esc", "cancel"] {
            assert!(v.event(action)["values"].get("code").is_none());
        }
        assert_eq!(v.event("save")["values"]["code"], "protected");
        let text = frame(&mut v, 116, 31);
        assert!(text.contains("Online") && !text.contains("protected"));
    }

    #[test]
    fn real_snapshot_requires_two_steps_and_stays_within_its_owner() {
        let model = json!({"kind":"graph","title":"My plan","selected":"frontend","nodes":[
            {"id":"db","name":"Database","layer":"Data"},
            {"id":"frontend","name":"Website","layer":"Edge","links":["db"],"action":"Edit service"}
        ]});
        let mut v = View::new(&model);
        assert!(frame(&mut v, 112, 31).contains("My plan"));
        assert!(v.key(Key::Enter, KeyModifiers::NONE).is_none());
        assert!(frame(&mut v, 112, 31).contains("Edit service"));
        v.key(Key::Right, KeyModifiers::NONE);
        assert_eq!(v.event("tick")["selected"], "db");
        assert!(v.key(Key::Enter, KeyModifiers::NONE).is_none());
        v.key(Key::Left, KeyModifiers::NONE);
        assert_eq!(
            v.key(Key::Enter, KeyModifiers::NONE).as_deref(),
            Some("open")
        );
        assert_eq!(v.event("open")["selected"], "frontend");
    }
    #[test]
    fn small_terminal_blocks_hidden_controls_and_mouse_changes_only_the_chosen_field() {
        let model = json!({"kind":"form", "items":[{"id":"confirm","label":"Confirm"},
            {"type":"select","id":"mode","options":["A","B"],"value":"A"}]});
        let mut v = View::new(&model);
        frame(&mut v, 30, 12);
        assert!(v.key(Key::Enter, KeyModifiers::NONE).is_none());
        assert_eq!(v.key(Key::Esc, KeyModifiers::NONE).as_deref(), Some("esc"));
        frame(&mut v, 110, 30);
        let (r, _) = v
            .hits
            .iter()
            .find(|(_, t)| matches!(t, Target::Select(1, Key::Right)))
            .unwrap();
        let event = event::MouseEvent {
            kind: Mouse::Down(MouseButton::Left),
            column: r.x,
            row: r.y,
            modifiers: KeyModifiers::NONE,
        };
        assert!(v.mouse(event).is_none());
        assert_eq!(v.event("save")["values"]["mode"], "B");
        assert_eq!(v.form.index, 1);
    }

    #[test]
    fn layouts_survive_resize_and_filter_terminal_commands() {
        let mut items = Vec::new();
        for i in 0..55 {
            items.push(json!({"label":format!("Extension {i}"), "id":"open", "description":"Untrusted \u{1b}[3J"}));
        }
        for kind in ["menu", "home", "form", "message", "graph"] {
            let model = json!({"kind":kind,"items":items,"notice":"Status","nodes":[{"id":"test","name":"DNS","layer":"Services"}]});
            let mut v = View::new(&model);
            for (w, h) in [(1, 1), (40, 16), (50, 22), (65, 16), (80, 24), (130, 36)] {
                assert!(!frame(&mut v, w, h).contains('\u{1b}'));
                v.key(Key::End, KeyModifiers::NONE);
                frame(&mut v, w, h);
            }
        }
    }
}
