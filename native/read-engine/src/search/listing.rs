//! The cursor of a complete, paged list of units (`unit_listing.py`). The list orders its units by a key alone, so a
//! page continues from the last key shown. `paging.rs` holds the spelling of the `more` value.
//!
//! No search calls this yet, so outside the tests the code is dead.
#![cfg_attr(not(test), allow(dead_code))]

use std::cmp::Ordering;

use crate::json::J;

use super::paging::{count, short_digest, spell, text, unspell, Refusal, DIGEST_CHARS, VERSION};

const PREFIX: &str = "ul1.";

/// `unit_listing.Key`, with the tier that a widened list puts in front of it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Key {
    /// 0 for the exact tier and 1 for the related one; None in an exact list. One list holds one kind.
    pub tier: Option<i64>,
    /// 1 for a superseded unit, else 0.
    pub demoted: i64,
    pub updated: String,
    pub parent_path: String,
    pub source_order: i64,
}

/// `unit_listing.follows`: whether `key` comes after `mark` in the list's order. The tier and the demotion ascend,
/// then the newest page comes first, then the path descends, then a page's units are in source order.
pub(super) fn follows(key: &Key, mark: &Key) -> bool {
    (key.tier, key.demoted)
        .cmp(&(mark.tier, mark.demoted))
        .then_with(|| mark.updated.cmp(&key.updated))
        .then_with(|| mark.parent_path.cmp(&key.parent_path))
        .then_with(|| key.source_order.cmp(&mark.source_order))
        == Ordering::Greater
}

/// `unit_listing.revision`: a short digest of the memory's revision. The keys of an object keep their own order.
pub(super) fn revision(freshness: &J) -> String {
    let mut text = String::new();
    freshness.write_compact(&mut text, false);
    short_digest(&text, DIGEST_CHARS)
}

/// `unit_listing.Cursor`: the next page starts after `after`, the `position`-th unit of the list at `revision`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Cursor {
    pub position: i64,
    pub revision: String,
    /// The key of the last unit shown (`Cursor.mark`), so it carries the cursor's tier.
    pub after: Key,
    /// The memory had already changed under an earlier page of this walk.
    pub changed: bool,
}

/// `unit_listing.encode`.
pub(super) fn encode(cursor: &Cursor, request: &str) -> String {
    let after = &cursor.after;
    let mut payload = vec![
        ("v", J::Int(VERSION)),
        ("r", J::str(request)),
        ("p", J::Int(cursor.position)),
        ("g", J::str(&cursor.revision)),
        (
            "a",
            J::Arr(vec![
                J::Int(after.demoted),
                J::str(&after.updated),
                J::str(&after.parent_path),
                J::Int(after.source_order),
            ]),
        ),
    ];
    if cursor.changed {
        payload.push(("c", J::Int(1)));
    }
    if let Some(tier) = after.tier {
        payload.push(("t", J::Int(tier)));
    }
    format!("{PREFIX}{}", spell(&J::obj(payload)))
}

/// `unit_listing.decode`: the cursor that `token` carries for this exact search.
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
    let Some(J::Arr(after)) = payload.get("a") else {
        return None;
    };
    let [demoted, J::Str(updated), J::Str(parent_path), source_order] = after.as_slice() else {
        return None;
    };
    let tier = match payload.get("t") {
        None => None,
        Some(J::Int(tier @ (0 | 1))) => Some(*tier),
        Some(_) => return None,
    };
    let cursor = Cursor {
        position: count(payload.get("p")?)?,
        revision: text(payload, "g")?.to_owned(),
        after: Key {
            tier,
            demoted: count(demoted)?,
            updated: updated.clone(),
            parent_path: parent_path.clone(),
            source_order: count(source_order)?,
        },
        // Any other mark reads as unchanged here and then fails the comparison.
        changed: payload.get("c") == Some(&J::Int(1)),
    };
    Some((cursor, text(payload, "r")?))
}

/// The vectors are the frozen ones of `tests/test_search_token_vectors.py`.
#[cfg(test)]
mod tests {
    use super::super::paging::tests::{payload_of, respelled, token_of, unwritten};
    use super::*;
    use crate::recall::pyjson;

    const LIST_DIGEST: &str = "a056bd2a4534e6c6";
    const UNICODE_PATH: &str = "Insights/Naïve café — 港口 notes.md";

    fn key(tier: Option<i64>, demoted: i64, updated: &str, parent_path: &str, source_order: i64) -> Key {
        Key { tier, demoted, updated: updated.to_owned(), parent_path: parent_path.to_owned(), source_order }
    }

    fn cursor(position: i64, revision: &str, after: Key, changed: bool) -> Cursor {
        Cursor { position, revision: revision.to_owned(), after, changed }
    }

    fn vectors() -> Vec<(Cursor, &'static str, &'static str)> {
        vec![
            (
                cursor(2, "0123456789abcdef", key(None, 0, "2026-03-01", "Insights/Harbor tide log.md", 0), false),
                r#"{"a": [0, "2026-03-01", "Insights/Harbor tide log.md", 0], "g": "0123456789abcdef", "p": 2, "r": "a056bd2a4534e6c6", "v": 1}"#,
                "ul1.pmrgcir2ebntalbaeizdamrwfuydgljqgercyibcjfxhg2lhnb2hgl2imfzge33seb2gszdfebwg6zzonvscelbagbosyibc\
                 m4rduibcgaytemzugu3doobzmfrggzdfmyrcyibcoarduibsfqqce4rchiqceyjqgu3gezbsme2dkmzumu3ggnrcfqqce5rchiqd\
                 c7i",
            ),
            (
                cursor(4, "0123456789abcdef", key(None, 0, "2026-03-01", UNICODE_PATH, 3), false),
                r#"{"a": [0, "2026-03-01", "Insights/Na\u00efve caf\u00e9 \u2014 \u6e2f\u53e3 notes.md", 3], "g": "0123456789abcdef", "p": 4, "r": "a056bd2a4534e6c6", "v": 1}"#,
                "ul1.pmrgcir2ebntalbaeizdamrwfuydgljqgercyibcjfxhg2lhnb2hgl2omfohkmbqmvthmzjamnqwmxdvgaygkojalr2tembr\
                 gqqfy5jwmuzgmxdvguzwkmzanzxxizltfzwwiirmeazv2lbaejtseoraeiydcmrtgq2tmnzyhfqwey3emvtcelbaejyceoragqwc\
                 aitsei5caitbga2tmytegjqtinjtgrstmyzweiwcaitwei5caml5",
            ),
            (
                cursor(100, "fedcba9876543210", key(None, 1, "0000-00-00", "Patterns/Dockside mooring checklist.md", 12), true),
                r#"{"a": [1, "0000-00-00", "Patterns/Dockside mooring checklist.md", 12], "c": 1, "g": "fedcba9876543210", "p": 100, "r": "a056bd2a4534e6c6", "v": 1}"#,
                "ul1.pmrgcir2ebntclbaeiydambqfuydaljqgarcyibckbqxi5dfojxhgl2en5rww43jmrssa3lpn5zgs3thebrwqzldnnwgs43u\
                 fzwwiirmeaytexjmearggir2eaysyibcm4rduibcmzswiy3cme4tqnzwgu2dgmrrgarcyibcoarduibrgaycyibcoirduibcmeyd\
                 kntcmqzgcnbvgm2gkntdgyrcyibcoyrduibrpu",
            ),
            (
                cursor(3, "0123456789abcdef", key(Some(1), 0, "2026-02-11", "Insights/Quay sighting notes.md", 1), false),
                r#"{"a": [0, "2026-02-11", "Insights/Quay sighting notes.md", 1], "g": "0123456789abcdef", "p": 3, "r": "a056bd2a4534e6c6", "t": 1, "v": 1}"#,
                "ul1.pmrgcir2ebntalbaeizdamrwfuydeljrgercyibcjfxhg2lhnb2hgl2rovqxsidtnftwq5djnztsa3tporsxgltnmqrcyibr\
                 luwcaithei5cairqgezdgnbvgy3tqolbmjrwizlgeiwcaitqei5camzmearheir2eargcmbvgzrgimtbgq2tgndfgzrtmirmearh\
                 iir2eaysyibcoyrduibrpu",
            ),
            (
                cursor(7, "0123456789abcdef", key(Some(0), 0, "2026-01-04", UNICODE_PATH, 42), true),
                r#"{"a": [0, "2026-01-04", "Insights/Na\u00efve caf\u00e9 \u2014 \u6e2f\u53e3 notes.md", 42], "c": 1, "g": "0123456789abcdef", "p": 7, "r": "a056bd2a4534e6c6", "t": 0, "v": 1}"#,
                "ul1.pmrgcir2ebntalbaeizdamrwfuydcljqgqrcyibcjfxhg2lhnb2hgl2omfohkmbqmvthmzjamnqwmxdvgaygkojalr2tembr\
                 gqqfy5jwmuzgmxdvguzwkmzanzxxizltfzwwiirmea2dexjmearggir2eaysyibcm4rduibcgaytemzugu3doobzmfrggzdfmyrc\
                 yibcoarduibxfqqce4rchiqceyjqgu3gezbsme2dkmzumu3ggnrcfqqce5bchiqdalbaej3ceoragf6q",
            ),
        ]
    }

    #[test]
    fn a_list_token_is_frozen_byte_for_byte_and_decodes_to_its_cursor() {
        for (cursor, payload, token) in vectors() {
            assert_eq!(encode(&cursor, LIST_DIGEST), token);
            assert_eq!(payload_of(token), payload);
            assert_eq!(decode(token, LIST_DIGEST), Ok(cursor));
        }
    }

    #[test]
    fn a_character_above_the_first_plane_is_a_surrogate_pair() {
        let after = key(None, 0, "2026-03-01", "Notes/\u{1f600}\u{7f}\"\\.md", 0);
        let cursor = cursor(1, "0123456789abcdef", after, false);
        let token = encode(&cursor, LIST_DIGEST);
        assert!(payload_of(&token).contains(r#""Notes/\ud83d\ude00\u007f\"\\.md""#));
        assert_eq!(decode(&token, LIST_DIGEST), Ok(cursor));
    }

    #[test]
    fn a_list_token_decodes_only_in_the_spelling_that_encode_writes() {
        for (spelling, token) in respelled(vectors()[0].2) {
            assert_eq!(decode(&token, LIST_DIGEST), Err(Refusal::NotReturned), "{spelling}");
        }
    }

    /// Catches a decoder that takes any JSON once its base32 is right.
    #[test]
    fn a_list_token_decodes_only_from_the_payload_bytes_that_encode_writes() {
        let escaped = vectors()[1].1;
        let mut forms = unwritten(vectors()[0].1);
        forms.push(("an escape in upper-case hex", escaped.replacen("\\u00ef", "\\u00EF", 1).into_bytes()));
        let unescaped = pyjson::sorted_as_written(&serde_json::from_str(escaped).unwrap()).unwrap();
        forms.push(("a character left unescaped", unescaped.into_bytes()));
        for (form, raw) in forms {
            assert_ne!(raw, escaped.as_bytes(), "{form}");
            assert_eq!(decode(&token_of(PREFIX, &raw), LIST_DIGEST), Err(Refusal::NotReturned), "{form}");
        }
    }

    #[test]
    fn a_list_payload_of_another_type_or_shape_is_refused() {
        let payload = vectors()[3].1;
        for (from, to) in [
            ("\"v\": 1", "\"v\": 2"),
            ("\"p\": 3", "\"p\": -1"),
            ("\"p\": 3", "\"p\": true"),
            ("\"p\": 3", "\"p\": 3.0"),
            ("\"g\": \"0123456789abcdef\"", "\"g\": 1"),
            ("\"r\": \"a056bd2a4534e6c6\"", "\"r\": null"),
            ("[0, ", "[-1, "),
            ("[0, ", "[false, "),
            ("[0, ", "["),
            ("[0, ", "[0, 0, "),
            ("\"2026-02-11\"", "20260211"),
            ("\"Insights/Quay sighting notes.md\"", "null"),
            ("md\", 1]", "md\", -1]"),
            ("md\", 1]", "md\", \"1\"]"),
            ("\"t\": 1", "\"t\": 2"),
            ("\"t\": 1", "\"t\": -1"),
            ("\"t\": 1", "\"t\": true"),
            ("\"t\": 1", "\"t\": null"),
            ("\"t\": 1", "\"t\": 1.0"),
        ] {
            let edited = payload.replacen(from, to, 1);
            assert_ne!(edited, payload, "{from}");
            let token = token_of(PREFIX, edited.as_bytes());
            assert_eq!(decode(&token, LIST_DIGEST), Err(Refusal::NotReturned), "{from} to {to}");
        }
    }

    #[test]
    fn a_list_token_of_another_kind_cut_short_or_of_another_search_is_refused() {
        let token = vectors()[0].2;
        assert_eq!(decode(token, "a54ceca71187fdb8"), Err(Refusal::DifferentSearch));
        let other_kind = token.replacen(PREFIX, "rp1.", 1);
        for edited in ["", PREFIX, &token[..token.len() - 1], &token[4..], &other_kind] {
            assert_eq!(decode(edited, LIST_DIGEST), Err(Refusal::NotReturned), "{edited}");
        }
    }

    /// Catches a decoder that keeps a float tier, which encodes back to the same bytes.
    #[test]
    fn a_list_tier_written_as_a_float_is_refused() {
        let payload = vectors()[4].1;
        let edited = payload.replacen("\"t\": 0", "\"t\": 0.0", 1);
        assert_ne!(edited, payload);
        assert_eq!(decode(&token_of(PREFIX, edited.as_bytes()), LIST_DIGEST), Err(Refusal::NotReturned));
    }

    /// Catches a parser without a depth limit: the payload is inside the size bound, but it nests deeper than the stack
    /// of an engine thread may hold. `serde_json` stops at depth 128, so `unspell` itself refuses it.
    #[test]
    fn a_list_token_that_nests_too_deep_is_refused() {
        let token = token_of(PREFIX, ("[".repeat(4000) + &"]".repeat(4000)).as_bytes());
        assert_eq!(unspell(&token, PREFIX), Err(Refusal::NotReturned));
        assert_eq!(decode(&token, LIST_DIGEST), Err(Refusal::NotReturned));
    }

    /// Catches a decoder without its size bound.
    #[test]
    fn a_list_token_past_the_payload_bound_is_refused() {
        let path = format!("Notes/{}.md", "a".repeat(9000));
        let token = encode(&cursor(1, "0123456789abcdef", key(None, 0, "2026-03-01", &path, 0), false), LIST_DIGEST);
        assert_eq!(decode(&token, LIST_DIGEST), Err(Refusal::TooLong));
    }

    #[test]
    fn a_key_follows_by_tier_demotion_newest_page_path_and_source_order() {
        // In the list's order, so each key follows exactly the ones before it.
        let listed = [
            key(Some(0), 0, "2026-03-01", "b.md", 0),
            key(Some(0), 0, "2026-03-01", "b.md", 7),
            key(Some(0), 0, "2026-03-01", "a.md", 0),
            key(Some(0), 0, "2026-02-01", "é.md", 0),
            key(Some(0), 0, "2026-02-01", "z.md", 0),
            key(Some(0), 0, "0000-00-00", "z.md", 0),
            key(Some(0), 1, "2026-03-02", "z.md", 0),
            key(Some(1), 0, "2026-03-03", "z.md", 0),
            key(Some(1), 1, "2026-03-04", "z.md", 0),
        ];
        let exact = listed.iter().take(7).map(|key| Key { tier: None, ..key.clone() }).collect::<Vec<_>>();
        for listed in [&listed[..], &exact] {
            for (at, one) in listed.iter().enumerate() {
                for (before, mark) in listed.iter().enumerate() {
                    assert_eq!(follows(one, mark), at > before, "{one:?} after {mark:?}");
                }
            }
        }
    }

    /// Values from Python's `unit_listing.revision`.
    #[test]
    fn a_revision_is_the_digest_of_the_compact_text_in_its_own_key_order() {
        for (freshness, digest) in [
            (J::obj([("b", J::Int(7)), ("a", J::str("café"))]), "c6bdc536f7b68ac7"),
            (J::Arr(vec![J::str("0123456789abcdef"), J::str("3d86387d96094d9c")]), "77099e3c40ad1861"),
            (J::Arr(vec![J::Int(1), J::Null, J::Bool(true), J::Float(1.5)]), "e4ffb3d0e8d5b382"),
        ] {
            assert_eq!(revision(&freshness), digest);
        }
    }
}
