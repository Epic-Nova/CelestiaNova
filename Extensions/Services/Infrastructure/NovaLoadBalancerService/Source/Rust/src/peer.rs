//! Strict HAProxy PROXY v1, before TLS, only on an explicitly private listener.
//! Plain public TLS never consumes proxy metadata. HTTP headers are irrelevant.
use std::net::{IpAddr, SocketAddr};
use tokio::{io::AsyncReadExt, net::TcpStream};

fn source(line: &[u8], peer: SocketAddr) -> Option<IpAddr> {
    let line = std::str::from_utf8(line).ok()?.strip_suffix("\r\n")?;
    if line == "PROXY UNKNOWN" {
        return Some(peer.ip());
    }
    let mut fields = line.strip_prefix("PROXY ")?.split(' ');
    let family = fields.next()?;
    let src = fields.next()?.parse::<IpAddr>().ok()?;
    let dst = fields.next()?.parse::<IpAddr>().ok()?;
    let _src_port = fields.next()?.parse::<u16>().ok()?;
    let _dst_port = fields.next()?.parse::<u16>().ok()?;
    (fields.next().is_none()
        && matches!(
            (family, src, dst),
            ("TCP4", IpAddr::V4(_), IpAddr::V4(_)) | ("TCP6", IpAddr::V6(_), IpAddr::V6(_))
        ))
    .then_some(src)
}

pub async fn client(
    stream: &mut TcpStream,
    peer: SocketAddr,
    proxies: &[IpAddr],
) -> Option<IpAddr> {
    // Container-local health checks use TLS directly. An explicitly
    // listed loopback proxy still has to send its preface.
    if proxies.is_empty()
        || (peer.ip().to_canonical().is_loopback() && !proxies.contains(&peer.ip().to_canonical()))
    {
        return Some(peer.ip());
    }
    if !proxies.contains(&peer.ip().to_canonical()) {
        return None;
    }
    let mut bytes = [0; 107];
    for i in 0..bytes.len() {
        bytes[i] = stream.read_u8().await.ok()?;
        if bytes[i] == b'\n' {
            return source(&bytes[..=i], peer);
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_proxy_line() {
        let p = "127.0.0.1:42".parse().unwrap();
        assert_eq!(
            source(b"PROXY TCP4 192.0.2.1 192.0.2.9 3434 443\r\n", p),
            Some("192.0.2.1".parse().unwrap())
        );
        assert!(source(b"PROXY TCP4 ::1 192.0.2.9 443 80\r\n", p).is_none());
        assert!(source(b"PROXY UNKNOWN\n", p).is_none());
    }
}
