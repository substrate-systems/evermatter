//! The newest rows of the Records collections that a turn reaches (`records_digest.py`), and the collections that its
//! leads link.

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record};

use super::super::asked::Asked;
use super::super::handed::{Cuts, Linked, Unread};
use super::super::parts::{rules, Draft, Part};
use super::super::Recall;
use super::agenda::day::Zone;

mod block;
mod call;
mod links;
pub mod reach;
pub mod read;

use block::{Calls, Item, Maker, Most, Texts, What, KEY};
use call::Template;
use reach::{reached, Reach};
use read::Limits;

/// The visits that the blocks before this one spent of the one allowance that Python's recall has for its reads.
pub struct Visits(pub i64);

/// The links of the leads, or none where the vault turns the block off.
struct Links(Option<links::Rules>);

pub fn admit_links(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Links(rules(sent)?)))
}

impl Part for Links {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let abstained = draft.get("abstained") == Some(&J::Bool(true));
        let collections = match &self.0 {
            Some(rules) if !abstained => links::linked(recall, draft, rules)?,
            _ => Vec::new(),
        };
        let strongly = reached(draft, &collections)?.iter().any(Reach::strong);
        draft.hold(Linked { collections, strongly });
        Ok(())
    }
}

/// `read_engine_recall_day._records`: the Unix time of the recall, and the rules.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Sent {
    now: i64,
    /// None when the vault turns the block off.
    rules: Option<Rules>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    limits: Limits,
    most: Most,
    texts: Texts,
    /// The calls of the caller's surface that read a collection, as `{"tool", "args"}` with places to fill.
    plain: String,
    query: String,
    /// Whether the SQL of a saved view runs. Python then names such views beside the rows.
    sql: bool,
    units: BTreeMap<String, String>,
    zone: Zone,
}

struct Records {
    now: i64,
    rules: Option<(Rules, Calls)>,
}

pub fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    let Sent { now, rules } = rules(sent)?;
    let called = |rules: Rules| {
        let calls = Calls { plain: Template::new(&rules.plain)?, query: Template::new(&rules.query)? };
        Ok::<_, Reason>((rules, calls))
    };
    Ok(Box::new(Records { now, rules: rules.map(called).transpose()? }))
}

impl Part for Records {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        draft.hold(Cuts(Vec::new()));
        draft.hold(Unread(self.rules.is_none()));
        let Some((rules, calls)) = &self.rules else { return Ok(()) };
        let reached = reached(draft, &draft.held::<Linked>()?.collections)?;
        if reached.is_empty() {
            return Ok(());
        }
        let first = reached.iter().take_while(|reach| reach.strong()).take(rules.most.collections).count();
        let served = read::above(draft.get("subject_records"))?;
        let spent = draft.held::<Visits>().map_or(0, |visits| visits.0);
        let (reads, records) =
            read::read(recall.reader, &rules.limits, &reached[..first], &served, rules.sql, spent)?;
        let mut reads = reads.into_iter();
        let mut items = Vec::with_capacity(reached.len());
        for (at, reach) in reached.into_iter().enumerate() {
            let what = match (at < first).then(|| reads.next().flatten()) {
                Some(Some(read)) => What::Read(read),
                // Python leaves a collection of another kind out.
                Some(None) => continue,
                None if reach.strong() => What::Omitted,
                None => What::Weak,
            };
            items.push(Item { reach, what });
        }
        if items.is_empty() {
            return Ok(());
        }
        draft.hold(Unread(items.iter().any(Item::unavailable)));
        let Rules { most, texts, units, zone, .. } = rules;
        let maker = Maker { most, texts, calls, units, zone, now: self.now };
        let fitted = maker.fit(&items, draft.limit - draft.used)?;
        draft.records.extend(records);
        // The entry of a collection that only a link reaches names it by its path, whether or not its rows were read.
        for path in items.iter().filter_map(|item| item.reach.path.as_ref()) {
            if !draft.records.iter().any(|record| record.path == *path) {
                let (path, unit, revision) = (path.clone(), path.clone(), recall.revision(path)?);
                draft.records.push(Record { path, unit, revision, fragment: String::new(), whole: false });
            }
        }
        draft.hold(Cuts(fitted.cuts));
        if let Some((block, charge)) = fitted.block {
            draft.used += charge;
            return draft.put(KEY, block);
        }
        // The reply's own gaps say that the rows were left out. No row at all would read as none held.
        let gap = J::obj([("role", J::str(KEY)), ("reason", J::str("budget"))]);
        match draft.get_mut("missing") {
            Some(J::Arr(gaps)) if gaps.contains(&gap) => Ok(()),
            Some(J::Arr(gaps)) => {
                gaps.push(gap);
                Ok(())
            }
            _ => draft.put("missing", J::Arr(vec![gap])),
        }
    }
}
