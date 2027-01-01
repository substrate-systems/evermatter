//! The owner's agenda: what their plans and Records hold for today, the days ahead and the days past (`agenda.py`).

use std::sync::Arc;

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record};

use super::super::asked::Asked;
use super::super::handed::AgendaLine;
use super::super::parts::{rules, Draft, Part};
use super::super::Recall;

mod block;
pub mod day;
mod read;
pub mod rows;

pub use read::{manifest, text};

use block::{counts_line, fitted, size, Texts, KEY};
use day::{Today, Zone};
use rows::{Kept, Values};

/// What the agenda is made with, as Python's constants, settings and registries hold it.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    pub zone: Zone,
    /// How many days after today `next_days` covers.
    pub horizon: i64,
    /// The block takes at most one part in this many of the requested characters, counted up to `most`. A packet
    /// compiled at `ceiling` counts `lists` characters instead (`agenda._cap`).
    pub share: i64,
    pub ceiling: i64,
    pub lists: i64,
    pub most: i64,
    pub kept: Kept,
    pub values: Values,
    pub texts: Texts,
    /// The Planning fields that name a row and that start its window.
    pub title_field: String,
    pub window_start: String,
}

/// `read_engine_recall_day.agenda`: the instant of the recall, in seconds of the Unix clock, and the rules.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Sent {
    now: i64,
    /// None when the vault's Planning vocabulary cannot be read.
    rules: Option<Rules>,
}

struct Agenda {
    day: Today,
    rules: Arc<Rules>,
}

/// The block between the time when it holds back its room and the time when it is added, with the collections that it
/// can name or count a row of and the rows that it can show.
struct Prepared(J, Vec<(String, String, i64)>);

pub fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    let Sent { now, rules } = rules(sent)?;
    let rules = rules.ok_or(Reason::RegistrySkew)?;
    Ok(Box::new(Agenda { day: Today::at(now, rules.zone.clone(), rules.horizon)?, rules: Arc::new(rules) }))
}

/// The engine serves the owner without a boundary and refuses a vault with a policy or a tombstone, so no collection
/// is withheld (`agenda.withheld` and `uniform_release`).
impl Part for Agenda {
    fn reserve(&self, recall: &Recall, draft: &mut Draft) -> Result<i64, Reason> {
        let reading = read::read(recall.reader, &self.rules, &self.day)?;
        let chars = if draft.limit < self.rules.ceiling { draft.limit } else { self.rules.lists };
        let block = fitted(&reading, &self.rules.texts, chars.min(self.rules.most) / self.rules.share)?;
        let reserve = size(&block);
        draft.hold(Prepared(block, reading.from));
        Ok(reserve)
    }

    fn attach(&self, _: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let Prepared(block, from) = draft.held()?;
        let (block, from) = (block.clone(), from.clone());
        // The door decides the release of a reply by the paths that it names.
        draft.records.extend(from.into_iter().map(|(path, unit, revision)| {
            Record { path, unit, revision, fragment: String::new(), whole: false }
        }));
        draft.hold(AgendaLine(counts_line(&block, self.rules.horizon)));
        draft.used += size(&block);
        draft.put(KEY, block)
    }
}

#[cfg(test)]
mod tests;
