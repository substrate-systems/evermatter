//! The byte budget, the binding and the continuation of a flat `query_records` page (`record_page`,
//! `record_formats._PageFill` and `_FlatPlan`). The numbers come with the request: Python owns them.

use crate::json::J;
use crate::sha256;

/// What `record_page.mcp_bytes` counts around the two copies of a reply.
const RESULT_FRAME: &str =
    r#"{"content":[{"type":"text","text":""}],"structuredContent":,"isError":false,"resultType":"complete"}"#;

/// The bytes of a JSON text and of its copy inside a JSON string. The text holds no bare control character, so
/// only a quote and a backslash grow.
fn twice(text: &str) -> usize {
    2 * text.len() + text.bytes().filter(|byte| matches!(byte, b'"' | b'\\')).count()
}

/// `record_page.mcp_bytes`: the bytes of the MCP result that carries `reply`.
pub fn mcp_bytes(reply: &J) -> usize {
    RESULT_FRAME.len() + twice(&reply.mcp_text())
}

/// `record_page.copy_cost`: the bytes that one value adds to the result.
pub fn copy_cost(value: &J) -> usize {
    let mut text = String::new();
    value.write_compact(&mut text, false);
    twice(&text)
}

/// `record_page.fingerprint`: the name of a normalized query, its projection mode and its collection.
pub fn fingerprint(collection_id: &str, query: J, mode: &str) -> String {
    let bound = J::obj([
        ("collection_id", J::str(collection_id)),
        ("mode", J::str(mode)),
        ("query", query),
    ]);
    let mut digest = sha256::hex_digest(ascii(&bound.canonical()).as_bytes());
    digest.truncate(32);
    digest
}

/// JSON text as `json.dumps(..., ensure_ascii=True)` spells it.
fn ascii(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for character in text.chars() {
        if (' '..='~').contains(&character) {
            out.push(character);
        } else {
            for unit in character.encode_utf16(&mut [0; 2]) {
                out.push_str(&format!("\\u{unit:04x}"));
            }
        }
    }
    out
}

const BASE64: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
const TOKEN_CHUNK: usize = 24;

/// `base64.urlsafe_b64encode`, without its padding.
pub fn base64(bytes: &[u8]) -> String {
    let mut encoded = String::new();
    for group in bytes.chunks(3) {
        let bits = group
            .iter()
            .enumerate()
            .fold(0u32, |bits, (at, byte)| bits | u32::from(*byte) << (16 - 8 * at));
        for at in 0..=group.len() {
            encoded.push(char::from(BASE64[(bits >> (18 - 6 * at) & 63) as usize]));
        }
    }
    encoded
}

/// `record_formats._MAX_TOKEN_PAYLOAD_BYTES`. A token that holds no more than this is within the bound of its own length.
const MAX_TOKEN_PAYLOAD_BYTES: usize = 4 * 1024;

fn payload(collection_id: &str, snapshot: &str, query: J, offset: usize) -> String {
    J::obj([
        ("collection_id", J::str(collection_id)),
        ("snapshot", J::str(snapshot)),
        ("query", query),
        ("offset", J::Int(offset as i64)),
    ])
    .canonical()
}

/// `record_formats.mint_flat_continuation`.
pub fn continuation(collection_id: &str, snapshot: &str, fingerprint: &str, offset: usize) -> String {
    token(&payload(collection_id, snapshot, J::obj([("qfp", J::str(fingerprint))]), offset))
}

/// The continuation of a page that repeats its whole query, which the token then holds. None for one so long that
/// Python refuses the page.
pub fn whole_continuation(collection_id: &str, snapshot: &str, query: &J, offset: usize) -> Option<String> {
    let payload = payload(collection_id, snapshot, query.clone(), offset);
    (payload.len() <= MAX_TOKEN_PAYLOAD_BYTES).then(|| token(&payload))
}

/// `record_formats._encode_continuation`.
fn token(payload: &str) -> String {
    let mut signed = b"exomem.record-continuation.v1\0".to_vec();
    signed.extend(payload.as_bytes());
    let encoded = base64(payload.as_bytes());
    let chunks: Vec<&str> = encoded
        .as_bytes()
        .chunks(TOKEN_CHUNK)
        .map(|chunk| std::str::from_utf8(chunk).expect("base64 is ASCII"))
        .collect();
    format!("v1.{}.{}", chunks.join("~"), sha256::hex_digest(&signed))
}

/// The offset of a continuation, or none for a token that this query on this snapshot did not mint: Python
/// says what is wrong with one. `minted` gives the token of an offset.
pub fn offset(token: &str, minted: impl Fn(usize) -> Option<String>) -> Option<usize> {
    let encoded = token.strip_prefix("v1.")?.split('.').next()?;
    let (mut payload, mut bits, mut held) = (Vec::new(), 0u32, 0);
    for byte in encoded.bytes().filter(|byte| *byte != b'~') {
        bits = bits << 6 | BASE64.iter().position(|known| *known == byte)? as u32;
        held += 6;
        if held >= 8 {
            held -= 8;
            payload.push((bits >> held) as u8);
            bits &= (1 << held) - 1;
        }
    }
    let J::Int(offset) = *J::from_canonical(std::str::from_utf8(&payload).ok()?)?.get("offset")? else {
        return None;
    };
    let offset = usize::try_from(offset).ok()?;
    (minted(offset)? == token).then_some(offset)
}

/// Takes a page's rows in answer order up to its byte room, plus one row that the exact count may still admit.
pub struct Fill {
    /// The bytes left for rows, which the reply around them can already have used up.
    pub room: i64,
    /// What each row adds beside its own two copies.
    pub row_overhead: usize,
    pub rows: Vec<J>,
    pub lookahead: bool,
}

impl Fill {
    /// Offer the next row, with the bytes of the source version that no row before it has. False once the page
    /// needs no more.
    pub fn take(&mut self, row: J, source: usize) -> bool {
        let cost = (copy_cost(&row) + self.row_overhead + source) as i64;
        self.lookahead = cost > self.room;
        self.room -= cost;
        self.rows.push(row);
        !self.lookahead
    }

    /// `_FlatPlan.finish`: how many rows the reply can hold within `budget`, where `size` counts the reply that
    /// shows that many of them. None when not even the first row fits.
    pub fn fitting(&self, budget: usize, size: impl Fn(usize) -> usize) -> Option<usize> {
        let mut kept = self.rows.len();
        if kept == 0 {
            return Some(0);
        }
        loop {
            let bytes = size(kept);
            if bytes <= budget {
                return Some(kept);
            }
            if kept == 1 {
                return None;
            }
            kept = if self.lookahead && kept == self.rows.len() {
                kept - 1
            } else {
                (kept - 1).min(kept * budget / bytes).max(1)
            };
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const CID: &str = "0c4f1a52-6a0e-4b3f-9a56-0a1b2c3d4e5f";

    #[test]
    fn a_continuation_reads_back_only_for_its_own_query_and_snapshot() {
        let (snapshot, query) = ("ab".repeat(32), "cd".repeat(16));
        let read = |token: &str, snapshot: &str, query: &str| {
            offset(token, |offset| Some(continuation(CID, snapshot, query, offset)))
        };
        for page in [0, 7, 1000] {
            let token = continuation(CID, &snapshot, &query, page);
            assert_eq!(read(&token, &snapshot, &query), Some(page));
            assert_eq!(read(&token, &"0".repeat(64), &query), None);
            assert_eq!(read(&token, &snapshot, &"0".repeat(32)), None);
            assert_eq!(read(&token[..token.len() - 1], &snapshot, &query), None);
        }
        assert_eq!(read("junk", &snapshot, &query), None);
    }

    /// Catches a page that goes on under another query, and one that Python refuses because its query is too long.
    #[test]
    fn a_continuation_of_a_whole_query_holds_it_up_to_pythons_bound() {
        let snapshot = "ab".repeat(32);
        let query = |text: &str| J::obj([("sort_by", J::str(text)), ("columns", J::Null)]);
        let minted = |text: &str, offset| whole_continuation(CID, &snapshot, &query(text), offset);
        let token = minted("tons", 7).expect("a short query");
        assert_eq!(offset(&token, |offset| minted("tons", offset)), Some(7));
        assert_eq!(offset(&token, |offset| minted("crew", offset)), None);
        let around = payload(CID, &snapshot, query(""), 7).len();
        assert!(minted(&"x".repeat(MAX_TOKEN_PAYLOAD_BYTES - around), 7).is_some());
        assert!(minted(&"x".repeat(MAX_TOKEN_PAYLOAD_BYTES - around + 1), 7).is_none());
    }

    #[test]
    fn a_page_drops_the_extra_row_first_and_then_the_share_that_is_over() {
        let mut fill = Fill { room: 100, row_overhead: 0, rows: vec![], lookahead: false };
        assert!(fill.take(J::str("x".repeat(19)), 1));
        assert!(fill.take(J::str("x".repeat(19)), 1));
        assert!(!fill.take(J::str("x".repeat(19)), 1));
        assert_eq!(fill.fitting(30, |rows| rows * 10), Some(3));
        assert_eq!(fill.fitting(29, |rows| rows * 10), Some(2));
        assert_eq!(fill.fitting(19, |rows| rows * 10), Some(1));
        assert_eq!(fill.fitting(9, |rows| rows * 10), None);
    }
}
