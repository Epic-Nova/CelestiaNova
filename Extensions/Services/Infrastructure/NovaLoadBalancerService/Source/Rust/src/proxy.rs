use crate::verifier::context;
use crate::{
    pool::{Node, Route},
    Runtime,
};
use http_body_util::{BodyExt, Full, Limited};
use hyper::{
    body::{Bytes, Incoming},
    header::{self, HeaderMap, HeaderValue},
    Request, Response, StatusCode as Code,
};
use std::{
    convert::Infallible,
    sync::{atomic::Ordering::Relaxed, Arc},
    time::Duration,
};
use tokio::time::timeout;

type Reply = Response<Full<Bytes>>;
const UNAVAILABLE: Code = Code::SERVICE_UNAVAILABLE;
const BAD: Code = Code::BAD_REQUEST;
const WORKLOAD_CLUSTER: &str = "x-nova-workload-cluster";

pub(super) async fn collect(body: Incoming, n: usize) -> Result<Bytes, Code> {
    let body = Limited::new(body, n)
        .collect()
        .await
        .map_err(|_| Code::PAYLOAD_TOO_LARGE)?;
    if body.trailers().is_some() {
        return Err(BAD);
    }
    Ok(body.to_bytes())
}
fn exact_header(headers: &HeaderMap, key: &str, value: Option<&str>) -> bool {
    headers
        .get_all(key)
        .iter()
        .map(|v| v.as_bytes())
        .eq(value.map(str::as_bytes))
}

pub async fn probe(app: &Runtime, node: &Node) {
    let target = &node.target;
    let check = async {
        let req = Request::get(format!("{}/gateway/v1/status", target.origin))
            .header(header::HOST, &app.cfg.hosts[0])
            .body(Full::default())
            .ok()?;
        let res = app.client.request(req).await.ok()?;
        let g = app.cfg.groups.iter().find(|g| g.name == target.group)?;
        let role = match (g.workload_cluster.as_ref(), target.primary) {
            (Some(_), _) => "shared",
            (None, true) => "primary",
            (None, false) => "replica",
        };
        // One exact cluster header in shared mode. The local store must omit it.
        if res.status() != Code::OK
            || !exact_header(
                res.headers(),
                WORKLOAD_CLUSTER,
                g.workload_cluster.as_deref(),
            )
            || [
                ("x-nova-gateway-role", role),
                ("x-nova-environment", g.environment.as_str()),
                ("x-nova-deployment", g.deployment.as_str()),
                ("x-nova-shard", g.shard.as_str()),
            ]
            .iter()
            .any(|(k, v)| !exact_header(res.headers(), k, Some(v)))
        {
            return None;
        }
        let workload_ready = g.workload_cluster.is_some()
            && exact_header(res.headers(), "x-nova-workload-ready", Some("1"));
        let data = collect(res.into_body(), 8192).await.ok()?;
        let status: serde_json::Value = serde_json::from_slice(&data).ok()?;
        (status["status"] == "ready" && status["schema_version"] == 1).then_some(workload_ready)
    };
    match timeout(Duration::from_millis(app.cfg.timeout_ms.min(2000)), check).await {
        Ok(Some(workload_ready)) => node.probe(true, workload_ready),
        _ => node.probe(false, false),
    }
}

fn clean(headers: &mut HeaderMap) -> Result<(), Code> {
    if headers.get_all(header::CONNECTION).iter().any(|v| {
        !v.as_bytes().eq_ignore_ascii_case(b"close")
            && !v.as_bytes().eq_ignore_ascii_case(b"keep-alive")
    }) || headers.contains_key("upgrade")
        || headers.contains_key("trailer")
    {
        return Err(BAD);
    }
    for k in [
        "connection",
        "keep-alive",
        "proxy-connection",
        "proxy-authorization",
        "proxy-authenticate",
        "te",
        "transfer-encoding",
        "content-length",
        "expect",
        "forwarded",
        "x-real-ip",
        "x-infra-authority",
        "x-original-url",
        "x-rewrite-url",
    ] {
        headers.remove(k);
    }
    let reserved: Vec<_> = headers
        .keys()
        .filter(|k| {
            [
                "x-nova-",
                "x-forwarded-",
                "x-celestia-",
                "x-gateway-",
                "x-infra-",
            ]
            .iter()
            .any(|p| k.as_str().starts_with(p))
        })
        .cloned()
        .collect();
    for k in reserved {
        headers.remove(k);
    }
    Ok(())
}

async fn dispatch(
    req: Request<Incoming>,
    host: String,
    app: &Runtime,
    deadline: tokio::time::Instant,
) -> Result<Reply, Code> {
    if req.uri().authority().is_some()
        || req.uri().scheme().is_some()
        || req.method() == hyper::Method::CONNECT
        || req.headers().get_all(header::AUTHORIZATION).iter().count() > 1
        || req.headers().get_all(header::HOST).iter().count() != 1
    {
        return Err(BAD);
    }
    let authority = req.headers()[header::HOST].to_str().map_err(|_| BAD)?;
    if authority != host && authority != format!("{host}:443") {
        return Err(Code::MISDIRECTED_REQUEST);
    }
    let path = req.uri().path();
    if !path.starts_with('/')
        || path.contains("//")
        || path.starts_with("/providers/")
        || path.starts_with("/api/auth/v1/internal/")
        || path.contains('\\')
        || path.contains('%')
        || path.split('/').any(|p| p == "." || p == "..")
        || path.starts_with("/api/v1/internal/")
        || path.starts_with("/gateway/v1/provider")
    {
        return Err(BAD);
    }
    let workload = matches!(path, "/gateway/v1/query" | "/gateway/v1/command");
    let exchange = req.method() == hyper::Method::POST
        && path == "/api/auth/v1/authentication/deployment-token"
        && req.uri().query().is_none();
    let (mut parts, stream) = req.into_parts();
    clean(&mut parts.headers)?;
    let data = collect(stream, 16_384).await?;
    let ctx = match (
        workload || exchange,
        parts.headers.get(header::AUTHORIZATION),
    ) {
        (false, Some(value)) => Some(context(app, value).await?),
        (true, None) => return Err(Code::UNAUTHORIZED),
        _ => None,
    };
    // Only the registered default may serve anonymous, token exchange and workload paths.
    // The target gateway still validates every published operation.
    let authenticated = parts.headers.contains_key(header::AUTHORIZATION);
    let group = app
        .cfg
        .groups
        .iter()
        .find(|g| {
            g.hosts.contains(&host)
                && match &ctx {
                    None => g.default,
                    Some(c) => {
                        c.environment == g.environment
                            && c.deployment == g.deployment
                            && c.shard == g.shard
                    }
                }
        })
        .ok_or(Code::FORBIDDEN)?;
    // Pin the storage identity even if the TLS endpoint changes between probes.
    // clean() has already removed all client-supplied x-nova-* fields.
    let route = match (workload, &group.workload_cluster) {
        (true, Some(cluster)) => {
            parts.headers.insert(
                WORKLOAD_CLUSTER,
                HeaderValue::from_str(cluster).map_err(|_| UNAVAILABLE)?,
            );
            Route::SharedWorkload
        }
        (true, None) => Route::FileWorkload,
        _ => Route::Ordinary,
    };
    if workload && host != app.cfg.hosts[0] {
        return Err(Code::MISDIRECTED_REQUEST);
    }
    let lease = app
        .pool
        .select(&group.name, route, app.cfg.max_per_target, None)
        .ok_or(UNAVAILABLE)?;
    let attempted = lease.node.target.id.as_str();
    parts.version = hyper::Version::HTTP_11;
    let req = Request::from_parts(parts, Full::new(data));
    // Only the read-only, exact shared query endpoint tolerates one replay.
    // HTTP responses (including denials), writes, other paths and aborted
    // overall deadlines never trigger a retry.
    let backup = (matches!(route, Route::SharedWorkload)
        && req.method() == hyper::Method::POST
        && req.uri().path() == "/gateway/v1/query"
        && req.uri().query().is_none())
    .then(|| req.clone());
    let reply = forward(app, req, lease, authenticated, deadline).await;
    if matches!(reply, Err(Code::BAD_GATEWAY)) && tokio::time::Instant::now() < deadline {
        if let Some(req) = backup {
            if let Some(next) =
                app.pool
                    .select(&group.name, route, app.cfg.max_per_target, Some(attempted))
            {
                return forward(app, req, next, authenticated, deadline).await;
            }
        }
    }
    reply
}

async fn forward(
    app: &Runtime,
    mut req: Request<Full<Bytes>>,
    lease: crate::pool::Lease<'_>,
    authenticated: bool,
    deadline: tokio::time::Instant,
) -> Result<Reply, Code> {
    let path = req.uri().path_and_query().ok_or(BAD)?.as_str();
    *req.uri_mut() = format!("{}{path}", lease.node.target.origin)
        .parse()
        .map_err(|_| BAD)?;
    let reply = tokio::time::timeout_at(deadline, async {
        let res = app
            .client
            .request(req)
            .await
            .map_err(|_| Code::BAD_GATEWAY)?;
        let (mut parts, body) = res.into_parts();
        clean(&mut parts.headers).map_err(|_| Code::BAD_GATEWAY)?;
        if authenticated {
            parts.headers.insert(
                header::CACHE_CONTROL,
                HeaderValue::from_static("private, no-store"),
            );
        }
        let bytes = collect(body, 2 * 1024 * 1024)
            .await
            .map_err(|_| Code::BAD_GATEWAY)?;
        Ok::<_, Code>(Response::from_parts(parts, Full::new(bytes)))
    })
    .await
    .unwrap_or(Err(Code::GATEWAY_TIMEOUT));
    lease.finish(
        reply
            .as_ref()
            .map_or(true, |r| r.status().is_server_error()),
    );
    reply
}
pub async fn handle(
    req: Request<Incoming>,
    host: String,
    app: Arc<Runtime>,
) -> Result<Reply, Infallible> {
    let deadline = tokio::time::Instant::now() + Duration::from_millis(app.cfg.timeout_ms);
    // Bound the entire request, including the private authorization call.
    // The local controller never consults PostgreSQL on this path.
    let shared = matches!(
        req.uri().path(),
        "/gateway/v1/query" | "/gateway/v1/command"
    ) && app
        .cfg
        .groups
        .iter()
        .any(|g| g.default && g.workload_cluster.is_some() && g.hosts.contains(&host));
    let status = if let Some(permit) = app.admission.try_acquire() {
        let reply = tokio::time::timeout_at(deadline, dispatch(req, host, &app, deadline))
            .await
            .unwrap_or(Err(Code::GATEWAY_TIMEOUT));
        // Reserve capacity for every request. Pool health handles shared-store
        // failures separately, without teaching API admission that all paths are slow.
        if !shared {
            permit.finish(match &reply {
                Ok(response) => response.status().is_server_error(),
                Err(code) => code.is_server_error(),
            });
        }
        match reply {
            Ok(response) => return Ok(response),
            Err(code) => code,
        }
    } else {
        UNAVAILABLE
    };
    if status.is_server_error() {
        app.pool.rejected.fetch_add(1, Relaxed);
    }
    let mut res = Response::new(Full::default());
    *res.status_mut() = status;
    res.headers_mut()
        .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    if status == Code::UNAUTHORIZED {
        res.headers_mut()
            .insert(header::WWW_AUTHENTICATE, HeaderValue::from_static("Bearer"));
    }
    Ok(res)
}
