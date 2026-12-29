//! Local concurrency control shared by the edge and native gateway.
//! The PostgreSQL policy writer supplies bounds. Each process independently
//! samples its own load. No file or database access on the request path.
use serde::Deserialize;
use std::{
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

const INVALID: &str = "Invalid gateway admission policy or file permissions";

#[derive(Deserialize, PartialEq, Eq, Debug)]
#[serde(deny_unknown_fields)]
struct Policy {
    schema_version: u8,
    cluster: String,
    term: u64,
    revision: u64,
    min_inflight: usize,
    max_inflight: usize,
    target_ms: u64,
}

struct Source {
    path: PathBuf,
    cluster: String,
}

#[cfg(unix)]
fn read_private(path: &Path) -> Option<Vec<u8>> {
    use std::{
        fs,
        io::Read,
        os::unix::fs::{MetadataExt, OpenOptionsExt},
    };
    const MAX: u64 = 4096;
    let parent = path.parent()?;
    // SAFETY: geteuid has no arguments or preconditions.
    let uid = unsafe { libc::geteuid() };
    let dir = parent.symlink_metadata().ok()?;
    if !path.is_absolute()
        || !dir.is_dir()
        || parent.canonicalize().ok()? != parent
        || (dir.uid() != uid && dir.uid() != 0)
        || dir.mode() & 0o022 != 0
    {
        return None;
    }
    let file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let meta = file.metadata().ok()?;
    if !meta.is_file()
        || meta.uid() != uid
        || meta.mode() & 0o7777 != 0o600
        || meta.nlink() != 1
        || meta.len() > MAX
    {
        return None;
    }
    let mut bytes = Vec::new();
    file.take(MAX + 1).read_to_end(&mut bytes).ok()?;
    (bytes.len() as u64 == meta.len()).then_some(bytes)
}

// Until equivalent owner and ACL checks exist, reject opt-in on non-Unix hosts.
#[cfg(not(unix))]
fn read_private(_: &Path) -> Option<Vec<u8>> {
    None
}

impl Source {
    fn read(&self) -> Option<Policy> {
        let p: Policy = serde_json::from_slice(&read_private(&self.path)?).ok()?;
        (p.schema_version == 1
            && p.cluster == self.cluster
            && p.term > 0
            && p.revision > 0
            && (1..=4096).contains(&p.max_inflight)
            && (1..=p.max_inflight).contains(&p.min_inflight)
            && (5..=60_000).contains(&p.target_ms))
        .then_some(p)
    }
}

#[derive(Clone, Copy, Default, Debug)]
pub struct Snapshot {
    pub term: u64,
    pub revision: u64,
    pub active: usize,
    pub limit: usize,
    pub rejected: u64,
    pub reload_errors: u64,
    pub stale: bool,
}

struct Window {
    start: Instant,
    samples: u64,
    slow: u64,
    failures: u64,
    peak: usize,
}

impl Window {
    fn new(start: Instant) -> Self {
        Self {
            start,
            samples: 0,
            slow: 0,
            failures: 0,
            peak: 0,
        }
    }
}

struct State {
    status: Snapshot,
    policy: Option<Policy>,
    window: Window,
}

impl State {
    fn install(&mut self, policy: Policy, hard: usize) {
        let ceiling = policy.max_inflight.min(hard);
        let floor = policy.min_inflight.min(ceiling);
        self.status.limit = self.status.limit.clamp(floor, ceiling);
        self.status.term = policy.term;
        self.status.revision = policy.revision;
        self.status.stale = false;
        self.window = Window::new(Instant::now());
        self.policy = Some(policy);
    }

    fn reload(&mut self, candidate: Option<Policy>, hard: usize) {
        if let (Some(next), Some(old)) = (candidate, &self.policy) {
            if &next == old {
                self.status.stale = false;
                return;
            }
            // Re-election can carry the same revision, never redefine it.
            if next.term >= old.term
                && (next.revision > old.revision
                    || (next.revision == old.revision
                        && next.min_inflight == old.min_inflight
                        && next.max_inflight == old.max_inflight
                        && next.target_ms == old.target_ms))
            {
                self.install(next, hard);
                return;
            }
        }
        self.status.reload_errors = self.status.reload_errors.saturating_add(1);
        self.status.stale = true;
    }

    fn sample(&mut self, hard: usize, duration: Duration, failed: bool, now: Instant) {
        let Some(p) = &self.policy else { return };
        let w = &mut self.window;
        w.samples += 1;
        w.slow += u64::from(duration > Duration::from_millis(p.target_ms));
        w.failures += u64::from(failed);
        let elapsed = now.saturating_duration_since(w.start);
        if elapsed < Duration::from_millis(250)
            || (w.samples < 8 && elapsed < Duration::from_secs(2))
        {
            return;
        }
        let limit = self.status.limit;
        if w.peak >= (limit * 4).div_ceil(5) {
            // AIMD under pressure only. Slow idle requests do not cause cuts.
            if w.slow * 10 >= w.samples || w.failures * 20 >= w.samples {
                self.status.limit = (limit * 3 / 4).max(p.min_inflight.min(hard));
            } else if w.failures == 0 && !self.status.stale {
                self.status.limit = (limit + 1).min(p.max_inflight.min(hard));
            }
        }
        self.window = Window::new(now);
    }
}

pub struct Controller {
    source: Option<Source>,
    hard: usize,
    state: Mutex<State>,
}

impl Controller {
    pub fn from_env(hard: usize) -> Result<Arc<Self>, &'static str> {
        let source = if let Some(path) = std::env::var_os("NOVA_GATEWAY_POLICY_FILE") {
            let cluster = std::env::var("NOVA_GATEWAY_CLUSTER").map_err(|_| INVALID)?;
            if cluster.is_empty()
                || cluster.len() > 63
                || !cluster.bytes().enumerate().all(|(i, c)| {
                    c.is_ascii_lowercase() || c.is_ascii_digit() || (i > 0 && b".-".contains(&c))
                })
            {
                return Err(INVALID);
            }
            Some(Source {
                path: path.into(),
                cluster,
            })
        } else {
            None
        };
        Self::new(hard, source)
    }

    fn new(hard: usize, source: Option<Source>) -> Result<Arc<Self>, &'static str> {
        if hard == 0 {
            return Err(INVALID);
        }
        let mut state = State {
            status: Snapshot {
                limit: hard,
                ..Default::default()
            },
            policy: None,
            window: Window::new(Instant::now()),
        };
        if let Some(source) = &source {
            state.install(source.read().ok_or(INVALID)?, hard);
        }
        Ok(Arc::new(Self {
            source,
            hard,
            state: Mutex::new(state),
        }))
    }

    pub fn snapshot(&self) -> Snapshot {
        self.state.lock().unwrap().status
    }

    pub fn try_acquire(self: &Arc<Self>) -> Option<Permit> {
        let mut state = self.state.lock().unwrap();
        if state.status.active >= state.status.limit {
            state.status.rejected = state.status.rejected.saturating_add(1);
            return None;
        }
        state.status.active += 1;
        state.window.peak = state.window.peak.max(state.status.active);
        Some(Permit {
            owner: self.clone(),
            start: Instant::now(),
            result: None,
        })
    }

    /// Keep the returned guard alive for the life of this Tokio service.
    #[must_use]
    pub fn watch(self: &Arc<Self>) -> Watch {
        if self.source.is_none() {
            return Watch(None);
        }
        let weak = Arc::downgrade(self);
        Watch(Some(tokio::spawn(async move {
            loop {
                tokio::time::sleep(Duration::from_secs(1)).await;
                let Some(owner) = weak.upgrade() else { break };
                let reader = owner.clone();
                let next = tokio::task::spawn_blocking(move || reader.source.as_ref()?.read())
                    .await
                    .ok()
                    .flatten();
                owner.state.lock().unwrap().reload(next, owner.hard);
            }
        })))
    }
}

pub struct Watch(Option<tokio::task::JoinHandle<()>>);
impl Drop for Watch {
    fn drop(&mut self) {
        if let Some(task) = self.0.take() {
            task.abort();
        }
    }
}

#[must_use]
pub struct Permit {
    owner: Arc<Controller>,
    start: Instant,
    result: Option<bool>,
}
impl Permit {
    pub fn finish(mut self, failed: bool) {
        self.result = Some(failed);
    }
}
impl Drop for Permit {
    fn drop(&mut self) {
        let mut state = self.owner.state.lock().unwrap_or_else(|e| e.into_inner());
        state.status.active -= 1;
        if let Some(failed) = self.result {
            // Old in-flight work releases capacity but must not train a new window.
            if self.start >= state.window.start {
                let now = Instant::now();
                state.sample(self.owner.hard, now.duration_since(self.start), failed, now);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn policy(revision: u64) -> Policy {
        Policy {
            schema_version: 1,
            cluster: "eu1".into(),
            term: 2,
            revision,
            min_inflight: 2,
            max_inflight: 12,
            target_ms: 100,
        }
    }
    fn controller(hard: usize) -> Arc<Controller> {
        let c = Controller::new(hard, None).unwrap();
        c.state.lock().unwrap().install(policy(2), hard);
        c
    }
    #[test]
    fn aimd_respects_bounds_and_spares_idle_traffic() {
        let c = controller(8);
        let mut state = c.state.lock().unwrap();
        let mut run = |slow, failed, peak| {
            state.window.peak = peak;
            let tick = state.window.start + Duration::from_secs(1);
            for _ in 0..8 {
                state.sample(
                    8,
                    Duration::from_millis(if slow { 200 } else { 1 }),
                    failed,
                    tick,
                );
            }
            state.status.limit
        };
        assert_eq!(run(true, false, 1), 8);
        assert_eq!(run(true, false, 8), 6);
        assert_eq!(run(false, false, 6), 7);
        assert_eq!(run(false, false, 7), 8);
        assert_eq!(run(false, true, 8), 6);
        for _ in 0..5 {
            run(true, true, 6);
        }
        assert_eq!(run(true, false, 2), 2);
    }
    #[test]
    fn reload_keeps_inflight_and_rejects_rewrites() {
        let c = controller(4);
        let slots: Vec<_> = (0..4).map(|_| c.try_acquire().unwrap()).collect();
        assert!(c.try_acquire().is_none());
        for change in [
            None,
            Some(policy(1)),
            Some(Policy {
                term: 1,
                ..policy(3)
            }),
            Some(Policy {
                max_inflight: 2,
                ..policy(2)
            }),
            Some(Policy {
                term: 3,
                ..policy(1)
            }),
        ] {
            c.state.lock().unwrap().reload(change, 4);
            assert!(c.snapshot().stale);
            assert_eq!(c.snapshot().limit, 4);
        }
        c.state.lock().unwrap().reload(
            Some(Policy {
                max_inflight: 2,
                ..policy(3)
            }),
            4,
        );
        assert!(!c.snapshot().stale);
        assert_eq!(c.snapshot().limit, 2);
        assert!(c.try_acquire().is_none());
        assert_eq!(c.snapshot().active, 4);
        drop(slots);
        assert_eq!(c.snapshot().active, 0);
        c.try_acquire().unwrap().finish(false);
        assert_eq!(c.snapshot().active, 0);
        assert_eq!(c.snapshot().reload_errors, 5);
    }
    #[cfg(unix)]
    #[test]
    fn private_file_and_atomic_refresh() {
        use std::{
            fs,
            os::unix::fs::{symlink, DirBuilderExt, PermissionsExt},
        };
        let root = std::env::temp_dir().join(format!("nova-policy-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        let path = root.join("policy.json");
        let text = r#"{"schema_version":1,"cluster":"eu1","term":2,"revision":1,"min_inflight":1,"max_inflight":10,"target_ms":25}"#;
        let src = || Source {
            path: path.clone(),
            cluster: "eu1".into(),
        };
        assert!(Controller::new(8, Some(src())).is_err());
        fs::write(&path, text).unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(src().read().is_none());
        fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
        let c = Controller::new(8, Some(src())).unwrap();
        assert_eq!(c.snapshot().limit, 8);
        let link = root.join("link");
        symlink(&path, &link).unwrap();
        assert!(read_private(&link).is_none());
        for bad in [
            text.replace("eu1", "eu2"),
            text.replace("25", "4"),
            text.replace("10", "4097"),
            text.replace("25}", "25,\"extra\":1}"),
        ] {
            fs::write(&path, bad).unwrap();
            assert!(src().read().is_none());
        }
        let tmp = root.join("pending");
        fs::write(
            &tmp,
            text.replace("revision\":1", "revision\":2")
                .replace("10", "3"),
        )
        .unwrap();
        fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600)).unwrap();
        fs::rename(&tmp, &path).unwrap();
        tokio::runtime::Builder::new_current_thread()
            .enable_time()
            .build()
            .unwrap()
            .block_on(async {
                let _guard = c.watch();
                tokio::time::timeout(Duration::from_secs(4), async {
                    while c.snapshot().limit != 3 {
                        tokio::time::sleep(Duration::from_millis(20)).await;
                    }
                })
                .await
                .unwrap();
            });
        fs::remove_dir_all(&root).unwrap();
    }
}
