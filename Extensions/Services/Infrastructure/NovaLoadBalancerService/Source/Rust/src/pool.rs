//! Only locally declared destinations can enter the pool. Snapshot addresses
//! and role strings are never used as routing targets.
use crate::{private_read, Config, Target};
use serde::Deserialize;
use std::{
    collections::HashSet,
    sync::atomic::{AtomicU64, AtomicUsize, Ordering::*},
    time::{Instant, SystemTime, UNIX_EPOCH},
};

pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

#[derive(Deserialize)]
struct Snapshot {
    schema_version: u8,
    environment: String,
    deployment: String,
    primary: String,
    term: u64,
    revision: u64,
    valid_until: u64,
    instances: Vec<Row>,
}
#[derive(Deserialize)]
struct Row {
    service: String,
    id: String,
    host_id: String,
    state: String,
    health: String,
    observed: u64,
    activated: u64,
    due: u64,
    weight: u64,
    replacement: Option<String>,
    boot_id: Option<String>,
}
pub struct Pool {
    pub nodes: Vec<Node>,
    thresholds: Option<(usize, u64)>,
    pub export_errors: AtomicU64,
    // Independent sampling cycles keep a busy tenant from starving probes elsewhere.
    cursors: std::collections::HashMap<String, AtomicUsize>,
    pub reload_events: AtomicU64,
    pub total: AtomicU64,
    pub rejected: AtomicU64,
    pub failures: AtomicU64,
}
#[derive(Clone, Copy)]
pub enum Route {
    Ordinary,
    FileWorkload,
    SharedWorkload,
}

#[derive(Default)]
struct Circuit {
    retry_at: AtomicU64,
    errors: AtomicU64,
}
impl Circuit {
    fn failed(&self) {
        let n = self.errors.fetch_add(1, Relaxed).min(4);
        self.retry_at.fetch_max(now() + (1 << n), Release);
    }
}
pub struct Node {
    pub target: Target,
    remote: bool,
    pub demand: crate::regional::Demand,
    requests: AtomicUsize,
    latency: AtomicU64,
    probe_until: AtomicU64,
    workload_until: AtomicU64,
    policy_until: AtomicU64,
    shared_until: AtomicU64,
    circuit: Circuit,
    workload_circuit: Circuit,
    weight: AtomicU64,
}
impl Node {
    pub fn probe(&self, ready: bool, workload_ready: bool) {
        let until = if ready { now() + 4 } else { 0 };
        self.workload_until
            .store(if workload_ready { until } else { 0 }, Release);
        self.probe_until.store(until, Release);
    }
    fn eligible(&self, at: u64) -> bool {
        self.probe_until.load(Acquire) > at
            && self.policy_until.load(Acquire) > at
            && self.circuit.retry_at.load(Acquire) <= at
    }
    fn eligible_for(&self, at: u64, route: Route) -> bool {
        match route {
            Route::Ordinary => self.eligible(at),
            Route::FileWorkload => self.target.primary && self.eligible(at),
            Route::SharedWorkload => {
                self.shared_until.load(Acquire) > at
                    && self.probe_until.load(Acquire) > at
                    && self.workload_until.load(Acquire) > at
                    && self.circuit.retry_at.load(Acquire) <= at
                    && self.workload_circuit.retry_at.load(Acquire) <= at
            }
        }
    }
}
pub struct Lease<'a> {
    pub node: &'a Node,
    pool: &'a Pool,
    circuit: &'a Circuit,
    started: Instant,
    done: bool,
}
impl Lease<'_> {
    // A successful device approval may include up to 20 seconds of deliberate
    // waiting. Release the slot without attributing that delay to this region.
    pub fn finish_poll(mut self) {
        self.done = true;
        self.circuit.errors.store(0, Relaxed);
    }

    pub fn finish(mut self, failed: bool) {
        self.done = true;
        if failed {
            self.pool.failures.fetch_add(1, Relaxed);
            self.circuit.failed();
            return;
        }
        self.circuit.errors.store(0, Relaxed);
        let sample = self.started.elapsed().as_micros().clamp(100, 30_000_000) as u64;
        let _ = self
            .node
            .latency
            .fetch_update(Relaxed, Relaxed, |prev| Some((7 * prev + sample) / 8));
    }
}
impl Drop for Lease<'_> {
    fn drop(&mut self) {
        self.node.requests.fetch_sub(1, Release);
        // A cancelled client request must not open the backend circuit.
        if !self.done {
            self.pool.failures.fetch_add(1, Relaxed);
        }
    }
}

impl Pool {
    pub fn new(cfg: &Config) -> Self {
        Self {
            thresholds: cfg
                .regional
                .as_ref()
                .map(|p| (p.spill_percent, p.slow_ms * 1000)),
            export_errors: 0.into(),
            nodes: cfg
                .targets
                .iter()
                .cloned()
                .map(|target| Node {
                    remote: cfg
                        .regional
                        .as_ref()
                        .is_some_and(|p| target.region.as_ref() != Some(&p.local)),
                    demand: Default::default(),
                    target,
                    requests: 0.into(),
                    latency: 10_000.into(),
                    probe_until: 0.into(),
                    policy_until: 0.into(),
                    shared_until: 0.into(),
                    workload_until: 0.into(),
                    circuit: Circuit::default(),
                    workload_circuit: Circuit::default(),
                    weight: 100.into(),
                })
                .collect(),
            cursors: cfg
                .groups
                .iter()
                .map(|g| (g.name.clone(), 0.into()))
                .collect(),
            reload_events: 0.into(),
            total: 0.into(),
            rejected: 0.into(),
            failures: 0.into(),
        }
    }
    pub fn sample(&self, at: u64, config: &Config) -> Vec<serde_json::Value> {
        let limit = config.max_per_target;
        self.nodes.iter().filter_map(|n| {
            let group=config.groups.iter().find(|g| g.name == n.target.group)?;
            let shared = group.workload_cluster.is_some();
            let ready = n.probe_until.load(Acquire)>at && (!shared || n.workload_until.load(Acquire)>at);
            let active = n.requests.load(Relaxed);
            let forecast = n.demand.tick(active, limit);
            Some(serde_json::json!({
                "environment": group.environment, "deployment": group.deployment,
                "shard": group.shard, "workload_cluster": group.workload_cluster,
                "workload_ready": ready,
                "workload_eligible": if shared { n.eligible_for(at,Route::SharedWorkload) } else { n.eligible(at) },
                "id": n.target.id, "group": n.target.group, "region": n.target.region,
                "eligible": n.eligible(at), "active": active, "limit": limit,
                "latency_us": n.latency.load(Relaxed), "forecast_active": forecast,
                "pressure_percent": n.demand.pressure.load(Relaxed), "probe_us": n.demand.rtt.load(Relaxed)
            }))
        }).collect()
    }
    pub fn status(&self) -> (bool, String) {
        let at = now();
        let healthy = self.nodes.iter().filter(|n| n.eligible(at)).count();
        let busy = self
            .nodes
            .iter()
            .map(|n| n.requests.load(Relaxed))
            .sum::<usize>();
        let latency = self
            .nodes
            .iter()
            .map(|n| n.latency.load(Relaxed))
            .max()
            .unwrap_or_default();
        // A draining replica must not take its healthy siblings offline. The file
        // store still requires its one authorized primary for workload requests.
        let available = self
            .cursors
            .keys()
            .filter(|group| {
                self.nodes
                    .iter()
                    .any(|node| node.target.group == group.as_str() && node.eligible(at))
            })
            .count();
        (available == self.cursors.len(), format!(
            "ready={healthy}/{} groups={available}/{} active={busy} admitted={} unavailable={} failed={} max_ewma_us={latency} updates={} export_errors={}",
            self.nodes.len(), self.cursors.len(), self.total.load(Relaxed),
            self.rejected.load(Relaxed), self.failures.load(Relaxed), self.reload_events.load(Relaxed), self.export_errors.load(Relaxed)
        ))
    }
    pub fn select(
        &self,
        group: &str,
        route: Route,
        max: usize,
        exclude: Option<&str>,
    ) -> Option<Lease<'_>> {
        let at = now();
        let round = self.cursors.get(group)?.fetch_add(1, Relaxed);
        // Periodically resample a recovered, idle node even if it used to be slow.
        let explore = round % 32 == 31;
        let offset = (if explore { round / 32 } else { round }) % self.nodes.len();
        // Prefer expected completion time; rotate ties so idle nodes get samples.
        for _ in 0..3 {
            let node = self
                .nodes
                .iter()
                .cycle()
                .skip(offset)
                .take(self.nodes.len())
                .filter(|n| {
                    n.target.group == group
                        && Some(n.target.id.as_str()) != exclude
                        && n.eligible_for(at, route)
                        && n.requests.load(Relaxed) < max
                })
                .min_by_key(|n| {
                    // An old version past the normal ramp is a last resort,
                    // never preferred over a ready replacement, even on exploration.
                    let standby = n.policy_until.load(Acquire) <= at;
                    let active = n.requests.load(Relaxed);
                    let latency = n.latency.load(Relaxed);
                    let (spill, cost) = match self.thresholds {
                        Some((load, slow)) => {
                            n.demand.rank(n.remote, active, max, latency, load, slow)
                        }
                        None => (0, latency.max(5000)),
                    };
                    let score = if explore && active == 0 {
                        0
                    } else {
                        cost * (1 + active as u64) / n.weight.load(Relaxed)
                    };
                    (standby, spill, score)
                })?;
            if let Ok(previous) = node
                .requests
                .fetch_update(AcqRel, Relaxed, |v| (v < max).then_some(v + 1))
            {
                if !node.eligible_for(now(), route) {
                    node.requests.fetch_sub(1, Release);
                    continue;
                }
                if self.thresholds.is_some() {
                    node.demand.peak.fetch_max(previous + 1, Relaxed);
                }
                self.total.fetch_add(1, Relaxed);
                return Some(Lease {
                    node,
                    pool: self,
                    // PostgreSQL failures must not disable unrelated API routes.
                    circuit: match route {
                        Route::SharedWorkload => &node.workload_circuit,
                        _ => &node.circuit,
                    },
                    started: Instant::now(),
                    done: false,
                });
            }
        }
        None
    }
    pub fn refresh(&self, group: &crate::Group, mark: &mut (u64, u64, String)) {
        let apply = || -> Option<(Snapshot, Vec<(u64, u64, u64)>)> {
            let s: Snapshot =
                serde_json::from_slice(&private_read(&group.snapshot, 262144).ok()?).ok()?;
            let at = now();
            if s.schema_version != 1
                || s.primary.is_empty()
                || s.term == 0
                || s.revision == 0
                || s.instances.len() > 128
                || s.environment != group.environment
                || s.deployment != group.deployment
                || s.valid_until <= at
                || s.valid_until > at + 15
                || (s.term, s.revision) < (mark.0, mark.1)
                || (s.term == mark.0 && s.primary != mark.2)
            {
                return None;
            }
            let mut ids = HashSet::new();
            let mut by_boot = std::collections::HashMap::new();
            for row in &s.instances {
                if let Some(boot) = &row.boot_id {
                    if boot.is_empty() || by_boot.insert(boot, row).is_some() {
                        return None;
                    }
                }
                if !ids.insert((&row.service, &row.id)) || !(1..=100).contains(&row.weight) {
                    return None;
                }
            }
            let entries = self
                .nodes
                .iter()
                .filter(|n| n.target.group == group.name)
                .map(|node| {
                    let row = s.instances.iter().find(|r| {
                        r.service == "novagatewayservice"
                            && r.id == node.target.id
                            && r.host_id == node.target.host_id
                            && r.state == "ready"
                            && r.health == "healthy"
                            && r.observed <= at
                            && at - r.observed < 15
                    });
                    let Some(r) = row else {
                        return (0, 0, 1);
                    };
                    let mut weight = r.weight;
                    if r.activated > 0 {
                        weight =
                            (weight * (3 + at.saturating_sub(r.activated)).min(30) / 30).max(1);
                    }
                    let mut until = if r.due == 0 { u64::MAX } else { r.due };
                    // A successor's general probe is insufficient proof of its
                    // database access. Retain the predecessor for workload-only
                    // fallback strictly until the original registry deadline.
                    let shared_until = s.valid_until.min(r.observed + 15).min(until);
                    if r.replacement.is_some() {
                        // Never split writes between two owners of the workload state.
                        if node.target.primary || r.due == 0 {
                            return (0, 0, 1);
                        }
                        let mut next = r;
                        for _ in 0..by_boot.len() {
                            let Some(boot) = &next.replacement else { break };
                            let Some(candidate) = by_boot.get(boot) else {
                                return (0, 0, 1);
                            };
                            if candidate.service != r.service {
                                return (0, 0, 1);
                            }
                            next = candidate;
                        }
                        if next.replacement.is_some() {
                            return (0, 0, 1);
                        }
                        if next.state == "ready"
                            && next.health == "healthy"
                            && next.observed <= at
                            && at - next.observed < 15
                            && next.activated > 0
                            && next.activated <= at
                            && (next.due == 0 || next.due > at)
                            && self.nodes.iter().any(|new| {
                                new.target.group == group.name
                                    && new.target.id == next.id
                                    && new.target.host_id == next.host_id
                                    && new.probe_until.load(Acquire) > at
                                    && new.circuit.retry_at.load(Acquire) <= at
                            })
                        {
                            until = until.min(next.activated.saturating_add(30));
                        }
                        weight = (weight * until.saturating_sub(at).min(30) / 30).max(1);
                    }
                    (shared_until.min(until), shared_until, weight)
                })
                .collect();
            Some((s, entries))
        };
        let entries = match apply() {
            Some((s, entries)) => {
                *mark = (s.term, s.revision, s.primary);
                entries
            }
            None => Vec::new(),
        };
        for (i, node) in self
            .nodes
            .iter()
            .filter(|n| n.target.group == group.name)
            .enumerate()
        {
            let (until, shared_until, weight) = entries.get(i).copied().unwrap_or((0, 0, 1));
            node.shared_until.store(shared_until, Release);
            node.weight.store(weight, Relaxed);
            node.policy_until.store(until, Release);
        }
    }
}
