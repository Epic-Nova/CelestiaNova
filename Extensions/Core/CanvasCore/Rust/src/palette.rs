//! Terminal palette negotiation and conversion. RGB is always the design space.
use ratatui::{buffer::Buffer, style::Color};

pub const INK: Color = Color::Rgb(10, 11, 25);
pub const SURFACE: Color = Color::Rgb(20, 20, 43);
pub const RAISED: Color = Color::Rgb(39, 36, 68);
pub const RULE: Color = Color::Rgb(79, 74, 126);
pub const ICE: Color = Color::Rgb(249, 246, 255);
pub const MUTED: Color = Color::Rgb(181, 178, 210);
pub const ACCENT: Color = Color::Rgb(204, 169, 255);
pub const BRAND: Color = Color::Rgb(176, 113, 255);
pub const FOCUS: Color = Color::Rgb(102, 237, 255);
pub const NOTICE: Color = Color::Rgb(255, 197, 106);
pub const GOOD: Color = Color::Rgb(83, 242, 183);
pub const ROSE: Color = Color::Rgb(255, 121, 177);
pub const LAYERS: [Color; 4] = [FOCUS, Color::Rgb(178, 143, 255), ROSE, NOTICE];

pub fn mix(a: Color, b: Color, t: f64) -> Color {
    let (Color::Rgb(r, g, b), Color::Rgb(x, y, z)) = (a, b) else {
        return a;
    };
    let part = |a: u8, b: u8| (a as f64 + (b as f64 - a as f64) * t.clamp(0., 1.)) as u8;
    Color::Rgb(part(r, x), part(g, y), part(b, z))
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Mode {
    Rgb,
    Indexed,
    Ansi,
    Plain,
}

impl Mode {
    pub fn detect() -> Self {
        let env = |name| std::env::var(name).unwrap_or_default();
        if env("TERM_PROGRAM") == "Apple_Terminal" {
            Self::Indexed
        } else if matches!(env("COLORTERM").as_str(), "truecolor" | "24bit")
            || env("TERM").ends_with("-direct")
        {
            Self::Rgb
        } else if env("TERM").contains("256color") {
            Self::Indexed
        } else {
            Self::Ansi
        }
    }
    pub fn next(self) -> Self {
        match self {
            Self::Rgb => Self::Indexed,
            Self::Indexed => Self::Ansi,
            Self::Ansi | Self::Plain => Self::Rgb,
        }
    }
    pub fn label(self) -> &'static str {
        match self {
            Self::Rgb => "RGB",
            Self::Indexed => "256",
            Self::Ansi => "16",
            Self::Plain => "Off",
        }
    }
    pub fn apply(self, buf: &mut Buffer) {
        if self == Self::Rgb {
            return;
        }
        for cell in &mut buf.content {
            cell.fg = self.convert(cell.fg);
            cell.bg = self.convert(cell.bg);
        }
    }
    fn convert(self, c: Color) -> Color {
        let Color::Rgb(r, g, b) = c else { return c };
        match self {
            Self::Rgb => c,
            Self::Plain => Color::Reset,
            Self::Indexed => {
                // Compare the nearest xterm cube color with the grayscale ramp.
                let cube = |v: u8| match v {
                    0..=47 => 0,
                    48..=114 => 1,
                    115..=154 => 2,
                    155..=194 => 3,
                    195..=234 => 4,
                    _ => 5,
                };
                let (i, j, k) = (cube(r), cube(g), cube(b));
                let lift = |n: u8| if n == 0 { 0 } else { 55 + 40 * n as i32 };
                let err = |v: u8, u: i32| (v as i32 - u).pow(2);
                let grey = ((r as i32 + g as i32 + b as i32 - 9) / 30).clamp(0, 23);
                let v = grey * 10 + 8;
                if err(r, v) + err(g, v) + err(b, v)
                    < err(r, lift(i)) + err(g, lift(j)) + err(b, lift(k))
                {
                    Color::Indexed(232 + grey as u8)
                } else {
                    Color::Indexed(16 + 36 * i + 6 * j + k)
                }
            }
            Self::Ansi => {
                // Preserve role and contrast even when a terminal remaps its 16 colors.
                match c {
                    INK | SURFACE => Color::Black,
                    RAISED => Color::Blue,
                    RULE => Color::DarkGray,
                    ICE => Color::White,
                    MUTED => Color::Gray,
                    FOCUS => Color::LightCyan,
                    NOTICE => Color::LightYellow,
                    GOOD => Color::LightGreen,
                    ROSE => Color::LightRed,
                    ACCENT | BRAND => Color::LightMagenta,
                    _ if r.max(g).max(b) < 65 => Color::Black,
                    _ if r.min(g).min(b) > 178 => Color::White,
                    _ if r > g && r > b => {
                        if g > b {
                            Color::Yellow
                        } else {
                            Color::LightRed
                        }
                    }
                    _ if g > r && g > 125 => Color::LightCyan,
                    _ if r > 100 => Color::LightMagenta,
                    _ if r > 60 && r > g => Color::Magenta,
                    _ if b > 145 => Color::LightBlue,
                    _ => Color::Blue,
                }
            }
        }
    }
}
