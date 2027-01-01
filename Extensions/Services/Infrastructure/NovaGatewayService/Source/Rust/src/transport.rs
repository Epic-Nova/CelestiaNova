//! TCP, TLS and bounded asynchronous HTTP/1 serving.
use http_body_util::{BodyExt, Full, Limited};
use hyper::{
    body::{Bytes, Incoming},
    header::{self, HeaderValue},
    server::conn::http1,
    Request, Response, StatusCode,
};
use hyper_util::rt::{TokioIo, TokioTimer};
use nova_admission::Controller;
use std::{
    convert::Infallible,
    fs::File,
    io::{BufReader, Read},
    net::TcpListener,
    sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    },
    thread,
    time::Duration,
};
use tokio::{
    sync::{oneshot, watch, Semaphore},
    task::JoinSet,
    time::timeout,
};
use tokio_rustls::{rustls, TlsAcceptor};

use celestia_sdk::valve::{Denial, Endpoint, Valve};
type HttpResponse = Response<Full<Bytes>>;
const IO_LIMIT: Duration = Duration::from_secs(4);
const MAX_HEADERS: usize = 64;
const MAX_HEADER_BYTES: usize = 8192;

struct Handlers {
    app: Arc<crate::App>,
    valve: Option<nova_valve_cluster::Meter>,
    pooled: bool,
    workers: Arc<Semaphore>,
    worker_limit: usize,
    probes: Arc<Semaphore>,
    portals: nova_gateway_pages::Portals,
    pressure: AtomicUsize,
    admission: Arc<Controller>,
    idle: Duration,
    keep_alive: HeaderValue,
    max_requests: usize,
    max_body: usize,
}

fn error(status: StatusCode) -> HttpResponse {
    let code = match status {
        StatusCode::PAYLOAD_TOO_LARGE => "request_too_large",
        StatusCode::TOO_MANY_REQUESTS => "rate_limited",
        StatusCode::SERVICE_UNAVAILABLE => "gateway_unavailable",
        _ => "invalid_request",
    };
    let body = format!(
        r#"{{"version":1,"schema_version":1,"error":{{"code":"{code}","message":"Gateway request failed."}}}}"#
    );
    Response::builder()
        .status(status)
        .header(header::CONTENT_TYPE, "application/json; charset=utf-8")
        .header(header::CACHE_CONTROL, "no-store")
        .header("x-content-type-options", "nosniff")
        .body(Full::new(Bytes::from(body)))
        .unwrap()
}

impl Handlers {
    async fn dispatch(
        self: Arc<Self>,
        request: Request<Incoming>,
        peer: std::net::IpAddr,
    ) -> Result<HttpResponse, StatusCode> {
        let (parts, stream) = request.into_parts();
        let h = &parts.headers;
        if h.len() > MAX_HEADERS
            || h.iter()
                .map(|(k, v)| k.as_str().len() + v.len() + 4)
                .sum::<usize>()
                > MAX_HEADER_BYTES
        {
            return Err(StatusCode::REQUEST_HEADER_FIELDS_TOO_LARGE);
        }
        if parts.uri.authority().is_some()
            || parts.uri.scheme().is_some()
            || !parts.uri.path().starts_with('/')
            || parts.uri.path().starts_with("//")
            || !matches!(
                parts.method.as_str(),
                "GET" | "HEAD" | "POST" | "PUT" | "PATCH" | "DELETE" | "OPTIONS"
            )
            || h.get_all(header::HOST).iter().count() != 1
            || h.contains_key(header::UPGRADE)
            || h.contains_key(header::TRAILER)
            || h.get_all(header::TRANSFER_ENCODING).iter().count() > 1
            || h.get(header::TRANSFER_ENCODING).is_some_and(|v| {
                !v.as_bytes().eq_ignore_ascii_case(b"chunked")
                    || h.contains_key(header::CONTENT_LENGTH)
            })
            || h.get_all(header::CONTENT_ENCODING).iter().count() > 1
        {
            return Err(StatusCode::BAD_REQUEST);
        }
        if parts
            .uri
            .path_and_query()
            .is_none_or(|t| t.as_str().len() > 8192)
        {
            return Err(StatusCode::URI_TOO_LONG);
        }
        let host = nova_gateway_pages::authority(&parts.headers);
        if host
            .as_deref()
            .is_some_and(|name| !self.portals.admit_dashboard(name, peer))
        {
            let mut reply = error(StatusCode::TOO_MANY_REQUESTS);
            reply
                .headers_mut()
                .insert(header::RETRY_AFTER, HeaderValue::from_static("1"));
            return Ok(reply);
        }
        let mut route = Endpoint::classify(parts.method.as_str(), parts.uri.path());
        // The ingress strips the probe marker from public requests. Only
        // exact, unauthenticated health reads can use the reserved budget.
        if route == Endpoint::Probe
            && (parts.uri.query().is_some()
                || h.contains_key(header::AUTHORIZATION)
                || host.as_deref().is_some_and(|v| {
                    self.portals.link(v).is_some()
                        || (!self.app.default_host.is_empty() && v != self.app.default_host)
                })
                || (self.pooled && !h.get("x-nova-pool-probe").is_some_and(|v| v == "1")))
        {
            route = Endpoint::Read;
        }
        let probe = route == Endpoint::Probe;
        if let Some(valve) = &self.valve {
            let busy = self.workers.available_permits() * 100 <= self.worker_limit * 15
                || self.pressure.load(Ordering::Relaxed) >= 85;
            match valve.admit(route, peer, busy, self.pooled).await {
                Ok(()) => {}
                Err(Denial::Unavailable) => return Err(StatusCode::SERVICE_UNAVAILABLE),
                Err(Denial::Retry(wait)) => {
                    let mut reply = error(StatusCode::TOO_MANY_REQUESTS);
                    reply
                        .headers_mut()
                        .insert(header::RETRY_AFTER, HeaderValue::from(wait));
                    return Ok(reply);
                }
            }
        }
        let collected = timeout(IO_LIMIT, Limited::new(stream, self.max_body).collect())
            .await
            .map_err(|_| StatusCode::REQUEST_TIMEOUT)?
            .map_err(|e| {
                if e.is::<http_body_util::LengthLimitError>() {
                    StatusCode::PAYLOAD_TOO_LARGE
                } else {
                    StatusCode::BAD_REQUEST
                }
            })?;
        if collected.trailers().is_some() {
            return Err(StatusCode::BAD_REQUEST);
        }
        let body = collected.to_bytes();
        // A probe never opens the data gate. It still needs a static worker and
        // normal host validation, but a full local window cannot mask health.
        let shared = matches!(self.app.workload, crate::workload::Store::Shared(_))
            && matches!(
                parts.uri.path(),
                "/gateway/v1/query" | "/gateway/v1/command"
            );
        let ticket = if !probe && self.admission.snapshot().term != 0 {
            Some(
                self.admission
                    .try_acquire()
                    .ok_or(StatusCode::SERVICE_UNAVAILABLE)?,
            )
        } else {
            None
        };
        let permit = timeout(
            Duration::from_millis(250),
            if probe { &self.probes } else { &self.workers }
                .clone()
                .acquire_owned(),
        )
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or(StatusCode::SERVICE_UNAVAILABLE)?;
        let _slot = permit;
        let web = nova_gateway_pages::browser(&parts.method, &parts.headers);
        if let Some((name, link)) = host
            .as_deref()
            .and_then(|name| self.portals.link(name).map(|link| (name, link)))
        {
            return Ok(
                nova_gateway_pages::page(name, Some(link), web).map(|v| Full::new(Bytes::from(v)))
            );
        }
        let held_poll = parts.method == hyper::Method::POST
            && parts.uri.path() == "/api/auth/v1/native-login/device-token"
            && parts.uri.query().is_none()
            && !parts.headers.contains_key(header::AUTHORIZATION)
            && serde_json::from_slice::<serde_json::Value>(&body)
                .ok()
                .is_some_and(|v| matches!(v["wait_seconds"].as_u64(), Some(1..=20)));
        let req = Request::from_parts(parts, body.to_vec());
        let mut reply =
            match timeout(Duration::from_secs(30), crate::dispatch(&self.app, &req)).await {
                Ok(Ok(reply)) => reply,
                Ok(Err(fault)) => fault.response(),
                Err(_) if web => {
                    nova_gateway_pages::page(host.as_deref().unwrap_or("Gateway"), None, true)
                }
                Err(_) => return Err(StatusCode::GATEWAY_TIMEOUT),
            };
        // Shared DB latency and outages must not shrink the regular API window.
        // Dropping an unsampled permit still releases its capacity.
        // An intentional device-login wait is not service latency.
        if !shared && (!held_poll || reply.status().is_server_error()) {
            if let Some(ticket) = ticket {
                ticket.finish(reply.status().is_server_error());
            }
        }
        if web && matches!(reply.status().as_u16(), 502..=504) {
            reply = nova_gateway_pages::page(host.as_deref().unwrap_or("Gateway"), None, true);
        }
        if probe && reply.status() == StatusCode::OK {
            let active = self
                .worker_limit
                .saturating_sub(self.workers.available_permits());
            let stats = self.admission.snapshot();
            let load =
                (active * 100 / self.worker_limit).max(stats.active * 100 / stats.limit.max(1));
            let pressure = load.max(self.pressure.load(Ordering::Relaxed)).min(100);
            reply
                .headers_mut()
                .insert("x-nova-pressure", HeaderValue::from(pressure as u16));
        }
        Ok(reply.map(|v| Full::new(Bytes::from(v))))
    }
}

async fn connection<T: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin>(
    stream: T,
    peer: std::net::IpAddr,
    app: Arc<Handlers>,
    mut drain: watch::Receiver<()>,
) {
    let served = AtomicUsize::new(0);
    let svc = hyper::service::service_fn(|req: Request<Incoming>| {
        let count = served.fetch_add(1, Ordering::Relaxed) + 1;
        let app = app.clone();
        let end = count >= app.max_requests
            || req.version() != hyper::Version::HTTP_11
            || req.headers().get_all(header::CONNECTION).iter().any(|h| {
                h.to_str().map_or(true, |s| {
                    s.split(',').any(|v| v.trim().eq_ignore_ascii_case("close"))
                })
            });
        async move {
            let mut response = app.clone().dispatch(req, peer).await.unwrap_or_else(error);
            if matches!(response.status().as_u16(), 502..=504) {
                response
                    .headers_mut()
                    .insert("x-nova-error", HeaderValue::from_static("REF_GTW"));
            }
            if end || response.status().as_u16() >= 400 {
                response
                    .headers_mut()
                    .insert(header::CONNECTION, HeaderValue::from_static("close"));
            } else {
                response
                    .headers_mut()
                    .insert("keep-alive", app.keep_alive.clone());
            }
            Ok::<_, Infallible>(response)
        }
    });
    let mut server = http1::Builder::new();
    server
        .timer(TokioTimer::new())
        .header_read_timeout(app.idle)
        .max_headers(MAX_HEADERS)
        .max_buf_size(32768)
        .half_close(false);
    let connection = server.serve_connection(TokioIo::new(stream), svc);
    tokio::pin!(connection);
    tokio::select! {
        _ = &mut connection => return,
        _ = drain.changed() => {},
        _ = tokio::time::sleep(Duration::from_secs(120)) => {},
    }
    // Stop taking requests on this connection. The longest published
    // device-login operation can take 24 seconds plus discovery.
    connection.as_mut().graceful_shutdown();
    let _ = timeout(Duration::from_secs(30), &mut connection).await;
}

async fn serve(
    listener: tokio::net::TcpListener,
    tls: Option<TlsAcceptor>,
    app: Arc<Handlers>,
    connections: usize,
    mut stop: oneshot::Receiver<()>,
) {
    let _policy = app.admission.watch();
    if cfg!(target_os = "linux") {
        let health = app.clone();
        tokio::spawn(async move {
            let mut sample = crate::pressure::Sample::default();
            while let Ok((next, load)) = tokio::task::spawn_blocking(move || sample.update()).await
            {
                sample = next;
                health.pressure.store(load, Ordering::Relaxed);
                tokio::time::sleep(Duration::from_secs(1)).await;
            }
        });
    }
    let slots = Arc::new(Semaphore::new(connections));
    let (drain, _) = watch::channel(());
    let mut clients = JoinSet::new();
    loop {
        tokio::select! {
            biased;
            _ = &mut stop => break,
            _ = clients.join_next(), if !clients.is_empty() => {},
            accepted = listener.accept() => {
                let Ok((stream, peer)) = accepted else {
                    tokio::time::sleep(Duration::from_millis(20)).await;
                    continue
                };
                let Ok(slot) = slots.clone().try_acquire_owned() else {continue};
                let tls = tls.clone();
                let app = app.clone();
                let _ = stream.set_nodelay(true);
                let mut signal = drain.subscribe();
                clients.spawn(async move {
                    let _slot = slot;
                    if let Some(tls) = tls {
                        let Ok(Ok(stream)) = (tokio::select! {
                            _ = signal.changed() => return,
                            accepted = timeout(IO_LIMIT, tls.accept(stream)) => accepted,
                        }) else { return };
                        connection(stream,peer.ip(),app,signal).await;
                    } else {
                        connection(stream,peer.ip(),app,signal).await;
                    }
                });
            }
        }
    }
    drop(listener);
    drop(drain);
    while clients.join_next().await.is_some() {}
}

fn tls(chain: &str, key: &str) -> Option<TlsAcceptor> {
    let read = |file: &str| {
        let input = File::open(file).ok()?;
        let meta = input.metadata().ok()?;
        (meta.is_file() && meta.len() <= 256 * 1024).then(|| BufReader::new(input.take(256 * 1024)))
    };
    let certs = rustls_pemfile::certs(&mut read(chain)?)
        .collect::<Result<Vec<_>, _>>()
        .ok()?;
    let key = rustls_pemfile::private_key(&mut read(key)?).ok()??;
    let server = rustls::ServerConfig::builder_with_provider(Arc::new(
        rustls::crypto::ring::default_provider(),
    ))
    .with_protocol_versions(&[&rustls::version::TLS13])
    .ok()?
    .with_no_client_auth()
    .with_single_cert(certs, key)
    .ok()?;
    Some(TlsAcceptor::from(Arc::new(server)))
}

pub struct Listener {
    stop: Option<oneshot::Sender<()>>,
    thread: Option<thread::JoinHandle<()>>,
    admission: Arc<Controller>,
}
impl Listener {
    pub fn start(
        application: Arc<crate::App>,
        cert: &str,
        key: &str,
        valve: Option<Valve>,
    ) -> Result<Self, String> {
        use crate::{env, number};
        let pooled = match env("GATEWAY_PRIVATE_POOL_WORKER").as_str() {
            "1" => true,
            "" | "0" => false,
            _ => return Err("Invalid private pool mode".into()),
        };
        if (pooled || valve.is_none()) && std::env::var_os("NOVA_VALVE_CLUSTER_FILE").is_some() {
            return Err(
                "A shared ValveCore budget requires a public listener with ValveCore".into(),
            );
        }
        let portals = nova_gateway_pages::Portals::parse(
            &std::env::var_os("GATEWAY_VPN_PORTALS")
                .unwrap_or_default()
                .into_string()
                .map_err(|_| "Invalid VPN portals")?,
        )?;
        // A private pooled worker cannot see the original TCP peer.
        if portals.link(nova_gateway_pages::DASHBOARD).is_some() && pooled {
            return Err("The public dashboard requires a direct listener".into());
        }
        let valve = valve.map(nova_valve_cluster::Meter::new).transpose()?;
        let tls = if cert.is_empty() && key.is_empty() {
            None
        } else {
            Some(tls(cert, key).ok_or("Invalid TLS material")?)
        };
        let host = env("GATEWAY_BIND_ADDRESS");
        let host = if host.is_empty() {
            "127.0.0.1"
        } else {
            host.as_str()
        };
        let workers = number("GATEWAY_HTTP_MAX_WORKERS", 64, 8, 256)?;
        let pending = number("GATEWAY_HTTP_PENDING_CONNECTIONS", 128, 1, 1024)?;
        let idle = number("GATEWAY_HTTP_KEEP_ALIVE_SECONDS", 2, 1, 5)?;
        let port = number("GATEWAY_PORT", 8090, 1, 65535)?;
        let admission = Controller::from_env(workers)?;
        let socket = TcpListener::bind((host, port as u16)).map_err(|_| "Gateway bind failed")?;
        socket
            .set_nonblocking(true)
            .map_err(|_| "Gateway nonblocking failed")?;
        let threads = number(
            "GATEWAY_HTTP_THREADS",
            thread::available_parallelism()
                .map_or(2, |n| n.get())
                .clamp(2, 16),
            2,
            64,
        )?;
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(threads)
            .max_blocking_threads(workers + 2)
            .thread_name("nova-gateway")
            .enable_all()
            .build()
            .map_err(|_| "Runtime")?;
        let listener = {
            let _guard = runtime.enter();
            tokio::net::TcpListener::from_std(socket).map_err(|_| "Listener")?
        };
        runtime.block_on(application.workload.start());
        runtime.block_on(crate::deployment::start(application.clone()));
        let app = Arc::new(Handlers {
            app: application,
            valve,
            pooled,
            idle: Duration::from_secs(idle as u64),
            keep_alive: HeaderValue::from_str(&format!("timeout={idle}, max=100"))
                .map_err(|_| "Keep alive")?,
            workers: Arc::new(Semaphore::new(workers)),
            worker_limit: workers,
            portals,
            probes: Arc::new(Semaphore::new(2)),
            pressure: AtomicUsize::new(0),
            admission: admission.clone(),
            max_body: 16384,
            max_requests: 100,
        });
        let (stop, signal) = oneshot::channel();
        let thread = thread::Builder::new()
            .name("nova-gateway-main".into())
            .spawn(move || runtime.block_on(serve(listener, tls, app, workers + pending, signal)))
            .map_err(|_| "Thread")?;
        Ok(Self {
            stop: Some(stop),
            thread: Some(thread),
            admission,
        })
    }
    pub fn health(&self) -> (bool, String) {
        let v = self.admission.snapshot();
        (
            self.thread.as_ref().is_some_and(|t| !t.is_finished()),
            format!(
                "policy={}/{} permits={}/{} rejected={} stale={}",
                v.term, v.revision, v.active, v.limit, v.rejected, v.stale
            ),
        )
    }
}
impl Drop for Listener {
    fn drop(&mut self) {
        if let Some(stop) = self.stop.take() {
            let _ = stop.send(());
        }
        if let Some(worker) = self.thread.take() {
            let _ = worker.join();
        }
    }
}
