//! Native Rust gateway ingress. Application authorization and endpoint discovery
//! stay in the selected gateway. No client input supplies an upstream URL.
mod peer;
mod pool;
mod proxy;
mod regional;
mod verifier;
mod watch;

use celestia_sdk::{
    dependencies::{Dependencies, Extension},
    valve::Valve,
};
use http_body_util::Full;
use hyper::{body::Bytes, server::conn::http1, Uri};
use hyper_rustls::{HttpsConnector, HttpsConnectorBuilder};
use hyper_util::{
    client::legacy::{connect::HttpConnector, Client},
    rt::{TokioExecutor, TokioIo, TokioTimer},
};
use pool::Pool;
use serde::Deserialize;
use std::{
    collections::HashSet,
    io::Read,
    net::SocketAddr,
    path::Path,
    sync::{
        atomic::{AtomicBool, Ordering::*},
        Arc,
    },
    time::Duration,
};
use tokio::{
    sync::{oneshot, Semaphore},
    time::timeout,
};
use tokio_rustls::{
    rustls::{ClientConfig, RootCertStore, ServerConfig},
    TlsAcceptor,
};
type Http = Client<HttpsConnector<HttpConnector>, Full<Bytes>>;
const INVALID: &str = "Invalid gateway configuration";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    listen: SocketAddr,
    #[serde(default)]
    trusted_proxies: Vec<std::net::IpAddr>,
    hosts: Vec<String>,
    workers: usize,
    max_connections: usize,
    max_per_target: usize,
    timeout_ms: u64,
    ca: String,
    certificate: Option<String>,
    key: Option<String>,
    verifier: String,
    #[serde(default)]
    verifier_replicas: Vec<String>,
    verifier_timeout_ms: Option<u64>,
    verifier_token_file: String,
    groups: Vec<Group>,
    targets: Vec<Target>,
    regional: Option<regional::Policy>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Group {
    name: String,
    environment: String,
    deployment: String,
    shard: String,
    snapshot: String,
    hosts: Vec<String>,
    default: bool,
    #[serde(default, deserialize_with = "workload_cluster")]
    workload_cluster: Option<String>,
}

// Omission selects the single-owner file store. Reject an explicit null or
// malformed identifier rather than accidentally switching storage modes.
fn workload_cluster<'de, D: serde::Deserializer<'de>>(
    input: D,
) -> Result<Option<String>, D::Error> {
    let value = String::deserialize(input)?;
    if !(1..=63).contains(&value.len())
        || !value.bytes().enumerate().all(|(i, c)| {
            c.is_ascii_lowercase() || c.is_ascii_digit() || (i > 0 && b".-".contains(&c))
        })
    {
        return Err(serde::de::Error::custom("Invalid workload cluster"));
    }
    Ok(Some(value))
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Target {
    group: String,
    id: String,
    host_id: String,
    origin: String,
    primary: bool,
    region: Option<String>,
}

fn private_read(path: &str, limit: usize) -> Result<Vec<u8>, String> {
    let p = Path::new(path);
    if !p.is_absolute() || p.is_symlink() {
        return Err(INVALID.into());
    }
    let mut options = std::fs::OpenOptions::new();
    #[cfg(target_os = "linux")]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = options.read(true).open(p).map_err(|_| INVALID)?;
    let meta = file.metadata().map_err(|_| INVALID)?;
    if !meta.is_file() || meta.len() > limit as u64 {
        return Err(INVALID.into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if meta.mode() & 0o077 != 0 || meta.nlink() != 1 || meta.uid() != unsafe { libc::geteuid() }
        {
            return Err(INVALID.into());
        }
    }
    let mut out = Vec::new();
    file.take((limit + 1) as u64)
        .read_to_end(&mut out)
        .map_err(|_| INVALID)?;
    if out.len() > limit {
        return Err(INVALID.into());
    }
    Ok(out)
}

// Compare TLS origins by network endpoint rather than text. In particular,
// Authority::port_u16() alone cannot distinguish absent and malformed ports.
fn origin(s: &str) -> Result<(String, u16), String> {
    let uri = s.parse::<Uri>().map_err(|_| INVALID)?;
    let a = uri.authority().ok_or(INVALID)?;
    if a.as_str().contains('@') || s.strip_prefix("https://") != Some(a.as_str()) {
        return Err(INVALID.into());
    }
    let raw = a.host();
    let port = if raw == a.as_str() {
        443
    } else {
        let digits = a
            .as_str()
            .strip_prefix(raw)
            .and_then(|v| v.strip_prefix(':'))
            .ok_or(INVALID)?;
        if !digits.bytes().all(|v| v.is_ascii_digit()) {
            return Err(INVALID.into());
        }
        a.port_u16().filter(|p| *p != 0).ok_or(INVALID)?
    };
    let name = if let Some(ip) = raw.strip_prefix('[').and_then(|h| h.strip_suffix(']')) {
        let ip = ip.parse::<std::net::Ipv6Addr>().map_err(|_| INVALID)?;
        std::net::IpAddr::V6(ip).to_canonical().to_string()
    } else {
        let host = raw.strip_suffix('.').unwrap_or(raw);
        if host.len() > 253
            || host.split('.').any(|label| {
                label.is_empty()
                    || label.len() > 63
                    || label.starts_with('-')
                    || label.ends_with('-')
                    || !label
                        .bytes()
                        .all(|c| c == b'-' || c.is_ascii_alphanumeric())
            })
        {
            return Err(INVALID.into());
        }
        if host.bytes().all(|c| c.is_ascii_digit() || c == b'.') {
            host.parse::<std::net::Ipv4Addr>().map_err(|_| INVALID)?;
        }
        host.to_ascii_lowercase()
    };
    Ok((name, port))
}

impl Config {
    fn validate(&self) -> Result<(), String> {
        let ok = |s: &str| {
            !s.is_empty()
                && s.len() <= 128
                && s.bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"_-.:".contains(&c))
        };
        if !(2..=64).contains(&self.workers)
            || !(1..=8192).contains(&self.max_connections)
            || !(1..=512).contains(&self.max_per_target)
            || !(100..=30000).contains(&self.timeout_ms)
            || self.listen.port() == 0
            || self.hosts.is_empty()
            || self.hosts.len() > 128
            || !self.hosts.iter().all(|h| {
                h.len() <= 253
                    && h.split('.').all(|l| {
                        !l.is_empty()
                            && l.len() <= 63
                            && l.bytes()
                                .all(|c| c == b'-' || c.is_ascii_lowercase() || c.is_ascii_digit())
                    })
            })
            || self.verifier_replicas.len() > 7
            // With a standby, reserve one share of the overall deadline
            // for each verifier attempt and one for the selected gateway.
            || self.verifier_timeout_ms.is_some_and(|ms| {
                !(25..=self.timeout_ms).contains(&ms)
                    || (!self.verifier_replicas.is_empty() && ms > self.timeout_ms / 3)
            })
            || self.groups.is_empty()
            || self.targets.len() > 128
            || self.groups.len() > 32
        {
            return Err(INVALID.into());
        }
        let mut names = HashSet::new();
        let mut bindings = HashSet::new();
        let mut defaults = HashSet::new();
        let mut clusters = HashSet::new();
        for g in &self.groups {
            let mut members = self.targets.iter().filter(|n| n.group == g.name).peekable();
            if members.peek().is_none()
                || members.filter(|n| n.primary).count()
                    != usize::from(g.workload_cluster.is_none())
                || g.workload_cluster
                    .as_ref()
                    .is_some_and(|id| !clusters.insert(id))
                || !ok(&g.name)
                || !names.insert(&g.name)
                || !(2..=96).contains(&g.shard.len())
                || !g.shard.bytes().enumerate().all(|(i, c)| {
                    c.is_ascii_lowercase() || c.is_ascii_digit() || (i > 0 && b"._-".contains(&c))
                })
                || g.hosts.is_empty()
                || !matches!(
                    g.environment.as_str(),
                    "production" | "staging" | "development"
                )
                || !matches!(
                    g.deployment.as_str(),
                    "release" | "beta" | "alpha" | "testing"
                )
            {
                return Err(INVALID.into());
            }
            for h in &g.hosts {
                if !self.hosts.contains(h)
                    || !bindings.insert((h, &g.environment, &g.deployment, &g.shard))
                    || (g.default && !defaults.insert(h))
                {
                    return Err(INVALID.into());
                }
            }
        }
        if !defaults.contains(&self.hosts[0]) {
            return Err(INVALID.into());
        }
        let mut ids = HashSet::new();
        let mut origins = HashSet::new();
        // Authority credentials may only travel to explicitly trusted TLS
        // origins. A gateway cannot double as an authorization oracle.
        for endpoint in std::iter::once(&self.verifier).chain(&self.verifier_replicas) {
            if !origins.insert(origin(endpoint)?) {
                return Err(INVALID.into());
            }
        }
        for t in &self.targets {
            if !ok(&t.id)
                || !ok(&t.host_id)
                || !names.contains(&t.group)
                || !ids.insert((&t.group, &t.id))
                || !origins.insert(origin(&t.origin)?)
            {
                return Err(INVALID.into());
            }
        }
        regional::validate(self)
    }
}

struct Runtime {
    cfg: Config,
    valve: nova_valve_cluster::Meter,
    client: Http,
    auth: hyper::header::HeaderValue,
    verifiers: verifier::Verifiers,
    portals: nova_gateway_pages::Portals,
    admission: Arc<nova_admission::Controller>,
    pool: Arc<Pool>,
}
struct Ingress {
    stop: Option<oneshot::Sender<()>>,
    thread: Option<std::thread::JoinHandle<()>>,
    admission: Arc<nova_admission::Controller>,
    pool: Arc<Pool>,
    live: Arc<AtomicBool>,
}
struct Module(Option<Ingress>);
celestia_sdk::export_extension!(Module);
impl Extension for Module {
    fn start(host: Dependencies) -> Result<Self, String> {
        if std::env::var_os("NOVA_INGRESS_CONFIG").is_none() {
            return Ok(Self(None));
        }
        Ok(Self(Some(Ingress::start(host)?)))
    }
    fn health(&self) -> (bool, String) {
        self.0
            .as_ref()
            .map(Ingress::health)
            .unwrap_or_else(|| (false, "Inactive".into()))
    }
}

fn certificates(
    path: &str,
) -> Result<Vec<tokio_rustls::rustls::pki_types::CertificateDer<'static>>, String> {
    let data = std::fs::read(path).map_err(|_| INVALID)?;
    rustls_pemfile::certs(&mut &data[..])
        .collect::<Result<_, _>>()
        .map_err(|_| INVALID.into())
}
impl Ingress {
    fn start(host: Dependencies) -> Result<Self, String> {
        let path = std::env::var("NOVA_INGRESS_CONFIG").map_err(|_| INVALID)?;
        let cfg: Config =
            serde_json::from_slice(&private_read(&path, 64 * 1024)?).map_err(|_| INVALID)?;
        cfg.validate()?;
        if cfg.trusted_proxies.len() > 16
            || cfg
                .trusted_proxies
                .iter()
                .any(|ip| ip.is_unspecified() || ip.is_multicast() || ip.to_canonical() != *ip)
        {
            return Err(INVALID.into());
        }
        let valve = nova_valve_cluster::Meter::new(Valve::required(host)?)?;
        let (chain, key) = match (&cfg.certificate, &cfg.key) {
            (Some(cert), Some(key)) => (cert.clone(), key.clone()),
            (None, None) => {
                let scope = std::env::var("NOVA_INGRESS_TLS_SCOPE").map_err(|_| INVALID)?;
                let input = serde_json::json!({"scope":scope, "hostname":cfg.hosts[0]}).to_string();
                let paths = host
                    .call("keyforge", "certificate.ensure.v1", input.as_bytes(), 8192)
                    .map_err(|_| INVALID)?;
                let paths: serde_json::Value =
                    serde_json::from_slice(&paths).map_err(|_| INVALID)?;
                (
                    paths["chain"].as_str().ok_or(INVALID)?.to_owned(),
                    paths["key"].as_str().ok_or(INVALID)?.to_owned(),
                )
            }
            _ => return Err(INVALID.into()),
        };
        let key = rustls_pemfile::private_key(&mut &private_read(&key, 32768)?[..])
            .map_err(|_| INVALID)?
            .ok_or(INVALID)?;
        let tls = ServerConfig::builder_with_provider(Arc::new(
            tokio_rustls::rustls::crypto::ring::default_provider(),
        ))
        .with_protocol_versions(&[&tokio_rustls::rustls::version::TLS13])
        .map_err(|_| INVALID)?
        .with_no_client_auth()
        .with_single_cert(certificates(&chain)?, key)
        .map_err(|_| INVALID)?;
        let mut roots = RootCertStore::empty();
        for cert in certificates(&cfg.ca)? {
            roots.add(cert).map_err(|_| INVALID)?;
        }
        if roots.is_empty() {
            return Err(INVALID.into());
        }
        let connector = HttpsConnectorBuilder::new()
            .with_tls_config(
                ClientConfig::builder_with_provider(Arc::new(
                    tokio_rustls::rustls::crypto::ring::default_provider(),
                ))
                .with_protocol_versions(&[&tokio_rustls::rustls::version::TLS13])
                .map_err(|_| INVALID)?
                .with_root_certificates(roots)
                .with_no_client_auth(),
            )
            .https_only()
            .enable_http1()
            .build();
        let client = Client::builder(TokioExecutor::new())
            .retry_canceled_requests(false)
            .pool_timer(TokioTimer::new())
            .pool_idle_timeout(Duration::from_secs(10))
            .pool_max_idle_per_host(32)
            .http1_max_headers(96)
            .http1_max_buf_size(32768)
            .build(connector);
        let token = private_read(&cfg.verifier_token_file, 46)?;
        let token = std::str::from_utf8(&token)
            .map_err(|_| INVALID)?
            .trim_end_matches(['\r', '\n']);
        if token.len() != 43
            || !token
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"-_".contains(&b))
        {
            return Err(INVALID.into());
        }
        let mut auth = hyper::header::HeaderValue::from_str(token).map_err(|_| INVALID)?;
        auth.set_sensitive(true);
        let admission = nova_admission::Controller::from_env(cfg.max_connections)?;
        let pool = Arc::new(Pool::new(&cfg));
        let listener = std::net::TcpListener::bind(cfg.listen).map_err(|_| INVALID)?;
        listener.set_nonblocking(true).map_err(|_| INVALID)?;
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(cfg.workers)
            .max_blocking_threads(16)
            .enable_all()
            .build()
            .map_err(|_| INVALID)?;
        let portals = nova_gateway_pages::Portals::parse(
            &std::env::var_os("NOVA_INGRESS_VPN_PORTALS")
                .unwrap_or_default()
                .into_string()
                .map_err(|_| INVALID)?,
        )?;
        if portals.hosts().any(|name| {
            !cfg.hosts.iter().any(|h| h == name)
                || cfg.groups.iter().any(|g| g.hosts.iter().any(|h| h == name))
        }) {
            return Err(INVALID.into());
        }
        let runtime = Arc::new(Runtime {
            valve,
            portals,
            admission: admission.clone(),
            verifiers: verifier::Verifiers::new(&cfg),
            cfg,
            client,
            auth,
            pool: pool.clone(),
        });
        let (stop, rx) = oneshot::channel();
        let live = Arc::new(AtomicBool::new(true));
        let flag = live.clone();
        let thread = std::thread::Builder::new()
            .name("nova-ingress".into())
            .spawn(move || {
                rt.block_on(serve(
                    listener,
                    runtime,
                    TlsAcceptor::from(Arc::new(tls)),
                    rx,
                ));
                flag.store(false, Release);
                // Join all async and blocking work before the host may unload the library.
                drop(rt);
            })
            .map_err(|_| INVALID)?;
        Ok(Self {
            stop: Some(stop),
            thread: Some(thread),
            admission,
            pool,
            live,
        })
    }
    fn health(&self) -> (bool, String) {
        if !self.live.load(Acquire) || self.thread.as_ref().is_none_or(|t| t.is_finished()) {
            return (false, "Listener stopped".into());
        }
        let (healthy, status) = self.pool.status();
        let stats = self.admission.snapshot();
        (
            healthy,
            format!(
                "{status} policy={}/{} permits={}/{} shed={} policy_errors={} stale={}",
                stats.term,
                stats.revision,
                stats.active,
                stats.limit,
                stats.rejected,
                stats.reload_errors,
                stats.stale
            ),
        )
    }
}
impl Drop for Ingress {
    fn drop(&mut self) {
        if let Some(tx) = self.stop.take() {
            let _ = tx.send(());
        }
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

async fn serve(
    socket: std::net::TcpListener,
    app: Arc<Runtime>,
    tls: TlsAcceptor,
    mut shutdown: oneshot::Receiver<()>,
) {
    let Ok(listener) = tokio::net::TcpListener::from_std(socket) else {
        return;
    };
    let _policy = app.admission.watch();
    tokio::spawn(regional::monitor(app.clone()));
    let slots = Arc::new(Semaphore::new(app.cfg.max_connections));
    for i in 0..app.cfg.groups.len() {
        let state = app.clone();
        tokio::spawn(async move {
            let mut changes = watch::Changes::new(&state.cfg.groups[i].snapshot);
            let mut mark = Default::default();
            loop {
                let reader = state.clone();
                let Ok(next) = tokio::task::spawn_blocking(move || {
                    reader.pool.refresh(&reader.cfg.groups[i], &mut mark);
                    mark
                })
                .await
                else {
                    return;
                };
                mark = next;
                if changes.wait().await {
                    state.pool.reload_events.fetch_add(1, Relaxed);
                }
            }
        });
    }
    for i in 0..app.pool.nodes.len() {
        let state = app.clone();
        tokio::spawn(async move {
            loop {
                proxy::probe(&state, &state.pool.nodes[i]).await;
                tokio::time::sleep(Duration::from_millis(750)).await;
            }
        });
    }
    let (drain, _) = tokio::sync::watch::channel(());
    loop {
        let accepted = tokio::select! {
            biased;
            _ = &mut shutdown => break,
            accepted = listener.accept() => accepted,
        };
        let Ok((mut stream, peer)) = accepted else {
            tokio::time::sleep(Duration::from_millis(20)).await;
            continue;
        };
        let Ok(slot) = slots.clone().try_acquire_owned() else {
            app.pool.rejected.fetch_add(1, Relaxed);
            continue;
        };
        let _ = stream.set_nodelay(true);
        let tls = tls.clone();
        let state = app.clone();
        let mut stop = drain.subscribe();
        tokio::spawn(async move {
            let _slot = slot;
            let Ok(Some(remote)) = timeout(
                Duration::from_secs(2),
                peer::client(&mut stream, peer, &state.cfg.trusted_proxies),
            )
            .await
            else {
                return;
            };
            let Ok(Ok(stream)) = (tokio::select! {
                biased;
                _ = stop.changed() => return,
                result = timeout(Duration::from_secs(4), tls.accept(stream)) => result,
            }) else {
                return;
            };
            let Some(name) = stream.get_ref().1.server_name().map(str::to_owned) else {
                return;
            };
            if !state.cfg.hosts.contains(&name) {
                return;
            }
            let budget = Duration::from_millis(state.cfg.timeout_ms);
            let svc = hyper::service::service_fn(move |req| {
                proxy::handle(req, name.clone(), state.clone(), remote)
            });
            let mut server = http1::Builder::new();
            server
                .timer(TokioTimer::new())
                .header_read_timeout(Duration::from_secs(6))
                .max_headers(64)
                .max_buf_size(32768)
                .half_close(false);
            let http = server.serve_connection(TokioIo::new(stream), svc);
            tokio::pin!(http);
            tokio::select! {
                biased;
                _ = stop.changed() => {},
                _ = &mut http => return,
                _ = tokio::time::sleep(Duration::from_secs(120)) => {},
            }
            http.as_mut().graceful_shutdown();
            let _ = timeout(budget, &mut http).await;
        });
    }
    // Stop accepting first. Closing the channel interrupts incomplete handshakes
    // and prevents keep-alive connections from starting another request.
    // Reclaiming every permit waits for accepted work, including response writes.
    drop(listener);
    drop(drain);
    let _ = timeout(
        Duration::from_millis(app.cfg.timeout_ms),
        slots.acquire_many(app.cfg.max_connections as u32),
    )
    .await;
}
