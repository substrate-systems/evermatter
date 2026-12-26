//! The one form in which web addresses are compared (`duplicates.canonical_url`).

use crate::read::py_strip as strip;

/// An address that Python's URL reader treats in a way this port does not: only Python can compare it.
#[derive(Debug, PartialEq, Eq)]
pub(super) struct Unusual;

/// `url` with its scheme and host in lower case and without its default port and its fragment. None when it is no
/// absolute address with a host.
pub(super) fn canonical_url(url: &str) -> Result<Option<String>, Unusual> {
    let url = strip(url);
    let Some((scheme, rest)) = url.split_once(':') else { return Ok(None) };
    let is_scheme = scheme.starts_with(|c: char| c.is_ascii_alphabetic())
        && scheme.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '-' | '.'));
    let Some(rest) = rest.strip_prefix("//").filter(|_| is_scheme) else { return Ok(None) };
    let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
    let (netloc, tail) = rest.split_at(end);
    let tail = tail.split('#').next().unwrap_or(tail);
    let (user, host) = netloc.rsplit_once('@').map_or((None, netloc), |(user, host)| (Some(user), host));
    if url.contains(|c: char| c.is_ascii_control()) || netloc.contains(['[', ']']) || !netloc.is_ascii() {
        return Err(Unusual);
    }
    let (host, port) = host.split_once(':').map_or((host, ""), |(host, port)| (host, port));
    if host.is_empty() {
        return Ok(None);
    }
    let port = match port {
        "" => None,
        port if port.bytes().all(|b| b.is_ascii_digit()) => match port.parse::<u32>() {
            Ok(port) if port <= 65535 => Some(port),
            _ => return Ok(None),
        },
        _ => return Ok(None),
    };
    let scheme = scheme.to_ascii_lowercase();
    let standard = match scheme.as_str() {
        "https" => Some(443),
        "http" => Some(80),
        _ => None,
    };
    let user = user.filter(|user| !user.is_empty()).map(|user| format!("{user}@")).unwrap_or_default();
    let port = port.filter(|_| port != standard).map(|port| format!(":{port}")).unwrap_or_default();
    let tail = tail.strip_suffix('?').filter(|path| !path.contains('?')).unwrap_or(tail);
    let slash = if tail.is_empty() || tail.starts_with('/') || tail.starts_with('?') { "" } else { "/" };
    Ok(Some(format!("{scheme}://{user}{}{port}{slash}{tail}", host.to_ascii_lowercase())))
}

/// Whether the host of `canonical`, an address in that form, is one of `hosts` or lies below one of them
/// (`acquisition_policy.host_row`).
pub(super) fn is_under(canonical: &str, hosts: &[String]) -> bool {
    let rest = canonical.split_once("://").map_or("", |(_, rest)| rest);
    let netloc = &rest[..rest.find(['/', '?']).unwrap_or(rest.len())];
    let host = netloc.rsplit_once('@').map_or(netloc, |(_, host)| host);
    let host = host.split_once(':').map_or(host, |(host, _)| host);
    hosts.iter().any(|known| host.strip_suffix(known.as_str()).is_some_and(|below| below.is_empty() || below.ends_with('.')))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_address_has_one_form() {
        for (written, form) in [
            ("HTTPS://Harbour.Example:443/Tide?b=2&a=1#low", "https://harbour.example/Tide?b=2&a=1"),
            ("http://harbour.example:80", "http://harbour.example"),
            ("http://harbour.example:443/", "http://harbour.example:443/"),
            ("https://harbour.example/tide?", "https://harbour.example/tide"),
            ("https://harbour.example?tide", "https://harbour.example?tide"),
            ("\u{a0}https://Reader@harbour.example/ ", "https://Reader@harbour.example/"),
        ] {
            assert_eq!(canonical_url(written), Ok(Some(form.to_owned())), "{written}");
        }
    }

    #[test]
    fn a_host_is_under_a_known_one_only_by_whole_labels() {
        let known = ["harbour.example".to_owned()];
        for under in ["https://harbour.example", "http://user@pier.harbour.example:8443/a@b.example", "https://harbour.example?a"] {
            assert!(is_under(under, &known), "{under}");
        }
        for other in ["https://oldharbour.example/", "https://a.example/harbour.example", "https://harbour.example@a.example/"] {
            assert!(!is_under(other, &known), "{other}");
        }
    }

    #[test]
    fn what_is_no_web_address_has_none_and_an_unusual_one_is_left_to_python() {
        for none in ["", "harbour", "harbour.example/tide", "mailto:pier@harbour.example", "https://", "https://a:x/", "https://a:70000/"] {
            assert_eq!(canonical_url(none), Ok(None), "{none}");
        }
        for unusual in ["https://[::1]/", "https://sadam.näide/", "https://harbour.example/a\tb"] {
            assert_eq!(canonical_url(unusual), Err(Unusual), "{unusual}");
        }
    }
}
