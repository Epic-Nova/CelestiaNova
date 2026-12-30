//! Route context is a read-only operation. No positive decision is cached at
//! the edge. Authorization failures and invalid replies are always final.
use crate::{proxy::collect, Config, Runtime};
use http_body_util::Full;
use hyper::{
    body::Bytes,
    header::{self, HeaderValue},
    Request, StatusCode as Code,
};
use serde::Deserialize;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering::Relaxed};
use std::time::{Duration, Instant};
use tokio::{sync::Semaphore, time::timeout};

const UNAVAILABLE: Code = Code::SERVICE_UNAVAILABLE;

pub(super) struct Verifiers {
    nodes: Vec<Node>,
    slots: Semaphore,
    thresholds: Option<(u64, u64)>,
    budget: Duration,
    start: Instant,
    cursor: AtomicUsize,
}

struct Node {
    endpoint: String,
    remote: bool,
    busy: AtomicUsize,
    latency_us: AtomicU64,
    retry_ms: AtomicU64,
}

// Cancellation or a client disconnect must release the in-flight reservation.
struct InFlight<'a>(&'a Node);
impl Drop for InFlight<'_> {
    fn drop(&mut self) {
        self.0.busy.fetch_sub(1, Relaxed);
    }
}

impl Verifiers {
    pub fn new(cfg: &Config) -> Self {
        let nodes = std::iter::once(&cfg.verifier)
            .chain(&cfg.verifier_replicas)
            .map(|origin| Node {
                remote: cfg
                    .regional
                    .as_ref()
                    .is_some_and(|p| p.verifier_regions[origin] != p.local),
                endpoint: format!("{origin}/api/v1/internal/deployment/context"),
                busy: 0.into(),
                latency_us: 10_000.into(),
                retry_ms: 0.into(),
            })
            .collect();
        let budget = cfg.verifier_timeout_ms.unwrap_or_else(|| {
            if cfg.verifier_replicas.is_empty() {
                cfg.timeout_ms
            } else {
                (cfg.timeout_ms / 3).min(1000)
            }
        });
        Self {
            nodes,
            thresholds: cfg.regional.as_ref().map(|p| {
                let budget = (cfg.max_connections / 2).max(1) * p.spill_percent;
                (
                    budget.div_ceil(100 * (1 + cfg.verifier_replicas.len())) as u64,
                    p.slow_ms * 1000,
                )
            }),
            slots: Semaphore::new((cfg.max_connections / 2).max(1)),
            budget: Duration::from_millis(budget),
            start: Instant::now(),
            cursor: 0.into(),
        }
    }

    fn select(&self, previous: Option<usize>) -> Option<usize> {
        let now = self.start.elapsed().as_millis() as u64;
        let turn = self.cursor.fetch_add(1, Relaxed);
        let count = self.nodes.len();
        let probe = turn % 32 == 31;
        let offset = if probe { turn / 32 } else { turn } % count;
        (0..count)
            .map(|i| (i + offset) % count)
            .filter(|&i| Some(i) != previous && self.nodes[i].retry_ms.load(Relaxed) <= now)
            .min_by_key(|&i| {
                let node = &self.nodes[i];
                let busy = node.busy.load(Relaxed) as u64;
                let latency = node.latency_us.load(Relaxed);
                let hot = self
                    .thresholds
                    .is_some_and(|(capacity, slow)| busy >= capacity || latency >= slow);
                // Keep resampling a recovered idle local verifier. A denial is
                // still final, even when another region has unused capacity.
                let tier = if hot && !(probe && busy == 0) {
                    2
                } else {
                    u8::from(node.remote)
                };
                (
                    tier,
                    if probe && busy == 0 {
                        0
                    } else {
                        (busy + 1) * latency
                    },
                )
            })
    }
}

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub(super) enum Decision {
    Deployment {
        allowed: bool,
        environment: String,
        deployment: String,
        shard: String,
    },
    Native {
        allowed: bool,
        native_operator: bool,
    },
}

enum Failure {
    Transient,
    Final(Code),
}

async fn verify(app: &Runtime, node: &Node, bearer: &HeaderValue) -> Result<Decision, Failure> {
    let req = Request::post(&node.endpoint)
        .header(header::AUTHORIZATION, bearer)
        .header("X-Infra-Authority", &app.auth)
        .header(header::ACCEPT, "application/json")
        .header(header::CONTENT_TYPE, "application/json")
        .body(Full::new(Bytes::from_static(b"{}")))
        .map_err(|_| Failure::Final(UNAVAILABLE))?;
    let res = app
        .client
        .request(req)
        .await
        .map_err(|_| Failure::Transient)?;
    match res.status() {
        Code::OK => {}
        Code::FORBIDDEN | Code::UNAUTHORIZED | Code::TOO_MANY_REQUESTS => {
            return Err(Failure::Final(res.status()))
        }
        Code::BAD_GATEWAY | Code::SERVICE_UNAVAILABLE | Code::GATEWAY_TIMEOUT => {
            return Err(Failure::Transient)
        }
        _ => return Err(Failure::Final(UNAVAILABLE)),
    }
    let bytes = collect(res.into_body(), 2048)
        .await
        .map_err(|_| Failure::Final(UNAVAILABLE))?;
    let decision: Decision =
        serde_json::from_slice(&bytes).map_err(|_| Failure::Final(UNAVAILABLE))?;
    match decision {
        Decision::Deployment { allowed: true, .. }
        | Decision::Native {
            allowed: true,
            native_operator: true,
        } => Ok(decision),
        _ => Err(Failure::Final(Code::FORBIDDEN)),
    }
}

pub(super) async fn context(app: &Runtime, bearer: &HeaderValue) -> Result<Decision, Code> {
    let value = bearer.as_bytes();
    if !(8..=7800).contains(&value.len())
        || !value[..7].eq_ignore_ascii_case(b"Bearer ")
        || value[7..]
            .iter()
            .any(|&b| !b.is_ascii_graphic() || b == b',')
    {
        return Err(Code::UNAUTHORIZED);
    }
    let pool = &app.verifiers;
    let _slot = pool.slots.try_acquire().map_err(|_| UNAVAILABLE)?;
    let mut previous = None;
    for _ in 0..pool.nodes.len().min(2) {
        let index = pool.select(previous).ok_or(UNAVAILABLE)?;
        let node = &pool.nodes[index];
        node.busy.fetch_add(1, Relaxed);
        let _reservation = InFlight(node);
        let started = Instant::now();
        match timeout(pool.budget, verify(app, node, bearer)).await {
            Ok(Ok(decision)) => {
                let elapsed = started.elapsed().as_micros().clamp(100, 30_000_000) as u64;
                let _ = node
                    .latency_us
                    .fetch_update(Relaxed, Relaxed, |old| Some((7 * old + elapsed) / 8));
                return Ok(decision);
            }
            Ok(Err(Failure::Final(status))) => return Err(status),
            Ok(Err(Failure::Transient)) | Err(_) => {
                if pool.nodes.len() > 1 {
                    node.retry_ms
                        .fetch_max(pool.start.elapsed().as_millis() as u64 + 1000, Relaxed);
                }
                previous = Some(index);
            }
        }
    }
    Err(UNAVAILABLE)
}
