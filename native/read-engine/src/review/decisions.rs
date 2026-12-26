//! What the owner decided about review items, and by which names (`review_state.py`): the item's id and fingerprint, the
//! decision that holds for them, each family's disposition, and the ledger of what a review showed before.
//!
//! Python writes that file and this engine only reads it. Where Python's own read would write, the call goes back.

use std::collections::HashMap;
use std::fs::OpenOptions;
use std::io::{ErrorKind, Read};
use std::os::unix::fs::OpenOptionsExt;

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::audit::dump::dump;
use crate::calendar::{self, Day};
use crate::json::J;
use crate::links;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::search;
use crate::sha256;
use crate::yaml::{self, Y};

/// `review_state`'s file and constants.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub file: String,
    version: i64,
    pub most_bytes: u64,
    /// The dispositions of the families that have one before the owner decides (`DEFAULT_DISPOSITIONS`).
    pub defaults: Vec<(String, String)>,
    /// How many dismissals of one family make Python offer to quiet it.
    offer_after: usize,
    /// The start of a review reference, of a page's own reference and of one by path, and the folder of the Sources.
    review: String,
    memory: String,
    pub source: String,
    vault: String,
    pub sources: String,
}

/// What a decision makes of an item. Python spells these four in the reply (`VALID_STATES`).
pub const STATES: [&str; 4] = ["open", "snoozed", "dismissed", "competing"];

/// A standing decision, as `ReviewDecision.as_dict` shows it.
#[derive(Debug, Clone, PartialEq)]
pub struct Decision {
    pub action: String,
    until: Option<String>,
    why: Option<String>,
    updated_at: String,
}

impl Decision {
    pub fn shown(&self) -> J {
        let text = |value: &Option<String>| value.as_ref().map_or(J::Null, J::str);
        J::obj([
            ("action", J::str(&self.action)),
            ("until", text(&self.until)),
            ("why", text(&self.why)),
            ("updated_at", J::str(&self.updated_at)),
        ])
    }
}

/// The file as one request reads it.
pub struct Ledger<'a> {
    pub config: &'a Config,
    pub held: Map<String, Value>,
}

/// Python's truth of a JSON value.
pub fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64() != Some(0.0),
        Value::String(text) => !text.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(fields) => !fields.is_empty(),
    }
}

/// `str(value) if value else None`, for a value that is a text. Python spells any other in its own way.
pub fn text(value: Option<&Value>) -> Result<Option<&str>, Reason> {
    match value {
        Some(Value::String(text)) if !text.is_empty() => Ok(Some(text)),
        Some(value) if truthy(value) => Err(Reason::PageUnported),
        _ => Ok(None),
    }
}

impl<'a> Ledger<'a> {
    /// `ReviewStateStore.load`. A file that Python would refuse or migrate goes back.
    pub fn read(config: &'a Config) -> Result<Ledger<'a>, Reason> {
        let opened = OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(&config.file);
        let file = match opened {
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(Ledger { config, held: Map::new() }),
            Err(_) => return Err(Reason::PageUnported),
            Ok(file) => file,
        };
        let mut bytes = Vec::new();
        let whole = file.metadata().is_ok_and(|found| found.is_file())
            && file.take(config.most_bytes + 1).read_to_end(&mut bytes).is_ok()
            && bytes.len() as u64 <= config.most_bytes;
        if !whole {
            return Err(Reason::PageUnported);
        }
        Ledger::of(config, &bytes)
    }

    pub fn of(config: &'a Config, bytes: &[u8]) -> Result<Ledger<'a>, Reason> {
        let held: Map<String, Value> = serde_json::from_slice(bytes).map_err(|_| Reason::PageUnported)?;
        let object = |value: Option<&Value>| value.is_some_and(Value::is_object);
        let vocabulary = held.get("vocabulary").and_then(Value::as_object).ok_or(Reason::PageUnported)?;
        let parts = ["items", "decisions", "notifications"].iter().all(|part| object(vocabulary.get(*part)));
        let recovered = vocabulary.get("recoveries").is_none_or(Value::is_object);
        if held.get("version").and_then(Value::as_i64) != Some(config.version) || !object(held.get("records")) || !parts || !recovered {
            return Err(Reason::PageUnported);
        }
        Ok(Ledger { config, held })
    }

    /// A section of the file. One that is no object counts as empty, as in `_migrated`.
    pub fn section(&self, name: &str) -> Option<&Map<String, Value>> {
        self.held.get(name).and_then(Value::as_object)
    }

    fn row(&self, section: &str, item: &str, fingerprint: &str) -> Option<&Map<String, Value>> {
        self.section(section)?.get(&format!("{item}:{fingerprint}"))?.as_object()
    }

    /// `ReviewStateStore.effective_state`: the state of an item in this version, and the decision that made it. A snooze
    /// that ran out leaves the item open and is still shown.
    pub fn state(&self, item: &str, fingerprint: &str, today: Day) -> Result<(&'static str, Option<Decision>), Reason> {
        let Some(row) = self.row("records", item, fingerprint) else { return Ok((STATES[0], None)) };
        let owned = |key: &str| text(row.get(key)).map(|text| text.map(str::to_owned));
        let action = owned("action")?.unwrap_or_default();
        let settled = match action.as_str() {
            "dismiss" => Some(STATES[2]),
            "competing" => Some(STATES[3]),
            "snooze" => None,
            _ => return Ok((STATES[0], None)),
        };
        let decision =
            Decision { action, until: owned("until")?, why: owned("why")?, updated_at: owned("updated_at")?.unwrap_or_default() };
        let state = match settled {
            Some(state) => state,
            None => {
                let until = decision.until.as_deref().filter(|until| until.is_ascii()).and_then(calendar::iso_date);
                // Python answers a snooze without a day with an error.
                if until.ok_or(Reason::PageUnported)? >= today { STATES[1] } else { STATES[0] }
            }
        };
        Ok((state, Some(decision)))
    }

    /// `disposition_map`: each family that is `quiet` or `off`.
    pub fn dispositions(&self) -> Result<HashMap<String, String>, Reason> {
        let empty = Map::new();
        let stored = self.section("dispositions").unwrap_or(&empty);
        let mut found: HashMap<String, String> =
            self.config.defaults.iter().filter(|(family, _)| !stored.contains_key(family)).cloned().collect();
        for (family, row) in stored {
            let Some(row) = row.as_object() else { continue };
            let value = text(row.get("disposition"))?.unwrap_or_default();
            if !value.is_ascii() {
                return Err(Reason::PageUnported);
            }
            let value = value.trim_matches(crate::fold::is_space).to_ascii_lowercase();
            if value == "quiet" || value == "off" {
                found.insert(family.clone(), value);
            }
        }
        Ok(found)
    }

    /// When a review first showed the item in this version. An item that it never showed goes back, because Python writes
    /// the moment, and so does one that stands under another family (`record_surfaced`).
    pub fn stamp(&self, item: &str, fingerprint: &str, family: Option<&str>) -> Result<&str, Reason> {
        let row = self.row("surfaced", item, fingerprint).ok_or(Reason::UpkeepDue)?;
        if family.is_some() && text(row.get("family"))? != family {
            return Err(Reason::UpkeepDue);
        }
        text(row.get("first_surfaced_at"))?.ok_or(Reason::UpkeepDue)
    }

    /// `_quiet_offer_due`: Python offers to quiet the family now, and writes that it did.
    pub fn offer_due(&self, family: &str) -> Result<bool, Reason> {
        let row = self.section("dispositions").and_then(|stored| stored.get(family)).and_then(Value::as_object);
        let offered = row.and_then(|row| row.get("quiet_offered_at")).is_some_and(truthy);
        if offered || self.dispositions()?.contains_key(family) {
            return Ok(false);
        }
        Ok(self.dismissed(family)? >= self.config.offer_after)
    }

    /// `manual_dismissal_events`: how many items of the family a person dismissed since its last reset.
    pub fn dismissed(&self, family: &str) -> Result<usize, Reason> {
        let moment = |value: &str| calendar::instant(value).ok_or(Reason::PageUnported);
        let reset = self.section("adaptation_resets").and_then(|resets| resets.get(family)).filter(|reset| !reset.is_null());
        let reset = reset.map(|reset| reset.as_str().ok_or(Reason::PageUnported).and_then(moment)).transpose()?;
        let mut items = std::collections::HashSet::new();
        for row in self.section("records").into_iter().flat_map(Map::values).filter_map(Value::as_object) {
            let manual = row.get("origin").is_none_or(|origin| origin.as_str() == Some("manual"));
            if row.get("action").and_then(Value::as_str) != Some("dismiss") || !manual || text(row.get("family"))? != Some(family) {
                continue;
            }
            if let Some(reset) = reset {
                if moment(text(row.get("updated_at"))?.ok_or(Reason::PageUnported)?)? <= reset {
                    continue;
                }
            }
            items.extend(text(row.get("item_id"))?);
        }
        Ok(items.len())
    }
}

pub fn short(text: &str, digits: usize) -> String {
    let mut hash = sha256::hex_digest(text.as_bytes());
    hash.truncate(digits);
    hash
}

/// `item_id`: the name of an item, whatever version of its signal it shows.
pub fn item_id(target: &str, namespace: Option<&str>, partition: Option<&str>) -> String {
    let mut identity = links::stored(target);
    if let Some(namespace) = namespace {
        identity = format!("{namespace}:{identity}");
    }
    if let Some(partition) = partition {
        identity = format!("{identity}:{partition}");
    }
    short(&identity, 24)
}

impl Config {
    pub fn review_ref(&self, item: &str) -> String {
        format!("{}{item}", self.review)
    }

    /// `refs_for_paths` for one page: the reference by its own id, or else by its path. A page whose id the rows do not
    /// settle goes back.
    pub fn target(&self, reader: &Reader, path: &str) -> Result<String, Reason> {
        if path.contains('\\') || path.trim_matches(crate::fold::is_space) != path || path.starts_with('/') {
            return Err(Reason::NameUnresolved);
        }
        if let Some(id) = search::identity(reader, path)? {
            return Ok(format!("{}{id}", self.memory));
        }
        let encoded = |path: &str| path.split('/').map(links::quoted).collect::<Vec<_>>().join("/");
        if !path.starts_with(&self.sources) {
            return Ok(format!("{}{}", self.vault, encoded(path)));
        }
        let bare = path.len().checked_sub(3).filter(|at| path.is_char_boundary(*at) && path[*at..].eq_ignore_ascii_case(".md"));
        Ok(format!("{}{}", self.source, encoded(bare.map_or(path, |at| &path[..at]))))
    }
}

/// One reason as the fingerprint reads it: its category, the version of its signal and the pages that it relates.
pub struct Signal {
    pub category: String,
    pub version: String,
    pub related: Vec<String>,
}

/// The version of a signal that states none (`review_state.fingerprint`).
pub fn worded(detail: &str) -> String {
    short(detail, 16)
}

/// `review_state.fingerprint`: the version of an item, by which a decision holds.
pub fn fingerprint(target: &str, categories: &[String], mut signals: Vec<Signal>, related: &[String]) -> String {
    let sorted = |texts: &[String]| {
        let mut texts = texts.to_vec();
        texts.sort();
        J::Arr(texts.into_iter().map(J::Str).collect())
    };
    signals.sort_by(|a, b| (&a.category, &a.version).cmp(&(&b.category, &b.version)));
    let reasons = signals.iter().map(|signal| {
        J::obj([
            ("category", J::str(&signal.category)),
            ("related_paths", sorted(&signal.related)),
            ("version", J::str(&signal.version)),
        ])
    });
    let payload = J::obj([
        ("categories", sorted(categories)),
        ("reasons", J::Arr(reasons.collect())),
        ("related_refs", sorted(&related.iter().map(|text| links::stored(text)).collect::<Vec<_>>())),
        ("target_ref", J::Str(links::stored(target))),
    ]);
    short(&ascii(&payload.canonical()), 24)
}

/// JSON text as `json.dumps` writes it for ASCII alone.
fn ascii(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut units = [0; 2];
    for character in text.chars() {
        match character {
            ' '..='~' => out.push(character),
            _ => character.encode_utf16(&mut units).iter().for_each(|unit| out.push_str(&format!("\\u{unit:04x}"))),
        }
    }
    out
}

/// `contradiction_stance.pair_identity`: the id and the version of an open question between two pages. Each side is its
/// page's reference and version, in the order of the paths.
pub fn pair(left: (&str, &str), right: (&str, &str)) -> (String, String) {
    let space = STATES[3];
    let item = short(&format!("{space}:{}|{}", links::stored(left.0), links::stored(right.0)), 24);
    let version = short(&format!("{space}\n{}\n{}", left.1, right.1), 16);
    let signal = Signal { category: space.to_owned(), version, related: Vec::new() };
    (item, fingerprint(left.0, &[space.to_owned()], vec![signal], &[right.0.to_owned()]))
}

/// The front matter of a page as Python parses it. A page without one has an empty one.
pub fn front_of(front: Option<&str>) -> Result<Y, Reason> {
    match front {
        None => Ok(Y::Map(Vec::new())),
        Some(front) if front.trim_matches(['\n', ' ']).is_empty() => Ok(Y::Map(Vec::new())),
        Some(front) => yaml::parse(front).map_err(|_| Reason::PageUnported),
    }
}

/// `_page_signal_version`: the version of a page's own text, which every signal on the page carries.
pub fn page_version(front: &Y, body: &str) -> String {
    short(&format!("{}\n{body}", dump(front)), 16)
}

pub fn version_with(page: &str, more: &str) -> String {
    short(&format!("{page}{more}"), 16)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config() -> Config {
        let text = str::to_owned;
        Config {
            file: String::new(),
            version: 4,
            most_bytes: 100,
            defaults: vec![(text("recap"), text("off"))],
            offer_after: 2,
            review: text("evermatter://review/"),
            memory: text("evermatter://memory/"),
            source: text("evermatter://source/"),
            vault: text("evermatter://vault/"),
            sources: text("Sources/"),
        }
    }

    fn ledger<'a>(config: &'a Config, more: &str) -> Result<Ledger<'a>, Reason> {
        let vocabulary = r#""vocabulary": {"items": {}, "decisions": {}, "notifications": {}}"#;
        Ledger::of(config, format!("{{\"version\": 4, {vocabulary}, {more}}}").as_bytes())
    }

    /// A decision that outlives its version, or a snooze that never ends, hides work.
    #[test]
    fn a_decision_holds_for_its_version_and_until_its_day() {
        let config = config();
        let records = r#""records": {"a:1": {"action": "dismiss"}, "a:2": {"action": "snooze", "until": "2026-03-04"},
            "a:3": {"action": "snooze"}, "a:4": {"action": "later"}, "a:5": {"action": "competing", "why": "both", "updated_at": "x"}}"#;
        let held = ledger(&config, records).unwrap();
        let state = |version: &str, day: i64| held.state("a", version, Day::new(2026, 3, day).unwrap()).map(|(state, by)| (state, by.is_some()));
        assert_eq!(state("1", 1), Ok(("dismissed", true)));
        assert_eq!(state("9", 1), Ok(("open", false)));
        assert_eq!((state("2", 4), state("2", 5)), (Ok(("snoozed", true)), Ok(("open", true))));
        assert_eq!(state("3", 1), Err(Reason::PageUnported));
        assert_eq!((state("4", 1), state("5", 1)), (Ok(("open", false)), Ok(("competing", true))));
    }

    #[test]
    fn a_file_of_another_shape_goes_back() {
        let config = config();
        assert!(ledger(&config, r#""records": {}"#).is_ok());
        assert!(ledger(&config, r#""records": []"#).is_err());
        for bytes in ["", "[]", r#"{"version": 3, "records": {}}"#, r#"{"version": 4, "records": {}}"#] {
            assert!(Ledger::of(&config, bytes.as_bytes()).is_err(), "{bytes}");
        }
    }

    /// The offer is made once, for items and not for records, and a reset counts from its own moment.
    #[test]
    fn an_offer_is_due_after_enough_dismissals() {
        let config = config();
        let row = |key: &str, item: &str, at: &str| {
            format!(r#""{key}": {{"action": "dismiss", "family": "old", "item_id": "{item}", "updated_at": "2026-03-0{at}T00:00:00Z"}}"#)
        };
        let two = format!(r#""records": {{{}, {}}}"#, row("a:1", "a", "1"), row("b:1", "b", "3"));
        let same = format!(r#""records": {{{}, {}}}"#, row("a:1", "a", "1"), row("a:2", "a", "3"));
        let due = |more: &str| ledger(&config, more).unwrap().offer_due("old");
        assert_eq!(due(&two), Ok(true));
        assert_eq!(due(&same), Ok(false));
        assert_eq!(due(&format!(r#"{two}, "dispositions": {{"old": {{"disposition": "normal", "quiet_offered_at": "x"}}}}"#)), Ok(false));
        assert_eq!(due(&format!(r#"{two}, "dispositions": {{"old": {{"disposition": " Quiet"}}}}"#)), Ok(false));
        assert_eq!(due(&format!(r#"{two}, "adaptation_resets": {{"old": "2026-03-02T00:00:00Z"}}"#)), Ok(false));
    }

    #[test]
    fn a_fingerprint_reads_ascii_text() {
        assert_eq!(ascii("a\u{e9} \u{1f41a}").replace('\\', "%"), "a%u00e9 %ud83d%udc1a");
        assert_eq!(ascii("\u{7f}").replace('\\', "%"), "%u007f");
    }
}
