#![forbid(unsafe_code)]
//! Local UI comparison only. No credentials, filesystem mutations or network client.
mod data;
mod orbit;
mod palette;
mod scene;
#[cfg(test)]
mod tests;
mod ui;

use crossterm::{
    event::{
        self, DisableMouseCapture, EnableMouseCapture, Event, KeyCode as Key, KeyEventKind,
        KeyModifiers, MouseButton, MouseEventKind as Mouse,
    },
    execute,
};
use data::{EXTENSIONS, HOME, MESH, OPTIONS, PLAN};
use ratatui::layout::Rect;
use std::{
    io::{self, IsTerminal},
    time::{Duration, Instant},
};

type Text = &'static str;
struct Node {
    id: Text,
    name: Text,
    layer: Text,
    kind: Text,
    host: Text,
    state: Text,
    detail: Text,
    links: &'static [Text],
}
impl Node {
    fn adjacent(&self, n: &Node) -> bool {
        self.links.contains(&n.id) || n.links.contains(&self.id)
    }
}

const NETWORKS: &[(&str, &str)] = &[
    (
        "Epic Nova",
        "https://gateway.epicnova.net    Open the offline Mesh example. No sign-in or connection.",
    ),
    (
        "Aurora community",
        "https://gateway.aurora.example    Open the offline Mesh example. No sign-in or connection.",
    ),
    (
        "Options",
        "Configure secure login retention on this device.",
    ),
    ("Back", "Leave network selection."),
];
const CONTROLS: &[(&str, &str)] = &[
    (
        "Import .infraboot",
        "Use the bundled Ubuntu example in memory. No files are read or written.",
    ),
    (
        "Validate plan",
        "Review the missing fields in the offline example.",
    ),
    (
        "Edit services",
        "Inspect the service dependencies in this preview.",
    ),
    (
        "Prepare files",
        "File generation is available only in the native client.",
    ),
    (
        "Set up server",
        "Deployment is disabled in this offline demo.",
    ),
    ("Back", "Return to the service map."),
];

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Page {
    Home,
    Networks,
    Extensions,
    Options,
    Graph,
    Controls,
}
impl Page {
    fn menu(self) -> (Text, Text, &'static [(&'static str, &'static str)]) {
        match self {
            Self::Home => ("Local workspace", "Local", HOME),
            Self::Networks => ("Connect to network", "Sign in", NETWORKS),
            Self::Extensions => ("Extensions", "Local", EXTENSIONS),
            Self::Options => ("Options", "Device", OPTIONS),
            Self::Controls => ("Plan", "Infrastructure Boot", CONTROLS),
            Self::Graph => unreachable!("graph has its own view"),
        }
    }
}

#[derive(Clone, Copy)]
enum Target {
    Row(usize),
    Node(usize),
    Layer(usize),
    Link(usize),
    Key(Key),
}
struct Graph {
    nodes: &'static [Node],
    layers: [Text; 4],
    mesh: bool,
    list: bool,
    draft: bool,
    visible: Vec<usize>,
    cursor: usize,
    top: usize,
    origin: Option<usize>,
    query: String,
    typing: bool,
    missing: bool,
    details: bool,
    related: usize,
    trail: Vec<usize>,
}
impl Graph {
    fn new(mesh: bool) -> Self {
        let nodes = if mesh { MESH } else { PLAN };
        Self {
            nodes,
            mesh,
            layers: if mesh {
                ["Internal", "First party", "Second party", "Third party"]
            } else {
                ["Data", "Control", "Services", "Edge"]
            },
            list: false,
            draft: false,
            visible: (0..nodes.len()).collect(),
            cursor: 0,
            top: 0,
            origin: None,
            query: String::new(),
            typing: false,
            missing: false,
            details: false,
            related: 0,
            trail: vec![],
        }
    }
    fn current(&self) -> Option<usize> {
        self.visible.get(self.cursor).copied()
    }
    fn layer(&self, i: usize) -> usize {
        self.layers
            .iter()
            .position(|&s| s == self.nodes[i].layer)
            .expect("known snapshot layer")
    }
    fn filtered(&self) -> bool {
        self.typing || !self.query.is_empty() || self.origin.is_some() || self.missing
    }
    fn neighbors(&self, id: usize) -> Vec<usize> {
        (0..self.nodes.len())
            .filter(|&j| self.nodes[id].adjacent(&self.nodes[j]))
            .collect()
    }
    fn select(&mut self, cursor: usize) {
        if cursor != self.cursor {
            self.related = 0;
        }
        self.cursor = cursor;
    }
    fn filter(&mut self) {
        let keep = self.current();
        let needle = self.query.to_lowercase();
        self.visible = (0..self.nodes.len())
            .filter(|&i| {
                let n = &self.nodes[i];
                (!self.missing || n.state == "Missing")
                    && self
                        .origin
                        .is_none_or(|o| o == i || n.adjacent(&self.nodes[o]))
                    && (needle.is_empty()
                        || [n.name, n.layer, n.id, n.kind, n.host, n.state]
                            .iter()
                            .any(|v| v.to_lowercase().contains(&needle)))
            })
            .collect();
        self.top = 0;
        self.select(
            self.visible
                .iter()
                .position(|&i| Some(i) == keep)
                .unwrap_or(0),
        );
    }
    fn clear(&mut self) {
        self.origin = None;
        self.query.clear();
        self.typing = false;
        self.missing = false;
        self.filter();
    }
    fn follow(&mut self, to: usize, remember: bool) {
        if remember && let Some(from) = self.current() {
            if self.trail.len() == 32 {
                self.trail.remove(0);
            }
            self.trail.push(from);
        }
        if !self.visible.contains(&to) {
            self.clear();
        }
        if let Some(pos) = self.visible.iter().position(|&v| v == to) {
            self.select(pos);
        }
    }
    fn navigate(&mut self, k: Key, rows: usize) {
        if self.typing {
            match k {
                Key::Enter => self.typing = false,
                Key::Esc => {
                    self.typing = false;
                    self.query.clear();
                }
                Key::Backspace => {
                    self.query.pop();
                }
                Key::Char(c) if c.is_ascii_graphic() || c == ' ' => {
                    if self.query.len() < 64 {
                        self.query.push(c)
                    }
                }
                _ => return,
            }
            self.filter();
            return;
        }
        if self.details {
            if let Some(id) = self.current() {
                let links = self.neighbors(id);
                match k {
                    Key::Esc => {
                        self.details = false;
                        self.trail.clear();
                    }
                    Key::Left | Key::Backspace => {
                        if let Some(to) = self.trail.pop() {
                            self.follow(to, false);
                        }
                    }
                    Key::Right => {
                        if let Some(&j) = links.get(self.related) {
                            self.follow(j, true);
                        }
                    }
                    Key::Enter if !self.mesh => {
                        self.draft = true;
                        self.details = false;
                        self.trail.clear();
                    }
                    _ => self.related = move_by(self.related, k, links.len(), rows),
                }
            }
            return;
        }
        match k {
            Key::Esc => self.clear(),
            Key::Enter | Key::Char('i') => {
                self.details = self.current().is_some();
                self.related = 0;
            }
            Key::Tab | Key::BackTab => self.list = !self.list,
            Key::Char('/') => self.typing = true,
            Key::Char('!') => {
                self.missing = !self.missing;
                self.filter();
            }
            Key::Char(' ') => {
                self.origin = if self.origin.is_some() {
                    None
                } else {
                    self.current()
                };
                self.query.clear();
                self.missing = false;
                self.filter();
            }
            Key::Char('r' | 'R') => self.clear(),
            Key::Left | Key::Right => {
                if let Some(id) = self.current() {
                    for step in 1..=4 {
                        let layer =
                            (self.layer(id) + if k == Key::Left { 4 - step } else { step }) % 4;
                        if let Some(pos) = self.visible.iter().position(|&v| self.layer(v) == layer)
                        {
                            self.select(pos);
                            break;
                        }
                    }
                }
            }
            _ => self.select(move_by(self.cursor, k, self.visible.len(), rows)),
        }
    }
}
fn move_by(i: usize, k: Key, count: usize, rows: usize) -> usize {
    if count == 0 {
        return 0;
    }
    match k {
        Key::Up | Key::BackTab => (i + count - 1) % count,
        Key::Down | Key::Tab => (i + 1) % count,
        Key::Home => 0,
        Key::End => count - 1,
        Key::PageDown => (i + rows).min(count - 1),
        Key::PageUp => i.saturating_sub(rows),
        _ => i,
    }
}

struct App {
    page: Page,
    index: usize,
    stack: Vec<(Page, usize)>,
    graph: Graph,
    options: [bool; 3],
    help: bool,
    hits: Vec<(Rect, Target)>,
    rows: usize,
    colors: palette::Mode,
    running_since: Option<Instant>,
    elapsed: Duration,
}
impl App {
    fn new() -> Self {
        Self {
            page: Page::Home,
            index: 0,
            stack: vec![],
            graph: Graph::new(false),
            options: [false, true, true],
            help: false,
            hits: vec![],
            rows: 10,
            colors: palette::Mode::detect(),
            running_since: Some(Instant::now()),
            elapsed: Duration::ZERO,
        }
    }
    fn animation_time(&self) -> Duration {
        self.elapsed
            + self
                .running_since
                .map_or(Duration::ZERO, |start| start.elapsed())
    }

    fn open(&mut self, page: Page) {
        self.stack.push((self.page, self.index));
        self.page = page;
        self.index = 0;
    }
    fn show_map(&mut self, mesh: bool) {
        self.graph = Graph::new(mesh);
        self.open(Page::Graph);
    }
    fn back(&mut self) -> bool {
        if let Some((page, index)) = self.stack.pop() {
            self.page = page;
            self.index = index;
            true
        } else {
            false
        }
    }
    fn activate(&mut self) -> bool {
        match (self.page, self.index) {
            (Page::Home, 0) => self.open(Page::Networks),
            (Page::Home, 1) => self.open(Page::Extensions),
            (Page::Home, 2) => self.show_map(false),
            (Page::Home, 3) | (Page::Networks, 2) | (Page::Extensions, 1) => {
                self.open(Page::Options)
            }
            (Page::Networks, 0 | 1) => self.show_map(true),
            (Page::Extensions, 3) => self.show_map(false),
            (Page::Extensions, 0) => self.open(Page::Networks),
            (Page::Extensions, _) | (Page::Controls, 3 | 4) => self.help = true,
            (Page::Options, i @ 0..=2) => self.options[i] = !self.options[i],
            (Page::Controls, action @ 0..=2) => {
                self.back();
                let g = &mut self.graph;
                g.details = false;
                g.trail.clear();
                g.clear();
                match action {
                    0 => g.draft = true,
                    1 => {
                        g.missing = true;
                        g.filter();
                    }
                    _ => {
                        g.details = true;
                        g.related = 0;
                    }
                }
            }
            _ => return self.back(),
        }
        true
    }
    fn key(&mut self, k: Key) -> bool {
        if !(self.page == Page::Graph && self.graph.typing) {
            match k {
                Key::Char('c' | 'C') => {
                    self.colors = self.colors.next();
                    return true;
                }
                Key::Char('m' | 'M') => {
                    if let Some(start) = self.running_since.take() {
                        self.elapsed += start.elapsed();
                    } else {
                        self.running_since = Some(Instant::now());
                    }
                    return true;
                }
                _ => {}
            }
        }
        if self.help {
            if matches!(k, Key::Esc | Key::Enter | Key::F(1) | Key::Char('?')) {
                self.help = false;
            }
            return true;
        }
        if self.page == Page::Graph && self.graph.typing {
            self.graph.navigate(k, self.rows);
            return true;
        }
        if matches!(k, Key::Char('?') | Key::F(1)) {
            self.help = true;
            return true;
        }
        if self.page == Page::Graph {
            if k == Key::Esc && !self.graph.filtered() && !self.graph.details {
                return self.back();
            }
            if k == Key::F(2) {
                if self.graph.mesh {
                    self.help = true;
                } else {
                    self.open(Page::Controls);
                }
            } else if k == Key::Enter && self.graph.details && self.graph.draft {
                self.open(Page::Controls);
            } else {
                self.graph.navigate(k, self.rows);
            }
            return true;
        }
        match k {
            Key::Esc => return self.back(),
            Key::F(2) if self.page == Page::Controls => return self.back(),
            Key::Char(c @ '1'..='5') if self.page == Page::Home => {
                self.index = c as usize - '1' as usize
            }
            Key::Enter => return self.activate(),
            _ => self.index = move_by(self.index, k, self.page.menu().2.len(), self.rows),
        }
        true
    }
    fn mouse(&mut self, m: event::MouseEvent) -> bool {
        if !self.options[1] {
            return true;
        }
        let click = match m.kind {
            Mouse::ScrollDown => return self.key(Key::Down),
            Mouse::ScrollUp => return self.key(Key::Up),
            Mouse::Down(MouseButton::Left) => true,
            Mouse::Moved => false,
            _ => return true,
        };
        let Some((_, target)) = self
            .hits
            .iter()
            .rev()
            .find(|(r, _)| r.contains((m.column, m.row).into()))
            .copied()
        else {
            return true;
        };
        match target {
            Target::Row(i) => {
                self.index = i;
                if click {
                    return self.activate();
                }
            }
            Target::Layer(i) => {
                if click {
                    self.graph.follow(i, false);
                }
            }
            Target::Node(i) => {
                if let Some(pos) = self.graph.visible.iter().position(|&x| x == i) {
                    self.graph.select(pos);
                    if click {
                        self.graph.typing = false;
                        return self.key(Key::Enter);
                    }
                }
            }
            Target::Link(i) => {
                self.graph.related = i;
                if click {
                    return self.key(Key::Right);
                }
            }
            Target::Key(k) if click => return self.key(k),
            _ => {}
        }
        true
    }
}

struct MouseGuard;
impl Drop for MouseGuard {
    fn drop(&mut self) {
        let _ = execute!(io::stdout(), DisableMouseCapture);
    }
}

fn run(mut app: App) -> io::Result<()> {
    // A visual preview must render its palette even when launched from
    // an IDE with NO_COLOR set. --color=never is an explicit opt-out.
    crossterm::style::force_color_output(true);
    let mut term = ratatui::try_init()?;
    let result = (|| {
        let _guard = MouseGuard;
        execute!(io::stdout(), EnableMouseCapture)?;
        let mut tick = Instant::now();
        loop {
            let size = term
                .draw(|frame| ui::render(&mut app, frame.buffer_mut()))?
                .area;
            let animating = app.running_since.is_some()
                && !app.help
                && size.height >= 16
                && ((app.page == Page::Home && size.width >= 65)
                    || (app.page == Page::Graph
                        && !app.graph.list
                        && !app.graph.details
                        && (size.width >= 63 && app.graph.current().is_some())));
            if animating {
                // Poll until the next frame, never sleep through a key or click.
                let now = Instant::now();
                if tick <= now {
                    tick = now + Duration::from_millis(100);
                }
                if !event::poll(tick.saturating_duration_since(now))? {
                    continue;
                }
            }
            let stay = match event::read()? {
                Event::Key(k) if k.kind != KeyEventKind::Release => {
                    if k.modifiers.contains(KeyModifiers::CONTROL) && k.code == Key::Char('c') {
                        false
                    } else {
                        app.key(k.code)
                    }
                }
                Event::Mouse(m) => app.mouse(m),
                _ => true,
            };
            if !stay {
                return Ok(());
            }
        }
    })();
    result.and(ratatui::try_restore())
}
fn main() -> io::Result<()> {
    let mut app = App::new();
    let mut initial = None;
    for arg in std::env::args().skip(1) {
        match arg.as_str() {
            "--plan" => initial = Some(false),
            "--mesh" => initial = Some(true),
            "--still" => app.running_since = None,
            "--color=rgb" => app.colors = palette::Mode::Rgb,
            "--color=256" => app.colors = palette::Mode::Indexed,
            "--color=16" => app.colors = palette::Mode::Ansi,
            "--color=never" => app.colors = palette::Mode::Plain,
            "-h" | "--help" => {
                println!(
                    "celestia-ratatui [--plan | --mesh] [--still] [--color=rgb|256|16|never]\nOffline demo. C switches colors, M switches motion, Esc goes back, Ctrl+C quits."
                );
                return Ok(());
            }
            _ => return Err(io::Error::other("Unknown option. See --help.")),
        }
    }
    if let Some(mesh) = initial {
        app.index = if mesh { 0 } else { 2 };
        app.show_map(mesh)
    }
    if !io::stdin().is_terminal() || !io::stdout().is_terminal() {
        return Err(io::Error::other("Open this demo in a terminal."));
    }
    run(app)
}
