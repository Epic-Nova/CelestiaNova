//! Region labels are operator policy, never derived from HTTP headers or claims.
use crate::{Config, Runtime, INVALID};
use serde::Deserialize;
use std::collections::{HashMap, HashSet};
use std::io::Write;
use std::path::Path;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering::Relaxed};
use std::sync::Arc;
use std::time::Duration;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Policy {
    pub local: String,
    pub spill_percent: usize,
    pub slow_ms: u64,
    pub verifier_regions: HashMap<String, String>,
    pub groups: HashMap<String, Vec<String>>,
    pub telemetry_dir: Option<String>,
}

fn label(s: &str) -> bool {
    (1..=32).contains(&s.len())
        && s.bytes()
            .enumerate()
            .all(|(i, b)| b.is_ascii_lowercase() || b.is_ascii_digit() || (i != 0 && b == b'-'))
}

pub fn validate(cfg: &Config) -> Result<(), String> {
    let Some(p) = &cfg.regional else {
        return if cfg.targets.iter().all(|t| t.region.is_none()) {
            Ok(())
        } else {
            Err(INVALID.into())
        };
    };
    if !label(&p.local)
        || !(20..=100).contains(&p.spill_percent)
        || !(5..=cfg.timeout_ms).contains(&p.slow_ms)
        || p.groups.len() != cfg.groups.len()
        || p.verifier_regions.len() != 1 + cfg.verifier_replicas.len()
        || !std::iter::once(&cfg.verifier)
            .chain(&cfg.verifier_replicas)
            .all(|v| p.verifier_regions.get(v).is_some_and(|s| label(s)))
        || !p.verifier_regions.values().any(|r| r == &p.local)
        || p.telemetry_dir
            .as_ref()
            .is_some_and(|s| !private_directory(Path::new(s)))
    {
        return Err(INVALID.into());
    }
    for g in &cfg.groups {
        let regions = p.groups.get(&g.name).ok_or(INVALID)?;
        let allowed: HashSet<_> = regions.iter().collect();
        if allowed.len() != regions.len()
            || allowed.is_empty()
            || regions.iter().any(|r| !label(r))
            || cfg
                .targets
                .iter()
                .filter(|t| t.group == g.name)
                .any(|t| !t.region.as_ref().is_some_and(|r| allowed.contains(r)))
        {
            return Err(INVALID.into());
        }
    }
    Ok(())
}

#[derive(Default)]
pub struct Demand {
    pub peak: AtomicUsize,
    pub forecast: AtomicUsize,
    pub pressure: AtomicUsize,
    pub rtt: AtomicU64,
    smoothed: AtomicUsize,
}
impl Demand {
    // Smooth one-second peaks, then project one positive step. A single spike
    // decays automatically. A forecast can change ranking but never admission.
    pub fn tick(&self, active: usize, limit: usize) -> usize {
        let peak = self.peak.swap(0, Relaxed).max(active);
        let last = self.smoothed.load(Relaxed);
        let next = (last * 3 + peak * 16) / 4;
        self.smoothed.store(next, Relaxed);
        let predicted = (next + 4 * next.saturating_sub(last))
            .div_ceil(16)
            .max(peak)
            .min(limit);
        self.forecast.store(predicted, Relaxed);
        predicted
    }
    pub fn rank(
        &self,
        remote: bool,
        active: usize,
        limit: usize,
        latency: u64,
        spill: usize,
        slow_us: u64,
    ) -> (u8, u64) {
        let load = (active.max(self.forecast.load(Relaxed)) * 100 / limit)
            .max(self.pressure.load(Relaxed));
        let delay = latency.max(self.rtt.load(Relaxed));
        let saturated = load >= spill || delay >= slow_us;
        // Prefer spare local capacity. If local nodes are saturated, use spare
        // remote nodes before comparing hot nodes by expected completion time.
        (
            if saturated { 2 } else { u8::from(remote) },
            delay.max(5000) * (100 + load as u64 + if remote { 20 } else { 0 }),
        )
    }
}

fn private_directory(path: &Path) -> bool {
    if !path.is_absolute() {
        return false;
    }
    let Ok(meta) = path.symlink_metadata() else {
        return false;
    };
    if !meta.is_dir() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if meta.mode() & 0o077 != 0 || meta.uid() != unsafe { libc::geteuid() } {
            return false;
        }
    }
    true
}

fn publish(dir: &Path, snapshot: &serde_json::Value) -> std::io::Result<()> {
    if !private_directory(dir) {
        return Err(std::io::ErrorKind::PermissionDenied.into());
    }
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let tmp = dir.join(format!(".ingress-{}-{stamp}.tmp", std::process::id()));
    let mut options = std::fs::OpenOptions::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.write(true).create_new(true).open(&tmp)?;
    let result = (|| {
        serde_json::to_writer(&mut file, snapshot)?;
        file.flush()?;
        std::fs::rename(&tmp, dir.join("ingress.json"))
    })();
    if result.is_err() {
        let _ = std::fs::remove_file(tmp);
    }
    result
}

pub async fn monitor(app: Arc<Runtime>) {
    let Some(p) = &app.cfg.regional else {
        return;
    };
    let mut timer = tokio::time::interval(Duration::from_secs(1));
    timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    loop {
        timer.tick().await;
        let copy = app.clone();
        let exported = tokio::task::spawn_blocking(move || {
            let at = crate::pool::now();
            let targets = copy.pool.sample(at, &copy.cfg);
            if let Some(policy) = &copy.cfg.regional {
                if let Some(dir) = &policy.telemetry_dir {
                    return publish(Path::new(dir), &serde_json::json!({
                        "schema_version": 1, "observed": at, "region": policy.local, "targets": targets
                    }));
                }
            }
            Ok(())
        }).await;
        if p.telemetry_dir.is_some() && !matches!(exported, Ok(Ok(()))) {
            app.pool.export_errors.fetch_add(1, Relaxed);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn peaks_are_bounded_and_decay() {
        let d = Demand::default();
        for _ in 0..6 {
            d.peak.store(8, Relaxed);
            assert!((8..=10).contains(&d.tick(0, 10)));
        }
        assert_eq!(d.tick(0, 10), 5);
        for _ in 0..24 {
            d.tick(0, 10);
        }
        assert_eq!(d.forecast.load(Relaxed), 0);
    }
    #[test]
    fn locality_then_pressure_and_rtt() {
        let d = Demand::default();
        let remote = d.rank(true, 0, 10, 5000, 75, 100000);
        assert!(d.rank(false, 0, 10, 20000, 75, 100000) < remote);
        assert!(d.rank(false, 8, 10, 5000, 75, 100000) > remote);
        assert!(d.rank(false, 0, 10, 120000, 75, 100000) > remote);
    }
}
