//! Projection of untrusted catalogs and per-request authorization of published Auth routes.
//! The short-lived discovery cache is metadata for GET / only. It never authorizes a request.
use crate::{bearer, json_reply, parse_input, read_json, send, App, Fault, Reply, Req, Result};
use hyper::{header, HeaderMap, Request, Response};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::Mutex;

pub const INFRA_PATH: &str = "/infrastructure/v1/catalog";
const EXTERNAL: &str = "/api/auth/v1/";
const INTERNAL: &str = "/api/v1/";
const DISCOVERY: &str = "/api/v1/discovery/endpoints";
const OPERATION: &str = "x-epic-nova-auth-operation";
const MAX_BYTES: usize = 65536;
const METHODS: &[&str] = &["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"];
const MEDIA: &[&str] = &[
    "application/json",
    "application/jose",
    "application/problem+json",
    "text/plain",
];
const HEALTH: &[&str] = &["healthy", "degraded", "unhealthy", "unknown"];
const TYPES: &[&str] = &[
    "object", "array", "string", "integer", "number", "boolean", "null",
];

struct CachedPublication {
    fetched: Instant,
    records: Option<Arc<[Value]>>,
}

pub struct Catalog {
    local: Option<Value>,
    infrastructure: Option<Value>,
    publication: Mutex<Option<CachedPublication>>,
}

fn descriptor(path: &str) -> Option<Value> {
    use std::io::Read;
    let file = std::fs::File::open(path).ok()?;
    if !file.metadata().ok()?.is_file() {
        return None;
    }
    let mut bytes = Vec::new();
    file.take((MAX_BYTES + 1) as u64)
        .read_to_end(&mut bytes)
        .ok()?;
    let value = document(&bytes)?;
    (value["id"] == "novagatewayservice").then_some(value)
}

fn declaration(descriptor: &Value, env: &str, deployment: &str) -> Option<Value> {
    let mut record = descriptor["optional"]["publicApi"].clone();
    record.as_object_mut()?.remove("observed_at");
    if record["environment"] != "production" || record["deployment"] != "release" {
        return None;
    }
    for key in ["id", "name", "version"] {
        record[key] = descriptor[key].clone();
    }
    record["health"] = json!("healthy");
    record["environment"] = json!(env);
    record["deployment"] = json!(deployment);
    service(&record)
}

impl Catalog {
    pub fn new(path: &str, environment: &str, deployment: &str) -> Result<Self> {
        if selection(environment, deployment).is_none() {
            return Err(Fault::new(
                503,
                "invalid_catalog_selection",
                "Invalid catalog environment or deployment.",
            ));
        }
        let source = descriptor(path).unwrap_or_default();
        Ok(Self {
            local: declaration(&source, environment, deployment),
            infrastructure: hostable(&source["optional"]["hostableInfrastructure"]),
            publication: Mutex::new(None),
        })
    }
}

// Build the response from allowed fields. Never expose a Primary/extension record directly.
fn text(value: &Value, max: usize) -> Option<&str> {
    value.as_str().filter(|s| {
        !s.is_empty()
            && s.len() <= max
            && !s.contains("://")
            && !s.bytes().any(|b| b.is_ascii_control())
    })
}
fn one_of<'a>(value: &'a Value, choices: &[&str]) -> Option<&'a str> {
    value.as_str().filter(|s| choices.contains(s))
}
fn identifier(s: &str) -> bool {
    s.len() <= 64
        && s.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
        && s.bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
}
fn id(value: &Value) -> Option<&str> {
    value.as_str().filter(|s| identifier(s))
}
fn array(value: &Value, max: usize) -> Option<&[Value]> {
    value
        .as_array()
        .filter(|a| a.len() <= max)
        .map(Vec::as_slice)
}
fn fields(input: &Value, params: bool) -> Option<Vec<Value>> {
    array(input, 24)?
        .iter()
        .map(|field| {
            let mut out = json!({
                "name":id(&field["name"])?,
                "type":one_of(&field["type"],TYPES)?,
                "description":text(&field["description"],240)?
            });
            if params {
                out["location"] = json!(one_of(&field["location"], &["path", "query", "body"])?);
            }
            Some(out)
        })
        .collect()
}
fn endpoint(input: &Value) -> Option<Value> {
    let path = text(&input["path"], 192)?;
    if !path.starts_with('/')
        || path.contains("//")
        || path.contains("/.")
        || !path
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"/-_.{}".contains(&b))
    {
        return None;
    }
    let returns = &input["returns"];
    let mut record = json!({
        "method": one_of(&input["method"],METHODS)?,
        "operation":id(&input["operation"])?,
        "description":text(&input["description"],240)?,
        "path":path,
        "required":fields(&input["required"],true)?,
        "optional":fields(&input["optional"],true)?,
        "returns":{"type":one_of(&returns["type"],TYPES)?,"content_type":one_of(&returns["content_type"],MEDIA)?}
    });
    if let Some(f) = returns.get("fields") {
        record["returns"]["fields"] = Value::Array(fields(f, false)?);
    }
    if let Some(a) = input.get("authentication") {
        record["authentication"] = json!(one_of(a, &["none", "required"])?);
    }
    Some(record)
}

fn service(input: &Value) -> Option<Value> {
    let mut operations = BTreeSet::new();
    let mut endpoints = Vec::new();
    for spec in array(&input["endpoints"], 32)? {
        if !operations.insert(id(&spec["operation"])?) {
            return None;
        }
        endpoints.push(endpoint(spec)?);
    }
    let mut output = json!({
        "id":id(&input["id"])?, "name":text(&input["name"],96)?,
        "health":one_of(&input["health"],HEALTH)?,
        "environment":input["environment"], "deployment":input["deployment"], "endpoints":endpoints
    });
    if let Some(v) = input.get("version") {
        output["version"] = json!(id(v)?);
    }
    if let Some(p) = input.get("portal") {
        output["portal"] = json!({"label":text(&p["label"],80)?});
    }
    if let Some(at) = input.get("observed_at") {
        let stamp = text(at, 32)?;
        if !stamp
            .bytes()
            .all(|b| b.is_ascii_digit() || b"-:+.TZ".contains(&b))
        {
            return None;
        }
        output["observed_at"] = json!(stamp);
    }
    if let Some(layer) = input.get("layer") {
        output["layer"] = json!(one_of(
            layer,
            &["edge", "ingress", "control", "data", "artifacts"]
        )?);
    }
    if let Some(deps) = input.get("dependencies") {
        output["dependencies"] = json!(array(deps, 32)?
            .iter()
            .map(id)
            .collect::<Option<Vec<_>>>()?);
    }
    Some(output)
}

fn selection(environment: &str, deployment: &str) -> Option<()> {
    (matches!(environment, "production" | "staging" | "development")
        && matches!(deployment, "release" | "beta" | "alpha" | "testing"))
    .then_some(())
}
fn dns_label(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 63
        && !s.starts_with('-')
        && !s.ends_with('-')
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}
fn port(s: &str) -> bool {
    s.len() <= 5 && s.bytes().all(|b| b.is_ascii_digit()) && s.parse::<u16>().is_ok_and(|v| v > 0)
}
fn website(url: &str, env: &str) -> bool {
    if let Some(local) = url.strip_prefix("http://127.0.0.1:") {
        return env == "development" && port(local);
    }
    let Some(origin) = url.strip_prefix("https://") else {
        return false;
    };
    let (host, valid) = origin
        .split_once(':')
        .map_or((origin, true), |(h, p)| (h, port(p)));
    url.len() <= 240 && valid && host.contains('.') && host.split('.').all(dns_label)
}
fn sanitize(app: &App, raw: &Value) -> Option<Value> {
    if raw["schema_version"] != 1 {
        return None;
    }
    let data = &raw["data"];
    let selected = (&*app.environment, &*app.deployment);
    selection(selected.0, selected.1)?;
    let mut visible = BTreeMap::new();
    let mut services = Vec::new();
    let input = array(&data["services"], 32)?;
    if input.len() + usize::from(app.catalog.local.is_some()) > 32 {
        return None;
    }
    for item in input.iter().chain(app.catalog.local.iter()) {
        let pair = (item["environment"].as_str()?, item["deployment"].as_str()?);
        selection(pair.0, pair.1)?;
        if pair != selected {
            continue;
        }
        let key = id(&item["id"])?;
        let web = item["layer"] == "edge" && key.starts_with("website-");
        if visible.insert(key, web).is_some() {
            return None;
        }
        services.push(service(item)?);
    }
    for item in &mut services {
        let key = item["id"].as_str()?.to_owned();
        if let Some(deps) = item.get_mut("dependencies").and_then(Value::as_array_mut) {
            deps.retain(|d| {
                d.as_str()
                    .is_some_and(|s| s != key && visible.contains_key(s))
            });
        }
    }
    let mut output = json!({"schema_version":1,"data":{"services":services}});
    if let Some(entries) = data.get("instances") {
        let mut instances = Vec::new();
        let mut seen = BTreeSet::new();
        for entry in array(entries, 128)? {
            let svc = id(&entry["service"])?;
            let Some(&web) = visible.get(svc) else {
                continue;
            };
            let key = id(&entry["id"])?;
            if !seen.insert((svc, key)) {
                return None;
            }
            let host = id(&entry["host_id"])?;
            let mut instance = json!({"service":svc,"id":key,"name":text(&entry["name"],96)?,"host_id":host,"health":one_of(&entry["health"],HEALTH)?});
            if let Some(v) = entry.get("version") {
                instance["version"] = json!(id(v)?);
            }
            if let Some(v) = entry.get("public_origin") {
                let origin = v.as_str()?;
                let valid = if web {
                    website(origin, &app.environment)
                } else {
                    crate::deployment::deployed_origin(svc, selected.0, host, selected.1).as_deref()
                        == Some(origin)
                };
                if valid {
                    instance["public_origin"] = json!(origin);
                }
            }
            instances.push(instance);
        }
        output["data"]["instances"] = Value::Array(instances);
    }
    (output.to_string().len() <= MAX_BYTES).then_some(output)
}

// Hostable infrastructure is descriptor-owned. A broken dependency graph disables this
// endpoint without interrupting the gateway or leaking unrelated descriptor fields.
fn item_id(value: &Value) -> Option<&str> {
    text(value, 48).filter(|s| dns_label(s) && s.as_bytes()[0].is_ascii_lowercase())
}
fn hostable(manifest: &Value) -> Option<Value> {
    if manifest.as_object()?.len() != 4 || manifest["schema_version"] != 2 {
        return None;
    }
    let rings = array(&manifest["rings"], 8)?;
    let offers = array(&manifest["offerings"], 32)?;
    let groups = array(&manifest["minimum_groups"], 16)?;
    if rings.is_empty() || offers.is_empty() || groups.is_empty() {
        return None;
    }
    for (index, ring) in rings.iter().enumerate() {
        if ring.as_object()?.len() != 2 || ring["index"].as_u64()? != index as u64 {
            return None;
        }
        text(&ring["label"], 80)?;
    }
    let mut by_id = BTreeMap::new();
    for offer in offers {
        if offer.as_object()?.len() != 6 || offer["ring"].as_u64()? >= rings.len() as u64 {
            return None;
        }
        let key = item_id(&offer["id"])?;
        text(&offer["label"], 80)?;
        text(&offer["description"], 240)?;
        let local = one_of(&offer["availability"], &["local", "planning"])? == "local";
        let mut deps = BTreeSet::new();
        for requirement in array(&offer["requires"], 8)? {
            let dep = item_id(requirement)?;
            if dep == key || !deps.insert(dep) {
                return None;
            }
        }
        if by_id.insert(key, (local, deps)).is_some() {
            return None;
        }
    }
    let mut resolved = BTreeSet::new();
    while resolved.len() < by_id.len() {
        let before = resolved.len();
        for (&key, (local, requirements)) in &by_id {
            for dep in requirements {
                if *local && !by_id.get(dep)?.0 {
                    return None;
                }
            }
            if requirements.is_subset(&resolved) {
                resolved.insert(key);
            }
        }
        if before == resolved.len() {
            return None;
        }
    }
    let mut names = BTreeSet::new();
    let mut grouped = BTreeSet::new();
    let mut defaults = BTreeSet::new();
    for group in groups {
        if group.as_object()?.len() != 3 || !names.insert(item_id(&group["id"])?) {
            return None;
        }
        text(&group["label"], 80)?;
        let options = array(&group["options"], 8)?;
        defaults.insert(item_id(options.first()?)?);
        for option in options {
            let key = item_id(option)?;
            if !by_id.get(key)?.0 || !grouped.insert(key) {
                return None;
            }
        }
    }
    loop {
        let before = defaults.len();
        let add: Vec<_> = defaults
            .iter()
            .flat_map(|key| by_id[key].1.iter().copied())
            .collect();
        defaults.extend(add);
        if before == defaults.len() {
            break;
        }
    }
    for group in groups {
        if group["options"]
            .as_array()?
            .iter()
            .filter(|o| o.as_str().is_some_and(|s| defaults.contains(s)))
            .count()
            != 1
        {
            return None;
        }
    }
    let body = json!({"schema_version":2,"data":{"rings":rings,"offerings":offers,"minimum_groups":groups}});
    (body.to_string().len() <= MAX_BYTES).then_some(body)
}
pub fn infrastructure(app: &App) -> Result<Reply> {
    app.catalog
        .infrastructure
        .as_ref()
        .map(|value| json_reply(200, value.clone()))
        .ok_or_else(|| {
            Fault::new(
                503,
                "infrastructure_catalog_unavailable",
                "The hostable infrastructure catalog is unavailable.",
            )
        })
}

fn document(bytes: &[u8]) -> Option<Value> {
    fn bounded(v: &Value, depth: usize) -> bool {
        depth <= 12
            && match v {
                Value::Array(a) => a.iter().all(|v| bounded(v, depth + 1)),
                Value::Object(o) => o.values().all(|v| bounded(v, depth + 1)),
                _ => true,
            }
    }
    if bytes.len() > MAX_BYTES {
        return None;
    }
    let value = read_json(bytes).ok()?;
    (value.is_object() && bounded(&value, 0)).then_some(value)
}
fn catalog_response(reply: &Reply) -> Option<Value> {
    if reply.status() != 200 || reply.headers().get_all(header::CONTENT_TYPE).iter().count() != 1 {
        return None;
    }
    let mime = reply.headers().get(header::CONTENT_TYPE)?.to_str().ok()?;
    if !mime.eq_ignore_ascii_case("application/json")
        && !mime.eq_ignore_ascii_case("application/json; charset=utf-8")
    {
        return None;
    }
    document(reply.body())
}
fn auth_unavailable() -> Fault {
    Fault::new(
        503,
        "auth_discovery_unavailable",
        "The Auth API publication is unavailable.",
    )
}
async fn get(app: &App, origin: &str, path: &str, token: &str, resolve: bool) -> Result<Reply> {
    let mut builder = Request::get(path).header(header::ACCEPT, "application/json");
    if !token.is_empty() {
        builder = builder.header(header::AUTHORIZATION, format!("Bearer {token}"));
    }
    if resolve && origin == app.authority && origin.starts_with("https://") {
        builder = builder.header("x-infra-authority", &app.credential);
    }
    let req = builder.body(Vec::new()).map_err(|_| auth_unavailable())?;
    send(
        app,
        origin,
        req,
        if resolve { 3000 } else { 2000 },
        MAX_BYTES,
    )
    .await
}

fn public_metadata_path(path: &str) -> bool {
    let Some(tail) = path.strip_prefix("/api/") else {
        return false;
    };
    let suffix = if let Some(s) = tail.strip_prefix("v1/") {
        s
    } else {
        let Some((service, s)) = tail.split_once("/v1/") else {
            return false;
        };
        if service == "internal"
            || service.len() > 32
            || !service
                .as_bytes()
                .first()
                .is_some_and(u8::is_ascii_lowercase)
            || !service
                .bytes()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
        {
            return false;
        }
        s
    };
    !suffix.is_empty()
        && !suffix
            .split('/')
            .next()
            .is_some_and(|s| s.eq_ignore_ascii_case("internal"))
}
async fn fetch_publication(app: &App) -> Option<Vec<Value>> {
    let mut result = Vec::new();
    let mut operations = BTreeSet::new();
    let mut consistency = None;
    for page in 1..=2 {
        let path = format!("{DISCOVERY}?page={page}&per_page=16");
        let reply = get(app, &app.authority, &path, "", false).await.ok()?;
        let body = catalog_response(&reply)?;
        let meta = &body["pagination"];
        let total = meta["total"].as_u64()?;
        let data = array(&body["data"], 16)?;
        let binding = (total, body["route_binding"] == 1);
        if body["schema_version"] != 1
            || meta["page"] != page
            || meta["per_page"] != 16
            || total > 30
            || consistency.is_some_and(|previous| previous != binding)
            || data.len() != (total as usize).checked_sub(result.len())?.min(16)
        {
            return None;
        }
        consistency = Some(binding);
        for spec in data {
            let record = endpoint(spec)?;
            if !public_metadata_path(record["path"].as_str()?)
                || record.get("authentication").is_none()
                || !operations.insert(id(&record["operation"])?.to_owned())
            {
                return None;
            }
            result.push(record);
        }
        if result.len() == total as usize {
            return Some(result);
        }
    }
    None
}
// Single-flight refresh. Expire negative results too, and only clone an Arc
// while holding the mutex so readers do not queue behind a JSON deep copy.
async fn publication(app: &App) -> Option<Arc<[Value]>> {
    let mut cache = app.catalog.publication.lock().await;
    if let Some(snapshot) = &*cache {
        if snapshot.fetched.elapsed() < Duration::from_secs(5) {
            return snapshot.records.clone();
        }
    }
    let result = tokio::time::timeout(Duration::from_millis(1250), fetch_publication(app))
        .await
        .ok()
        .flatten()
        .map(Arc::<[Value]>::from);
    *cache = Some(CachedPublication {
        fetched: Instant::now(),
        records: result.clone(),
    });
    result
}
async fn public_catalog(app: &App) -> Option<Value> {
    if app.primary.is_empty() {
        return None;
    }
    let response = get(app, &app.primary, "/catalog", "", false).await.ok()?;
    let mut output = sanitize(app, &catalog_response(&response)?)?;
    let services = output["data"]["services"].as_array()?;
    let Some(index) = ["auth-api", "novaauthenticationproviderservice"]
        .iter()
        .find_map(|name| services.iter().position(|v| v["id"] == *name))
    else {
        return Some(output);
    };
    let existing = services[index]["endpoints"].as_array()?;
    if let Some(records) = publication(app).await {
        if existing.len() + records.len() <= 32
            && records
                .iter()
                .all(|r| !existing.iter().any(|e| e["operation"] == r["operation"]))
        {
            let previous = existing.len();
            output["data"]["services"][index]["endpoints"]
                .as_array_mut()?
                .extend_from_slice(&records);
            if output.to_string().len() <= MAX_BYTES {
                return Some(output);
            }
            output["data"]["services"][index]["endpoints"]
                .as_array_mut()?
                .truncate(previous);
        }
    }
    let auth = &mut output["data"]["services"][index];
    if auth["health"] != "unhealthy" {
        auth["health"] = json!("degraded");
        auth.as_object_mut()?.remove("observed_at");
    }
    Some(output)
}

fn parameters(query: Option<&str>) -> Option<BTreeMap<&str, &str>> {
    let mut values = BTreeMap::new();
    if let Some(q) = query.filter(|s| !s.is_empty()) {
        for pair in q.split('&') {
            let (k, v) = pair.split_once('=')?;
            if values.len() == 3 || values.insert(k, v).is_some() {
                return None;
            }
        }
    }
    Some(values)
}
pub async fn root(app: &App, req: &Req) -> Result<Reply> {
    let invalid = || {
        Fault::new(
            400,
            "invalid_catalog_selection",
            "Supply a supported environment and deployment.",
        )
    };
    let mut query = parameters(req.uri().query()).ok_or_else(invalid)?;
    let env = query.remove("environment").unwrap_or(&app.environment);
    let dep = query.remove("deployment").unwrap_or(&app.deployment);
    if !query.is_empty() || selection(env, dep).is_none() {
        return Err(invalid());
    }
    if env != app.environment || dep != app.deployment {
        return Err(Fault::new(
            403,
            "catalog_selection_forbidden",
            "No authorized route is configured for this selection.",
        ));
    }
    public_catalog(app)
        .await
        .map(|v| json_reply(200, v))
        .ok_or_else(|| {
            Fault::new(
                503,
                "catalog_unavailable",
                "The Primary public API catalog is unavailable.",
            )
        })
}

// Query bytes are kept verbatim for dispatch. Decode keys separately so neither a
// percent escape nor PHP's dotted parameter syntax can smuggle a method override.
fn validate_query(query: &str) -> Result<()> {
    for pair in query.split(['&', ';']) {
        let mut key = Vec::new();
        let mut in_key = true;
        let mut bytes = pair.bytes();
        while let Some(c) = bytes.next() {
            if !c.is_ascii_graphic() || c == b'#' || c == b'\\' {
                return Err(unknown_route());
            }
            let value = match c {
                b'=' => {
                    in_key = false;
                    continue;
                }
                b'%' => {
                    let mut hex = || {
                        bytes
                            .next()
                            .and_then(|b| (b as char).to_digit(16))
                            .ok_or_else(unknown_route)
                    };
                    (hex()? * 16 + hex()?) as u8
                }
                b'+' => b' ',
                _ => c,
            };
            if in_key {
                if value == b' ' && key.is_empty() {
                    continue;
                }
                if value == 0 {
                    return Err(unknown_route());
                }
                key.push(if matches!(value, b'.' | b' ') {
                    b'_'
                } else {
                    value
                });
            }
        }
        if key.split(|b| *b == b'[').next() == Some(&b"_method"[..]) {
            return Err(Fault::new(
                400,
                "invalid_request",
                "Method overrides are unavailable.",
            ));
        }
    }
    Ok(())
}
fn segment(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 255
        && !s.starts_with('.')
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-.:".contains(&b))
}
fn unknown_route() -> Fault {
    Fault::new(404, "unknown_route", "The endpoint does not exist.")
}
fn target(req: &Req) -> Result<(&str, String)> {
    let uri = req.uri();
    let raw = uri.path_and_query().ok_or_else(unknown_route)?.as_str();
    let suffix = uri
        .path()
        .strip_prefix(EXTERNAL)
        .ok_or_else(unknown_route)?;
    if uri.scheme().is_some()
        || uri.authority().is_some()
        || raw.len() > 4096
        || uri.path().len() > 1024
        || suffix.split('/').count() > 12
        || !suffix.split('/').all(segment)
        || suffix.split('/').next().is_some_and(|s| {
            ["internal", "discovery", "oauth"]
                .iter()
                .any(|name| s.eq_ignore_ascii_case(name))
        })
    {
        return Err(unknown_route());
    }
    validate_query(uri.query().unwrap_or_default())?;
    Ok((suffix, format!("{INTERNAL}{}", &raw[EXTERNAL.len()..])))
}
fn matches_template(template: &str, path: &str) -> bool {
    let Some(suffix) = template
        .strip_prefix(EXTERNAL)
        .or_else(|| template.strip_prefix(INTERNAL))
    else {
        return false;
    };
    let mut names = BTreeSet::new();
    let mut actual = path.split('/');
    for (index, part) in suffix.split('/').enumerate() {
        let Some(value) = actual.next() else {
            return false;
        };
        if value == part {
            continue;
        }
        let Some(name) = part.strip_prefix('{').and_then(|s| s.strip_suffix('}')) else {
            return false;
        };
        if index == 0
            || name.len() > 64
            || !name
                .as_bytes()
                .first()
                .is_some_and(u8::is_ascii_alphanumeric)
            || !name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
            || !names.insert(name)
        {
            return false;
        }
    }
    actual.next().is_none()
}
fn unauthenticated() -> Fault {
    Fault::new(
        401,
        "unauthenticated",
        "A valid Auth API bearer is required.",
    )
}
fn optional_bearer(req: &Req) -> Result<String> {
    if req.headers().contains_key(header::AUTHORIZATION) {
        bearer(req).map_err(|_| unauthenticated())
    } else {
        Ok(String::new())
    }
}
fn denied(code: u16) -> Fault {
    Fault::new(
        code,
        "auth_route_denied",
        "The Auth API rejected the published operation.",
    )
}

async fn resolve(
    app: &App,
    origin: &str,
    req: &Req,
    path: &str,
    token: &str,
) -> Result<(String, bool)> {
    let method = req.method().as_str();
    if !METHODS.contains(&method) {
        return Err(unknown_route());
    }
    let encoded = format!("{INTERNAL}{path}")
        .replace('/', "%2F")
        .replace(':', "%3A");
    let query = format!("{DISCOVERY}/resolve?method={method}&path={encoded}");
    let reply = get(app, origin, &query, token, true)
        .await
        .map_err(|_| auth_unavailable())?;
    let status = reply.status().as_u16();
    if matches!(status, 401 | 403 | 404 | 405) {
        let mut fault = denied(status);
        if let (405, Some(allow)) = (status, reply.headers().get(header::ALLOW)) {
            fault.headers.insert(header::ALLOW, allow.clone());
        }
        return Err(fault);
    }
    let body = catalog_response(&reply).ok_or_else(auth_unavailable)?;
    let spec = endpoint(&body["data"]).ok_or_else(auth_unavailable)?;
    if body["route_binding"] != 1
        || spec["method"] != method
        || spec.get("authentication").is_none()
        || !matches_template(spec["path"].as_str().ok_or_else(auth_unavailable)?, path)
    {
        return Err(auth_unavailable());
    }
    let forward = body["forward_bearer"]
        .as_bool()
        .ok_or_else(auth_unavailable)?;
    if (forward && token.is_empty()) || (!forward && spec["authentication"] == "required") {
        return Err(unauthenticated());
    }
    Ok((
        id(&spec["operation"])
            .ok_or_else(auth_unavailable)?
            .to_owned(),
        forward,
    ))
}

fn invalid_reply() -> Fault {
    Fault::new(
        502,
        "invalid_auth_response",
        "The Auth API response cannot be forwarded.",
    )
}
fn single<'a>(headers: &'a HeaderMap, name: &str) -> Result<Option<&'a str>> {
    let mut values = headers.get_all(name).iter();
    let first = values.next();
    if values.next().is_some() {
        return Err(invalid_reply());
    }
    first
        .map(|h| h.to_str().map_err(|_| invalid_reply()))
        .transpose()
}
fn auth_reply(reply: Reply, operation: &str) -> Result<Reply> {
    let status = reply.status().as_u16();
    let headers = reply.headers();
    if single(headers, OPERATION)? != Some(operation) {
        if matches!(status, 400 | 401 | 403 | 404 | 405 | 409 | 415 | 422 | 429) {
            return Err(denied(status));
        }
        return Err(Fault::new(
            502,
            "auth_operation_unbound",
            "The Auth API did not confirm the published operation.",
        ));
    }
    if !matches!(status,200..=299|400..=499)
        || single(headers, "content-encoding")?.is_some_and(|s| !s.eq_ignore_ascii_case("identity"))
    {
        return Err(invalid_reply());
    }
    let mime = single(headers, "content-type")?.unwrap_or_default();
    let base = mime.split(';').next().unwrap_or_default();
    if mime.len() > 120
        || (!reply.body().is_empty() && !MEDIA.iter().any(|s| s.eq_ignore_ascii_case(base)))
    {
        return Err(invalid_reply());
    }
    let mut output = Response::builder()
        .status(status)
        .header(header::CACHE_CONTROL, "no-store")
        .header(header::X_CONTENT_TYPE_OPTIONS, "nosniff")
        .header(OPERATION, operation);
    if status == 401 {
        output = output.header(header::WWW_AUTHENTICATE, "Bearer");
    }
    if !reply.body().is_empty() {
        output = output.header(header::CONTENT_TYPE, mime);
    }
    output.body(reply.into_body()).map_err(|_| invalid_reply())
}
pub async fn published(app: &App, req: &Req, origin: &str) -> Result<Reply> {
    if !app.published {
        return Err(unknown_route());
    }
    let (path, backend) = target(req)?;
    let token = optional_bearer(req)?;
    if matches!(req.method().as_str(), "GET" | "HEAD" | "OPTIONS") && !req.body().is_empty() {
        return Err(Fault::new(
            400,
            "invalid_request",
            "The operation does not accept a request body.",
        ));
    }
    let (operation, forward) = resolve(app, origin, req, path, &token).await?;
    let mut outbound = Request::builder()
        .method(req.method())
        .uri(backend.as_str())
        .header(
            header::ACCEPT,
            "application/json, application/jose, application/problem+json, text/plain",
        )
        .header(OPERATION, &operation);
    if forward {
        outbound = outbound.header(header::AUTHORIZATION, format!("Bearer {token}"));
    }
    let mut timeout = 2500;
    if !req.body().is_empty() {
        let body = parse_input(req)?;
        if !body.is_object() || body.get("_method").is_some() {
            return Err(Fault::new(
                400,
                "invalid_request",
                "The operation requires a JSON object without a method override.",
            ));
        }
        if req.method() == "POST"
            && operation == "native-login.device-token"
            && backend == "/api/v1/native-login/device-token"
            && matches!(body["wait_seconds"].as_u64(), Some(1..=20))
        {
            timeout = 24000;
        }
        outbound = outbound.header(header::CONTENT_TYPE, "application/json");
    }
    let request = outbound
        .body(req.body().clone())
        .map_err(|_| unknown_route())?;
    let reply = send(app, origin, request, timeout, 512 * 1024)
        .await
        .map_err(|_| {
            Fault::new(
                502,
                "auth_upstream_unavailable",
                "The Auth API response is unavailable.",
            )
        })?;
    auth_reply(reply, &operation)
}

fn discovery_path(req: &Req, dashboard: bool) -> Option<String> {
    const PATH: &str = "/api/auth/v1/discovery/endpoints";
    if !matches!(req.method().as_str(), "GET" | "HEAD") || !req.body().is_empty() {
        return None;
    }
    let uri = req.uri();
    if uri.path() == "/" && uri.query().is_none() {
        return Some(DISCOVERY.into());
    }
    let suffix = uri.path().strip_prefix(PATH)?;
    if !suffix.is_empty() {
        let operation = suffix.strip_prefix('/')?;
        return (uri.query().is_none()
            && identifier(operation)
            && !operation.eq_ignore_ascii_case("resolve"))
        .then(|| format!("{DISCOVERY}/{operation}"));
    }
    let mut path = DISCOVERY.to_owned();
    for (i, (k, v)) in parameters(uri.query())?.into_iter().enumerate() {
        match k {
            "page" | "per_page"
                if !v.is_empty() && v.len() <= 4 && v.bytes().all(|b| b.is_ascii_digit()) => {}
            "dashboard" if dashboard && matches!(v, "cdn" | "storage") => {}
            _ => return None,
        }
        path.push(if i == 0 { '?' } else { '&' });
        path.push_str(k);
        path.push('=');
        path.push_str(v);
    }
    Some(path)
}
pub async fn deployment_auth(
    app: &App,
    req: &Req,
    origin: &str,
    branch: Option<&str>,
) -> Result<Reply> {
    if !app.published {
        return Err(unknown_route());
    }
    let Some(path) = discovery_path(req, branch.is_none()) else {
        return published(app, req, origin).await;
    };
    let token = match branch {
        Some(value) => value.to_owned(),
        None => optional_bearer(req)?,
    };
    let response = get(app, origin, &path, &token, false).await?;
    if response.status().is_client_error() {
        return Err(Fault::new(
            response.status().as_u16(),
            "instance_request_denied",
            "The deployment instance rejected the request.",
        ));
    }
    let data = catalog_response(&response).ok_or_else(|| {
        Fault::new(
            503,
            "instance_unavailable",
            "The selected deployment instance is unavailable.",
        )
    })?;
    let mut reply = json_reply(200, data);
    if branch.is_none() {
        reply.headers_mut().insert(
            header::VARY,
            header::HeaderValue::from_static("Authorization"),
        );
    }
    Ok(reply)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn request(uri: &str) -> Req {
        Request::get(uri).body(Vec::new()).unwrap()
    }

    #[test]
    fn published_paths_bind_literal_service_and_preserve_query() {
        let req = request("/api/auth/v1/shards/acme:one?needle=hello%20nova");
        let (path, backend) = target(&req).ok().unwrap();
        assert_eq!(backend, "/api/v1/shards/acme:one?needle=hello%20nova");
        for template in ["/api/auth/v1/shards/{id}", "/api/v1/shards/{id}"] {
            assert!(matches_template(template, path));
        }
        for template in [
            "/api/v1/{entity}/{id}",
            "/api/v1/sites/{id}",
            "/api/v1/shards/{id}/suffix",
        ] {
            assert!(!matches_template(template, path));
        }
        assert!(!matches_template(
            "/api/v1/shards/{id}/{id}",
            "shards/foo/bar"
        ));
        for suffix in [
            "Internal/workload/verify",
            "oauth/token",
            "discovery/endpoints",
            "shards/../id",
            "shards//id",
            "shards/a%2Fb",
            "shards/id?x=%",
            "shards/id?%5Fmethod=POST",
            "shards/id?.method=POST",
            "shards/id?%20_method=POST",
        ] {
            assert!(
                target(&request(&format!("{EXTERNAL}{suffix}"))).is_err(),
                "{suffix}"
            );
        }
    }

    #[test]
    fn dashboard_discovery_is_not_a_branch_or_resolution_api() {
        let shared = request("/api/auth/v1/discovery/endpoints?dashboard=cdn&page=1");
        assert_eq!(
            discovery_path(&shared, true).as_deref(),
            Some("/api/v1/discovery/endpoints?dashboard=cdn&page=1")
        );
        assert!(discovery_path(&shared, false).is_none());
        for uri in [
            "/api/auth/v1/discovery/endpoints/resolve",
            "/api/auth/v1/discovery/endpoints/resolve?method=GET",
            "/api/auth/v1/discovery/endpoints?page=2&page=1",
            "/api/auth/v1/discovery/endpoints/a/b",
        ] {
            assert!(discovery_path(&request(uri), true).is_none());
        }
    }

    #[test]
    fn forward_only_bound_replies_and_exclude_cookie() {
        let fixture = || {
            Response::builder()
                .header(OPERATION, "login.start")
                .header("content-type", "application/json")
                .header("set-cookie", "upstream=confidential")
                .body(b"{}".to_vec())
                .unwrap()
        };
        let reply = auth_reply(fixture(), "login.start").ok().unwrap();
        assert_eq!(reply.headers()[OPERATION], "login.start");
        assert_eq!(reply.headers()[header::CACHE_CONTROL], "no-store");
        assert!(!reply.headers().contains_key(header::SET_COOKIE));
        assert!(auth_reply(fixture(), "other").is_err());
        let mut duplicate = fixture();
        duplicate
            .headers_mut()
            .append(OPERATION, header::HeaderValue::from_static("login.start"));
        assert!(auth_reply(duplicate, "login.start").is_err());
        let mut redirect = fixture();
        *redirect.status_mut() = hyper::StatusCode::TEMPORARY_REDIRECT;
        assert!(auth_reply(redirect, "login.start").is_err());
    }

    #[test]
    fn descriptor_projection_and_graph_validation() {
        let path =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../NovaGatewayService.json");
        let source = descriptor(path.to_str().unwrap()).unwrap();
        let local = declaration(&source, "development", "testing").unwrap();
        assert_eq!(local["environment"], "development");
        assert_eq!(local["deployment"], "testing");
        let mut manifest = source["optional"]["hostableInfrastructure"].clone();
        assert!(hostable(&manifest).is_some());
        let a = manifest["offerings"][0]["id"].clone();
        let b = manifest["offerings"][1]["id"].clone();
        manifest["offerings"][0]["requires"] = json!([b]);
        manifest["offerings"][1]["requires"] = json!([a]);
        assert!(hostable(&manifest).is_none());
    }
}
