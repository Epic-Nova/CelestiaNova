use super::*;
use ratatui::buffer::Buffer;

fn draw(a: &mut App, w: u16, h: u16, indexed: bool) -> String {
    let mut buffer = Buffer::empty(Rect::new(0, 0, w, h));
    a.colors = if indexed {
        palette::Mode::Indexed
    } else {
        palette::Mode::Rgb
    };
    ui::render(a, &mut buffer);
    buffer
        .content
        .chunks(w as usize)
        .map(|line| line.iter().map(|c| c.symbol()).collect::<String>())
        .collect::<Vec<_>>()
        .join("\n")
}

fn press(a: &mut App, keys: &[Key]) {
    for k in keys {
        assert!(a.key(*k));
    }
}

fn current(a: &App) -> Text {
    a.graph.nodes[a.graph.current().unwrap()].id
}

#[test]
fn menu_and_pointer() {
    let mut a = App::new();
    let home = draw(&mut a, 104, 28, false);
    assert!(home.contains("Local workspace"));
    assert!(home.contains("12 extensions   ·   2 networks"));
    let pos = a
        .hits
        .iter()
        .find(|(_, t)| matches!(t, Target::Row(2)))
        .unwrap()
        .0;
    for kind in [Mouse::Moved, Mouse::Down(MouseButton::Left)] {
        assert!(a.mouse(event::MouseEvent {
            kind,
            column: pos.x + 1,
            row: pos.y,
            modifiers: KeyModifiers::NONE
        }));
        if kind == Mouse::Moved {
            assert_eq!(a.page, Page::Home);
            assert_eq!(a.index, 2);
        }
    }
    assert_eq!(current(&a), "mariadb");
    press(&mut a, &[Key::Esc, Key::Char('4'), Key::Enter, Key::Enter]);
    assert!(a.options[0]);
    press(&mut a, &[Key::Esc, Key::Char('1'), Key::Enter, Key::Enter]);
    assert!(a.graph.mesh);
    press(&mut a, &[Key::Esc, Key::Esc]);
    assert!(!a.key(Key::Esc));
}

#[test]
fn follow_dependencies_and_back() {
    let mut a = App::new();
    press(
        &mut a,
        &[Key::Char('3'), Key::Enter, Key::Right, Key::Down, Key::Down],
    );
    assert_eq!(current(&a), "auth-api");
    let plan = draw(&mut a, 112, 31, false);
    for label in ["Data 4", "Control 5", "Services 6", "Edge 7"] {
        assert!(plan.contains(label));
    }
    press(&mut a, &[Key::Char(' '), Key::Tab]);
    assert!(draw(&mut a, 112, 31, false).contains("11 results"));
    press(&mut a, &[Key::Enter]);
    assert!(draw(&mut a, 112, 31, false).contains("Related  1/10"));
    press(&mut a, &[Key::Right]);
    assert_eq!(current(&a), "mariadb");
    press(&mut a, &[Key::Left, Key::Esc, Key::Esc]);
    assert_eq!(current(&a), "auth-api");
    assert_eq!(a.graph.visible.len(), 22);
}

#[test]
fn empty_search_and_controls() {
    let mut a = App::new();
    a.show_map(false);
    for c in "/portfolio".chars() {
        a.key(Key::Char(c));
    }
    assert_eq!(a.graph.visible.len(), 2);
    press(&mut a, &[Key::Char('z'), Key::Enter, Key::Down, Key::Enter]);
    assert!(!a.graph.details);
    assert!(draw(&mut a, 80, 24, false).contains("0 results"));
    press(
        &mut a,
        &[Key::Esc, Key::Enter, Key::F(2), Key::Down, Key::Enter],
    );
    assert!(!a.graph.details);
    assert_eq!(a.graph.visible.len(), 4);
    press(&mut a, &[Key::Esc, Key::Enter, Key::Enter]);
    assert!(a.graph.draft);
    assert!(draw(&mut a, 80, 24, false).contains("In-memory demo"));
}

#[test]
fn snapshots_reference_real_nodes() {
    for nodes in [MESH, PLAN] {
        for n in nodes {
            assert_eq!(nodes.iter().filter(|j| j.id == n.id).count(), 1);
            for &id in n.links {
                assert!(nodes.iter().any(|j| j.id == id), "{} → {id}", n.name);
            }
        }
    }
}

#[test]
fn layouts_cover_small_terminals_and_both_palettes() {
    let mut a = App::new();
    for (w, h) in [
        (1, 1),
        (39, 15),
        (40, 16),
        (52, 17),
        (58, 20),
        (63, 16),
        (74, 22),
        (80, 24),
        (104, 28),
        (112, 31),
        (132, 38),
    ] {
        for indexed in [true, false] {
            for page in [
                Page::Home,
                Page::Extensions,
                Page::Networks,
                Page::Options,
                Page::Controls,
            ] {
                a.page = page;
                a.index = page.menu().2.len() - 1;
                for help in [false, true] {
                    a.help = help;
                    draw(&mut a, w, h, indexed);
                }
            }
            a.help = false;
            for mesh in [false, true] {
                a.show_map(mesh);
                for key in [
                    Key::End,
                    Key::Tab,
                    Key::Enter,
                    Key::Esc,
                    Key::Char('!'),
                    Key::Tab,
                ] {
                    a.key(key);
                    draw(&mut a, w, h, indexed);
                }
            }
        }
    }
}

#[test]
fn the_planet_survives_palette_switching_and_pause() {
    use palette::Mode;
    use ratatui::style::Color;
    use std::collections::HashSet;
    let mut a = App::new();
    a.elapsed = Duration::from_secs(3);
    press(&mut a, &[Key::Char('m')]);
    let paused = a.animation_time();
    assert!(paused >= Duration::from_secs(3));
    a.colors = Mode::Plain;
    for (mode, minimum) in [
        (Mode::Plain, 1),
        (Mode::Rgb, 100),
        (Mode::Indexed, 25),
        (Mode::Ansi, 7),
    ] {
        assert_eq!(a.colors, mode);
        let mut buf = Buffer::empty(Rect::new(0, 0, 104, 28));
        ui::render(&mut a, &mut buf);
        let colors: HashSet<_> = buf
            .content
            .iter()
            .flat_map(|cell| [cell.fg, cell.bg])
            .collect();
        assert!(colors.len() >= minimum);
        for c in colors {
            match mode {
                Mode::Plain => assert_eq!(c, Color::Reset),
                Mode::Rgb => assert!(matches!(c, Color::Rgb(..))),
                Mode::Indexed => assert!(matches!(c, Color::Indexed(..))),
                Mode::Ansi => assert!(!matches!(c, Color::Rgb(..) | Color::Indexed(..))),
            }
        }
        press(&mut a, &[Key::Char('C')]);
    }
    assert_eq!(paused, a.animation_time());
    press(&mut a, &[Key::Char('M')]);
    assert!(a.running_since.is_some());
    assert!(a.animation_time() >= paused);
}

#[test]
fn color_and_motion_shortcuts_do_not_steal_search_input() {
    let mut a = App::new();
    let mode = a.colors;
    a.show_map(false);
    press(&mut a, &[Key::Char('/'), Key::Char('c'), Key::Char('m')]);
    assert_eq!(a.graph.query, "cm");
    assert_eq!(a.colors, mode);
    assert!(a.running_since.is_some());
}
