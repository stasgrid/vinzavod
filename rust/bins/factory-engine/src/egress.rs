//! Where workflows may send requests. HTTP and notification nodes and MCP
//! servers are configured by users, so the engine itself (which trusts the
//! portal's user header on loopback), the host's other local services and
//! cloud metadata (link-local) must stay out of reach. Private networks stay
//! allowed: the center exists to call internal systems. The name is resolved
//! once, every address is checked, and the connection goes to a checked
//! address only; redirects are not followed.

use std::net::{IpAddr, SocketAddr};
use std::time::Duration;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Egress {
    /// Production: no loopback, link-local, unspecified or multicast targets.
    Strict,
    /// Development and tests with local fakes: loopback is allowed too.
    AllowLoopback,
}

impl Egress {
    /// `FACTORY_EGRESS=allow-loopback` relaxes the policy for a dev stand.
    pub fn from_env() -> Self {
        match std::env::var("FACTORY_EGRESS").as_deref() {
            Ok("allow-loopback") => Egress::AllowLoopback,
            _ => Egress::Strict,
        }
    }
}

/// CIDRs of `FACTORY_EGRESS_DENY` (comma-separated): the host's own
/// networks, a cluster's node, pod and service ranges, container bridges.
fn deny_list() -> &'static [(IpAddr, u8)] {
    static DENY: std::sync::OnceLock<Vec<(IpAddr, u8)>> = std::sync::OnceLock::new();
    DENY.get_or_init(|| parse_cidrs(&std::env::var("FACTORY_EGRESS_DENY").unwrap_or_default()))
}

/// "10.0.0.0/8, 172.29.0.1, fd00::/8" → networks; unparsable entries are skipped.
pub fn parse_cidrs(text: &str) -> Vec<(IpAddr, u8)> {
    text.split(',')
        .filter_map(|item| {
            let item = item.trim();
            let (addr, bits) = item.split_once('/').unwrap_or((item, ""));
            let ip: IpAddr = addr.parse().ok()?;
            let max = if ip.is_ipv4() { 32 } else { 128 };
            let bits = if bits.is_empty() {
                max
            } else {
                bits.parse().ok().filter(|b| *b <= max)?
            };
            Some((ip, bits))
        })
        .collect()
}

pub fn in_network(ip: IpAddr, (net, bits): (IpAddr, u8)) -> bool {
    match (ip, net) {
        (IpAddr::V4(ip), IpAddr::V4(net)) => {
            let mask = if bits == 0 {
                0
            } else {
                u32::MAX << (32 - u32::from(bits))
            };
            u32::from(ip) & mask == u32::from(net) & mask
        }
        (IpAddr::V6(ip), IpAddr::V6(net)) => {
            let mask = if bits == 0 {
                0
            } else {
                u128::MAX << (128 - u32::from(bits))
            };
            u128::from(ip) & mask == u128::from(net) & mask
        }
        _ => false,
    }
}

/// Addresses no user-configured request may reach (besides loopback, which
/// the policy decides, and the configured deny list).
pub fn forbidden(ip: IpAddr, egress: Egress) -> bool {
    let ip = match ip {
        IpAddr::V6(v6) => v6
            .to_ipv4_mapped()
            .map(IpAddr::V4)
            .unwrap_or(IpAddr::V6(v6)),
        v4 => v4,
    };
    deny_list().iter().any(|net| in_network(ip, *net)) || basic_forbidden(ip, egress)
}

fn basic_forbidden(ip: IpAddr, egress: Egress) -> bool {
    let ip = match ip {
        IpAddr::V6(v6) => v6
            .to_ipv4_mapped()
            .map(IpAddr::V4)
            .unwrap_or(IpAddr::V6(v6)),
        v4 => v4,
    };
    let loopback = ip.is_loopback();
    let always = match ip {
        IpAddr::V4(v4) => {
            v4.is_unspecified()
                || v4.is_link_local()
                || v4.is_multicast()
                || v4.is_broadcast()
                || v4.octets()[0] == 0
        }
        IpAddr::V6(v6) => {
            v6.is_unspecified() || v6.is_multicast() || (v6.segments()[0] & 0xffc0) == 0xfe80 // link-local
        }
    };
    always || (loopback && egress == Egress::Strict)
}

/// Checks the URL and resolves its host; the addresses to connect to.
pub async fn vet(url: &str, egress: Egress) -> Result<(reqwest::Url, Vec<SocketAddr>), String> {
    let parsed = reqwest::Url::parse(url).map_err(|_| "некорректный адрес".to_owned())?;
    if !matches!(parsed.scheme(), "http" | "https") {
        return Err("разрешены только адреса http и https".into());
    }
    let host = parsed
        .host_str()
        .ok_or("в адресе нет хоста")?
        .trim_matches(|c| c == '[' || c == ']')
        .to_owned();
    let port = parsed.port_or_known_default().ok_or("в адресе нет порта")?;
    let addrs: Vec<SocketAddr> = tokio::time::timeout(
        Duration::from_secs(10),
        tokio::net::lookup_host((host.as_str(), port)),
    )
    .await
    .map_err(|_| format!("имя {host} не разрешилось за 10 с"))?
    .map_err(|_| format!("имя {host} не разрешается"))?
    .collect();
    if addrs.is_empty() {
        return Err(format!("имя {host} не разрешается"));
    }
    if let Some(bad) = addrs.iter().find(|a| forbidden(a.ip(), egress)) {
        return Err(format!(
            "адрес {} запрещён политикой исходящих запросов центра",
            bad.ip()
        ));
    }
    Ok((parsed, addrs))
}

/// A client pinned to the vetted addresses of the URL's host.
pub async fn client(
    url: &str,
    egress: Egress,
    timeout: Duration,
) -> Result<(reqwest::Url, reqwest::Client), String> {
    let (parsed, addrs) = vet(url, egress).await?;
    crate::tls_ready();
    let mut builder = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(timeout);
    if let Some(host) = parsed.host_str()
        && host
            .trim_matches(|c| c == '[' || c == ']')
            .parse::<IpAddr>()
            .is_err()
    {
        builder = builder.resolve_to_addrs(host, &addrs);
    }
    let client = builder.build().map_err(|e| e.to_string())?;
    Ok((parsed, client))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn local_and_metadata_addresses_are_refused() {
        let ip = |s: &str| s.parse::<IpAddr>().unwrap();
        for bad in [
            "127.0.0.1",
            "127.8.8.8",
            "::1",
            "::ffff:127.0.0.1",
            "169.254.169.254",
            "0.0.0.0",
            "::",
            "fe80::1",
            "224.0.0.1",
            "255.255.255.255",
        ] {
            assert!(forbidden(ip(bad), Egress::Strict), "{bad}");
        }
        for fine in [
            "10.0.0.5",
            "192.168.1.10",
            "172.16.0.1",
            "8.8.8.8",
            "fd00::1",
            "2001:db8::1",
        ] {
            assert!(!forbidden(ip(fine), Egress::Strict), "{fine}");
        }
        assert!(!forbidden(ip("127.0.0.1"), Egress::AllowLoopback));
        assert!(
            forbidden(ip("169.254.169.254"), Egress::AllowLoopback),
            "metadata stays closed"
        );
    }

    #[test]
    fn deny_lists_are_networks() {
        let nets = parse_cidrs("172.16.0.0/12, 10.1.2.3, fd00::/8, nonsense, 1.2.3.4/40");
        assert_eq!(nets.len(), 3);
        let ip = |s: &str| s.parse::<IpAddr>().unwrap();
        assert!(in_network(ip("172.29.0.1"), nets[0]));
        assert!(!in_network(ip("172.32.0.1"), nets[0]));
        assert!(in_network(ip("10.1.2.3"), nets[1]) && !in_network(ip("10.1.2.4"), nets[1]));
        assert!(in_network(ip("fd12::1"), nets[2]));
    }

    #[tokio::test]
    async fn names_are_resolved_and_checked() {
        assert!(
            vet("http://localhost:9/x", Egress::Strict)
                .await
                .unwrap_err()
                .contains("запрещён")
        );
        assert!(vet("http://[::1]:9/x", Egress::Strict).await.is_err());
        assert!(vet("file:///etc/passwd", Egress::Strict).await.is_err());
        assert!(
            vet("http://127.0.0.1:9/x", Egress::AllowLoopback)
                .await
                .is_ok()
        );
    }
}
