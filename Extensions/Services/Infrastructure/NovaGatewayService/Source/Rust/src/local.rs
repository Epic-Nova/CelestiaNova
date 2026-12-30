//! Optional development ingress. Exactly two loopback targets, no redirect following.
use super::{json_reply, read_json, Dependencies, Reply};
use http_body_util::{BodyExt, Full, Limited};
use hyper::{
    body::{Bytes, Incoming},
    server::conn::http1,
    Request,
};
use hyper_util::{
    client::legacy::{connect::HttpConnector, Client},
    rt::{TokioExecutor, TokioIo, TokioTimer},
};
use serde_json::json;
use std::{
    sync::{
        atomic::{AtomicU8, Ordering},
        Arc,
    },
    thread,
    time::Duration,
};
use tokio::{
    sync::{oneshot, Semaphore},
    task::JoinSet,
    time::timeout,
};

pub struct Listener {
    stop: Option<oneshot::Sender<()>>,
    thread: Option<thread::JoinHandle<()>>,
    health: Arc<AtomicU8>,
}
struct Proxy {
    host: Dependencies,
    client: Client<HttpConnector, Full<Bytes>>,
    valve: celestia_sdk::valve::Valve,
    health: Arc<AtomicU8>,
}

fn hop(name: &str) -> bool {
    matches!(
        name,
        "connection"
            | "proxy-connection"
            | "keep-alive"
            | "transfer-encoding"
            | "te"
            | "trailer"
            | "upgrade"
            | "proxy-authenticate"
            | "proxy-authorization"
    )
}
fn busy() -> Reply {
    json_reply(503, json!({"error":"local_upstream_unavailable"}))
}
impl Proxy {
    async fn dispatch(&self, req: Request<Incoming>) -> Option<Reply> {
        use celestia_sdk::valve::{Denial, Endpoint};
        let route = Endpoint::classify(req.method().as_str(), req.uri().path());
        match self
            .valve
            .admit(route, std::net::Ipv4Addr::LOCALHOST.into(), false, false)
        {
            Ok(()) => {}
            Err(Denial::Unavailable) => return Some(busy()),
            Err(Denial::Retry(wait)) => {
                let mut reply = json_reply(429, json!({"error":"local_rate_limit"}));
                reply
                    .headers_mut()
                    .insert(hyper::header::RETRY_AFTER, wait.into());
                return Some(reply);
            }
        }
        let (mut parts, stream) = req.into_parts();
        if parts.uri.authority().is_some() || parts.uri.scheme().is_some() {
            return None;
        }
        let data = Limited::new(stream, 1048576).collect().await.ok()?;
        if data.trailers().is_some() {
            return None;
        }
        let body = data.to_bytes();
        let headers: Vec<_> = parts
            .headers
            .iter()
            .map(|(name, value)| Some((name.as_str(), value.to_str().ok()?)))
            .collect::<Option<_>>()?;
        let input = json!({"peer":"127.0.0.1","method":parts.method.as_str(),"target":parts.uri.to_string(),
            "version":format!("{:?}",parts.version),"headers":headers,"body_bytes":body.len()});
        let decision = read_json(
            &self
                .host
                .call(
                    "novafirewallservice",
                    "ingress.evaluate.v1",
                    input.to_string().as_bytes(),
                    2048,
                )
                .ok()?,
        )
        .ok()?;
        if decision["allowed"] != true {
            return Some(json_reply(
                decision["status"]
                    .as_u64()
                    .filter(|s| (400..600).contains(s))
                    .unwrap_or(403) as u16,
                json!({"error":decision["reason"]}),
            ));
        }
        if parts.uri.path() == "/_celestia/health" {
            let h = self.health.load(Ordering::Acquire);
            return Some(json_reply(
                if h == 3 { 200 } else { 503 },
                json!({"status":if h==3{"healthy"}else{"degraded"},"listener":true,
                "ingress_policy":true,"auth_upstream":h&1!=0,"site_upstream":h&2!=0}),
            ));
        }
        let port = if parts.uri.path().starts_with("/api/v1/") {
            8000
        } else {
            80
        };
        parts.uri = format!("http://127.0.0.1:{port}{}", parts.uri)
            .parse()
            .ok()?;
        let mut req = Request::from_parts(parts, Full::new(body));
        let old = std::mem::take(req.headers_mut());
        for (k, v) in &old {
            let n = k.as_str();
            if !hop(n)
                && !matches!(n, "host" | "expect" | "content-length" | "forwarded")
                && !n.starts_with("x-forwarded-")
            {
                req.headers_mut().append(k, v.clone());
            }
        }
        for (n, v) in [
            ("host", "127.0.0.1:9081"),
            ("x-forwarded-for", "127.0.0.1"),
            ("x-forwarded-proto", "http"),
        ] {
            req.headers_mut().insert(n, v.parse().ok()?);
        }
        let reply = self.client.request(req).await.ok()?;
        let (mut parts, stream) = reply.into_parts();
        let old = std::mem::take(&mut parts.headers);
        for (k, v) in &old {
            if !hop(k.as_str()) && k != "content-length" {
                parts.headers.append(k, v.clone());
            }
        }
        Some(Reply::from_parts(
            parts,
            Limited::new(stream, 16 * 1024 * 1024)
                .collect()
                .await
                .ok()?
                .to_bytes()
                .to_vec(),
        ))
    }
}
async fn probe(port: u16) -> bool {
    matches!(
        timeout(
            Duration::from_secs(1),
            tokio::net::TcpStream::connect((std::net::Ipv4Addr::LOCALHOST, port))
        )
        .await,
        Ok(Ok(_))
    )
}
impl Listener {
    pub fn start(host: Dependencies, valve: celestia_sdk::valve::Valve) -> Result<Self, String> {
        if host
            .call("novafirewallservice", "health.v1", b"", 32)
            .as_deref()
            != Ok(b"healthy")
        {
            return Err("Firewall is unavailable".into());
        }
        let socket = std::net::TcpListener::bind("127.0.0.1:9081")
            .map_err(|_| "Local listener unavailable")?;
        socket.set_nonblocking(true).map_err(|_| "Local socket")?;
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .enable_all()
            .build()
            .map_err(|_| "Local runtime")?;
        let (stop, mut shutdown) = oneshot::channel();
        let health = Arc::new(AtomicU8::new(0));
        let bits = health.clone();
        let thread = thread::spawn(move || {
            rt.block_on(async move{
            let Ok(listener)=tokio::net::TcpListener::from_std(socket) else{return};
            let app=Arc::new(Proxy{host,client:Client::builder(TokioExecutor::new()).retry_canceled_requests(false).build_http(),valve,health:bits.clone()});
            tokio::spawn(async move{loop{
                let (auth,web)=tokio::join!(probe(8000),probe(80));
                bits.store(auth as u8 | ((web as u8)<<1),Ordering::Release);
                tokio::time::sleep(Duration::from_secs(30)).await;
            }});
            let slots=Arc::new(Semaphore::new(32));
            let mut jobs=JoinSet::new();
            loop{
                tokio::select!{
                    biased;
                    _=&mut shutdown=>break,
                    _=jobs.join_next(),if !jobs.is_empty()=>{},
                    socket=listener.accept()=>{
                        let Ok((socket,peer))=socket else{break};
                        if peer.ip()!=std::net::Ipv4Addr::LOCALHOST{continue}
                        let Ok(slot)=slots.clone().try_acquire_owned() else{continue};
                        let app=app.clone();
                        jobs.spawn(async move{
                            let _slot=slot;
                            let svc=hyper::service::service_fn(move|req|{let a=app.clone();async move{
                                Ok::<_,std::convert::Infallible>(a.dispatch(req).await.unwrap_or_else(busy).map(|v|Full::new(Bytes::from(v))))
                            }});
                            let _=timeout(Duration::from_secs(20),http1::Builder::new().timer(TokioTimer::new()).header_read_timeout(Duration::from_secs(4)).max_buf_size(32768).keep_alive(false).serve_connection(TokioIo::new(socket),svc)).await;
                        });
                    }
                }
            }
        })
        });
        Ok(Self {
            stop: Some(stop),
            thread: Some(thread),
            health,
        })
    }
    pub fn health(&self) -> (bool, String) {
        (
            self.thread.as_ref().is_some_and(|t| !t.is_finished())
                && self.health.load(Ordering::Acquire) == 3,
            "Loopback 9081".into(),
        )
    }
}
impl Drop for Listener {
    fn drop(&mut self) {
        if let Some(tx) = self.stop.take() {
            let _ = tx.send(());
        }
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}
