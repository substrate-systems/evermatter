//! What the owner decided about the items and their families (`review_state.ReviewStateStore`), as the upkeep list reads
//! it. A file that Python would refuse or bring up to date goes to Python.

use std::collections::BTreeMap;
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::calendar::{self, Day};
use crate::held::Root;
use crate::protocol::Reason;
use crate::read::py_strip;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    file: PathBuf,
    version: i64,
    most_bytes: u64,
    /// The worker's own day, by which a snooze ends.
    today: String,
    /// The disposition of a family that has no record of its own (`DEFAULT_DISPOSITIONS`).
    defaults: BTreeMap<String, String>,
}

pub const NORMAL: &str = "normal";

#[derive(Debug)]
pub struct Decided {
    records: Map<String, Value>,
    /// Each family that is quiet or off.
    dispositions: BTreeMap<String, String>,
    today: Day,
}

impl Decided {
    pub fn read(rules: &Rules) -> Result<Decided, Reason> {
        let today = calendar::iso_date(&rules.today).ok_or(Reason::BadFrame)?;
        let held = bytes(&rules.file, rules.most_bytes)?;
        let mut held = match held {
            Some(held) => admitted(&held, rules.version).ok_or(Reason::NotPorted)?,
            None => Map::new(),
        };
        let mut part = |name: &str| match held.remove(name) {
            Some(Value::Object(part)) => part,
            _ => Map::new(),
        };
        let (records, stored) = (part("records"), part("dispositions"));
        let mut dispositions = rules.defaults.clone();
        dispositions.retain(|family, _| !stored.contains_key(family));
        for (family, record) in stored {
            let said = record.get("disposition").and_then(Value::as_str).unwrap_or_default();
            let said = py_strip(said).to_lowercase();
            if said == "quiet" || said == "off" {
                dispositions.insert(family, said);
            }
        }
        Ok(Decided { records, dispositions, today })
    }

    /// `disposition_for`.
    pub fn disposition(&self, family: &str) -> &str {
        self.dispositions.get(family).map_or(NORMAL, String::as_str)
    }

    /// `effective_state`.
    pub fn state(&self, id: &str, fingerprint: &str) -> Result<&'static str, Reason> {
        let Some(Value::Object(record)) = self.records.get(&format!("{id}:{fingerprint}")) else { return Ok("open") };
        match record.get("action").and_then(Value::as_str) {
            Some("dismiss") => Ok("dismissed"),
            Some("competing") => Ok("competing"),
            Some("snooze") => {
                // Python fails on a snooze that names no day.
                let until = record.get("until").and_then(Value::as_str).and_then(calendar::iso_date);
                Ok(if until.ok_or(Reason::NotPorted)? >= self.today { "snoozed" } else { "open" })
            }
            _ => Ok("open"),
        }
    }
}

/// The file as its private reader opens it: across no link and no mount, a plain file with one name. None where no file is.
fn bytes(file: &Path, most: u64) -> Result<Option<Vec<u8>>, Reason> {
    let failed = |_: io::Error| Reason::NotPorted;
    let (Some(folder), Some(name)) = (file.parent(), file.file_name().and_then(|name| name.to_str())) else {
        return Err(Reason::BadFrame);
    };
    let held = match Root::open(folder).map_err(failed)?.file(name, libc::O_NONBLOCK) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        held => held.map_err(failed)?,
    };
    let meta = held.metadata().map_err(failed)?;
    if !meta.is_file() || meta.nlink() != 1 || meta.len() > most {
        return Err(Reason::NotPorted);
    }
    let mut bytes = Vec::new();
    held.take(most + 1).read_to_end(&mut bytes).map_err(failed)?;
    if bytes.len() as u64 != meta.len() { Err(Reason::NotPorted) } else { Ok(Some(bytes)) }
}

/// The file's object, when `load` takes it as it stands.
fn admitted(bytes: &[u8], version: i64) -> Option<Map<String, Value>> {
    let Value::Object(held) = serde_json::from_slice(bytes).ok()? else { return None };
    let sections = held.get("vocabulary")?.as_object()?;
    let whole = ["items", "decisions", "notifications"].iter().all(|name| sections.get(*name).is_some_and(Value::is_object))
        && sections.get("recoveries").is_none_or(Value::is_object);
    (held.get("version")?.as_i64()? == version && held.get("records")?.is_object() && whole).then_some(held)
}

#[cfg(test)]
mod tests {
    use super::*;

    const WHOLE: &str = r#""vocabulary":{"items":{},"decisions":{},"notifications":{}}"#;

    #[test]
    fn a_file_that_python_refuses_or_moves_to_a_new_version_is_not_read() {
        let read = |text: String| admitted(text.as_bytes(), 4).is_some();
        assert!(read(format!(r#"{{"version":4,"records":{{}},{WHOLE}}}"#)));
        assert!(!read(format!(r#"{{"version":3,"records":{{}},{WHOLE}}}"#)));
        assert!(!read(format!(r#"{{"version":4,"records":[],{WHOLE}}}"#)));
        assert!(!read(r#"{"version":4,"records":{}}"#.to_owned()));
        assert!(!read(r#"{"version":4,"records":{},"vocabulary":{"items":{},"decisions":[],"notifications":{}}}"#.to_owned()));
        assert!(!read("[]".to_owned()) && !read("{".to_owned()));
    }

    #[test]
    fn a_snooze_lasts_through_its_day() {
        let record = |record: &str| Decided {
            records: [("a:f".to_owned(), serde_json::from_str(record).unwrap())].into_iter().collect(),
            dispositions: BTreeMap::new(),
            today: calendar::iso_date("2026-06-02").unwrap(),
        };
        let state = |text: &str| record(text).state("a", "f");
        assert_eq!(state(r#"{"action":"snooze","until":"2026-06-02"}"#), Ok("snoozed"));
        assert_eq!(state(r#"{"action":"snooze","until":"2026-06-01"}"#), Ok("open"));
        assert_eq!(state(r#"{"action":"snooze","until":"soon"}"#), Err(Reason::NotPorted));
        assert_eq!(state(r#"{"action":"snooze"}"#), Err(Reason::NotPorted));
        assert_eq!(state(r#"{"action":"competing"}"#), Ok("competing"));
        assert_eq!(state(r#"{"action":"reopen"}"#), Ok("open"));
        assert_eq!(state("[]"), Ok("open"));
        assert_eq!(record(r#"{"action":"dismiss"}"#).state("a", "g"), Ok("open"));
    }
}
