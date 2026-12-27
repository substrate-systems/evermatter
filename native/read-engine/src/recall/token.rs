//! The token that holds a caller's place in a view (`context_views._mint` and `_open`). Python and the engine sign with
//! the key that the catalogue keeps, so either goes on where the other one stopped.

use std::time::{SystemTime, UNIX_EPOCH};

use serde::Deserialize;
use serde_json::Value;

use crate::protocol::Reason;
use crate::sha256;

/// The block of SHA-256, which HMAC pads its key to.
const BLOCK: usize = 64;

/// `read_engine_recall_state._view_token`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    version: i64,
    /// The digest of the view, and the one of who asks and by which access file.
    view: String,
    caller: String,
    /// How long a token holds, and how many characters of one are read.
    seconds: i64,
    most_chars: usize,
}

/// A place in one state of a view.
#[derive(Debug, PartialEq)]
pub struct Place {
    pub generation: String,
    pub offset: usize,
}

/// `context_views._clock`.
pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |since| since.as_secs_f64())
}

impl Rules {
    pub fn mint(&self, secret: &str, Place { generation, offset }: &Place, now: f64) -> String {
        let Rules { version, view, caller, .. } = self;
        // Each text is a digest in hex, so none needs an escape.
        let payload = format!(
            r#"{{"caller":"{caller}","generation":"{generation}","minted":{},"offset":{offset},"v":{version},"view":"{view}"}}"#,
            now as i64
        );
        let body = sha256::hex(payload.as_bytes());
        let mac = signed(secret, &body);
        format!("{body}.{mac}")
    }

    /// The place that a token holds. Python words the refusal of any other token.
    pub fn open(&self, secret: &str, token: &str, now: f64) -> Result<Place, Reason> {
        self.place(secret, token, now).ok_or(Reason::TokenInvalid)
    }

    fn place(&self, secret: &str, token: &str, now: f64) -> Option<Place> {
        if token.chars().count() > self.most_chars {
            return None;
        }
        let (body, mac) = token.split_once('.')?;
        if !same(mac.as_bytes(), signed(secret, body).as_bytes()) {
            return None;
        }
        let payload: Value = serde_json::from_slice(&unhexed(body)?).ok()?;
        let age = now - payload["minted"].as_i64()? as f64;
        let ours = payload["v"].as_i64() == Some(self.version)
            && payload["view"].as_str() == Some(&self.view)
            && payload["caller"].as_str() == Some(&self.caller)
            && (0.0..=self.seconds as f64).contains(&age);
        let offset = usize::try_from(payload["offset"].as_u64()?).ok()?;
        ours.then_some(Place { generation: payload["generation"].as_str()?.to_owned(), offset })
    }
}

/// `context_views._sign`: HMAC-SHA256 in hex.
fn signed(secret: &str, body: &str) -> String {
    let mut key = [0; BLOCK];
    if secret.len() > BLOCK {
        key[..32].copy_from_slice(&sha256::digest(secret.as_bytes()));
    } else {
        key[..secret.len()].copy_from_slice(secret.as_bytes());
    }
    let padded = |pad: u8, text: &[u8]| sha256::digest(&[&key.map(|byte| byte ^ pad)[..], text].concat());
    sha256::hex(&padded(0x5c, &padded(0x36, body.as_bytes())))
}

/// Whether two texts are the same, in a time that does not say where they differ.
fn same(left: &[u8], right: &[u8]) -> bool {
    left.len() == right.len() && left.iter().zip(right).fold(0, |found, (left, right)| found | (left ^ right)) == 0
}

fn unhexed(text: &str) -> Option<Vec<u8>> {
    let digits: Option<Vec<u32>> = text.chars().map(|c| c.to_digit(16)).collect();
    digits.filter(|digits| digits.len() % 2 == 0).map(|digits| digits.chunks(2).map(|pair| (pair[0] * 16 + pair[1]) as u8).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rules() -> Rules {
        serde_json::from_str(r#"{"version": 1, "view": "aa", "caller": "bb", "seconds": 900, "most_chars": 1024}"#).unwrap()
    }

    /// A key shorter than a block, from an example of RFC 4231, and one longer than a block.
    #[test]
    fn the_signature_is_hmac_sha256() {
        assert_eq!(
            signed("Jefe", "what do ya want for nothing?"),
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
        );
        // The long key of the RFC is no text, so this one is Python's: hmac.new(b"k" * 131, b"abc", sha256).
        assert_eq!(
            signed(&"k".repeat(131), "abc"),
            "9e8f3782f349f42411b8e7e0546210f6ae2b0a54c05cf4e33e3aabc55c66fb15"
        );
    }

    #[test]
    fn a_token_holds_its_place_for_its_time_view_and_caller_alone() {
        let place = || Place { generation: "cc".to_owned(), offset: 40 };
        let token = rules().mint("key", &place(), 1000.9);
        let open = |rules: Rules, secret: &str, token: &str, now: f64| rules.open(secret, token, now);
        // It is minted in whole seconds.
        assert_eq!(open(rules(), "key", &token, 1000.0), Ok(place()));
        assert_eq!(open(rules(), "key", &token, 1900.0), Ok(place()));
        assert_eq!(open(rules(), "key", &token, 1900.1), Err(Reason::TokenInvalid), "too old");
        assert_eq!(open(rules(), "key", &token, 999.9), Err(Reason::TokenInvalid), "of a later time");
        assert_eq!(open(rules(), "other", &token, 1000.0), Err(Reason::TokenInvalid), "of another vault");
        assert_eq!(open(Rules { view: "a".to_owned(), ..rules() }, "key", &token, 1000.0), Err(Reason::TokenInvalid));
        assert_eq!(open(Rules { caller: "b".to_owned(), ..rules() }, "key", &token, 1000.0), Err(Reason::TokenInvalid));
        assert_eq!(open(Rules { version: 2, ..rules() }, "key", &token, 1000.0), Err(Reason::TokenInvalid));
        assert_eq!(open(Rules { most_chars: 100, ..rules() }, "key", &token, 1000.0), Err(Reason::TokenInvalid));
        for wrong in ["", ".", "ab", "ab.cd", &token[1..], &token[..token.len() - 1], &format!("{token}0")] {
            assert_eq!(open(rules(), "key", wrong, 1000.0), Err(Reason::TokenInvalid), "{wrong}");
        }
    }
}
