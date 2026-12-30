//! Typed ValveCore calls. Keys are bounded socket identities, never arbitrary
//! paths, bearer tokens or forwarded HTTP fields.
use super::dependencies::Dependencies;
use std::net::{IpAddr, Ipv6Addr};

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Endpoint {
    Credentials,
    Read,
    Write,
    Expensive,
    Query,
    Command,
    Probe,
}
impl Endpoint {
    pub fn classify(method: &str, path: &str) -> Self {
        if method == "GET" && path == "/gateway/v1/status" {
            return Self::Probe;
        }
        let path = path.trim_end_matches('/');
        if method == "POST" {
            match path {
                "/gateway/v1/query" => return Self::Query,
                "/gateway/v1/command" | "/gateway/v1/mesh/control" => return Self::Command,
                _ => {}
            }
        }
        let read = matches!(method, "GET" | "HEAD" | "OPTIONS");
        let mut expensive = false;
        for segment in path.split('/') {
            match segment {
                "login" | "server-login" | "password" | "forgot-password" | "reset-password"
                | "register" | "mfa" | "two-factor" | "otp" | "totp" | "deployment-token"
                | "token" | "refresh" | "recover" | "recovery" => return Self::Credentials,
                "command" | "query" | "export" | "search" | "import" | "backup" | "restore"
                | "native-login" | "download" | "validate" => expensive = true,
                _ => {}
            }
        }
        match (expensive, read) {
            (true, _) => Self::Expensive,
            (_, true) => Self::Read,
            _ => Self::Write,
        }
    }
    pub fn pressure_sensitive(self) -> bool {
        matches!(self, Self::Write | Self::Expensive | Self::Command)
    }
    pub fn policy(self) -> &'static str {
        match self {
            Self::Credentials => "auth-attempt-limit",
            Self::Read => "gateway-read",
            Self::Write => "gateway-write",
            Self::Expensive => "gateway-expensive",
            Self::Query => "gateway-query",
            Self::Command => "gateway-command",
            Self::Probe => "gateway-probe",
        }
    }
}

#[derive(Clone, Copy)]
pub struct Valve(Dependencies);

#[derive(Debug, PartialEq)]
pub enum Denial {
    Retry(u32),
    Unavailable,
}

pub fn identity(addr: IpAddr) -> IpAddr {
    match addr.to_canonical() {
        IpAddr::V6(v6) => IpAddr::V6(Ipv6Addr::from(u128::from(v6) & (u128::MAX << 64))),
        ip => ip,
    }
}

impl Valve {
    pub fn required(host: Dependencies) -> Result<Self, String> {
        let invalid = "Missing ValveCore gateway policies";
        let names = host
            .call("valvecore", "valve.policies.v1", &[], 8192)
            .map_err(|_| invalid)?;
        let names = std::str::from_utf8(&names).map_err(|_| invalid)?;
        use Endpoint::*;
        for name in [Credentials, Read, Write, Expensive, Query, Command, Probe]
            .map(Endpoint::policy)
            .into_iter()
            .chain(["gateway-pressure", "gateway-worker"])
        {
            if !names.lines().any(|n| n == name) {
                return Err(invalid.into());
            }
        }
        Ok(Self(host))
    }
    /// The active ValveCore configuration, sampled once at listener startup.
    pub fn buckets(&self) -> Result<Vec<u8>, Denial> {
        self.0
            .call("valvecore", "valve.buckets.v1", &[], 8192)
            .map_err(|_| Denial::Unavailable)
    }
    fn check(&self, policy: &str, key: &str) -> Result<(), Denial> {
        let input = format!("{policy}\n{key}");
        let bytes = self
            .0
            .call("valvecore", "valve.check.v1", input.as_bytes(), 16)
            .map_err(|_| Denial::Unavailable)?;
        match std::str::from_utf8(&bytes)
            .ok()
            .and_then(|s| s.parse::<u32>().ok())
        {
            Some(0) => Ok(()),
            Some(seconds) => Err(Denial::Retry(seconds)),
            None => Err(Denial::Unavailable),
        }
    }
    /// A private worker receives pooled sockets. Its shared safety ceiling
    /// must never replace per-client limits at the public ingress.
    pub fn admit(
        &self,
        endpoint: Endpoint,
        peer: IpAddr,
        busy: bool,
        pooled: bool,
    ) -> Result<(), Denial> {
        let key = identity(peer).to_string();
        if pooled && endpoint != Endpoint::Probe {
            self.check("gateway-worker", endpoint.policy())?;
        } else {
            self.check(endpoint.policy(), &key)?;
        }
        if busy && endpoint.pressure_sensitive() {
            self.check("gateway-pressure", if pooled { "pool" } else { &key })?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_keys_and_endpoint_families() {
        use Endpoint::*;
        assert_eq!(
            Endpoint::classify("POST", "/api/auth/v1/authentication/login/"),
            Credentials
        );
        assert_eq!(
            Endpoint::classify("POST", "/api/auth/v1/authentication/deployment-token"),
            Credentials
        );
        assert_eq!(Endpoint::classify("POST", "/gateway/v1/query"), Query);
        assert_eq!(Endpoint::classify("POST", "/gateway/v1/command"), Command);
        assert_eq!(Endpoint::classify("GET", "/gateway/v1/status"), Probe);
        assert_eq!(Endpoint::classify("GET", "/gateway/v1/status/"), Read);
        assert_eq!(
            Endpoint::classify("POST", "/gateway/v1/mesh/control"),
            Command
        );
        assert_eq!(Endpoint::classify("POST", "/gateway/v1/status"), Write);
        assert_eq!(
            Endpoint::classify("GET", "/documents/5342/export"),
            Expensive
        );
        assert_eq!(Endpoint::classify("GET", "/documents/5342"), Read);
        assert_eq!(
            identity("::ffff:192.0.2.1".parse().unwrap()).to_string(),
            "192.0.2.1"
        );
        assert_eq!(
            identity("2001:db8:0:1::ff".parse().unwrap()).to_string(),
            "2001:db8:0:1::"
        );
    }
}
