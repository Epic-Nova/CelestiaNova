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

type HttpResponse = Response<Full<Bytes>>;
const IO_LIMIT: Duration = Duration::from_secs(4);
const MAX_HEADERS: usize = 64;
const MAX_HEADER_BYTES: usize = 8192;

struct Handlers {
    app: Arc<crate::App>,
    workers: Arc<Semaphore>,
    admission: Arc<Controller>,
    idle: Duration,
    keep_alive: HeaderValue,
    max_requests: usize,
    max_body: usize,
}

fn error(status: StatusCode) -> HttpResponse {
    let code = match status {
        StatusCode::PAYLOAD_TOO_LARGE => "request_too_large",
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
        let probe = parts.method == hyper::Method::GET && parts.uri.path() == "/gateway/v1/status";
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
            self.workers.clone().acquire_owned(),
        )
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or(StatusCode::SERVICE_UNAVAILABLE)?;
        let _slot = permit;
        let req = Request::from_parts(parts, body.to_vec());
        let reply = match timeout(Duration::from_secs(30), crate::dispatch(&self.app, &req)).await {
            Ok(Ok(reply)) => reply,
            Ok(Err(fault)) => fault.response(),
            Err(_) => return Err(StatusCode::GATEWAY_TIMEOUT),
        };
        // Shared DB latency and outages must not shrink the regular API window.
        // Dropping an unsampled permit still releases its capacity.
        if !shared {
            if let Some(ticket) = ticket {
                ticket.finish(reply.status().is_server_error());
            }
        }
        Ok(reply.map(|v| Full::new(Bytes::from(v))))
    }
}

async fn connection<T: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin>(
    stream: T,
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
            let mut response = app.clone().dispatch(req).await.unwrap_or_else(error);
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
    let slots = Arc::new(Semaphore::new(connections));
    let (drain, _) = watch::channel(());
    let mut clients = JoinSet::new();
    loop {
        tokio::select! {
            biased;
            _ = &mut stop => break,
            _ = clients.join_next(), if !clients.is_empty() => {},
            accepted = listener.accept() => {
                let Ok((stream, _)) = accepted else {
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
                        connection(stream, app, signal).await;
                    } else {
                        connection(stream, app, signal).await;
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
    pub fn start(application: Arc<crate::App>, cert: &str, key: &str) -> Result<Self, String> {
        use crate::{env, number};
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
            idle: Duration::from_secs(idle as u64),
            keep_alive: HeaderValue::from_str(&format!("timeout={idle}, max=100"))
                .map_err(|_| "Keep alive")?,
            workers: Arc::new(Semaphore::new(workers)),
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
