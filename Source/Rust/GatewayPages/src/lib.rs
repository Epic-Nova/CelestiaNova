//! Shared fallback for the Rust edge and gateway. Never embed request paths,
//! query strings, identity information, raw exception text or forwarded headers.
use hyper::{header, HeaderMap, Method, Response, Uri};
use std::collections::BTreeMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::SystemTime;

static NEXT: AtomicU64 = AtomicU64::new(1);
const INVALID: &str = "Invalid public VPN landing page configuration";

#[derive(Default)]
pub struct Portals(BTreeMap<String, String>);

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
        Ok(Self(map))
    }
    pub fn link(&self, host: &str) -> Option<&str> {
        self.0.get(host).map(String::as_str)
    }
    pub fn hosts(&self) -> impl Iterator<Item = &str> {
        self.0.keys().map(String::as_str)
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

/// Public landing hosts never forward requests. Private DNS supplies the
/// actual portal only to WireGuard peers. No client header unlocks access.
pub fn page(host: &str, portal: Option<&str>, html: bool) -> Response<Vec<u8>> {
    let now = SystemTime::now();
    let id = format!(
        "{:x}-{:x}",
        now.duration_since(SystemTime::UNIX_EPOCH)
            .unwrap_or_default()
            .as_micros(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    );
    let (status, code, title, text, reason, dest) = if portal.is_some() {
        (403,"vpn_profile_required","Für diesen Dienst brauchst du ein VPN-Profil","Du erreichst das öffentliche Gateway. Lade dein persönliches Profil im Portal herunter, importiere es in WireGuard und verbinde dich. Öffne diese Seite danach erneut.","VPN-Zugang erforderlich","Privat")
    } else {
        (503,"REF_GTW","Dieser Dienst antwortet gerade nicht","Die Verbindung zu unserem Gateway steht. Der Dienst dahinter ist zurzeit nicht erreichbar. Bitte versuche es in einem Moment erneut.","Dienst vorübergehend nicht verfügbar","Dienst")
    };
    let mut res=Response::builder().status(status)
        .header(header::CACHE_CONTROL,"private, no-store")
        .header(header::VARY,"Accept").header("X-Request-ID",&id)
        .header("X-Nova-Error",code)
        .header("X-Content-Type-Options","nosniff")
        .header("Referrer-Policy","no-referrer")
        .header("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'");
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
        .map(|url| {
            format!(
                r#"<a rel="noreferrer" href="{}">VPN-Profil im Portal herunterladen →</a>"#,
                url.replace('&', "&amp;")
                    .replace('"', "&quot;")
                    .replace('<', "&lt;")
            )
        })
        .unwrap_or_default();
    let body = include_str!("page.html")
        .replace("%TITLE%", title)
        .replace("%MESSAGE%", text)
        .replace("%REASON%", reason)
        .replace("%STATUS%", &status.to_string())
        .replace("%DEST%", dest)
        .replace("%HOST%", if domain(host) { host } else { "Gateway" })
        .replace("%TIME%", &httpdate::fmt_http_date(now))
        .replace("%ID%", &id)
        .replace("%LINK%", &link);
    res.header(header::CONTENT_TYPE, "text/html; charset=utf-8")
        .body(body.into_bytes())
        .unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;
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
