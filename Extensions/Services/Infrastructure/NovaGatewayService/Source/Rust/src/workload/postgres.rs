//! Shared, revisioned state for the two workload endpoints only.
//! A transaction at the PostgreSQL writer decides each change. Never replay a
//! command after a lost response: its transaction may already have committed.
use super::{conforms, integral, state_fault, MAX_INTEGER, RECORD};
use crate::{invalid, read_json, Fault, Result};
use serde::Deserialize;
use serde_json::Value;
use std::{
    fs::OpenOptions,
    io::Read,
    net::IpAddr,
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use tokio::{sync::Semaphore, task::JoinHandle, time::timeout};
use tokio_postgres::{
    config::{ChannelBinding, SslMode},
    types::Type,
    Client, Config, NoTls,
};
use tokio_postgres_rustls::MakeRustlsConnect;

const BUDGET: Duration = Duration::from_secs(2);
const PROBE_VALIDITY: Duration = Duration::from_secs(4);
const SQL: &str = "SELECT gateway_workload.apply($1,$2,$3,$4,$5)::text";
const CHECK: &str = "SELECT gateway_workload.ready($1)";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Settings {
    database: String,
    user: String,
    port: u16,
    #[serde(default)]
    socket: Option<PathBuf>,
    #[serde(default)]
    host: Option<String>,
    #[serde(default)]
    address: Option<IpAddr>,
    #[serde(default)]
    ca: Option<PathBuf>,
    #[serde(default)]
    password_file: Option<PathBuf>,
}

fn private_file(path: &Path) -> Result<Vec<u8>> {
    if !path.is_absolute() || path.is_symlink() {
        return Err(invalid());
    }
    let mut options = OpenOptions::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = options.read(true).open(path).map_err(|_| invalid())?;
    let metadata = file.metadata().map_err(|_| invalid())?;
    if !metadata.is_file() || metadata.len() > 8192 {
        return Err(invalid());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        // SAFETY: geteuid has no arguments or preconditions.
        if metadata.mode() & 0o077 != 0
            || metadata.nlink() != 1
            || ![0, unsafe { libc::geteuid() }].contains(&metadata.uid())
        {
            return Err(invalid());
        }
    }
    let mut bytes = vec![];
    file.take(8193)
        .read_to_end(&mut bytes)
        .map_err(|_| invalid())?;
    if bytes.is_empty() || bytes.len() > 8192 {
        return Err(invalid());
    }
    Ok(bytes)
}

fn name_ok(value: &str) -> bool {
    (1..=63).contains(&value.len())
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

struct Database {
    config: Config,
    tls: Option<MakeRustlsConnect>,
}

impl Database {
    fn new(path: &Path) -> Result<Self> {
        let doc = read_json(&private_file(path)?).map_err(|_| invalid())?;
        if doc
            .as_object()
            .is_none_or(|o| o.values().any(Value::is_null))
        {
            return Err(invalid());
        }
        let s: Settings = serde_json::from_value(doc).map_err(|_| invalid())?;
        if !name_ok(&s.database) || !name_ok(&s.user) || s.port == 0 {
            return Err(invalid());
        }
        let mut config = Config::new();
        config
            .user(&s.user)
            .dbname(&s.database)
            .port(s.port)
            .connect_timeout(BUDGET)
            .application_name("nova-gateway")
            .options("-c statement_timeout=1500 -c lock_timeout=800 -c search_path=pg_catalog");
        let tls = match (s.socket, s.host, s.address, s.ca, s.password_file) {
            #[cfg(unix)]
            (Some(dir), None, None, None, None) => {
                use std::os::unix::fs::MetadataExt;
                let meta = dir.symlink_metadata().map_err(|_| invalid())?;
                // SAFETY: geteuid has no arguments or preconditions.
                let uid = unsafe { libc::geteuid() };
                if !dir.is_absolute()
                    || !meta.is_dir()
                    || meta.mode() & 0o022 != 0
                    || ![0, uid].contains(&meta.uid())
                {
                    return Err(invalid());
                }
                config.host_path(dir).ssl_mode(SslMode::Disable);
                None
            }
            (None, Some(host), Some(address), Some(ca), Some(secret)) => {
                if !ca.is_absolute()
                    || ca.to_str().is_none_or(|name| name.is_empty())
                    || host.len() > 253
                    || host.parse::<IpAddr>().is_ok()
                    || host.split('.').any(|label| {
                        !name_ok(label)
                            || label.contains('_')
                            || label.starts_with('-')
                            || label.ends_with('-')
                    })
                    || address.is_unspecified()
                    || address.is_multicast()
                {
                    return Err(invalid());
                }
                let password = String::from_utf8(private_file(&secret)?).map_err(|_| invalid())?;
                let password = password.strip_suffix('\n').unwrap_or(&password);
                if password.is_empty() || password.contains(['\n', '\r', '\0']) {
                    return Err(invalid());
                }
                config
                    .host(host)
                    .hostaddr(address)
                    .password(password)
                    .ssl_mode(SslMode::Require)
                    .channel_binding(ChannelBinding::Require);
                Some(MakeRustlsConnect::new(crate::http::tls_config(
                    ca.to_str().ok_or_else(invalid)?,
                )?))
            }
            _ => return Err(invalid()),
        };
        Ok(Self { config, tls })
    }

    async fn connect(&self) -> Result<Session> {
        // The driver must run for the duration of a session, including idle time.
        macro_rules! connect {
            ($tls:expr) => {{
                let (client, driver) =
                    self.config.connect($tls).await.map_err(|_| state_fault())?;
                Ok(Session {
                    client,
                    task: tokio::spawn(async move {
                        let _ = driver.await;
                    }),
                })
            }};
        }
        match &self.tls {
            Some(tls) => connect!(tls.clone()),
            None => connect!(NoTls),
        }
    }
}

struct Session {
    client: Client,
    task: JoinHandle<()>,
}
impl Drop for Session {
    fn drop(&mut self) {
        self.task.abort();
    }
}

pub(crate) struct Shared {
    pub(super) cluster: String,
    database: Database,
    slots: Semaphore,
    idle: Mutex<Vec<Session>>,
    last_ready: Mutex<Option<Instant>>,
}

impl Shared {
    pub(super) fn new(cluster: String, path: &Path, slots: usize) -> Result<Arc<Self>> {
        if !(1..=63).contains(&cluster.len())
            || !cluster.bytes().enumerate().all(|(i, b)| {
                b.is_ascii_lowercase() || b.is_ascii_digit() || (i > 0 && b".-".contains(&b))
            })
        {
            return Err(invalid());
        }
        Ok(Arc::new(Self {
            cluster,
            database: Database::new(path)?,
            slots: Semaphore::new(slots),
            idle: Mutex::new(Vec::new()),
            last_ready: Mutex::new(None),
        }))
    }

    pub(super) fn ready(&self) -> bool {
        self.last_ready
            .lock()
            .is_ok_and(|at| at.is_some_and(|t| t.elapsed() < PROBE_VALIDITY))
    }

    // One separate connection per gateway. No network I/O in the public API probe.
    pub(super) async fn start(self: Arc<Self>) {
        let mut current = None;
        self.probe(&mut current).await;
        tokio::spawn(async move {
            loop {
                tokio::time::sleep(Duration::from_secs(1)).await;
                self.probe(&mut current).await;
            }
        });
    }
    async fn probe(&self, current: &mut Option<Session>) {
        let result = timeout(BUDGET, async {
            let client = match current.take().filter(|c| !c.client.is_closed()) {
                Some(c) => c,
                None => self.database.connect().await?,
            };
            let allowed = client
                .client
                .query_typed_one(CHECK, &[(&self.cluster, Type::TEXT)])
                .await
                .map_err(|_| state_fault())?
                .try_get::<_, bool>(0)
                .map_err(|_| state_fault())?;
            if !allowed {
                return Err(state_fault());
            }
            *current = Some(client);
            Ok(())
        })
        .await;
        if let Ok(mut stamp) = self.last_ready.lock() {
            *stamp = matches!(result, Ok(Ok(()))).then(Instant::now);
        }
    }

    pub(super) async fn apply(&self, shard: &str, update: Option<&Value>) -> Result<Value> {
        let _slot = self.slots.try_acquire().map_err(|_| {
            let mut err = Fault::new(429, "workload_busy", "Workload concurrency limit reached.");
            err.headers.insert(
                hyper::header::RETRY_AFTER,
                hyper::header::HeaderValue::from_static("1"),
            );
            err
        })?;
        let mut expected = None;
        let mut cpu = None;
        let mut memory = None;
        if let Some(value) = update {
            expected = Some(integral(&value["expected_revision"]).ok_or_else(state_fault)?);
            cpu =
                Some(integral(&value["configuration"]["cpu_millicores"]).ok_or_else(state_fault)?);
            memory =
                Some(integral(&value["configuration"]["memory_bytes"]).ok_or_else(state_fault)?);
        }
        let data = timeout(BUDGET, async {
            let old = self.idle.lock().map_err(|_| state_fault())?.pop();
            let session = match old.filter(|s| !s.client.is_closed()) {
                Some(s) => s,
                None => self.database.connect().await?,
            };
            // One extended-protocol round trip with typed, bound arguments.
            let row = session
                .client
                .query_typed_one(
                    SQL,
                    &[
                        (&self.cluster, Type::TEXT),
                        (&shard, Type::TEXT),
                        (&expected, Type::INT8),
                        (&cpu, Type::INT8),
                        (&memory, Type::INT8),
                    ],
                )
                .await
                .map_err(|_| state_fault())?;
            let text: &str = row.try_get(0).map_err(|_| state_fault())?;
            if text.len() > 4096 {
                return Err(state_fault());
            }
            let parsed = read_json(text.as_bytes()).map_err(|_| state_fault())?;
            self.idle.lock().map_err(|_| state_fault())?.push(session);
            Ok(parsed)
        })
        .await
        .map_err(|_| state_fault())??;
        match data["error"].as_str() {
            Some("revision_conflict") => {
                let current = data["current_revision"]
                    .as_u64()
                    .filter(|v| *v <= MAX_INTEGER)
                    .ok_or_else(state_fault)?;
                Err(super::conflict(current))
            }
            Some("revision_exhausted") => Err(super::exhausted()),
            _ if conforms(&data, &RECORD)
                || (update.is_none()
                    && data == serde_json::json!({"revision":0,"configuration":null})) =>
            {
                Ok(data)
            }
            _ => Err(state_fault()),
        }
    }
}
