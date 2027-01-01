//! The stance: what the owner says of themselves that holds for every conversation (`stance.compile_block`).

use std::collections::BTreeSet;

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::recall::asked::Asked;
use crate::recall::handed::HeldStance;
use crate::recall::map::length;
use crate::recall::parts::{rules, Draft, Entry, Part};
use crate::recall::Recall;

use super::session::{self, digest, item, Line, Session};

pub const PART: Entry = Entry::ported("stance", &[], admit);

/// `read_engine_recall_units._stance`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Stance {
    enabled: bool,
    /// The characters that it may take (`budgets.stance_max_chars`).
    room: i64,
    /// What the block says when a later change may not show (`session_units.UNCHECKED_LINES`).
    unchecked: String,
    session: session::Rules,
}

fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<Stance>(sent)?))
}

impl Part for Stance {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        if !self.enabled {
            draft.hold(HeldStance(None));
            return Ok(());
        }
        let session = Session::new(recall, &self.session)?;
        let admitted = session.admit_standing(&marked(recall)?, |page| {
            Ok(page.is_true("stance") || self.session.global_profile(page)?)
        })?;
        let unproven = admitted.unproven;
        let served = session::serve(admitted.lines, session.today, self.room, |line, due| length(&written(line, due)));
        let items: Vec<J> = served.lines.iter().map(|(line, due)| item(line, due.as_deref())).collect();
        let state = if items.is_empty() { "empty" } else { "ready" };
        let block = |state: &str, generation: &str, items: &[J]| {
            J::obj([
                ("state", J::str(state)),
                ("generation", J::str(generation)),
                ("items", J::Arr(items.to_vec())),
                ("omitted", J::Int(served.omitted)),
                ("expired", J::Int(served.expired)),
            ])
        };
        let generation = digest(&block(state, "", &items))?;
        draft.hold(HeldStance((!items.is_empty()).then(|| generation.clone())));
        // A caller that holds exactly these lines gets none of them again.
        if !items.is_empty() && recall.asked.token.stance.as_ref() == Some(&generation) {
            return draft.put("stance", block("unchanged", &generation, &[]));
        }
        for (line, due) in &served.lines {
            draft.records.push(Record {
                path: line.path.clone(),
                unit: line.reference.clone(),
                revision: line.revision,
                fragment: written(line, due.as_deref()),
                whole: false,
            });
        }
        let mut block = block(state, &generation, &items);
        if let (J::Obj(fields), true) = (&mut block, unproven && !items.is_empty()) {
            fields.push(("unchecked".to_owned(), J::str(&self.unchecked)));
        }
        draft.put("stance", block)
    }
}

/// `stance.item_line`.
fn written(line: &Line, due: Option<&str>) -> String {
    let due = due.map(|day| format!(" (review due {day})")).unwrap_or_default();
    format!("- stance: {}{due} [{}]", line.text, line.reference)
}

/// The pages that the catalogue marks: those that say so, and a profile, which counts when it names no subject.
fn marked(recall: &Recall) -> Result<BTreeSet<String>, Reason> {
    let lost = |_: rusqlite::Error| Reason::StoreError;
    let mut statement = recall
        .catalogue
        .prepare_cached("SELECT path FROM entries WHERE (stance = 1 OR profile = 1) AND path != ''")
        .map_err(lost)?;
    let paths = statement.query_map([], |row| row.get(0)).map_err(lost)?;
    paths.collect::<Result<_, _>>().map_err(lost)
}
