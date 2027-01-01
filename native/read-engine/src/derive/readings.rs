//! The readings that a client or a person attached to a picture, as `media_readings` keeps them in the picture's page.
//! A search reads the current ones in place of the words that they correct. A block that Python calls damaged is refused.

use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;
use serde_json::Value;

use super::media::{extracted_bounds, EXTRACTED};
use super::value::V;
use super::{Derived, Refusal};
use crate::fold::heading_at;
use crate::sha256::hex_digest;

const OPEN: &str = "## Readings\n\n```json\n";
const CLOSE: &str = "\n```\n";
const SERVER: &str = "server";
const ATTACHED: [&str; 2] = ["client", "person"];
const MAX_ENGINE_CHARACTERS: usize = 200;
const MAX_TEXT_CHARACTERS: usize = 10_000;
const MAX_ALTERNATIVES: usize = 8;
const MAX_ID_DIGITS: usize = 6;
const MAX_WORDS: usize = 2000;
/// How far a box may pass the edge of the picture after rounding.
const EDGE: f64 = 1e-4;

/// Left, top, width and height, as fractions of the picture.
type Region = [f64; 4];

#[derive(Deserialize)]
#[serde(untagged)]
enum Batch {
    Server(Server),
    Attached(Attached),
}

/// The words that the server read in the original.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Server {
    original: Original,
    reader: Reader,
    pixels: [u32; 2],
    /// The digest of the extracted text that the words' places count in.
    text_sha256: String,
    /// Each word's confidence, its box in pixels, and its start and end in the extracted text.
    words: Vec<[u32; 7]>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Attached {
    original: Original,
    reader: Reader,
    units: Vec<Unit>,
    #[serde(default)]
    digest: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Original {
    sha256: String,
    #[allow(dead_code, reason = "a batch without a size is damaged")]
    size: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reader {
    engine: String,
    kind: String,
    #[serde(default)]
    version: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Unit {
    id: String,
    region: Region,
    text: String,
    /// Null when the reader measured none, but never absent.
    #[serde(deserialize_with = "Option::deserialize")]
    confidence: Option<f64>,
    #[serde(default)]
    alternatives: Vec<String>,
    #[serde(default)]
    revises: Option<String>,
    #[serde(default)]
    retracted: bool,
}

/// `media_readings.searched_body`, of a body with line feeds only on a page that can hold readings.
pub fn searched<'a>(text: Cow<'a, str>, fields: &V) -> Derived<Cow<'a, str>> {
    let count = fields.get("reading_units").filter(|count| **count != V::Null);
    let limit = heading_at(&text, EXTRACTED);
    let head = &text[..limit.unwrap_or(text.len())];
    let Some(start) = opening(head) else {
        // A block of a page that counts readings, which someone moved behind the text.
        let is_displaced = count.is_some() && limit.is_some_and(|limit| opening(&text[limit..]).is_some());
        return if is_displaced { Err(DAMAGED) } else { Ok(text) };
    };
    let opened = start + OPEN.len();
    let close = head[opened - 1..].find(CLOSE).map(|at| opened - 1 + at).ok_or(DAMAGED)?;
    let end = close + CLOSE.len();
    let end = end + usize::from(text[end..].starts_with('\n'));
    let batches = batches(text.get(opened..close).ok_or(DAMAGED)?).ok_or(DAMAGED)?;
    let extracted = extracted_bounds(&text).unwrap_or((0, 0));
    let words = &text[extracted.0..extracted.1];
    let units = valid(&batches, words).ok_or(DAMAGED)?;
    if !matches!(count, Some(V::Int(count)) if usize::try_from(*count) == Ok(units)) {
        return Err(DAMAGED);
    }

    let original = fields.get("binary_sha256").and_then(V::as_str).unwrap_or_default();
    let current = heads(&batches, original);
    let mut out = text[..start].to_owned();
    for unit in &current {
        out.extend(unit.text.chars().map(|c| if "#<>`[]\r\n".contains(c) { ' ' } else { c }));
        out.push('\n');
    }
    if !current.is_empty() {
        out.push('\n');
    }
    let mut cursor = end;
    for (from, to) in corrected(&batches, original, &current, words) {
        out.push_str(&text[cursor..extracted.0 + from]);
        out.push(' ');
        cursor = extracted.0 + to;
    }
    out.push_str(&text[cursor..]);
    Ok(Cow::Owned(out))
}

const DAMAGED: Refusal = Refusal("a readings block that does not read");

/// The batches of a block's JSON. Serde also reads a struct from a list, which Python calls damaged.
fn batches(json: &str) -> Option<Vec<Batch>> {
    let value: Value = serde_json::from_str(json).ok()?;
    let is_keyed = |batch: &Value| {
        let units = batch.get("units").map_or(Some(&[][..]), |units| units.as_array().map(Vec::as_slice));
        batch["original"].is_object() && batch["reader"].is_object()
            && units.is_some_and(|units| units.iter().all(Value::is_object))
    };
    value.as_array().filter(|batches| batches.iter().all(is_keyed))?;
    serde_json::from_value(value).ok()
}

/// Where the first line that opens a block starts.
fn opening(text: &str) -> Option<usize> {
    text.match_indices(OPEN).map(|(at, _)| at).find(|&at| at == 0 || text[..at].ends_with('\n'))
}

/// The number of units, when every rule of `media_readings._batches` holds and each word stands inside the text.
fn valid(batches: &[Batch], extracted: &str) -> Option<usize> {
    let mut count = 0;
    let mut has_server = false;
    // Each unit so far, and whether a later one may revise it.
    let mut open: BTreeMap<&str, bool> = BTreeMap::new();
    for batch in batches {
        match batch {
            Batch::Server(server) => {
                let holds = !has_server
                    && server.reader.kind == SERVER
                    && is_from(&server.original, &server.reader)
                    && is_digest(&server.text_sha256)
                    && are_words(server)
                    && (server.text_sha256 != hex_digest(extracted.as_bytes())
                        || server.words.last().is_some_and(|word| word[6] as usize <= extracted.chars().count()));
                has_server = true;
                count += holds.then_some(server.words.len())?;
            }
            Batch::Attached(Attached { original, reader, units, digest }) => {
                let holds = ATTACHED.contains(&reader.kind.as_str())
                    && is_from(original, reader)
                    && digest.as_deref().is_none_or(is_digest)
                    && !units.is_empty();
                count += holds.then_some(units.len())?;
                for unit in units {
                    if !is_unit(unit) || open.contains_key(unit.id.as_str()) {
                        return None;
                    }
                    if let Some(revised) = &unit.revises {
                        let may_be_revised = open.get_mut(revised.as_str())?;
                        if !std::mem::replace(may_be_revised, false) {
                            return None;
                        }
                    }
                    open.insert(&unit.id, !unit.retracted);
                }
            }
        }
    }
    Some(count)
}

fn is_from(original: &Original, reader: &Reader) -> bool {
    is_digest(&original.sha256) && is_line(&reader.engine) && reader.version.as_deref().is_none_or(is_line)
}

fn is_digest(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

/// One short line. A name that ends in a line break is one for Python too, and refused here.
fn is_line(text: &str) -> bool {
    let is_break = |c: char| c.is_control() || matches!(c, '\u{2028}' | '\u{2029}');
    !text.is_empty() && text.chars().count() <= MAX_ENGINE_CHARACTERS && !text.contains(is_break)
}

fn are_words(server: &Server) -> bool {
    let [width, height] = server.pixels.map(u64::from);
    let mut end = 0;
    width > 0 && height > 0 && (1..=MAX_WORDS).contains(&server.words.len()) && server.words.iter().all(|word| {
        let [confidence, left, top, across, down, start, stop] = word.map(u64::from);
        let holds = confidence <= 100 && left + across <= width && top + down <= height && end <= start && start < stop;
        end = stop;
        holds
    })
}

fn is_unit(unit: &Unit) -> bool {
    let is_id = unit.id.strip_prefix('c').is_some_and(|digits| {
        (1..=MAX_ID_DIGITS).contains(&digits.len()) && digits.bytes().all(|b| b.is_ascii_digit())
    });
    let [x, y, across, down] = unit.region;
    let is_short = |text: &str| text.chars().count() <= MAX_TEXT_CHARACTERS;
    is_id
        && unit.region.iter().all(|side| side.is_finite() && *side >= 0.0)
        && x + across <= 1.0 + EDGE
        && y + down <= 1.0 + EDGE
        && is_short(&unit.text)
        && (!unit.text.is_empty() || unit.retracted)
        && unit.confidence.is_none_or(|confidence| (0.0..=1.0).contains(&confidence))
        && (!unit.retracted || unit.revises.is_some())
        && unit.alternatives.len() <= MAX_ALTERNATIVES
        && unit.alternatives.iter().all(|text| !text.is_empty() && is_short(text))
}

/// `Block.current`: the last word of each chain of readings that read this original.
fn heads<'a>(batches: &'a [Batch], original: &str) -> Vec<&'a Unit> {
    let attached = || batches.iter().filter_map(|batch| match batch {
        Batch::Attached(batch) => Some(batch),
        Batch::Server(_) => None,
    });
    let revised: BTreeSet<&str> =
        attached().flat_map(|batch| &batch.units).filter_map(|unit| unit.revises.as_deref()).collect();
    attached()
        .filter(|batch| batch.original.sha256 == original)
        .flat_map(|batch| &batch.units)
        .filter(|unit| !unit.retracted && !revised.contains(unit.id.as_str()))
        .collect()
}

/// The bytes of the extracted text that a current reading corrects, word by word.
fn corrected(batches: &[Batch], original: &str, current: &[&Unit], extracted: &str) -> Vec<(usize, usize)> {
    let server = batches.iter().find_map(|batch| match batch {
        Batch::Server(server) if server.original.sha256 == original => Some(server),
        _ => None,
    });
    let Some(server) = server.filter(|server| server.text_sha256 == hex_digest(extracted.as_bytes())) else {
        return Vec::new();
    };
    let places: Vec<usize> = extracted.char_indices().map(|(at, _)| at).chain([extracted.len()]).collect();
    let [width, height] = server.pixels.map(f64::from);
    let words = server.words.iter().filter(|word| {
        let [_, left, top, across, down, ..] = word.map(f64::from);
        let word = [rounded(left / width), rounded(top / height), rounded(across / width), rounded(down / height)];
        current.iter().any(|unit| covers(&unit.region, &word))
    });
    words.map(|word| (places[word[5] as usize], places[word[6] as usize])).collect()
}

/// `round(value, 5)`: the nearest five decimals of the exact value, and the even one of two.
fn rounded(value: f64) -> f64 {
    format!("{value:.5}").parse().unwrap_or(value)
}

/// `media_readings.covered`: whether at least half of a word's box, or the centre of an empty one, lies in the region.
fn covers(&[left, top, width, height]: &Region, &[x, y, across, down]: &Region) -> bool {
    if across <= 0.0 || down <= 0.0 {
        let (x, y) = (x + across / 2.0, y + down / 2.0);
        return left <= x && x <= left + width && top <= y && y <= top + height;
    }
    let shared = |from: f64, size: f64, start: f64, length: f64| {
        ((from + size).min(start + length) - from.max(start)).max(0.0)
    };
    shared(x, across, left, width) * shared(y, down, top, height) >= 0.5 * across * down
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A page of Markdown in a picture whose own fence is taken for the block, a block that a search reads as text, or
    /// one that Python calls damaged and this reads.
    #[test]
    fn a_block_counts_in_its_place_and_form_only() {
        let page = |before: &str, after: &str| format!("{before}## Extracted text\n\n{after}").into();
        let block = |json: &str| format!("{OPEN}{json}{CLOSE}\n");
        let counted = |count: i64| V::Map(vec![(V::str("reading_units"), V::Int(count.into()))]);
        assert_eq!(searched(page(&block("[]"), "a"), &counted(0)).unwrap(), "## Extracted text\n\na");
        assert!(searched(page("", &block("[]")), &V::Map(Vec::new())).is_ok());
        assert_eq!(searched(page("", &block("[]")), &counted(0)), Err(DAMAGED));
        assert_eq!(searched(page(&block("[]"), ""), &counted(1)), Err(DAMAGED));
        let digest = "ab".repeat(32);
        let batch = |original: &str| {
            let unit = r#"{"id":"c1","region":[0,0,1,1],"text":"b","confidence":null}"#;
            block(&format!(r#"[{{"original":{original},"reader":{{"engine":"e","kind":"person"}},"units":[{unit}]}}]"#))
        };
        let keyed = batch(&format!(r#"{{"sha256":"{digest}","size":1}}"#));
        assert_eq!(searched(page(&keyed, "a"), &counted(1)).unwrap(), "## Extracted text\n\na");
        assert_eq!(searched(page(&batch(&format!(r#"["{digest}",1]"#)), "a"), &counted(1)), Err(DAMAGED));
    }

    /// A word on the edge of a region that counts as corrected in one language only.
    #[test]
    fn a_fraction_between_two_rounds_to_the_even_one() {
        assert_eq!([1.0 / 64.0, 3.0 / 64.0, 2.0 / 3.0].map(rounded), [0.01562, 0.04688, 0.66667]);
    }
}
