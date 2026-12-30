//! Async HTTP transport and scheduler for NovaGatewayService.
//! The scheduler below only receives slots from authorized service pools.
#![deny(unsafe_op_in_unsafe_fn)]

mod pressure;
mod transport;

use std::sync::Arc;
use std::time::{Duration, Instant};

const CAPACITY: usize = 128;
const UNAVAILABLE: u32 = u32::MAX;

#[derive(Clone, Copy, Default)]
#[repr(C)]
pub struct Candidate {
    term: u64,
    revision: u64,
    slot: u32,
    weight: u32,
}

#[derive(Default, Clone, Copy)]
struct Node {
    generation: (u64, u64),
    in_flight: u32,
    latency_us: u64,
    observations: u8,
    credit: i64,
    failures: u8,
    blocked_until: Option<Instant>,
}

struct Pool {
    nodes: [Node; CAPACITY],
    limit: u32,
}

impl Pool {
    fn new(limit: u32) -> Self {
        Self {
            nodes: [Node::default(); CAPACITY],
            limit,
        }
    }

    fn reserve(&mut self, candidates: &[Candidate], now: Instant) -> u32 {
        // Smooth weighted round-robin, with each share reduced by both
        // outstanding work and measured latency. The floor keeps LAN jitter
        // insignificant. Collect two observations before applying a penalty.
        let mut selected = UNAVAILABLE;
        let mut best = i64::MIN;
        let mut total = 0;
        for row in candidates {
            let node = &mut self.nodes[row.slot as usize];
            let generation = (row.term, row.revision);
            if node.generation != generation {
                *node = Node {
                    generation,
                    ..Node::default()
                };
            }
            if node.in_flight >= self.limit
                || node
                    .blocked_until
                    .is_some_and(|until| now < until || node.in_flight > 0)
            {
                continue;
            }
            let latency = if node.observations < 2 {
                10_000
            } else {
                node.latency_us.max(10_000)
            };
            let cost = latency * (u64::from(node.in_flight) + 1);
            let weight = if node.failures == 0 { row.weight } else { 1 };
            let share = (u64::from(weight) * 1_000_000_000 / cost).max(1) as i64;
            // Keep historical credit bounded when the available set changes.
            node.credit = node.credit.clamp(-2_000_000_000, 2_000_000_000) + share;
            total += share;
            if node.credit > best {
                selected = row.slot;
                best = node.credit;
            }
        }
        if selected != UNAVAILABLE {
            let node = &mut self.nodes[selected as usize];
            node.credit -= total;
            node.in_flight += 1;
        }
        selected
    }

    fn finish(&mut self, row: Candidate, latency_us: u64, failed: bool, now: Instant) {
        let node = &mut self.nodes[row.slot as usize];
        if node.generation != (row.term, row.revision) || node.in_flight == 0 {
            return; // A late response from a replaced instance.
        }
        node.in_flight -= 1;
        if failed {
            node.credit = 0;
            node.failures = (node.failures + 1).min(6);
            node.blocked_until = Some(now + Duration::from_millis(200 << (node.failures - 1)));
        } else {
            // A pre-failure in-flight response must not close the breaker early.
            if node.blocked_until.is_some_and(|until| now < until) {
                return;
            }
            node.failures = 0;
            node.blocked_until = None;
            let sample = latency_us.clamp(1, 30_000_000);
            node.latency_us = if node.observations == 0 {
                sample
            } else {
                (node.latency_us * 7 + sample) / 8
            };
            node.observations = node.observations.saturating_add(1);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(slot: u32) -> Candidate {
        Candidate {
            term: 1,
            revision: 1,
            weight: 100,
            slot,
        }
    }

    #[test]
    fn proportional_rollout() {
        let now = Instant::now();
        let mut pool = Pool::new(8);
        let rows = [
            row(0),
            Candidate {
                weight: 25,
                ..row(1)
            },
        ];
        let mut counts = [0usize; 2];
        for _ in 0..500 {
            let slot = pool.reserve(&rows, now) as usize;
            pool.finish(rows[slot], 1000, false, now);
            counts[slot] += 1;
        }
        assert_eq!(counts, [400, 100]);
    }

    #[test]
    fn prefers_healthy_fast_nodes_while_sampling_the_slow_one() {
        let now = Instant::now();
        let mut pool = Pool::new(8);
        let rows = [row(0), row(1)];
        let mut counts = [0usize; 2];
        for _ in 0..1000 {
            let slot = pool.reserve(&rows, now) as usize;
            pool.finish(rows[slot], [5000, 500000][slot], false, now);
            counts[slot] += 1;
        }
        assert!(counts[1] > 4 && counts[1] < 30, "{counts:?}");
    }

    #[test]
    fn bounded_outstanding_work_and_one_recovery_probe() {
        let now = Instant::now();
        let mut pool = Pool::new(2);
        let rows = [row(0)];
        assert_eq!(pool.reserve(&rows, now), 0);
        assert_eq!(pool.reserve(&rows, now), 0);
        assert_eq!(pool.reserve(&rows, now), UNAVAILABLE);
        pool.finish(rows[0], 10, true, now);
        pool.finish(rows[0], 11, false, now);
        assert_eq!(pool.reserve(&rows, now), UNAVAILABLE);
        let later = now + Duration::from_secs(1);
        assert_eq!(pool.reserve(&rows, later), 0);
        assert_eq!(pool.reserve(&rows, later), UNAVAILABLE);
        pool.finish(rows[0], 20, false, later);
        assert_eq!(pool.reserve(&rows, later), 0);
        assert_eq!(pool.reserve(&rows, later), 0);
    }

    #[test]
    fn late_completion_cannot_penalize_replacement() {
        let now = Instant::now();
        let mut pool = Pool::new(1);
        let old = row(0);
        let new = Candidate { revision: 2, ..old };
        assert_eq!(pool.reserve(&[old], now), 0);
        assert_eq!(pool.reserve(&[new], now), 0);
        pool.finish(old, 500000, true, now);
        assert_eq!(pool.reserve(&[new], now), UNAVAILABLE);
        pool.finish(new, 1, false, now);
        assert_eq!(pool.reserve(&[new], now), 0);
    }
}

mod catalog;
mod deployment;
mod http;
mod input;
mod local;
mod mesh;
mod provider;
mod workload;

use celestia_sdk::dependencies::{Dependencies, Extension};
use http::{origin_ok, send, send_with_ca};
use hyper::{header, HeaderMap};
use input::{bearer, parse_input, read_json};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::Mutex;
type Req = hyper::Request<Vec<u8>>;
type Reply = hyper::Response<Vec<u8>>;
type Result<T> = std::result::Result<T, Fault>;

#[derive(Debug)]
struct Fault {
    status: u16,
    code: String,
    message: String,
    details: Value,
    headers: HeaderMap,
}
impl Fault {
    fn new(status: u16, id: &str, message: &str) -> Self {
        Self {
            status,
            code: id.into(),
            message: message.into(),
            details: Value::Null,
            headers: HeaderMap::new(),
        }
    }
    fn response(self) -> Reply {
        let mut error = json!({"code":self.code,"message":self.message});
        if !self.details.is_null() {
            error["details"] = self.details
        }
        let mut res = json_reply(
            self.status,
            json!({"version":1,"schema_version":1,"error":error}),
        );
        res.headers_mut().extend(self.headers);
        if self.status == 401 {
            res.headers_mut().insert(
                header::WWW_AUTHENTICATE,
                hyper::header::HeaderValue::from_static("Bearer"),
            );
        }
        res
    }
}
impl From<Fault> for String {
    fn from(f: Fault) -> String {
        f.message
    }
}
fn env(name: &str) -> String {
    std::env::var(name).unwrap_or_default()
}
fn setting(name: &str, otherwise: &str) -> String {
    let s = env(name);
    if s.is_empty() {
        otherwise.into()
    } else {
        s
    }
}
fn invalid() -> Fault {
    Fault::new(503, "invalid_settings", "Invalid gateway configuration.")
}
fn number(name: &str, default: usize, min: usize, max: usize) -> Result<usize> {
    let s = env(name);
    if s.is_empty() {
        return Ok(default);
    }
    s.parse()
        .ok()
        .filter(|v| (min..=max).contains(v))
        .ok_or_else(invalid)
}
fn json_reply(code: u16, body: Value) -> Reply {
    hyper::Response::builder()
        .status(code)
        .header(header::CONTENT_TYPE, "application/json; charset=utf-8")
        .header(header::CACHE_CONTROL, "no-store")
        .header("X-Content-Type-Options", "nosniff")
        .body(body.to_string().into_bytes())
        .expect("validated response status")
}

struct App {
    environment: String,
    deployment: String,
    shard: String,
    primary: String,
    authority: String,
    credential: String,
    default_host: String,
    control: Option<mesh::Bridge>,
    published: bool,
    catalog: catalog::Catalog,
    routes: deployment::Routes,
    workload: workload::Store,
    provider: provider::Provider,
    client: http::Http,
    pinned: Mutex<HashMap<String, http::Http>>,
}

impl App {
    fn new(descriptor: &str) -> Result<Self> {
        let environment = setting("GATEWAY_CATALOG_ENVIRONMENT", "production");
        let deployment = setting("GATEWAY_CATALOG_DEPLOYMENT", "release");
        let shard = env("GATEWAY_SHARD");
        let default_host = env("GATEWAY_DEFAULT_HOST");
        let authority = env("GATEWAY_AUTHORITY_URL");
        let authority = authority
            .strip_suffix('/')
            .unwrap_or(&authority)
            .to_string();
        let internal = env("GATEWAY_ALLOW_INTERNAL_HTTP") == "true";
        let primary = env("GATEWAY_PRIMARY_CATALOG_URL");
        let primary = primary
            .strip_suffix("/catalog")
            .filter(|s| origin_ok(s) || (internal && *s == "http://celestia-primary:19080"))
            .unwrap_or("")
            .to_string();
        if !matches!(
            environment.as_str(),
            "production" | "staging" | "development"
        ) || !matches!(
            deployment.as_str(),
            "release" | "beta" | "alpha" | "testing"
        ) || !(origin_ok(&authority) || (internal && authority == "http://auth-api:8080"))
            || shard.len() > 128
            || !shard
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._:-".contains(&c))
        {
            return Err(invalid());
        }
        let path = env("INFRA_AUTHORITY_TOKEN_FILE");
        let meta = std::fs::metadata(&path).map_err(|_| invalid())?;
        if !meta.is_file() || meta.len() > 64 {
            return Err(invalid());
        }
        let credential = std::fs::read_to_string(path)
            .map_err(|_| invalid())?
            .trim_end()
            .to_string();
        if credential.len() != 43
            || !credential
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
        {
            return Err(invalid());
        }
        let routes = deployment::Routes::new(&environment, &deployment, &default_host)?;
        let catalog = catalog::Catalog::new(descriptor, &environment, &deployment)?;
        let workload = workload::Store::new(&shard)?;
        Ok(Self {
            environment,
            deployment,
            shard,
            primary,
            authority,
            credential,
            control: mesh::Bridge::load(&default_host)?,
            default_host,
            published: env("GATEWAY_AUTH_PUBLISHED_ROUTING_ENABLED") == "1",
            catalog,
            routes,
            workload,
            provider: provider::Provider::new()?,
            client: http::client("", internal)?,
            pinned: Default::default(),
        })
    }
}
async fn gateway_read(app: &App, req: &Req) -> Result<Reply> {
    match req.uri().path() {
        "/gateway/v1/status" => {
            let mut ready = json!({"version":1,"schema_version":1,"status":"ready"});
            if let Some(stats) = app.routes.metrics() {
                ready["routing"] = stats
            }
            let mut reply = json_reply(200, ready);
            if !app.shard.is_empty() {
                app.workload.identify(reply.headers_mut())?;
                for (key, value) in [
                    ("x-nova-environment", &app.environment),
                    ("x-nova-deployment", &app.deployment),
                    ("x-nova-shard", &app.shard),
                ] {
                    reply
                        .headers_mut()
                        .insert(key, value.parse().map_err(|_| invalid())?);
                }
            }
            Ok(reply)
        }
        "/gateway/v1/schema" => Ok(json_reply(200, workload::schema())),
        catalog::INFRA_PATH => catalog::infrastructure(app),
        _ => catalog::root(app, req).await,
    }
}
async fn dispatch(app: &App, req: &Req) -> Result<Reply> {
    let unknown = || Fault::new(404, "unknown_route", "The endpoint does not exist.");
    if req.uri().path() != mesh::PATH {
        if let Some(result) = deployment::route(app, req).await {
            return result;
        }
    }
    let host = req.headers()[header::HOST]
        .to_str()
        .map_err(|_| unknown())?
        .to_ascii_lowercase();
    if !app.default_host.is_empty()
        && host != app.default_host
        && host != format!("{}:443", app.default_host)
    {
        return Err(unknown());
    }
    let path = req.uri().path();
    if app.published && path.starts_with("/api/auth/v1/") {
        return catalog::deployment_auth(app, req, &app.authority, None).await;
    }
    if req.uri().query().is_some() && path != "/" {
        return Err(unknown());
    }
    if path == mesh::PATH {
        return app.control.as_ref().ok_or_else(unknown)?.post(req).await;
    }
    let get = matches!(
        path,
        "/" | "/gateway/v1/status" | "/gateway/v1/schema" | catalog::INFRA_PATH
    );
    let command = matches!(path, "/gateway/v1/query" | "/gateway/v1/command");
    let provider = matches!(path, provider::VERIFY_PATH | provider::ACTION_PATH);
    if !get && !command && !provider {
        return Err(unknown());
    }
    if if get {
        !matches!(req.method().as_str(), "GET" | "HEAD")
    } else {
        req.method() != hyper::Method::POST
    } {
        let mut fault = Fault::new(
            405,
            "method_not_allowed",
            "The endpoint requires a different HTTP method.",
        );
        fault.headers.insert(
            header::ALLOW,
            hyper::header::HeaderValue::from_static(if get { "GET, HEAD" } else { "POST" }),
        );
        return Err(fault);
    }
    if get {
        gateway_read(app, req).await
    } else if command {
        workload::execute(app, req).await
    } else {
        provider::execute(app, req).await
    }
}

pub struct Gateway {
    workload: Option<transport::Listener>,
    local: Option<local::Listener>,
}
impl Gateway {
    pub fn start_with(
        descriptor: &str,
        host: Option<Dependencies>,
    ) -> std::result::Result<Self, String> {
        // The standalone test host is separate from the Celestia extension.
        let valve = host.map(celestia_sdk::valve::Valve::required).transpose()?;
        let workload = if !env("GATEWAY_STATE_DIRECTORY").is_empty() {
            let app = Arc::new(App::new(descriptor)?);
            let mut cert = env("GATEWAY_TLS_CERT_FILE");
            let mut key = env("GATEWAY_TLS_KEY_FILE");
            let scope = env("GATEWAY_TLS_SCOPE");
            if !scope.is_empty() {
                if !matches!(scope.as_str(), "internal" | "public")
                    || app.default_host.is_empty()
                    || !cert.is_empty()
                    || !key.is_empty()
                {
                    return Err("Invalid managed TLS configuration".into());
                }
                let response = host
                    .ok_or("TLS requires KeyForge")?
                    .call(
                        "keyforge",
                        "certificate.ensure.v1",
                        json!({"scope":scope,"hostname":app.default_host})
                            .to_string()
                            .as_bytes(),
                        8192,
                    )
                    .map_err(|_| "TLS certificate unavailable")?;
                let paths = read_json(&response)?;
                cert = paths["chain"].as_str().ok_or("Missing TLS chain")?.into();
                key = paths["key"].as_str().ok_or("Missing TLS key")?.into();
                if cert.is_empty() || key.is_empty() {
                    return Err("Missing TLS material".into());
                }
            }
            Some(transport::Listener::start(app, &cert, &key, valve)?)
        } else {
            None
        };
        let local = if env("CELESTIA_LOCAL_INTEGRATION") == "1" {
            Some(local::Listener::start(
                host.ok_or("Firewall service required")?,
                valve.ok_or("ValveCore required")?,
            )?)
        } else {
            None
        };
        Ok(Self { workload, local })
    }
}
impl Extension for Gateway {
    fn start(host: Dependencies) -> std::result::Result<Self, String> {
        let descriptor = host
            .call("self", "descriptor.path.v1", b"", 8192)
            .map_err(|_| "Descriptor unavailable")?;
        Self::start_with(
            std::str::from_utf8(&descriptor).map_err(|_| "Descriptor encoding")?,
            Some(host),
        )
    }
    fn health(&self) -> (bool, String) {
        let mut ok = true;
        let mut parts = Vec::new();
        if let Some(s) = &self.workload {
            let (live, msg) = s.health();
            ok &= live;
            parts.push(msg)
        }
        if let Some(s) = &self.local {
            let (live, msg) = s.health();
            ok &= live;
            parts.push(msg)
        }
        (ok && !parts.is_empty(), parts.join(" "))
    }
}
celestia_sdk::export_extension!(Gateway);
