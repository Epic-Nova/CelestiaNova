//! Only a local inventory selects upstream origins. The registry admits slots
//! in that inventory and changes their weight. No request waits for a refresh.
use crate::{
    bearer, env, gateway_read, json_reply, number, origin_ok, read_json, send, App, Candidate,
    Fault, Pool, Reply, Req, Result, UNAVAILABLE,
};
use hyper::{header, Request};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashSet};
use std::sync::{
    atomic::{AtomicU64, Ordering::Relaxed},
    Arc, Mutex,
};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const LIMIT: usize = 64 * 1024;
const MAX: usize = 128;

fn invalid() -> Fault {
    Fault::new(
        503,
        "instance_unavailable",
        "Invalid deployment inventory or registry.",
    )
}
fn unavailable() -> Fault {
    Fault::new(
        503,
        "instance_unavailable",
        "The deployment instance or its authorization service is unavailable.",
    )
}
fn check(ok: bool) -> Result<()> {
    if ok {
        Ok(())
    } else {
        Err(invalid())
    }
}
fn text(v: &Value) -> Result<&str> {
    v.as_str().ok_or_else(invalid)
}
fn uint(v: &Value) -> Result<u64> {
    v.as_u64().ok_or_else(invalid)
}
fn identifier(v: &Value) -> Result<&str> {
    let s = text(v)?;
    check(
        s.len() <= 64
            && s.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'_')),
    )?;
    Ok(s)
}
fn entries<'a>(v: &'a Value, field: &str, optional: bool) -> Result<&'a [Value]> {
    if optional && v.get(field).is_none() {
        return Ok(&[]);
    }
    v[field]
        .as_array()
        .filter(|a| a.len() <= MAX)
        .map(Vec::as_slice)
        .ok_or_else(invalid)
}
fn label(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 63
        && !s.starts_with('-')
        && !s.ends_with('-')
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}
pub fn canonical(host: &str) -> bool {
    host.len() <= 253
        && host.split('.').all(label)
        && host
            .rsplit_once('.')
            .is_some_and(|(_, last)| last.bytes().any(|b| b.is_ascii_lowercase()))
}
fn sandbox(s: &str) -> Option<&'static str> {
    match s {
        "production" => Some("yukichans-empire"),
        "staging" => Some("akiras-harbor"),
        "development" => Some("sakuras-playtime"),
        _ => None,
    }
}
fn release(s: &str) -> Option<&'static str> {
    match s {
        "release" => Some("hikarukuns-path"),
        "beta" => Some("satoshis-venture"),
        "alpha" => Some("akitos-genesis"),
        "testing" => Some("satorus-laboratory"),
        _ => None,
    }
}
fn hostname(service: &str, environment: &str, host: &str, deployment: &str) -> Option<String> {
    if !label(service) || !label(host) {
        return None;
    }
    Some(format!(
        "{service}.{}.{host}.{}.epicnova.net",
        sandbox(environment)?,
        release(deployment)?
    ))
}
pub fn deployed_origin(
    service: &str,
    environment: &str,
    host: &str,
    deployment: &str,
) -> Option<String> {
    if host.starts_with("cmd-") {
        return None;
    }
    Some(format!(
        "https://{}",
        hostname(service, environment, host, deployment)?
    ))
}
// Reserve legacy branch authorities too, so invalid names cannot fall through.
fn branch(host: &str) -> bool {
    let Some((_, tail)) = host
        .strip_suffix(".epicnova.net")
        .and_then(|s| s.split_once('.'))
    else {
        return false;
    };
    let deployment = |s: &str| {
        matches!(
            s,
            "hikarukuns-path" | "satoshis-venture" | "akitos-genesis" | "satorus-laboratory"
        )
    };
    let first = tail.split('.').next().unwrap_or_default();
    matches!(
        first,
        "yukichans-empire" | "akiras-harbor" | "sakuras-playtime"
    ) || deployment(first)
        || deployment(tail.rsplit('.').next().unwrap_or_default())
}

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
enum Surface {
    Gateway,
    Primary,
    Auth,
    Cdn,
}
fn service(id: &str) -> Result<(Surface, &'static str, &'static str)> {
    match id {
        "novagatewayservice" => Ok((Surface::Gateway, "gateway", "http://gateway-runtime:8090")),
        "celestia-primary" => Ok((Surface::Primary, "primary", "http://celestia-primary:19080")),
        "auth-api" => Ok((Surface::Auth, "auth", "http://auth-api:8080")),
        "novacdnservice" => Ok((Surface::Cdn, "cdn", "http://cdn:8091")),
        _ => Err(invalid()),
    }
}
struct Instance {
    id: String,
    service: String,
    surface: Surface,
    upstream: String,
}
#[derive(Default)]
struct Registry {
    commands: BTreeMap<String, (String, String)>,
    shared: BTreeMap<String, (Surface, bool)>,
    hosts: BTreeMap<String, usize>,
    targets: Vec<Instance>,
}
impl Registry {
    fn parse(doc: &Value, environment: &str, deployment: &str, http: bool) -> Result<Self> {
        check(uint(&doc["schema_version"])? == 1)?;
        let mut registry = Self::default();
        for row in entries(doc, "local_commands", true)? {
            check(row.as_object().is_some_and(|o| o.len() == 4))?;
            let id = identifier(&row["id"])?;
            let sid = identifier(&row["service"])?;
            service(sid)?;
            let host = identifier(&row["host_id"])?;
            let dest = identifier(&row["command_host_id"])?;
            check(label(id) && !host.starts_with("cmd-") && dest == format!("cmd-{host}"))?;
            let name = |node| hostname(sid, "development", node, "testing").ok_or_else(invalid);
            check(
                registry
                    .commands
                    .insert(name(host)?, (id.into(), name(dest)?))
                    .is_none(),
            )?;
        }
        let mut shared = HashSet::new();
        for row in entries(doc, "shared_routes", true)? {
            let host = text(&row["hostname"])?;
            let e = text(&row["environment"])?;
            let d = text(&row["deployment"])?;
            let (surface, ..) = service(identifier(&row["service"])?)?;
            let scope = e == environment && d == deployment;
            check(
                canonical(host)
                    && !branch(host)
                    && sandbox(e).is_some()
                    && release(d).is_some()
                    && registry
                        .shared
                        .insert(host.into(), (surface, scope))
                        .is_none(),
            )?;
            if scope {
                shared.insert(surface);
            }
        }
        let mut targets = BTreeMap::new();
        let mut identities = HashSet::new();
        for row in entries(doc, "instances", false)? {
            let Some(route) = row.get("route") else {
                continue;
            };
            let e = text(&route["environment"])?;
            let d = text(&route["deployment"])?;
            let sid = identifier(&row["service"])?;
            let id = identifier(&row["id"])?;
            let host = identifier(&row["host_id"])?;
            let origin = deployed_origin(sid, e, host, d).ok_or_else(invalid)?;
            let authority = &origin[8..];
            check(
                label(id)
                    && text(&route["public_origin"])? == origin
                    && !registry.commands.contains_key(authority),
            )?;
            if (e, d) != (environment, deployment) {
                continue;
            }
            let (surface, probe, compose) = service(sid)?;
            let upstream = text(&route["upstream"])?;
            check(identifier(&row["probe"])? == probe && upstream.len() <= 240)?;
            if !(http && upstream == compose) {
                check(upstream.starts_with("https://") && origin_ok(upstream))?;
                let auth = upstream[8..].to_ascii_lowercase();
                let name = auth
                    .split(':')
                    .next()
                    .unwrap_or_default()
                    .trim_end_matches('.');
                check(!branch(name) && !registry.shared.contains_key(name))?;
            }
            check(!shared.contains(&surface) || identities.insert((surface, id)))?;
            let target = Instance {
                id: id.into(),
                service: sid.into(),
                surface,
                upstream: upstream.into(),
            };
            check(targets.insert(authority.to_owned(), target).is_none())?;
        }
        for (host, target) in targets {
            registry.hosts.insert(host, registry.targets.len());
            registry.targets.push(target);
        }
        Ok(registry)
    }
}

type Version = (u64, u64);
#[derive(Default)]
struct Snapshot {
    version: Option<Version>,
    owner: String,
    until: u64,
    expires: Option<Instant>,
    groups: [Vec<Candidate>; 4],
}
impl Snapshot {
    fn supersedes(&self, prior: &Self, versioned: bool) -> bool {
        self.version >= prior.version
            && (!versioned
                || self.version.map(|v| v.0) != prior.version.map(|v| v.0)
                || self.owner == prior.owner)
    }
}
fn epoch() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(u64::MAX, |d| d.as_secs())
}
impl Registry {
    fn eligibility(
        &self,
        doc: &Value,
        environment: &str,
        deployment: &str,
        versioned: bool,
    ) -> Result<Snapshot> {
        check(
            uint(&doc["schema_version"])? == 1
                && text(&doc["environment"])? == environment
                && text(&doc["deployment"])? == deployment,
        )?;
        let mut out = Snapshot::default();
        let mut ids = HashSet::new();
        if versioned
            || ["term", "revision", "valid_until"]
                .iter()
                .any(|&k| doc.get(k).is_some())
        {
            let term = uint(&doc["term"])?;
            let revision = uint(&doc["revision"])?;
            out.version = Some((term, revision));
            out.until = uint(&doc["valid_until"])?;
            let now = epoch();
            check(out.until > now)?;
            if versioned {
                check(term > 0 && revision > 0 && out.until <= now.saturating_add(15))?;
                out.owner = identifier(&doc["primary"])?.into();
            }
        }
        let mut slots = vec![None; self.targets.len()];
        for row in entries(doc, "instances", false)? {
            let sid = identifier(&row["service"])?;
            let id = identifier(&row["id"])?;
            check(ids.insert((sid, id)))?;
            let origin = text(&row["public_origin"])?;
            if deployed_origin(sid, environment, identifier(&row["host_id"])?, deployment)
                .as_deref()
                != Some(origin)
            {
                continue;
            }
            let Some(&slot) = self.hosts.get(&origin[8..]) else {
                continue;
            };
            let instance = &self.targets[slot];
            if instance.id != id || instance.service != sid {
                continue;
            }
            let mut item = Candidate {
                term: out.version.map_or(0, |v| v.0),
                revision: 0,
                slot: slot as u32,
                weight: 100,
            };
            if out.version.is_some()
                || ["weight", "update_phase", "instance_revision"]
                    .iter()
                    .any(|&k| row.get(k).is_some())
            {
                let weight = uint(&row["weight"])?;
                check((1..=100).contains(&weight))?;
                item.weight = weight as u32;
                item.revision = uint(&row["instance_revision"])?;
                match text(&row["update_phase"])? {
                    "warming" | "draining" | "offline" => continue,
                    "ready" => (),
                    _ => return Err(invalid()),
                }
            }
            slots[slot] = Some(item);
        }
        for item in slots.into_iter().flatten() {
            out.groups[self.targets[item.slot as usize].surface as usize].push(item);
        }
        Ok(out)
    }
}

#[derive(Default)]
struct Metrics {
    selected: AtomicU64,
    unavailable: AtomicU64,
    upstream_failures: AtomicU64,
    refreshes: AtomicU64,
    refresh_failures: AtomicU64,
}
pub struct Routes {
    registry: Registry,
    state: Mutex<Snapshot>,
    pools: [Mutex<Pool>; 4],
    metrics: Metrics,
    dev_port: String,
    readers: Vec<String>,
    interval: Duration,
    budget: Duration,
    age: Duration,
    require_revision: bool,
}
fn readers(input: &str) -> Result<Vec<String>> {
    if input.is_empty() {
        return Ok(Vec::new());
    }
    check(input.len() <= 4096)?;
    let mut list = Vec::new();
    let mut seen = HashSet::new();
    for origin in input.split(',') {
        let origin = origin.to_ascii_lowercase();
        check(
            list.len() < 8
                && origin.len() <= 300
                && origin.starts_with("https://")
                && origin_ok(&origin),
        )?;
        let authority = origin[8..]
            .parse::<hyper::http::uri::Authority>()
            .map_err(|_| invalid())?;
        let port = authority.port_u16().unwrap_or(443);
        if authority.as_str() != authority.host() {
            check(authority.as_str() == format!("{}:{port}", authority.host()))?;
        }
        check(seen.insert((authority.host().to_string(), port)))?;
        list.push(origin);
    }
    Ok(list)
}
impl Routes {
    pub fn new(environment: &str, deployment: &str, default_host: &str) -> Result<Self> {
        let http = env("GATEWAY_ALLOW_INTERNAL_HTTP") == "true";
        let path = env("GATEWAY_INSTANCE_ROUTES_FILE");
        let registry = if path.is_empty() {
            Registry::default()
        } else {
            use std::io::Read;
            let file = std::fs::File::open(&path).map_err(|_| invalid())?;
            let info = file.metadata().map_err(|_| invalid())?;
            check(info.is_file() && info.len() <= LIMIT as u64)?;
            let mut bytes = Vec::with_capacity(info.len() as usize);
            file.take((LIMIT + 1) as u64)
                .read_to_end(&mut bytes)
                .map_err(|_| invalid())?;
            check(bytes.len() == info.len() as usize)?;
            Registry::parse(&read_json(&bytes)?, environment, deployment, http)?
        };
        check(
            default_host.is_empty()
                || (canonical(default_host)
                    && !branch(default_host)
                    && !registry.shared.contains_key(default_host)),
        )?;
        let dev_port = if http
            && environment == "development"
            && !env("GATEWAY_INSTANCE_DEV_HTTP_PORT").is_empty()
        {
            format!(
                ":{}",
                number("GATEWAY_INSTANCE_DEV_HTTP_PORT", 0, 1, 65535)?
            )
        } else {
            String::new()
        };
        let ms = |key: &str, val, lo, hi| {
            number(key, val, lo, hi).map(|n| Duration::from_millis(n as u64))
        };
        let interval = ms("GATEWAY_ROUTING_REFRESH_MS", 250, 50, 2000)?;
        let budget = ms("GATEWAY_ROUTING_TIMEOUT_MS", 1000, 100, 5000)?;
        let age = ms("GATEWAY_ROUTING_MAX_AGE_MS", 1500, 150, 10000)?;
        let limit = number("GATEWAY_ROUTING_MAX_INFLIGHT", 64, 1, 256)? as u32;
        check(registry.shared.is_empty() || interval + budget <= age)?;
        Ok(Self {
            registry,
            state: Mutex::new(Snapshot::default()),
            pools: std::array::from_fn(|_| Mutex::new(Pool::new(limit))),
            metrics: Metrics::default(),
            dev_port,
            interval,
            budget,
            age,
            readers: readers(&env("GATEWAY_ROUTING_READERS"))?,
            require_revision: number("GATEWAY_ROUTING_REQUIRE_REVISION", 0, 0, 1)? == 1,
        })
    }

    pub fn metrics(&self) -> Option<Value> {
        let m = &self.metrics;
        (!self.registry.shared.is_empty()).then(||json!({
            "selected":m.selected.load(Relaxed), "unavailable":m.unavailable.load(Relaxed),
            "upstream_failures":m.upstream_failures.load(Relaxed),
            "refreshes":m.refreshes.load(Relaxed),"refresh_failures":m.refresh_failures.load(Relaxed)
        }))
    }
    fn select(&self, surface: Surface) -> Option<Lease<'_>> {
        let state = self.state.lock().ok()?;
        let now = Instant::now();
        if state.expires.is_none_or(|t| t <= now) || (state.until != 0 && state.until <= epoch()) {
            return None;
        }
        let group = &state.groups[surface as usize];
        let pool = &self.pools[surface as usize];
        let slot = pool.lock().ok()?.reserve(group, now);
        if slot == UNAVAILABLE {
            return None;
        }
        let row = group.iter().find(|r| r.slot == slot)?;
        self.metrics.selected.fetch_add(1, Relaxed);
        Some(Lease {
            row: *row,
            pool,
            started: now,
            failed: true,
        })
    }

    async fn load(&self, app: &App, origin: &str, sent: Instant, timeout: Duration) -> Result<()> {
        let doc = fetch(app, origin, "/routing/eligibility", timeout).await?;
        let versioned = !self.readers.is_empty();
        let mut next =
            self.registry
                .eligibility(&doc, &app.environment, &app.deployment, versioned)?;
        let now = Instant::now();
        let mut state = self.state.lock().map_err(|_| invalid())?;
        check(
            (!self.require_revision || next.version.is_some())
                && next.supersedes(&state, versioned)
                && now < sent + self.budget,
        )?;
        next.expires = Some(if versioned { now } else { sent } + self.age);
        *state = next;
        Ok(())
    }
}

struct Lease<'a> {
    row: Candidate,
    pool: &'a Mutex<Pool>,
    started: Instant,
    failed: bool,
}
impl Drop for Lease<'_> {
    fn drop(&mut self) {
        if let Ok(mut pool) = self.pool.lock() {
            pool.finish(
                self.row,
                self.started.elapsed().as_micros() as u64,
                self.failed,
                Instant::now(),
            );
        }
    }
}

struct Rotation {
    cursor: usize,
    good: Option<usize>,
    retry: Vec<Instant>,
}
impl Rotation {
    async fn refresh(&mut self, app: &App) {
        let routes = &app.routes;
        routes.metrics.refreshes.fetch_add(1, Relaxed);
        let sent = Instant::now();
        let count = self.retry.len();
        let mut tried = 0;
        let attempts = count.min(2);
        // Keep the second try for the last known working reader.
        for _ in 0..count {
            let now = Instant::now();
            if tried >= attempts || now >= sent + routes.budget {
                break;
            }
            let idx = if let Some(good) = self.good.filter(|&i| tried > 0 && self.retry[i] <= now) {
                good
            } else {
                let idx = self.cursor;
                self.cursor = (self.cursor + 1) % count;
                idx
            };
            if self.retry[idx] > now {
                continue;
            }
            tried += 1;
            let source = routes.readers.get(idx).unwrap_or(&app.primary);
            if routes
                .load(app, source, sent, routes.budget / attempts as u32)
                .await
                .is_ok()
            {
                self.good = Some(idx);
                return;
            }
            if count > 1 {
                self.retry[idx] = Instant::now() + routes.interval * 2;
            }
        }
        routes.metrics.refresh_failures.fetch_add(1, Relaxed);
        // Retain the high-water mark, close the admission gate.
        if let Ok(mut state) = routes.state.lock() {
            state.expires = None;
        }
    }
}

pub async fn start(app: Arc<App>) {
    if app.routes.registry.shared.is_empty() {
        return;
    }
    let n = app.routes.readers.len().max(1);
    let cursor = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .subsec_nanos() as usize
        % n;
    let mut rotation = Rotation {
        cursor,
        good: None,
        retry: vec![Instant::now(); n],
    };
    let mut next = Instant::now() + app.routes.interval;
    rotation.refresh(&app).await;
    tokio::spawn(async move {
        loop {
            tokio::time::sleep_until(next.into()).await;
            next = Instant::now() + app.routes.interval;
            rotation.refresh(&app).await;
        }
    });
}

async fn fetch(app: &App, origin: &str, path: &str, timeout: Duration) -> Result<Value> {
    let req = Request::get(path)
        .header(header::ACCEPT, "application/json")
        .body(Vec::new())
        .map_err(|_| invalid())?;
    let reply = send(app, origin, req, timeout.as_millis() as u64, LIMIT)
        .await
        .map_err(|_| unavailable())?;
    if reply.status().is_client_error() {
        return Err(Fault::new(
            reply.status().as_u16(),
            "instance_request_denied",
            "The deployment instance rejected the request.",
        ));
    }
    let ty = reply
        .headers()
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or_default();
    check(
        reply.status().as_u16() == 200
            && (ty.eq_ignore_ascii_case("application/json")
                || ty.eq_ignore_ascii_case("application/json; charset=utf-8")),
    )?;
    read_json(reply.body()).map_err(|_| invalid())
}

async fn verify(app: &App, req: &Req, id: &str, local: bool) -> Result<String> {
    let token = bearer(req).map_err(|_| {
        Fault::new(
            401,
            "unauthenticated",
            "A valid Auth API bearer is required.",
        )
    })?;
    let (environment, deployment) = if local {
        ("development", "testing")
    } else {
        (app.environment.as_str(), app.deployment.as_str())
    };
    let mut input = json!({"instance_id":id,"environment":environment,"deployment":deployment});
    if !app.shard.is_empty() {
        input["shard"] = json!(app.shard);
    }
    let query = Request::post("/api/v1/internal/deployment/verify")
        .header(header::ACCEPT, "application/json")
        .header(header::CONTENT_TYPE, "application/json")
        .header(header::AUTHORIZATION, format!("Bearer {token}"))
        .header("X-Infra-Authority", app.credential.as_str())
        .body(input.to_string().into_bytes())
        .map_err(|_| unavailable())?;
    let decision = send(app, &app.authority, query, 2000, LIMIT)
        .await
        .map_err(|_| unavailable())?;
    let allowed = match decision.status().as_u16() {
        401 | 403 | 422 => false,
        200 => read_json(decision.body()).map_err(|_| unavailable())?["allowed"]
            .as_bool()
            .ok_or_else(unavailable)?,
        _ => return Err(unavailable()),
    };
    if !allowed {
        return Err(Fault::new(
            403,
            "instance_access_forbidden",
            "The selected deployment requires a gateway bypass grant.",
        ));
    }
    Ok(token)
}

async fn dispatch(app: &App, req: &Req, target: &Instance, token: Option<&str>) -> Result<Reply> {
    if target.surface == Surface::Auth && app.published {
        return crate::catalog::deployment_auth(app, req, &target.upstream, token).await;
    }
    let missing = || {
        Fault::new(
            404,
            "unknown_route",
            "The instance has no published route at this path.",
        )
    };
    if !matches!(req.method().as_str(), "GET" | "HEAD")
        || req.uri().query().is_some()
        || !req.body().is_empty()
    {
        return Err(missing());
    }
    let path = match (target.surface, req.uri().path()) {
        (Surface::Cdn, "/" | "/api/cdn/v1/status") => "/v1/cdn/status",
        (Surface::Primary, "/" | "/status") => "/status",
        (Surface::Gateway, path @ ("/" | "/gateway/v1/status" | "/gateway/v1/schema")) => {
            if target.upstream == "http://gateway-runtime:8090" {
                return gateway_read(app, req).await;
            }
            path
        }
        _ => return Err(missing()),
    };
    let mut doc = fetch(app, &target.upstream, path, Duration::from_secs(2)).await?;
    if target.surface == Surface::Cdn {
        check(doc["schema_version"] == 1 && doc["status"] == "ready")?;
        doc = json!({"schema_version":1,"status":"ready"});
    }
    Ok(json_reply(200, doc))
}

async fn direct(app: &App, req: &Req, host: &str) -> Result<Reply> {
    let registry = &app.routes.registry;
    if let Some((id, dest)) = registry.commands.get(host) {
        verify(app, req, id, true).await?;
        if !matches!(req.method().as_str(), "GET" | "HEAD")
            || req.uri().path() != "/"
            || req.uri().query().is_some()
            || !req.body().is_empty()
        {
            return Err(Fault::new(
                400,
                "invalid_command_request",
                "Open the local command host at / with GET or HEAD.",
            ));
        }
        return hyper::Response::builder()
            .status(302)
            .header(header::CACHE_CONTROL, "private, no-store")
            .header("Referrer-Policy", "no-referrer")
            .header(header::LOCATION, format!("https://{dest}/"))
            .body(Vec::new())
            .map_err(|_| invalid());
    }
    let index = registry.hosts.get(host).ok_or_else(|| {
        Fault::new(
            404,
            "unknown_instance",
            "The instance is not registered at this host.",
        )
    })?;
    let target = &registry.targets[*index];
    let token = verify(app, req, &target.id, false).await?;
    dispatch(app, req, target, Some(&token)).await
}

pub async fn route(app: &App, req: &Req) -> Option<Result<Reply>> {
    let authority = req
        .headers()
        .get(header::HOST)?
        .to_str()
        .ok()?
        .to_ascii_lowercase();
    let host = authority.split(':').next()?.trim_end_matches('.');
    let port = &authority[host.len()..];
    let r = &app.routes;
    let allowed = port.is_empty() || port == ":443" || port == r.dev_port;
    if let Some(&(surface, scope)) = r.registry.shared.get(host) {
        if !scope || !allowed {
            return Some(Err(Fault::new(
                404,
                "unknown_route",
                "The deployment has no published route at this host.",
            )));
        }
        let Some(mut slot) = r.select(surface) else {
            r.metrics.unavailable.fetch_add(1, Relaxed);
            return Some(Err(Fault::new(
                503,
                "instance_unavailable",
                "No healthy instance is available for this deployment.",
            )));
        };
        let res = dispatch(app, req, &r.registry.targets[slot.row.slot as usize], None).await;
        slot.failed = match &res {
            Ok(reply) => reply.status().is_server_error(),
            Err(err) => err.status >= 500,
        };
        if slot.failed {
            r.metrics.upstream_failures.fetch_add(1, Relaxed);
        }
        return Some(res);
    }
    if branch(host) {
        return Some(direct(app, req, if allowed { host } else { &authority }).await);
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    const PUBLIC: &str = "https://auth-api.akiras-harbor.edge.satoshis-venture.epicnova.net";

    fn inventory() -> Value {
        json!({"schema_version":1,"shared_routes":[{"service":"auth-api","hostname":"auth.example.test",
            "environment":"staging","deployment":"beta"}],
            "instances":[{"id":"a","host_id":"edge","service":"auth-api","probe":"auth","route":{
                "public_origin":PUBLIC,"environment":"staging","deployment":"beta","upstream":"https://origin.test"}}]})
    }

    #[test]
    fn exclusively_local_allowlist() -> Result<()> {
        let mut cfg = inventory();
        let routes = Registry::parse(&cfg, "staging", "beta", false)?;
        assert_eq!(routes.targets.len(), 1);
        assert!(branch(&PUBLIC[8..]));
        assert!(branch("old.hikarukuns-path.epicnova.net"));
        assert!(!branch("auth.api.epicnova.net"));
        assert!(deployed_origin("auth-api", "development", "cmd-foo", "testing").is_none());
        for url in [
            "https://auth.example.test",
            "https://origin.test/path",
            PUBLIC,
            "http://auth-api:8080",
        ] {
            cfg["instances"][0]["route"]["upstream"] = json!(url);
            assert!(Registry::parse(&cfg, "staging", "beta", false).is_err());
        }
        assert!(Registry::parse(&cfg, "staging", "beta", true).is_ok());
        cfg["shared_routes"][0]["hostname"] = json!(&PUBLIC[8..]);
        assert!(Registry::parse(&cfg, "staging", "beta", true).is_err());
        Ok(())
    }

    #[test]
    fn readers_have_distinct_tls_origins() {
        assert!(readers("https://a.internal,https://b.internal:19080").is_ok());
        for input in [
            "http://a.internal",
            "https://a.internal/",
            "https://a.internal,https://A.internal:443",
            "https://a.internal:0443",
            "https://a.internal:70000",
        ] {
            assert!(readers(input).is_err());
        }
    }

    #[test]
    fn revisions_terms_and_update_filters() -> Result<()> {
        let registry = Registry::parse(&inventory(), "staging", "beta", false)?;
        let mut data = json!({"schema_version":1,"environment":"staging","deployment":"beta",
            "term":2,"revision":7,"primary":"p1","valid_until":epoch()+10,
            "instances":[{"service":"auth-api","id":"a","host_id":"edge","public_origin":PUBLIC,
                "weight":30,"instance_revision":8,"update_phase":"ready","upstream":"https://untrusted.test"}]});
        let read = |doc: &Value| registry.eligibility(doc, "staging", "beta", true);
        let current = read(&data)?;
        let group = &current.groups[Surface::Auth as usize];
        assert_eq!(group.len(), 1);
        assert_eq!(group[0].weight, 30);
        assert_eq!(
            registry.targets[group[0].slot as usize].upstream,
            "https://origin.test"
        );
        for phase in ["draining", "offline", "warming"] {
            data["instances"][0]["update_phase"] = json!(phase);
            assert!(read(&data)?.groups[Surface::Auth as usize].is_empty());
        }
        data["instances"][0]["update_phase"] = json!("ready");
        data["revision"] = json!(6);
        assert!(!read(&data)?.supersedes(&current, true));
        data["revision"] = json!(8);
        data["primary"] = json!("p2");
        assert!(!read(&data)?.supersedes(&current, true));
        data["term"] = json!(3);
        data["revision"] = json!(1);
        assert!(read(&data)?.supersedes(&current, true));
        data["valid_until"] = json!(epoch());
        assert!(read(&data).is_err());
        data["valid_until"] = json!(epoch() + 10);
        data["instances"][0]["weight"] = json!(0);
        assert!(read(&data).is_err());
        Ok(())
    }
}
