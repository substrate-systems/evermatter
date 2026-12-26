//! What an earlier pass found (`due_state.load`): the worker's file beside the store. An audit never writes it.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;

use serde::de::IgnoredAny;
use serde::Deserialize;
use serde_json::Value;

use crate::held;
use crate::links;
use crate::protocol::Reason;
use crate::sha256;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The projection, and the file of the one family that it keeps apart.
    main: String,
    side: String,
    /// The name of that family.
    family: String,
    version: i64,
    /// The process that made this state holds a projection that the file does not hold yet.
    is_behind: bool,
    /// The kind of an entry that stands for many pages, and the rule that finds those of today.
    kind: String,
    rule: String,
}

#[derive(Deserialize)]
struct Projection {
    version: i64,
    categories: Categories,
    side_files: Option<Vec<String>>,
    backfill_cursors: Option<Value>,
}

#[derive(Deserialize)]
struct Categories {
    unreflected_observations: Option<BTreeMap<String, Value>>,
}

#[derive(Deserialize)]
struct Side {
    version: i64,
    #[serde(rename = "entries")]
    _entries: HashMap<String, IgnoredAny>,
}

/// An entry that stands for the older pages of one collection.
#[derive(Debug)]
pub struct Group {
    /// The signal of the claims that found it. None for a group of another rule, which carries nothing on.
    pub signal: Option<String>,
    /// Its pages, with the reference of each.
    pub pages: Vec<(String, String)>,
}

#[derive(Debug, Default)]
pub struct Tracked {
    /// The references of the pages that have an entry, as stored.
    pub pages: HashSet<String>,
    /// By the path of the collection.
    pub groups: HashMap<String, Group>,
    /// Where the look back of each collection goes on, by its id and the signal of its claims.
    pub cursors: HashMap<String, String>,
    /// The digests of the two files.
    read: [Option<String>; 2],
}

/// `str(value or "")` of a value that Python wrote as a text.
fn text<'v>(entry: &'v Value, name: &str) -> Result<&'v str, Reason> {
    match entry.get(name) {
        None | Some(Value::Null) => Ok(""),
        Some(Value::String(text)) => Ok(text),
        Some(_) => Err(Reason::DueStateBehind),
    }
}

impl Rules {
    fn bytes(&self) -> Result<[Option<Vec<u8>>; 2], Reason> {
        let read = |path: &str| {
            let path = Path::new(path);
            match held::plain(path) {
                // A link or a pipe is no file here, and is one to Python.
                Ok(None) if path.symlink_metadata().is_ok() => Err(Reason::DueStateBehind),
                Ok(bytes) => Ok(bytes),
                Err(_) => Err(Reason::DueStateBehind),
            }
        };
        Ok([read(&self.main)?, read(&self.side)?])
    }

    /// The projection as the file holds it, empty where there is none. Python makes a new one where it cannot read it,
    /// so any fault leaves the call to Python.
    pub fn read(&self) -> Result<Tracked, Reason> {
        if self.is_behind {
            return Err(Reason::DueStateBehind);
        }
        let bytes = self.bytes()?;
        let mut tracked = Tracked { read: digests(&bytes), ..Tracked::default() };
        let [Some(main), side] = bytes else { return Ok(tracked) };
        let found: Projection = parsed(&main)?;
        if found.version != self.version {
            return Err(Reason::DueStateBehind);
        }
        if found.side_files.iter().flatten().any(|family| *family == self.family) {
            let side: Side = parsed(&side.ok_or(Reason::DueStateBehind)?)?;
            if side.version != self.version {
                return Err(Reason::DueStateBehind);
            }
        }
        for bucket in found.categories.unreflected_observations.iter().flat_map(BTreeMap::values) {
            for rows in ["open", "pending"].iter().filter_map(|part| bucket.get(part)) {
                let rows = rows.as_array().ok_or(Reason::DueStateBehind)?;
                for component in rows.iter().filter_map(|row| row.get("component")).filter(|found| found.is_object()) {
                    self.add(&mut tracked, component)?;
                }
            }
        }
        if let Some(Value::Object(cursors)) = found.backfill_cursors {
            let text = |(key, at): (String, Value)| if let Value::String(at) = at { Some((key, at)) } else { None };
            tracked.cursors = cursors.into_iter().filter_map(text).collect();
        }
        Ok(tracked)
    }

    fn add(&self, tracked: &mut Tracked, component: &Value) -> Result<(), Reason> {
        tracked.pages.insert(links::stored(text(component, "observation_ref")?));
        if text(component, "kind")? != self.kind {
            return Ok(());
        }
        let mut pages = Vec::new();
        let signal = (text(component, "rule")? == self.rule).then(|| text(component, "claims_signal")).transpose()?;
        if signal.is_some() {
            let rows = component.get("pages").and_then(Value::as_array).ok_or(Reason::DueStateBehind)?;
            for row in rows {
                match (row.get("path"), row.get("ref")) {
                    (Some(Value::String(path)), Some(Value::String(reference))) => {
                        pages.push((path.clone(), reference.clone()));
                    }
                    _ => return Err(Reason::DueStateBehind),
                }
            }
        }
        let group = Group { signal: signal.map(str::to_owned), pages };
        // The later of two is the one that Python takes, and only the file knows their order.
        match tracked.groups.insert(text(component, "collection")?.to_owned(), group) {
            None => Ok(()),
            Some(_) => Err(Reason::DueStateBehind),
        }
    }

    /// The files still hold what was read.
    pub fn stands(&self, tracked: &Tracked) -> Result<(), Reason> {
        if digests(&self.bytes()?) == tracked.read { Ok(()) } else { Err(Reason::DueStateBehind) }
    }
}

fn digests(bytes: &[Option<Vec<u8>>; 2]) -> [Option<String>; 2] {
    [&bytes[0], &bytes[1]].map(|bytes| bytes.as_ref().map(|bytes| sha256::hex_digest(bytes)))
}

/// JSON in UTF-8. What this parser refuses, Python may still take.
fn parsed<T: for<'v> Deserialize<'v>>(bytes: &[u8]) -> Result<T, Reason> {
    let text = std::str::from_utf8(bytes).map_err(|_| Reason::DueStateBehind)?;
    serde_json::from_str(text).map_err(|_| Reason::DueStateBehind)
}
