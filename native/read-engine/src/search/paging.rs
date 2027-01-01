//! The `more` values of a search: the spelling that a complete list's cursor (`listing.rs`) and a ranked page's
//! cursor share, and the ranked page's cursor itself (`unit_listing.py`, `ranked_paging.py`).
//!
//! A value is a prefix and a body: the payload as `json.dumps(payload, sort_keys=True, ensure_ascii=True)` writes it,
//! in base32, lower case and without padding. It is not signed. A decoder accepts only the bytes that `encode` writes,
//! because it encodes the cursor it read and compares.

use std::collections::{BTreeMap, HashSet};

use crate::json::J;
use crate::read::base32;
use crate::recall::pyjson;
use crate::sha256;

pub(super) const VERSION: i64 = 1;
const PREFIX: &str = "rp1.";
/// The longest body of a payload of at most 16,384 bytes, without padding (`unit_listing._MAX_BODY_CHARS`).
const MAX_BODY_CHARS: usize = (16384_usize * 8).div_ceil(5);
/// Hex characters of a request digest, a revision and a fingerprint.
pub(super) const DIGEST_CHARS: usize = 16;
/// Hex characters of one hit's digest.
const HIT_DIGEST_CHARS: usize = 12;

/// Why a `more` value is refused. The worker words the answer (`super::Refused`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Refusal {
    /// The body is past the size bound, so it was not decoded. Python words it as `NotReturned`.
    TooLong,
    /// The value is edited, cut short or was never returned by a search (`unit_listing.not_returned`).
    NotReturned,
    /// Another search returned the value (`unit_listing.different_search`).
    DifferentSearch,
}

/// The bytes of a base32 `body`, lower case and without padding. None for another character, a length that no
/// bytes give, or a set bit past the last byte.
fn base32_decode(body: &str) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(body.len() * 5 / 8);
    let (mut buffer, mut bits) = (0u32, 0u32);
    for c in body.bytes() {
        let value = match c {
            b'a'..=b'z' => c - b'a',
            b'2'..=b'7' => c - b'2' + 26,
            _ => return None,
        };
        buffer = (buffer << 5) | u32::from(value);
        bits += 5;
        if bits >= 8 {
            bits -= 8;
            out.push((buffer >> bits) as u8);
            buffer &= (1 << bits) - 1;
        }
    }
    (bits < 5 && buffer == 0).then_some(out)
}

/// `unit_listing.spell`: the body of a `more` value. A cursor's payload holds only text and whole numbers.
pub(super) fn spell(payload: &J) -> String {
    let text = pyjson::sorted(payload).expect("a cursor holds no float");
    base32(text.as_bytes(), usize::MAX)
}

/// `unit_listing.unspell`: the payload of a `more` value that starts with `prefix`. The size bound comes before
/// the body is decoded.
pub(super) fn unspell(token: &str, prefix: &str) -> Result<J, Refusal> {
    let body = token.strip_prefix(prefix).ok_or(Refusal::NotReturned)?;
    if body.len() > MAX_BODY_CHARS {
        return Err(Refusal::TooLong);
    }
    let raw = base32_decode(body).ok_or(Refusal::NotReturned)?;
    serde_json::from_slice(&raw).map_err(|_| Refusal::NotReturned)
}

/// The text under `name` in a payload.
pub(super) fn text<'a>(payload: &'a J, name: &str) -> Option<&'a str> {
    match payload.get(name) {
        Some(J::Str(value)) => Some(value),
        _ => None,
    }
}

/// Whether Python may read a payload that the engine does not: half of a surrogate pair, or a number past 64 bits.
/// No search returned such a value, so only a value that somebody made is one.
pub(super) fn beyond(token: &str) -> bool {
    let raw = token.get(PREFIX.len()..).and_then(base32_decode).unwrap_or_default();
    let digits = |text: &[u8]| text.len() > 18;
    raw.windows(3).any(|part| part == b"\\ud") || raw.split(|byte| !byte.is_ascii_digit()).any(digits)
}

/// `unit_listing._count`: a whole number that is not negative.
pub(super) fn count(value: &J) -> Option<i64> {
    match value {
        J::Int(value) if *value >= 0 => Some(*value),
        _ => None,
    }
}

/// `unit_listing.request_digest`: a digest of everything that decides the list.
pub(super) fn request_digest(fields: &[(&str, J)]) -> String {
    let mut text = String::new();
    J::obj(fields.iter().cloned()).write_compact(&mut text, true);
    short_digest(&text, DIGEST_CHARS)
}

/// `ranked_paging.request_digest`: the same of a ranked request, with the ranking switches that a complete list does
/// not read. A later name replaces an earlier one.
pub(super) fn ranked_request_digest(fields: &[(&str, J)], ranking: &[(&str, J)], pack: bool) -> String {
    let own = [("pack", J::Bool(pack)), ("paging", J::str("ranked"))];
    let all: BTreeMap<&str, J> = fields.iter().chain(ranking).chain(&own).cloned().collect();
    request_digest(&all.into_iter().collect::<Vec<_>>())
}

/// The first `chars` hex characters of the SHA-256 of `text`.
pub(super) fn short_digest(text: &str, chars: usize) -> String {
    let mut digest = sha256::hex_digest(text.as_bytes());
    digest.truncate(chars);
    digest
}

/// `ranked_paging.identity`: a unit by its ref, a dataset value or a page by its path.
pub(super) fn identity(unit_ref: Option<&str>, path: &str, dataset_value: bool) -> String {
    match unit_ref {
        Some(unit_ref) if !unit_ref.is_empty() => format!("u\0{unit_ref}"),
        _ if dataset_value => format!("v\0{path}"),
        _ => format!("p\0{path}"),
    }
}

/// `ranked_paging._hit_digest`, of a hit's `identity`.
pub(super) fn hit_digest(identity: &str) -> String {
    short_digest(identity, HIT_DIGEST_CHARS)
}

/// `ranked_paging._fingerprint`: a digest of the ordered ranking.
pub(super) fn fingerprint(digests: &[String]) -> String {
    short_digest(&digests.join("\n"), DIGEST_CHARS)
}

/// `ranked_paging.Cursor`: where a continued page starts in the deep ranking without the page-one hits.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(super) struct Cursor {
    /// The digests of the page-one hits.
    pub seen: Vec<String>,
    pub position: i64,
    /// The fingerprint of the ranking when the previous page was cut; empty before page two.
    pub fingerprint: String,
    /// The digest of the last hit that the previous continued page showed; empty before page two.
    pub after: String,
    pub changed: bool,
}

/// `ranked_paging.is_token`: whether a value asks for a further page of a ranking.
pub(super) fn is_token(token: &str) -> bool {
    token.starts_with(PREFIX)
}

/// `ranked_paging.encode`.
pub(super) fn encode(cursor: &Cursor, request: &str) -> String {
    let mut payload = vec![
        ("v", J::Int(VERSION)),
        ("r", J::str(request)),
        ("s", J::Str(cursor.seen.concat())),
        ("p", J::Int(cursor.position)),
        ("f", J::str(&cursor.fingerprint)),
        ("a", J::str(&cursor.after)),
    ];
    if cursor.changed {
        payload.push(("c", J::Int(1)));
    }
    format!("{PREFIX}{}", spell(&J::obj(payload)))
}

/// `ranked_paging.decode`: the cursor that `token` carries for this exact search.
pub(super) fn decode(token: &str, request: &str) -> Result<Cursor, Refusal> {
    let payload = unspell(token, PREFIX)?;
    let (cursor, minted_for) = read(&payload).ok_or(Refusal::NotReturned)?;
    if encode(&cursor, minted_for) != token {
        return Err(Refusal::NotReturned);
    }
    if minted_for != request {
        return Err(Refusal::DifferentSearch);
    }
    Ok(cursor)
}

/// The cursor of a payload and the request it was minted for, by Python's type checks.
fn read(payload: &J) -> Option<(Cursor, &str)> {
    if payload.get("v") != Some(&J::Int(VERSION)) {
        return None;
    }
    let (seen, fingerprint, after) = (text(payload, "s")?, text(payload, "f")?, text(payload, "a")?);
    let whole = is_hex(seen) && seen.len() % HIT_DIGEST_CHARS == 0;
    let empty_or = |value: &str, chars: usize| value.is_empty() || (is_hex(value) && value.len() == chars);
    if !whole || !empty_or(fingerprint, DIGEST_CHARS) || !empty_or(after, HIT_DIGEST_CHARS) {
        return None;
    }
    let cursor = Cursor {
        seen: (0..seen.len())
            .step_by(HIT_DIGEST_CHARS)
            .map(|at| seen[at..at + HIT_DIGEST_CHARS].to_owned())
            .collect(),
        position: count(payload.get("p")?)?,
        fingerprint: fingerprint.to_owned(),
        after: after.to_owned(),
        // Any other mark reads as unchanged here and then fails the comparison.
        changed: payload.get("c") == Some(&J::Int(1)),
    };
    Some((cursor, text(payload, "r")?))
}

/// The page that a ranked search asks for (`ranked_paging.RankedPage`).
#[derive(Debug, PartialEq)]
pub(super) struct Page {
    /// The digest of the request, which each `more` value of its ranking carries.
    pub request: String,
    pub size: usize,
    /// Where a continued page starts. None on page one.
    pub cursor: Option<Cursor>,
    /// The value continues a complete list, which no ranked search makes. Python searches before it says so.
    pub of_a_list: bool,
}

/// What a page shows of its ranking and what its reply says of the rest.
#[derive(Debug, PartialEq)]
pub(super) struct Cut {
    /// The places in the ranking of the hits that the page shows.
    pub shown: Vec<usize>,
    offset: i64,
    more: bool,
    changed: bool,
    next: Option<Cursor>,
}

/// The step that a page asks for (`ranked_paging.next_state`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Next {
    More { changed: bool },
    Narrow,
}

impl Page {
    /// Cuts the page from the ranking, given as the digest of each hit. None for a page one that is not full, whose
    /// reply says nothing of paging (`first_page`, `page_of`). `pool_full` when the ranking is as deep as one can be.
    pub fn cut(&self, ranking: &[String], pool_full: bool, depth: usize) -> Option<Cut> {
        let Some(cursor) = &self.cursor else {
            let next = Cursor { seen: ranking.to_vec(), ..Cursor::default() };
            return (ranking.len() >= self.size).then(|| Cut {
                shown: (0..ranking.len()).collect(),
                offset: 0,
                more: true,
                changed: false,
                next: (self.size < depth).then_some(next),
            });
        };
        let mut seen: HashSet<&str> = cursor.seen.iter().map(String::as_str).collect();
        let (places, rest): (Vec<usize>, Vec<String>) =
            ranking.iter().enumerate().filter(|(_, digest)| seen.insert(digest)).map(|(at, digest)| (at, digest.clone())).unzip();
        let current = fingerprint(&rest);
        let resumed = usize::try_from(cursor.position).map_or(rest.len(), |position| position.min(rest.len()));
        let moved = !cursor.fingerprint.is_empty() && cursor.fingerprint != current;
        let start = match rest.iter().position(|digest| *digest == cursor.after) {
            _ if cursor.fingerprint.is_empty() => 0,
            Some(last) if moved => last + 1,
            _ => resumed,
        };
        let stop = (start + self.size).min(rest.len());
        let changed = cursor.changed || moved;
        let next = (stop < rest.len()).then(|| Cursor {
            seen: cursor.seen.clone(),
            position: stop as i64,
            fingerprint: current,
            after: rest[stop - 1].clone(),
            changed,
        });
        Some(Cut {
            shown: places[start..stop].to_vec(),
            offset: (cursor.seen.len() + start) as i64,
            more: next.is_some() || pool_full,
            changed,
            next,
        })
    }
}

impl Cut {
    /// `ranked_paging.reply_fields`.
    pub fn fields(&self, request: &str) -> Vec<(String, J)> {
        let mut fields = vec![("more_may_match".to_owned(), J::Bool(self.more))];
        if self.offset > 0 {
            fields.push(("offset".to_owned(), J::Int(self.offset)));
        }
        if let Some(next) = &self.next {
            fields.push(("continuation".to_owned(), J::Str(encode(next, request))));
        }
        if self.changed {
            fields.push(("list_changed".to_owned(), J::Bool(true)));
        }
        fields
    }

    /// `ranked_paging.summary`: the first line of the reply.
    pub fn summary(&self) -> String {
        let (shown, offset) = (self.shown.len() as i64, self.offset);
        let matches = if shown == 1 { "match" } else { "matches" };
        let found = match (offset, shown) {
            (0, _) => format!("Found {shown} {matches}"),
            (_, 0) => format!("Found no more matches after the first {offset}"),
            (_, 1) => format!("Found 1 more match, {}", offset + 1),
            _ => format!("Found {shown} more matches, {} to {}", offset + 1, offset + shown),
        };
        let rest = match (self.more, &self.next) {
            (true, None) => "; more may match, but this search cannot show more of them.",
            (true, Some(_)) => "; more may match.",
            (false, _) if shown > 0 => "; these are the last.",
            (false, _) => ".",
        };
        let changed = "The ranking changed since the previous page, so a match may repeat or be missing. ";
        format!("{}{found}{rest}", if self.changed { changed } else { "" })
    }

    /// `ranked_paging.next_state`.
    pub fn next(&self) -> Option<Next> {
        match self.next {
            Some(_) => Some(Next::More { changed: self.changed }),
            None => self.more.then_some(Next::Narrow),
        }
    }

    /// Whether the page stands behind others. An empty one then missed nothing (`read_next_action.state`).
    pub fn continued(&self) -> bool {
        self.offset > 0
    }
}

fn is_hex(text: &str) -> bool {
    text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

/// The vectors are the frozen ones of `tests/test_search_token_vectors.py`. The helpers serve `listing.rs` too.
#[cfg(test)]
pub(super) mod tests {
    use super::*;

    const RANKED_DIGEST: &str = "a54ceca71187fdb8";
    const UNIT: &str = "01966628f369";
    const PAGE: &str = "627929219ab3";
    const VALUE: &str = "79d47aaf857e";
    const ALPHABET: &str = "abcdefghijklmnopqrstuvwxyz234567";

    /// A token in the spelling that `encode` writes, around any payload bytes.
    pub fn token_of(prefix: &str, raw: &[u8]) -> String {
        format!("{prefix}{}", base32(raw, usize::MAX))
    }

    /// The payload text of a token.
    pub fn payload_of(token: &str) -> String {
        String::from_utf8(base32_decode(&token[4..]).unwrap()).unwrap()
    }

    /// `token` spelled in ways that decode to the same bytes, none of which `encode` writes.
    pub fn respelled(token: &str) -> Vec<(&'static str, String)> {
        let (prefix, body) = token.split_at(4);
        let (rest, last) = body.split_at(body.len() - 1);
        let value = ALPHABET.find(last).unwrap();
        assert!(body.len() * 5 % 8 != 0 && value & 1 == 0);
        let unused = &ALPHABET[value + 1..value + 2];
        vec![
            ("upper case", format!("{prefix}{}", body.to_uppercase())),
            ("one upper-case letter", format!("{prefix}{rest}{}", last.to_uppercase())),
            ("padding", format!("{token}{}", "=".repeat(8 - body.len() % 8))),
            ("a set unused bit", format!("{prefix}{rest}{unused}")),
        ]
    }

    /// Payloads that read as the same cursor, or one a decoder could take, but that `encode` never writes.
    pub fn unwritten(payload: &str) -> Vec<(&'static str, Vec<u8>)> {
        let J::Obj(entries) = serde_json::from_str(payload).unwrap() else {
            panic!("a payload is an object")
        };
        let with = |name: &str, value: i64| {
            let mut entries = entries.clone();
            entries.push((name.to_owned(), J::Int(value)));
            pyjson::sorted(&J::Obj(entries)).unwrap()
        };
        let backwards: Vec<String> = entries
            .iter()
            .rev()
            .map(|(key, value)| format!("\"{key}\": {}", pyjson::sorted(value).unwrap()))
            .collect();
        let mut compact = String::new();
        J::Obj(entries.clone()).write_compact(&mut compact, true);
        let forms = vec![
            ("compact separators", compact.into_bytes()),
            ("keys out of order", format!("{{{}}}", backwards.join(", ")).into_bytes()),
            ("an extra key", with("x", 1).into_bytes()),
            ("a duplicate key", payload.replacen('{', "{\"v\": 1, ", 1).into_bytes()),
            ("whitespace", format!(" {}\n", payload.replacen('{', "{ ", 1)).into_bytes()),
            ("a version of true", payload.replace("\"v\": 1", "\"v\": true").into_bytes()),
            ("a version of 1.0", payload.replace("\"v\": 1", "\"v\": 1.0").into_bytes()),
            ("a changed mark of 0", with("c", 0).into_bytes()),
            ("a needless escape", payload.replacen("\"r\": \"a", "\"r\": \"\\u0061", 1).into_bytes()),
            ("UTF-16", payload.encode_utf16().flat_map(u16::to_le_bytes).collect()),
            ("a byte order mark", format!("\u{feff}{payload}").into_bytes()),
        ];
        for (form, raw) in &forms {
            assert_ne!(raw, payload.as_bytes(), "{form}");
            if !matches!(*form, "UTF-16" | "a byte order mark") {
                let read: J = serde_json::from_slice(raw).unwrap();
                assert_eq!(text(&read, "r"), text(&J::Obj(entries.clone()), "r"), "{form}");
            }
        }
        forms
    }

    fn cursor(seen: &[&str], position: i64, fingerprint: &str, after: &str, changed: bool) -> Cursor {
        Cursor {
            seen: seen.iter().map(|&digest| digest.to_owned()).collect(),
            position,
            fingerprint: fingerprint.to_owned(),
            after: after.to_owned(),
            changed,
        }
    }

    fn vectors() -> Vec<(Cursor, &'static str, &'static str)> {
        vec![
            (
                cursor(&[UNIT, PAGE], 0, "", "", false),
                r#"{"a": "", "f": "", "p": 0, "r": "a54ceca71187fdb8", "s": "01966628f369627929219ab3", "v": 1}"#,
                "rp1.pmrgcir2earcelbaejtceoraeircyibcoarduibqfqqce4rchiqceyjvgrrwky3bg4ytcobxmzsgeobcfqqce4zchiqcembr\
                 he3dmnrshbtdgnrzgyzdoojshezdcolbmizselbaej3ceoragf6q",
            ),
            (
                cursor(&[UNIT], 2, "9cf5c8d43636feac", VALUE, false),
                r#"{"a": "79d47aaf857e", "f": "9cf5c8d43636feac", "p": 2, "r": "a54ceca71187fdb8", "s": "01966628f369", "v": 1}"#,
                "rp1.pmrgcir2eardoolegq3wcylgha2tozjcfqqcezrchiqceoldmy2wgodegqztmmzwmzswcyzcfqqce4bchiqdelbaejzceora\
                 ejqtknddmvrwcnzrge4doztemi4celbaejzseoraeiydcojwgy3deodggm3dsirmearhmir2eayx2",
            ),
            (
                cursor(&[PAGE, VALUE], 1, "105653023726b6cc", UNIT, true),
                r#"{"a": "01966628f369", "c": 1, "f": "105653023726b6cc", "p": 1, "r": "a54ceca71187fdb8", "s": "627929219ab379d47aaf857e", "v": 1}"#,
                "rp1.pmrgcir2eardamjzgy3dmmrymyztmojcfqqceyzchiqdclbaejtceoraeiytanjwguztamrtg4zdmyrwmnrselbaejyceora\
                 gewcaitsei5caitbgu2ggzldme3tcmjyg5tgiyryeiwcaittei5cairwgi3tsmrzgiytsylcgm3tszbug5qwczrygu3wkirmearh\
                 mir2eayx2",
            ),
            (
                cursor(&[UNIT, PAGE, VALUE], 0, "", "", false),
                r#"{"a": "", "f": "", "p": 0, "r": "a54ceca71187fdb8", "s": "01966628f369627929219ab379d47aaf857e", "v": 1}"#,
                "rp1.pmrgcir2earcelbaejtceoraeircyibcoarduibqfqqce4rchiqceyjvgrrwky3bg4ytcobxmzsgeobcfqqce4zchiqcembr\
                 he3dmnrshbtdgnrzgyzdoojshezdcolbmiztoolegq3wcylgha2tozjcfqqce5rchiqdc7i",
            ),
            (
                cursor(&[VALUE], 42, "a354cb8bbd634f18", PAGE, false),
                r#"{"a": "627929219ab3", "f": "a354cb8bbd634f18", "p": 42, "r": "a54ceca71187fdb8", "s": "79d47aaf857e", "v": 1}"#,
                "rp1.pmrgcir2eardmmrxhezdsmrrhfqwemzcfqqcezrchiqceyjtgu2ggyrymjrginrtgrtdcobcfqqce4bchiqdimrmearheir2\
                 eargcnjumnswgyjxgeytqn3gmrrdqirmearhgir2eardoolegq3wcylgha2tozjcfqqce5rchiqdc7i",
            ),
        ]
    }

    #[test]
    fn a_list_request_digest_is_frozen() {
        let finding = || J::Arr(vec![J::str("finding")]);
        for (fields, digest) in [
            (
                vec![("query", J::str("")), ("categories", finding()), ("limit", J::Int(2))],
                "a056bd2a4534e6c6",
            ),
            (vec![("query", J::str("café 港口")), ("limit", J::Int(15))], "33b692fd1c1df588"),
            (
                vec![("categories", finding()), ("widen_categories", J::Bool(true)), ("limit", J::Int(100))],
                "0dfc43348e4bfa91",
            ),
        ] {
            assert_eq!(request_digest(&fields), digest);
        }
    }

    #[test]
    fn a_ranked_request_digest_adds_its_switches_and_is_frozen() {
        let fields = [("query", J::str("harbor")), ("limit", J::Int(2))];
        let ranking = [
            ("graph", J::Bool(true)),
            ("rerank", J::Null),
            ("rerank_max_candidates", J::Null),
            ("explain", J::Bool(false)),
        ];
        assert_eq!(ranked_request_digest(&fields, &ranking, false), RANKED_DIGEST);
        assert_ne!(ranked_request_digest(&fields, &ranking, true), RANKED_DIGEST);
        // As `{**fields, **ranking, ...}`: the later value of a name stands.
        let stale = [("pack", J::Bool(true)), ("graph", J::Null), fields[0].clone(), fields[1].clone()];
        assert_eq!(ranked_request_digest(&stale, &ranking, false), RANKED_DIGEST);
    }

    #[test]
    fn a_ranked_hit_digest_is_frozen() {
        for (unit_ref, path, dataset_value, digest) in [
            (Some("u-harbor-1"), "Insights/Harbor tide log.md", false, UNIT),
            (Some("u-harbor-1"), "Insights/Harbor tide log.md", true, UNIT),
            (None, "Insights/Naïve café — 港口 notes.md", false, PAGE),
            (Some(""), "Insights/Naïve café — 港口 notes.md", false, PAGE),
            (None, "Records/Harbor deliveries/rope.md", true, VALUE),
        ] {
            assert_eq!(hit_digest(&identity(unit_ref, path, dataset_value)), digest);
        }
    }

    #[test]
    fn a_ranking_fingerprint_is_frozen() {
        for (digests, expected) in [
            (vec![UNIT, PAGE, VALUE], "a354cb8bbd634f18"),
            (vec![PAGE, VALUE], "9cf5c8d43636feac"),
            (vec![UNIT], "105653023726b6cc"),
        ] {
            let digests: Vec<String> = digests.into_iter().map(str::to_owned).collect();
            assert_eq!(fingerprint(&digests), expected);
        }
    }

    #[test]
    fn a_ranked_token_is_frozen_byte_for_byte_and_decodes_to_its_cursor() {
        for (cursor, payload, token) in vectors() {
            assert_eq!(encode(&cursor, RANKED_DIGEST), token);
            assert_eq!(payload_of(token), payload);
            assert_eq!(decode(token, RANKED_DIGEST), Ok(cursor));
        }
    }

    #[test]
    fn base32_reads_only_the_lower_case_spelling_of_whole_bytes() {
        for (body, bytes) in [("", &b""[..]), ("my", b"f"), ("mzxq", b"fo"), ("mzxw6", b"foo"), ("mzxw6yq", b"foob")] {
            assert_eq!(base32_decode(body).as_deref(), Some(bytes), "{body}");
        }
        assert_eq!(base32_decode("mzxw6ytboi").as_deref(), Some(&b"foobar"[..]));
        // Another case, padding, a character outside the alphabet, a set unused bit, a length no bytes give.
        for body in ["MY", "my======", "m1", "m y", "mé", "mz", "mzxr", "m", "mzx", "mzxw6y", "aaaaaaaaa"] {
            assert_eq!(base32_decode(body), None, "{body}");
        }
    }

    #[test]
    fn a_ranked_token_decodes_only_in_the_spelling_that_encode_writes() {
        for (spelling, token) in respelled(vectors()[0].2) {
            assert_eq!(decode(&token, RANKED_DIGEST), Err(Refusal::NotReturned), "{spelling}");
        }
    }

    /// Catches a decoder that takes any JSON once its base32 is right.
    #[test]
    fn a_ranked_token_decodes_only_from_the_payload_bytes_that_encode_writes() {
        for (form, raw) in unwritten(vectors()[0].1) {
            assert_eq!(decode(&token_of(PREFIX, &raw), RANKED_DIGEST), Err(Refusal::NotReturned), "{form}");
        }
    }

    /// Each edit keeps the spelling that `encode` writes, so only a type check can refuse it.
    #[test]
    fn a_ranked_payload_of_another_type_or_shape_is_refused() {
        let payload = vectors()[1].1;
        for (from, to) in [
            ("\"v\": 1", "\"v\": 2"),
            ("\"p\": 2", "\"p\": -1"),
            ("\"p\": 2", "\"p\": true"),
            ("\"p\": 2", "\"p\": \"2\""),
            ("\"r\": \"a54ceca71187fdb8\"", "\"r\": 1"),
            ("\"s\": \"01966628f369\"", "\"s\": \"01966628f36\""),
            ("\"s\": \"01966628f369\"", "\"s\": \"01966628F369\""),
            ("\"s\": \"01966628f369\"", "\"s\": \"é1966628f3\""),
            ("\"s\": \"01966628f369\"", "\"s\": null"),
            ("\"f\": \"9cf5c8d43636feac\"", "\"f\": \"9cf5c8d43636fea\""),
            ("\"f\": \"9cf5c8d43636feac\"", "\"f\": \"9cf5c8d43636feag\""),
            ("\"a\": \"79d47aaf857e\"", "\"a\": \"79d47aaf857e0\""),
            ("\"a\": \"79d47aaf857e\"", "\"a\": \"79d47aaf857E\""),
            ("\"a\": \"79d47aaf857e\", ", ""),
        ] {
            let edited = payload.replacen(from, to, 1);
            assert_ne!(edited, payload, "{from}");
            let edited = pyjson::sorted(&serde_json::from_str(&edited).unwrap()).unwrap();
            let token = token_of(PREFIX, edited.as_bytes());
            assert_eq!(decode(&token, RANKED_DIGEST), Err(Refusal::NotReturned), "{from} to {to}");
        }
        for raw in ["", "[]", "\"a\"", "null", "{}", "{\"a\": "] {
            assert_eq!(decode(&token_of(PREFIX, raw.as_bytes()), RANKED_DIGEST), Err(Refusal::NotReturned), "{raw}");
        }
    }

    #[test]
    fn a_ranked_token_of_another_kind_cut_short_or_of_another_search_is_refused() {
        let token = vectors()[0].2;
        assert_eq!(decode(token, "a056bd2a4534e6c6"), Err(Refusal::DifferentSearch));
        let other_kind = token.replacen(PREFIX, "ul1.", 1);
        for edited in ["", "rp1", PREFIX, &token[..token.len() - 1], &token[4..], &other_kind] {
            assert_eq!(decode(edited, RANKED_DIGEST), Err(Refusal::NotReturned), "{edited}");
        }
        // An edited value is told as edited, whatever search it names.
        assert_eq!(decode(&token.to_uppercase().replacen("RP1.", PREFIX, 1), "other"), Err(Refusal::NotReturned));
    }

    /// Catches a parser without a depth limit: the payload is inside the size bound, but it nests deeper than the stack
    /// of an engine thread may hold. `serde_json` stops at depth 128, so `unspell` itself refuses it.
    #[test]
    fn a_ranked_token_that_nests_too_deep_is_refused() {
        let token = token_of(PREFIX, ("[".repeat(4000) + &"]".repeat(4000)).as_bytes());
        assert_eq!(unspell(&token, PREFIX), Err(Refusal::NotReturned));
        assert_eq!(decode(&token, RANKED_DIGEST), Err(Refusal::NotReturned));
    }

    /// Catches a decoder without its size bound, and one that decodes a body before it checks the bound.
    #[test]
    fn a_ranked_token_past_the_payload_bound_is_refused_before_it_is_decoded() {
        let seen = |count: usize| (0..count).map(|index| format!("{index:012x}")).collect();
        let long = Cursor { seen: seen(1400), ..Cursor::default() };
        let request = "a".repeat(16);
        let token = encode(&long, &request);
        assert!(token.len() - 4 > MAX_BODY_CHARS);
        assert_eq!(decode(&token, &request), Err(Refusal::TooLong));
        let unreadable = |chars: usize| format!("{PREFIX}{}", "!".repeat(chars));
        assert_eq!(decode(&unreadable(MAX_BODY_CHARS + 1), &request), Err(Refusal::TooLong));
        assert_eq!(decode(&unreadable(MAX_BODY_CHARS), &request), Err(Refusal::NotReturned));
        // The largest page a search mints stays well inside the bound.
        let page = Cursor { seen: seen(99), ..Cursor::default() };
        assert_eq!(decode(&encode(&page, &request), &request), Ok(page));
    }

    fn digests(names: &str) -> Vec<String> {
        names.chars().map(|name| hit_digest(&identity(None, &name.to_string(), false))).collect()
    }

    /// Catches a refusal in other words than Python's, which reads each of these as the value of another search.
    #[test]
    fn a_payload_that_only_python_reads_is_left_to_it() {
        let (_, payload, token) = &vectors()[0];
        assert!(!beyond(token));
        for (from, to) in [("a54ceca71187fdb8", "\\ud800"), ("\"p\": 0", "\"p\": 9223372036854775808")] {
            let edited = payload.replacen(from, to, 1);
            assert_ne!(edited, *payload);
            let token = token_of(PREFIX, edited.as_bytes());
            assert_eq!(decode(&token, "another"), Err(Refusal::NotReturned), "{edited}");
            assert!(beyond(&token), "{edited}");
        }
    }

    fn page(size: usize, cursor: Option<Cursor>) -> Page {
        Page { request: RANKED_DIGEST.to_owned(), size, cursor, of_a_list: false }
    }

    /// Catches a page one that says more may match when it is not full, and a value for a pool that cannot go deeper.
    #[test]
    fn a_first_page_continues_only_when_it_is_full_and_a_deeper_pool_exists() {
        assert_eq!(page(3, None).cut(&digests("ab"), false, 9), None);
        assert_eq!(page(3, None).cut(&[], false, 9), None);
        let full = page(2, None).cut(&digests("ab"), false, 9).unwrap();
        assert_eq!((full.shown.as_slice(), full.next()), (&[0, 1][..], Some(Next::More { changed: false })));
        assert_eq!(full.next, Some(Cursor { seen: digests("ab"), ..Cursor::default() }));
        assert_eq!(full.summary(), "Found 2 matches; more may match.");
        let deepest = page(2, None).cut(&digests("ab"), false, 2).unwrap();
        assert_eq!((deepest.next(), deepest.fields("r")), (Some(Next::Narrow), vec![("more_may_match".to_owned(), J::Bool(true))]));
        assert_eq!(deepest.summary(), "Found 2 matches; more may match, but this search cannot show more of them.");
        assert_eq!(page(1, None).cut(&digests("a"), false, 9).unwrap().summary(), "Found 1 match; more may match.");
    }

    /// Catches a page that repeats a hit of page one, or that skips one when the ranking stood still.
    #[test]
    fn continued_pages_cut_one_ranking_without_the_first_page() {
        // `b` led page one but not the deep ranking, which also names `d` twice.
        let ranking = digests("abcddef");
        let first = Cursor { seen: digests("ba"), ..Cursor::default() };
        let second = page(2, Some(first)).cut(&ranking, false, 9).unwrap();
        assert_eq!((second.shown.as_slice(), second.offset, second.changed), (&[2, 3][..], 2, false));
        assert_eq!(second.summary(), "Found 2 more matches, 3 to 4; more may match.");
        let next = second.next.clone().unwrap();
        assert_eq!((next.position, &next.after, &next.fingerprint), (2, &digests("d")[0], &fingerprint(&digests("cdef"))));
        let keys: Vec<String> = second.fields("r").into_iter().map(|(key, _)| key).collect();
        assert_eq!(keys, ["more_may_match", "offset", "continuation"]);
        let last = page(2, Some(next.clone())).cut(&ranking, false, 9).unwrap();
        assert_eq!((last.shown.as_slice(), last.offset, last.next()), (&[5, 6][..], 4, None));
        assert_eq!(last.summary(), "Found 2 more matches, 5 to 6; these are the last.");
        let deepest = page(2, Some(next.clone())).cut(&ranking, true, 9).unwrap();
        assert_eq!(deepest.next(), Some(Next::Narrow));
        assert_eq!(deepest.summary(), "Found 2 more matches, 5 to 6; more may match, but this search cannot show more of them.");
        let past = page(2, Some(Cursor { position: i64::MAX, ..next })).cut(&ranking, false, 9).unwrap();
        assert_eq!((past.shown.len(), past.offset, past.next(), past.continued()), (0, 6, None, true));
        assert_eq!(past.summary(), "Found no more matches after the first 6.");
        // A value without seen hits starts at the first one.
        let bare = page(9, Some(Cursor::default()));
        assert_eq!(bare.cut(&digests("a"), false, 9).unwrap().summary(), "Found 1 match; these are the last.");
        let none = bare.cut(&[], false, 9).unwrap();
        assert_eq!((none.summary().as_str(), none.continued()), ("Found 0 matches.", false));
    }

    /// Catches a page that serves a moved ranking as if it had stood still, and one that starts over.
    #[test]
    fn a_ranking_that_moved_resumes_after_the_last_hit_shown_and_stays_marked() {
        let cursor = |after: &str| Cursor {
            seen: digests("a"),
            position: 2,
            fingerprint: fingerprint(&digests("bcde")),
            after: digests(after).concat(),
            changed: false,
        };
        let moved = page(1, Some(cursor("c"))).cut(&digests("acbde"), false, 9).unwrap();
        assert_eq!((moved.shown.as_slice(), moved.offset, moved.next()), (&[2][..], 2, Some(Next::More { changed: true })));
        assert_eq!(moved.summary(), "The ranking changed since the previous page, so a match may repeat or be missing. \
                                     Found 1 more match, 3; more may match.");
        assert_eq!(moved.fields("r").last(), Some(&("list_changed".to_owned(), J::Bool(true))));
        // The last hit shown is gone, so the place counts.
        let gone = page(1, Some(cursor("z"))).cut(&digests("acbde"), false, 9).unwrap();
        assert_eq!(gone.shown, [3]);
        assert!(gone.next.as_ref().is_some_and(|next| next.changed));
        // The mark stays on each later page, though the ranking then stands still.
        let after = page(9, gone.next).cut(&digests("acbde"), false, 9).unwrap();
        assert_eq!((after.shown.as_slice(), after.changed, after.next()), (&[4][..], true, None));
    }
}
