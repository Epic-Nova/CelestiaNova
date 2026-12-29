//! Native Rust gateway ingress. Application authorization and endpoint discovery
//! stay in the selected gateway. No client input supplies an upstream URL.
mod pool;
mod proxy;

use celestia_sdk::{Host, Service};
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
    hosts: Vec<String>,
    workers: usize,
    max_connections: usize,
    max_per_target: usize,
    timeout_ms: u64,
    ca: String,
    certificate: Option<String>,
    key: Option<String>,
    verifier: String,
    verifier_token_file: String,
    groups: Vec<Group>,
    targets: Vec<Target>,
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
}
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Target {
    group: String,
    id: String,
    host_id: String,
    origin: String,
    primary: bool,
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

fn origin(s: &str) -> bool {
    s.parse::<Uri>().is_ok_and(|u| {
        u.scheme_str() == Some("https")
            && u.authority().is_some_and(|a| {
                !a.as_str().contains('@') && format!("https://{a}") == s && a.port_u16() != Some(0)
            })
    })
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
            || !origin(&self.verifier)
            || self.groups.is_empty()
            || self.targets.len() > 128
            || self.groups.len() > 32
        {
            return Err(INVALID.into());
        }
        let mut names = HashSet::new();
        let mut bindings = HashSet::new();
        let mut defaults = HashSet::new();
        for g in &self.groups {
            if !ok(&g.name)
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
                || self
                    .targets
                    .iter()
                    .filter(|n| n.group == g.name && n.primary)
                    .count()
                    != 1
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
        for t in &self.targets {
            if !ok(&t.id)
                || !ok(&t.host_id)
                || !origin(&t.origin)
                || !names.contains(&t.group)
                || !ids.insert((&t.group, &t.id))
                || !origins.insert(&t.origin)
            {
                return Err(INVALID.into());
            }
        }
        Ok(())
    }
}

struct Runtime {
    cfg: Config,
    client: Http,
    auth: hyper::header::HeaderValue,
    verifier_slots: Semaphore,
    pool: Arc<Pool>,
}
struct Ingress {
    stop: Option<oneshot::Sender<()>>,
    thread: Option<std::thread::JoinHandle<()>>,
    pool: Arc<Pool>,
    live: Arc<AtomicBool>,
}
celestia_sdk::export_service!(Ingress);

fn certificates(
    path: &str,
) -> Result<Vec<tokio_rustls::rustls::pki_types::CertificateDer<'static>>, String> {
    let data = std::fs::read(path).map_err(|_| INVALID)?;
    rustls_pemfile::certs(&mut &data[..])
        .collect::<Result<_, _>>()
        .map_err(|_| INVALID.into())
}
impl Service for Ingress {
    fn start(host: Host<'_>) -> Result<Self, String> {
        let path = std::env::var("NOVA_INGRESS_CONFIG").map_err(|_| INVALID)?;
        let cfg: Config =
            serde_json::from_slice(&private_read(&path, 64 * 1024)?).map_err(|_| INVALID)?;
        cfg.validate()?;
        let (chain, key) = match (&cfg.certificate, &cfg.key) {
            (Some(cert), Some(key)) => (cert.clone(), key.clone()),
            (None, None) => host
                .certificate(
                    &cfg.hosts[0],
                    std::env::var("NOVA_INGRESS_TLS_SCOPE").as_deref() == Ok("public"),
                )
                .ok_or(INVALID)?,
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
        let pool = Arc::new(Pool::new(&cfg));
        let listener = std::net::TcpListener::bind(cfg.listen).map_err(|_| INVALID)?;
        listener.set_nonblocking(true).map_err(|_| INVALID)?;
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(cfg.workers)
            .max_blocking_threads(16)
            .enable_all()
            .build()
            .map_err(|_| INVALID)?;
        let runtime = Arc::new(Runtime {
            verifier_slots: Semaphore::new((cfg.max_connections / 2).max(1)),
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
            pool,
            live,
        })
    }
    fn health(&self) -> (bool, String) {
        if !self.live.load(Acquire) || self.thread.as_ref().is_none_or(|t| t.is_finished()) {
            return (false, "Listener stopped".into());
        }
        self.pool.status()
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
    let slots = Arc::new(Semaphore::new(app.cfg.max_connections));
    for i in 0..app.cfg.groups.len() {
        let state = app.clone();
        tokio::spawn(async move {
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
                tokio::time::sleep(Duration::from_millis(200)).await;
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
    loop {
        tokio::select! {
            _=&mut shutdown => break,
            accepted=listener.accept()=>{
                let Ok((stream,_))=accepted else{tokio::time::sleep(Duration::from_millis(20)).await;continue};
                let Ok(slot)=slots.clone().try_acquire_owned() else{app.pool.rejected.fetch_add(1,Relaxed);continue};
                let _=stream.set_nodelay(true);
                let tls=tls.clone();
                let state=app.clone();
                tokio::spawn(async move{
                    let _slot=slot;
                    let Ok(Ok(stream))=timeout(Duration::from_secs(4),tls.accept(stream)).await else{return};
                    let Some(name)=stream.get_ref().1.server_name().map(str::to_owned) else{return};
                    if !state.cfg.hosts.contains(&name){return;}
                    let svc=hyper::service::service_fn(move|req|proxy::handle(req,name.clone(),state.clone()));
                    let mut server=http1::Builder::new();
                    server.timer(TokioTimer::new()).header_read_timeout(Duration::from_secs(6)).max_headers(64).max_buf_size(32768).half_close(false);
                    let _=timeout(Duration::from_secs(120),server.serve_connection(TokioIo::new(stream),svc)).await;
                });
            }
        }
    }
}
