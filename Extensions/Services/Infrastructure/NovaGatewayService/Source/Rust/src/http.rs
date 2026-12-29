use crate::{env, Fault, Reply, Req, Result};
use http_body_util::{BodyExt, Full, Limited};
use hyper::{body::Bytes, header, Uri};
use hyper_rustls::{HttpsConnector, HttpsConnectorBuilder};
use hyper_util::{
    client::legacy::{connect::HttpConnector, Client},
    rt::{TokioExecutor, TokioTimer},
};
use std::{fs::File, io::BufReader, time::Duration};
use tokio_rustls::rustls::{ClientConfig, RootCertStore};

pub type Http = Client<HttpsConnector<HttpConnector>, Full<Bytes>>;
fn unavailable() -> Fault {
    Fault::new(
        503,
        "upstream_unavailable",
        "The approved service did not return a valid response.",
    )
}

pub(super) fn tls_config(ca: &str) -> Result<ClientConfig> {
    let mut roots = RootCertStore::empty();
    let system = env("SSL_CERT_FILE");
    let path = if !ca.is_empty() {
        ca
    } else if !system.is_empty() {
        &system
    } else {
        "/etc/ssl/certs/ca-certificates.crt"
    };
    let mut input = BufReader::new(File::open(path).map_err(|_| unavailable())?);
    let list = rustls_pemfile::certs(&mut input)
        .collect::<std::result::Result<Vec<_>, _>>()
        .map_err(|_| unavailable())?;
    if roots.add_parsable_certificates(list).0 == 0 {
        return Err(unavailable());
    }
    let tls = ClientConfig::builder_with_provider(std::sync::Arc::new(
        tokio_rustls::rustls::crypto::ring::default_provider(),
    ))
    .with_protocol_versions(&[&tokio_rustls::rustls::version::TLS13])
    .map_err(|_| unavailable())?
    .with_root_certificates(roots)
    .with_no_client_auth();
    Ok(tls)
}
pub fn client(ca: &str, internal: bool) -> Result<Http> {
    let builder = HttpsConnectorBuilder::new().with_tls_config(tls_config(ca)?);
    let connector = if internal {
        builder.https_or_http()
    } else {
        builder.https_only()
    };
    let mut tcp = HttpConnector::new();
    tcp.set_nodelay(true);
    tcp.set_connect_timeout(Some(Duration::from_secs(2)));
    tcp.enforce_http(false);
    Ok(Client::builder(TokioExecutor::new())
        .retry_canceled_requests(false)
        .pool_timer(TokioTimer::new())
        .pool_idle_timeout(Duration::from_secs(3))
        .pool_max_idle_per_host(32)
        .http1_max_headers(96)
        .http1_max_buf_size(32768)
        .build(connector.enable_http1().wrap_connector(tcp)))
}

pub fn origin_ok(url: &str) -> bool {
    let Some(authority) = url.strip_prefix("https://") else {
        return false;
    };
    if authority.len() > 300 || authority.contains(['@', '/', '?', '#', '\\']) {
        return false;
    }
    let Ok(a) = authority.parse::<hyper::http::uri::Authority>() else {
        return false;
    };
    let host = a.host();
    let port = &authority[host.len()..];
    if !port.is_empty() && (!port.starts_with(':') || a.port_u16().is_none_or(|p| p == 0)) {
        return false;
    }
    if host.starts_with('[') {
        return host
            .strip_prefix('[')
            .and_then(|h| h.strip_suffix(']'))
            .is_some_and(|h| h.parse::<std::net::Ipv6Addr>().is_ok());
    }
    host.len() <= 253
        && host.split('.').all(|label| {
            !label.is_empty()
                && label.len() <= 63
                && !label.starts_with('-')
                && !label.ends_with('-')
                && label
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'-')
        })
}

pub async fn exchange(
    client: &Http,
    origin: &str,
    mut req: Req,
    timeout_ms: u64,
    max_bytes: usize,
) -> Result<Reply> {
    let target = req.uri().path_and_query().ok_or_else(unavailable)?.as_str();
    if req.uri().authority().is_some() || !target.starts_with('/') || target.starts_with("//") {
        return Err(unavailable());
    }
    *req.uri_mut() = format!("{origin}{target}")
        .parse::<Uri>()
        .map_err(|_| unavailable())?;
    for name in [
        header::HOST,
        header::TRANSFER_ENCODING,
        header::CONTENT_LENGTH,
        header::CONNECTION,
        header::UPGRADE,
        header::PROXY_AUTHORIZATION,
    ] {
        req.headers_mut().remove(name);
    }
    tokio::time::timeout(Duration::from_millis(timeout_ms), async {
        let res = client
            .request(req.map(|data| Full::new(Bytes::from(data))))
            .await
            .map_err(|_| unavailable())?;
        let (parts, stream) = res.into_parts();
        let body = Limited::new(stream, max_bytes)
            .collect()
            .await
            .map_err(|_| unavailable())?;
        if body.trailers().is_some() {
            return Err(unavailable());
        }
        Ok(Reply::from_parts(parts, body.to_bytes().to_vec()))
    })
    .await
    .map_err(|_| unavailable())?
}

pub async fn send(
    app: &crate::App,
    origin: &str,
    req: Req,
    timeout_ms: u64,
    max_bytes: usize,
) -> Result<Reply> {
    exchange(&app.client, origin, req, timeout_ms, max_bytes).await
}
pub async fn send_with_ca(
    app: &crate::App,
    origin: &str,
    req: Req,
    timeout_ms: u64,
    max_bytes: usize,
    ca_file: &str,
) -> Result<Reply> {
    if ca_file.is_empty() {
        return send(app, origin, req, timeout_ms, max_bytes).await;
    }
    let key = ca_file.to_owned();
    let cached = app
        .pinned
        .lock()
        .map_err(|_| unavailable())?
        .get(&key)
        .cloned();
    let pinned = if let Some(c) = cached {
        c
    } else {
        let path = key.clone();
        let c = tokio::task::spawn_blocking(move || client(&path, false))
            .await
            .map_err(|_| unavailable())??;
        let mut map = app.pinned.lock().map_err(|_| unavailable())?;
        if map.len() >= 128 {
            return Err(unavailable());
        }
        map.insert(key, c.clone());
        c
    };
    exchange(&pinned, origin, req, timeout_ms, max_bytes).await
}
