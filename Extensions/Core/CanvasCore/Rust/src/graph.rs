struct Node<'a> {
    id: &'a str,
    name: &'a str,
    layer: &'a str,
    kind: &'a str,
    host: &'a str,
    state: &'a str,
    detail: &'a str,
    links: Vec<&'a str>,
    action: &'a str,
}
impl Node<'_> {
    fn attention(&self) -> bool {
        matches!(
            self.state.to_ascii_lowercase().as_str(),
            "missing" | "offline" | "warning" | "unhealthy" | "degraded" | "error" | "failed"
        )
    }
    fn adjacent(&self, n: &Node) -> bool {
        self.links.contains(&n.id) || n.links.contains(&self.id)
    }
}

struct Graph<'a> {
    nodes: Vec<Node<'a>>,
    layers: [&'a str; 4],
    mesh: bool,
    list: bool,
    title: &'a str,
    subtitle: &'a str,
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
impl<'a> Graph<'a> {
    fn new(model: &'a Value) -> Self {
        let mesh = model["mesh"].as_bool().unwrap_or(false);
        let mut nodes: Vec<_> = model["nodes"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|n| Node {
                id: string(n, "id"),
                name: string(n, "name"),
                layer: string(n, "layer"),
                kind: string(n, "kind"),
                host: string(n, "host"),
                state: string(n, "state"),
                detail: string(n, "detail"),
                action: string(n, "action"),
                links: n["links"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(Value::as_str)
                    .collect(),
            })
            .collect();
        let layers = if mesh {
            ["Internal", "First party", "Second party", "Third party"]
        } else {
            ["Data", "Control", "Services", "Edge"]
        };
        nodes.sort_by_key(|n| layers.iter().position(|&s| s == n.layer).unwrap_or(3));
        let cursor = nodes
            .iter()
            .position(|n| n.id == string(model, "selected"))
            .unwrap_or(0);
        Self {
            title: string(model, "title"),
            subtitle: string(model, "subtitle"),
            mesh,
            layers,
            visible: (0..nodes.len()).collect(),
            nodes,
            list: model["list"].as_bool().unwrap_or_default(),
            cursor,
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
            .unwrap_or(3)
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
                (!self.missing || n.attention())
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
