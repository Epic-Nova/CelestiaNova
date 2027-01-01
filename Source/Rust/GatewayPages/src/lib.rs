//! Shared fallback for the Rust edge and gateway. Never embed request paths,
//! query strings, identity information, raw exception text or forwarded headers.
use base64::prelude::{Engine, BASE64_STANDARD};
use hyper::{header, HeaderMap, Method, Response, Uri};
use std::collections::BTreeMap;
use std::net::IpAddr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{LazyLock, Mutex};
use std::time::{Instant, SystemTime};

// All assets are compiled into the module. An outage at the CDN, the
// application or Novaverse must not break the status page itself.
static BRAND: LazyLock<String> = LazyLock::new(|| {
    format!(
        r#"/* {} */
@font-face {{font-family:"Barlow Condensed";font-weight:700;src:url(data:font/woff2;base64,{}) format("woff2")}}
@font-face {{font-family:"Plus Jakarta Sans";font-weight:500;src:url(data:font/woff2;base64,{}) format("woff2")}}
:root {{--logo:url(data:image/png;base64,{});}}"#,
        include_str!("assets/OFL.txt"),
        BASE64_STANDARD.encode(include_bytes!("assets/barlow-condensed.woff2")),
        BASE64_STANDARD.encode(include_bytes!("assets/plus-jakarta-sans.woff2")),
        BASE64_STANDARD.encode(include_bytes!("assets/epic-nova-nav.png"))
    )
});

const HTML_CSP: &str = "default-src 'none'; style-src 'unsafe-inline'; font-src data:; img-src data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'";

static NEXT: AtomicU64 = AtomicU64::new(1);
const INVALID: &str = "Invalid public VPN landing page configuration";
pub const DASHBOARD: &str = "dashboard.network.epicnova.net";
const CONTACT: &str = "owner-contact";

#[derive(Default)]
pub struct Portals {
    links: BTreeMap<String, String>,
    dashboard: Mutex<Window>,
}

// For direct Rust listeners, keep a separate ceiling on the 51 KiB response.
// The global count bounds the peer table to at most 30 entries per listener.
#[derive(Default)]
struct Window {
    start: Option<Instant>,
    peers: BTreeMap<IpAddr, u8>,
    count: u8,
}

impl Window {
    fn admit(&mut self, now: Instant, peer: IpAddr) -> bool {
        if self
            .start
            .is_none_or(|start| now.duration_since(start).as_secs() >= 1)
        {
            self.start = Some(now);
            self.peers.clear();
            self.count = 0;
        }
        if self.count >= 30 {
            return false;
        }
        let hits = self.peers.entry(peer.to_canonical()).or_default();
        if *hits >= 3 {
            return false;
        }
        *hits += 1;
        self.count += 1;
        true
    }
}

fn domain(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 253
        && value.split('.').all(|label| {
            !label.is_empty()
                && label.len() <= 63
                && !label.starts_with('-')
                && !label.ends_with('-')
                && label
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        })
}

impl Portals {
    pub fn parse(raw: &str) -> Result<Self, &'static str> {
        if raw.is_empty() {
            return Ok(Self::default());
        }
        if raw.len() > 16384 {
            return Err(INVALID);
        }
        let map: BTreeMap<String, String> = serde_json::from_str(raw).map_err(|_| INVALID)?;
        if map.len() > 64 {
            return Err(INVALID);
        }
        for (host, link) in &map {
            if host == DASHBOARD {
                if link != CONTACT {
                    return Err(INVALID);
                }
                continue;
            }
            let uri = link.parse::<Uri>().map_err(|_| INVALID)?;
            let target = uri.host().ok_or(INVALID)?;
            if !domain(host)
                || !domain(target)
                || target == host
                || !target.contains('.')
                || !uri.path().starts_with('/')
                || uri.path().contains("//")
                || !uri
                    .path()
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"/_-".contains(&b))
                || link != &format!("https://{target}{}", uri.path())
            {
                return Err(INVALID);
            }
        }
        Ok(Self {
            links: map,
            dashboard: Mutex::default(),
        })
    }
    pub fn admit_dashboard(&self, host: &str, peer: IpAddr) -> bool {
        host != DASHBOARD
            || self.link(host).is_none()
            || self
                .dashboard
                .lock()
                .is_ok_and(|mut window| window.admit(Instant::now(), peer))
    }
    pub fn link(&self, host: &str) -> Option<&str> {
        self.links.get(host).map(String::as_str)
    }
    pub fn hosts(&self) -> impl Iterator<Item = &str> {
        self.links.keys().map(String::as_str)
    }
}

pub fn authority(headers: &HeaderMap) -> Option<String> {
    let host = headers.get(header::HOST)?.to_str().ok()?;
    let authority = host.parse::<hyper::http::uri::Authority>().ok()?;
    if authority.as_str().contains('@') {
        return None;
    }
    let host = authority.host().trim_end_matches('.').to_ascii_lowercase();
    domain(&host).then_some(host)
}

pub fn browser(method: &Method, headers: &HeaderMap) -> bool {
    matches!(*method, Method::GET | Method::HEAD)
        && headers
            .get_all(header::ACCEPT)
            .iter()
            .filter_map(|v| v.to_str().ok())
            .flat_map(|v| v.split(','))
            .any(|media| {
                let mut fields = media.split(';');
                fields
                    .next()
                    .is_some_and(|v| v.trim().eq_ignore_ascii_case("text/html"))
                    && fields.all(|s| {
                        s.trim()
                            .strip_prefix("q=")
                            .is_none_or(|v| v.parse::<f32>().is_ok_and(|q| q > 0.0 && q <= 1.0))
                    })
            })
}

// httpdate provides the UTC calendar conversion in fixed IMF-fixdate format.
fn timestamp(now: SystemTime) -> String {
    let date = httpdate::fmt_http_date(now);
    let mut parts = date.split_ascii_whitespace();
    let (Some(day), Some(month), Some(year), Some(time)) =
        (parts.nth(1), parts.next(), parts.next(), parts.next())
    else {
        return date;
    };
    let months = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ];
    match months.iter().position(|name| *name == month) {
        Some(i) => format!("{day}.{:02}.{year} {time} UTC", i + 1),
        None => date,
    }
}

/// Public landing hosts never forward requests. Private DNS supplies the
/// actual portal only to WireGuard peers. No client header unlocks access.
pub fn page(host: &str, portal: Option<&str>, html: bool) -> Response<Vec<u8>> {
    let contact = host == DASHBOARD && portal.is_some();
    let now = SystemTime::now();
    let id = format!(
        "{:x}-{:x}",
        now.duration_since(SystemTime::UNIX_EPOCH)
            .unwrap_or_default()
            .as_micros(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    );
    let (status, code, title, text, reason, dest) = if portal.is_some() {
        (
            403,
            "vpn_profile_required",
            "Für diesen Dienst brauchst du ein VPN-Profil",
            if contact {
                "Wende dich an die Person, die das Betriebsnetz von Epic Nova verwaltet. Sie kann dir ein persönliches VPN-Profil ausstellen. Importiere es in WireGuard, verbinde dich mit dem VPN und öffne das Dashboard erneut."
            } else {
                "Lade dein persönliches Profil im Portal herunter und importiere es in WireGuard. Verbinde dich dann mit dem VPN und öffne diese Seite erneut."
            },
            "VPN-Zugang erforderlich",
            "Privat",
        )
    } else {
        (
            503, "REF_GTW",
            "Dieser Dienst antwortet gerade nicht",
            "Deine Verbindung zum Gateway steht. Versuche in einem Moment erneut, den Dienst zu öffnen.",
            "Dienst nicht erreichbar", "Dienst",
        )
    };
    let mut res = Response::builder()
        .status(status)
        .header(header::CACHE_CONTROL, "private, no-store")
        .header(header::VARY, "Accept")
        .header("X-Request-ID", &id)
        .header("X-Nova-Error", code)
        .header("X-Content-Type-Options", "nosniff")
        .header("Referrer-Policy", "no-referrer")
        .header(
            "Content-Security-Policy",
            if html {
                HTML_CSP
            } else {
                "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            },
        );
    if status == 503 {
        res = res.header(header::RETRY_AFTER, "5");
    }
    if !html {
        return res
            .header(header::CONTENT_TYPE, "application/json; charset=utf-8")
            .body(
                serde_json::json!({"schema_version":1,"error":{"code":code,"request_id":id}})
                    .to_string()
                    .into_bytes(),
            )
            .unwrap();
    }
    let link = portal
        .filter(|_| !contact)
        .map(|url| {
            format!(
                r#"<a rel="noreferrer" href="{}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/></svg>VPN-Profil abrufen</a>"#,
                url.replace('&', "&amp;")
                    .replace('"', "&quot;")
                    .replace('<', "&lt;")
            )
        })
        .unwrap_or_else(|| {
            if contact {
                return String::new();
            }
            // The empty URL retries the same browser GET without reflecting the URI.
            r#"<a href=""><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 5v6h-6M20 11a8 8 0 1 0-2 6"/></svg>Erneut versuchen</a>"#.to_owned()
        });
    // The exported dashboard response is served verbatim on a separate public
    // socket. Never bake an export time or request identifier into that page.
    let details = if contact {
        String::new()
    } else {
        format!(
            "  <dt>Zeitpunkt</dt><dd>{}</dd>\n  <dt>Anfrage-ID</dt><dd>{id}</dd>",
            timestamp(now)
        )
    };
    let body = include_str!("page.html")
        .replace("%TITLE%", title)
        .replace("%MESSAGE%", text)
        .replace("%REASON%", reason)
        .replace("%STATUS%", &status.to_string())
        .replace("%ERROR%", code)
        .replace("%DEST%", dest)
        .replace("%HOST%", if domain(host) { host } else { "Gateway" })
        .replace("%DETAILS%", &details)
        .replace("%LINK%", &link)
        // Insert once at the end so substitutions never scan or copy base64.
        .replacen("%BRAND%", &BRAND, 1);
    res.header(header::CONTENT_TYPE, "text/html; charset=utf-8")
        .body(body.into_bytes())
        .unwrap()
}

/// Exact, self-contained HTML used at the stock Ubuntu owner ingress.
pub fn dashboard_notice() -> Vec<u8> {
    page(DASHBOARD, Some(CONTACT), true).into_body()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn dashboard_budget_is_bounded_and_resets() {
        let now = Instant::now();
        let mut budget = Window::default();
        let peer = IpAddr::from([127, 0, 0, 1]);
        for _ in 0..3 {
            assert!(budget.admit(now, peer));
        }
        assert!(!budget.admit(now, "::ffff:127.0.0.1".parse().unwrap()));
        for n in 2..29 {
            assert!(budget.admit(now, IpAddr::from([127, 0, 0, n])));
        }
        assert!(!budget.admit(now, IpAddr::from([127, 0, 0, 30])));
        assert_eq!(budget.peers.len(), 28);
        assert!(budget.admit(now + std::time::Duration::from_secs(1), peer));
        let portals =
            Portals::parse(r#"{"dashboard.network.epicnova.net":"owner-contact"}"#).unwrap();
        for _ in 0..5 {
            assert!(portals.admit_dashboard("mail.example", peer));
        }
        for _ in 0..3 {
            assert!(portals.admit_dashboard(DASHBOARD, peer));
        }
        assert!(!portals.admit_dashboard(DASHBOARD, peer));
    }

    #[test]
    fn public_dashboard_has_no_download_or_private_link() {
        let map = Portals::parse(r#"{"dashboard.network.epicnova.net":"owner-contact"}"#).unwrap();
        let response = page(DASHBOARD, map.link(DASHBOARD), true);
        assert_eq!(response.status(), 403);
        assert_eq!(response.body(), &dashboard_notice());
        let html = String::from_utf8(dashboard_notice()).unwrap();
        assert!(html.contains("Betriebsnetz") && html.contains("WireGuard"));
        assert!(!html.contains("href=") && !html.contains("Anfrage-ID"));
        assert!(html.len() < 64 * 1024);
        assert!(Portals::parse(
            r#"{"dashboard.network.epicnova.net":"https://portal.example/vpn"}"#
        )
        .is_err());
        assert!(Portals::parse(r#"{"mail.example":"owner-contact"}"#).is_err());
        assert_eq!(page(DASHBOARD, map.link(DASHBOARD), false).status(), 403);
    }

    #[test]
    fn novaverse_pages_are_self_contained() {
        assert_eq!(timestamp(SystemTime::UNIX_EPOCH), "01.01.1970 00:00:00 UTC");
        for target in [None, Some("https://portal.example/vpn")] {
            let response = page("service.example", target, true);
            let html = std::str::from_utf8(response.body()).unwrap();
            assert!(html.len() < 64 * 1024);
            assert_eq!(response.headers()["Content-Security-Policy"], HTML_CSP);
            assert!(html.contains(response.headers()["X-Nova-Error"].to_str().unwrap()));
            assert!(html.contains(response.headers()["X-Request-ID"].to_str().unwrap()));
            assert_eq!(html.matches("data:font/woff2;base64,").count(), 2);
            assert!(html.contains("data:image/png;base64,"));
            assert!(html.contains("prefers-reduced-motion"));
            assert!(!html.contains("<script"));
            assert!(!html.contains("%BRAND%"));
            assert_eq!(html.contains(r#"href="""#), target.is_none());
            let json = page("service.example", target, false);
            assert!(json.body().len() < 512);
            assert!(!json.headers()["Content-Security-Policy"]
                .to_str()
                .unwrap()
                .contains("data:"));
        }
    }

    #[test]
    fn only_fixed_https_profile_pages() {
        let map = Portals::parse(r#"{"mail.example":"https://portal.example/vpn/mail"}"#).unwrap();
        let reply = page("mail.example", map.link("mail.example"), true);
        assert_eq!(reply.status(), 403);
        assert!(String::from_utf8_lossy(reply.body()).contains("https://portal.example/vpn/mail"));
        for url in [
            "javascript:x",
            "https://user@portal.example/vpn",
            "https://portal.example/url?u=secret",
            "https://mail.example/vpn",
            "https://portal.example/../vpn",
        ] {
            assert!(Portals::parse(&serde_json::json!({"mail.example":url}).to_string()).is_err())
        }
        let reply = page("<img>", None, true);
        assert_eq!(reply.status(), 503);
        assert!(!String::from_utf8_lossy(reply.body()).contains("<img>"));
    }
}
