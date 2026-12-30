//! One shared charge per public request, after the fast in-process ValveCore
//! check. Private pool workers and liveness probes stay independent of Redis.
use celestia_sdk::valve::{identity, Denial, Endpoint, Valve};
use redis::{aio::MultiplexedConnection, AsyncConnectionConfig, RedisConnectionInfo, Script};
use ring::hmac;
use serde::Deserialize;
use std::{
    collections::HashMap,
    fs::OpenOptions,
    io::Read,
    net::{IpAddr, SocketAddr},
    path::{Path, PathBuf},
    sync::Arc,
    time::Duration,
};
use tokio::{
    net::TcpStream,
    sync::{Mutex, Semaphore},
    task::JoinHandle,
    time::{timeout_at, Instant},
};
use tokio_rustls::{
    rustls::{self, pki_types::ServerName},
    TlsConnector,
};

const INVALID: &str = "Invalid NOVA_VALVE_CLUSTER_FILE or ValveCore configuration";
type Bucket = [u64; 3];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Settings {
    namespace: String,
    address: SocketAddr,
    hostname: String,
    ca_file: PathBuf,
    cert_file: PathBuf,
    key_file: PathBuf,
    username: String,
    password_file: PathBuf,
    identity_key_file: PathBuf,
    timeout_ms: u64,
    max_pending: usize,
}

// All files are owner-only KeyForge material or operator configuration.
// No credential can be supplied in the Redis URI or in an environment variable.
fn private(path: &Path) -> Result<Vec<u8>, &'static str> {
    if !path.is_absolute() || path.is_symlink() {
        return Err(INVALID);
    }
    let mut options = OpenOptions::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = options.read(true).open(path).map_err(|_| INVALID)?;
    let meta = file.metadata().map_err(|_| INVALID)?;
    if !meta.is_file() || meta.len() > 65536 {
        return Err(INVALID);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        // SAFETY: geteuid has no arguments or preconditions.
        if meta.mode() & 0o077 != 0
            || meta.nlink() != 1
            || ![0, unsafe { libc::geteuid() }].contains(&meta.uid())
        {
            return Err(INVALID);
        }
    }
    let mut bytes = vec![];
    file.take(65537)
        .read_to_end(&mut bytes)
        .map_err(|_| INVALID)?;
    if bytes.is_empty() || bytes.len() > 65536 {
        return Err(INVALID);
    }
    Ok(bytes)
}

fn credential(path: &Path) -> Result<String, &'static str> {
    let v = String::from_utf8(private(path)?).map_err(|_| INVALID)?;
    let s = v.trim_end_matches(['\r', '\n']);
    if !(32..=256).contains(&s.len()) || !s.bytes().all(|c| c.is_ascii_graphic()) {
        return Err(INVALID);
    }
    Ok(s.into())
}

pub struct Meter {
    local: Valve,
    shared: Option<Box<Shared>>,
}
impl Meter {
    pub fn new(local: Valve) -> Result<Self, String> {
        let shared = std::env::var_os("NOVA_VALVE_CLUSTER_FILE")
            .map(|path| Shared::load(Path::new(&path), local).map(Box::new))
            .transpose()?;
        Ok(Self { local, shared })
    }
    pub async fn admit(
        &self,
        endpoint: Endpoint,
        peer: IpAddr,
        busy: bool,
        pooled: bool,
    ) -> Result<(), Denial> {
        self.local.admit(endpoint, peer, busy, pooled)?;
        if let Some(shared) = &self.shared {
            if !pooled && endpoint != Endpoint::Probe {
                return shared.charge(endpoint, identity(peer), busy).await;
            }
        }
        Ok(())
    }
}

struct Link {
    connection: MultiplexedConnection,
    driver: JoinHandle<()>,
}
impl Drop for Link {
    fn drop(&mut self) {
        self.driver.abort();
    }
}
#[derive(Default)]
struct State {
    link: Option<Link>,
    reconnect_after: Option<Instant>,
}

struct Shared {
    namespace: String,
    addr: SocketAddr,
    name: ServerName<'static>,
    tls: TlsConnector,
    credentials: RedisConnectionInfo,
    key: hmac::Key,
    script: Script,
    policies: HashMap<String, Bucket>,
    limit: Semaphore,
    timeout: Duration,
    state: Mutex<State>,
}

fn label(name: &str) -> bool {
    (1..=64).contains(&name.len())
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
}

impl Shared {
    fn load(path: &Path, valve: Valve) -> Result<Self, &'static str> {
        let cfg: Settings = serde_json::from_slice(&private(path)?).map_err(|_| INVALID)?;
        let private_ip = match cfg.address.ip() {
            IpAddr::V4(ip) => ip.is_loopback() || ip.is_private(),
            IpAddr::V6(ip) => ip.is_loopback() || ip.is_unique_local(),
        };
        if !label(&cfg.namespace)
            || !label(&cfg.username)
            || cfg.username == "default"
            || !(10..=2000).contains(&cfg.timeout_ms)
            || !(1..=4096).contains(&cfg.max_pending)
            || !private_ip
            || cfg.address.port() == 0
        {
            return Err(INVALID);
        }
        let name = ServerName::try_from(cfg.hostname).map_err(|_| INVALID)?;
        let mut roots = rustls::RootCertStore::empty();
        for cert in rustls_pemfile::certs(&mut private(&cfg.ca_file)?.as_slice()) {
            roots.add(cert.map_err(|_| INVALID)?).map_err(|_| INVALID)?;
        }
        if roots.is_empty() {
            return Err(INVALID);
        }
        let chain = rustls_pemfile::certs(&mut private(&cfg.cert_file)?.as_slice())
            .collect::<Result<Vec<_>, _>>()
            .map_err(|_| INVALID)?;
        let secret = rustls_pemfile::private_key(&mut private(&cfg.key_file)?.as_slice())
            .map_err(|_| INVALID)?
            .ok_or(INVALID)?;
        let tls = rustls::ClientConfig::builder_with_provider(Arc::new(
            rustls::crypto::ring::default_provider(),
        ))
        .with_protocol_versions(&[&rustls::version::TLS13])
        .map_err(|_| INVALID)?
        .with_root_certificates(roots)
        .with_client_auth_cert(chain, secret)
        .map_err(|_| INVALID)?;
        let password = credential(&cfg.password_file)?;
        let id_key = credential(&cfg.identity_key_file)?;
        if password == id_key {
            return Err(INVALID);
        }
        let credentials = RedisConnectionInfo::default()
            .set_protocol(redis::ProtocolVersion::RESP2)
            .set_username(cfg.username)
            .set_password(password)
            .set_skip_set_lib_name();
        let policies: HashMap<String, Bucket> =
            serde_json::from_slice(&valve.buckets().map_err(|_| INVALID)?).map_err(|_| INVALID)?;
        use Endpoint::*;
        for policy in [Read, Write, Command, Query, Expensive, Credentials]
            .map(Endpoint::policy)
            .into_iter()
            .chain(["gateway-pressure"])
        {
            let [burst, rate, cost] = *policies.get(policy).ok_or(INVALID)?;
            if !(1..=1_000_000).contains(&burst)
                || !(1..=1_000_000).contains(&rate)
                || !(1..=86_400_000).contains(&cost)
            {
                return Err(INVALID);
            }
        }
        Ok(Self {
            namespace: cfg.namespace,
            addr: cfg.address,
            name,
            tls: TlsConnector::from(Arc::new(tls)),
            credentials,
            key: hmac::Key::new(hmac::HMAC_SHA256, id_key.as_bytes()),
            script: Script::new(include_str!("bucket.lua")),
            policies,
            limit: Semaphore::new(cfg.max_pending),
            timeout: Duration::from_millis(cfg.timeout_ms),
            state: Mutex::new(State::default()),
        })
    }

    async fn connect(&self) -> Result<Link, ()> {
        let socket = TcpStream::connect(self.addr).await.map_err(|_| ())?;
        socket.set_nodelay(true).map_err(|_| ())?;
        let tls = self
            .tls
            .connect(self.name.clone(), socket)
            .await
            .map_err(|_| ())?;
        let config = AsyncConnectionConfig::new().set_response_timeout(Some(self.timeout));
        let (connection, driver) =
            MultiplexedConnection::new_with_config(&self.credentials, tls, config)
                .await
                .map_err(|_| ())?;
        Ok(Link {
            connection,
            driver: tokio::spawn(driver),
        })
    }

    // Only the handshake holds the lock across I/O. Normal requests pipeline
    // concurrently on a cloned connection and share one absolute deadline.
    async fn checkout(
        &self,
        deadline: Instant,
    ) -> Result<(MultiplexedConnection, tokio::task::Id), Denial> {
        let mut state = timeout_at(deadline, self.state.lock())
            .await
            .map_err(|_| Denial::Unavailable)?;
        if state.reconnect_after.is_some_and(|t| t > Instant::now()) {
            return Err(Denial::Unavailable);
        }
        if state.link.is_none() {
            match timeout_at(deadline, self.connect()).await {
                Ok(Ok(link)) => state.link = Some(link),
                _ => {
                    state.reconnect_after = Some(Instant::now() + Duration::from_millis(500));
                    return Err(Denial::Unavailable);
                }
            }
        }
        let link = state.link.as_ref().ok_or(Denial::Unavailable)?;
        Ok((link.connection.clone(), link.driver.id()))
    }

    async fn charge(&self, endpoint: Endpoint, peer: IpAddr, busy: bool) -> Result<(), Denial> {
        let _slot = self.limit.try_acquire().map_err(|_| Denial::Unavailable)?;
        let deadline = Instant::now() + self.timeout;
        let (mut con, id) = self.checkout(deadline).await?;
        let subject = hmac::sign(&self.key, peer.to_string().as_bytes());
        let mut tag = String::with_capacity(32);
        for b in &subject.as_ref()[..16] {
            use std::fmt::Write;
            write!(tag, "{b:02x}").unwrap();
        }
        let mut cmd = self.script.prepare_invoke();
        let pressure = (busy && endpoint.pressure_sensitive()).then_some("gateway-pressure");
        for policy in std::iter::once(endpoint.policy()).chain(pressure) {
            cmd.key(format!("valve:{}:{{{tag}}}:{policy}", self.namespace));
            for arg in self.policies[policy] {
                cmd.arg(arg);
            }
        }
        match timeout_at(deadline, cmd.invoke_async::<u32>(&mut con)).await {
            Ok(Ok(0)) => Ok(()),
            Ok(Ok(wait)) => Err(Denial::Retry(wait)),
            // A rejected policy revision affects its bucket, not the transport
            // or unrelated requests multiplexed on this connection.
            Ok(Err(err))
                if !err.is_connection_dropped() && !err.is_io_error() && !err.is_timeout() =>
            {
                Err(Denial::Unavailable)
            }
            _ => {
                // The debit might have committed. Never replay it or switch
                // to local-only limits during an outage.
                if let Ok(mut state) = self.state.try_lock() {
                    if state.link.as_ref().is_some_and(|l| l.driver.id() == id) {
                        state.link = None;
                        state.reconnect_after = Some(Instant::now() + Duration::from_millis(500));
                    }
                }
                Err(Denial::Unavailable)
            }
        }
    }
}
