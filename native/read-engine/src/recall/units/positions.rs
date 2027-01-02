//! The person's own recorded positions on the pages that the task context serves (`positions.compile_block`).

use std::collections::BTreeSet;

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::recall::asked::Asked;
use crate::recall::handed::Reached;
use crate::recall::parts::{rules, Draft, Entry, Part};
use crate::recall::Recall;

use super::ranked::{self, fill, ranked};
use super::session::{self, standing, Line, Marked, Session, Standing};

pub const PART: Entry = Entry::ported("positions", &["task_context"], admit);

/// `read_engine_recall_units._positions`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Positions {
    about: String,
    /// The characters that it may take (`budgets.positions_max_chars`).
    room: i64,
    position: Marked,
    session: session::Rules,
}

fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<Positions>(sent)?))
}

impl Part for Positions {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        if self.room == 0 {
            return draft.put("positions", empty("empty", Some("disabled")));
        }
        let Reached { pages, gap } = draft.held()?;
        let gap = gap.clone();
        let gap = gap.as_deref();
        if pages.is_empty() {
            // Nothing was looked at when the search for pages did not finish.
            return draft.put("positions", empty(if gap.is_some() { "unavailable" } else { "empty" }, gap));
        }
        if self.position.is_empty() {
            return draft.put("positions", empty("empty", None));
        }
        let session = Session::new(recall, &self.session)?;
        let page_dates = session.holding(&self.position, &pages.iter().map(String::as_str).collect::<BTreeSet<_>>())?;
        let admitted = session.admit(page_dates.keys(), |page| Ok(!self.session.framed_elsewhere(page)?))?;
        let mut units = Vec::new();
        for (place, line) in admitted.lines.iter().enumerate().filter(|(_, line)| self.position.holds(line)) {
            if let Standing::Current(review_due) = standing(line, session.today) {
                units.push(ranked::Asked { line, place, review_due });
            }
        }
        let said = recall.language.content_stems(&recall.said())?;
        ranked(&mut units, &said, &page_dates, true, &recall.language)?;
        let filled = fill(
            &units,
            self.room,
            |unit| {
                let text = written(unit.line, unit.review_due.as_deref());
                Ok(vec![((item(unit.line, unit.review_due.as_deref()), unit.line, text.clone()), text)])
            },
            overflow,
        )?;
        let shown = filled.lines.iter().map(|(_, line, text)| (*line, text.clone()));
        let named = filled.references.iter().map(|line| (*line, format!("[{}]", line.reference)));
        for (line, fragment) in shown.chain(named) {
            draft.records.push(Record {
                path: line.path.clone(),
                unit: line.reference.clone(),
                revision: line.revision,
                fragment,
                whole: false,
            });
        }
        let served = !filled.lines.is_empty() || !filled.references.is_empty() || filled.omitted > 0;
        let references = filled.references.iter().map(|line| J::str(&line.reference)).collect();
        let items = filled.lines.into_iter().map(|(item, ..)| item).collect();
        let mut block = Vec::new();
        if served {
            // The framing comes first: an item is read in the light of it.
            block.push(("about", J::str(&self.about)));
        }
        let state = if gap.is_some() { "partial" } else if served { "ready" } else { "empty" };
        block.extend([
            ("state", J::str(state)),
            ("items", J::Arr(items)),
            ("overflow_refs", J::Arr(references)),
            ("omitted", J::Int(filled.omitted)),
        ]);
        block.extend(gap.map(|gap| ("reason", J::str(gap))));
        draft.put("positions", J::obj(block))
    }
}

fn empty(state: &str, reason: Option<&str>) -> J {
    let mut block = vec![
        ("state", J::str(state)),
        ("items", J::Arr(Vec::new())),
        ("overflow_refs", J::Arr(Vec::new())),
        ("omitted", J::Int(0)),
    ];
    block.extend(reason.map(|reason| ("reason", J::str(reason))));
    J::obj(block)
}

fn item(line: &Line, due: Option<&str>) -> J {
    let mut item =
        vec![("ref", J::str(&line.reference)), ("text", J::str(&line.text)), ("title", J::str(&line.title))];
    if !line.date.is_empty() {
        item.push(("date", J::str(&line.date)));
    }
    item.extend(due.map(|day| ("review_due", J::str(day))));
    J::obj(item)
}

/// `positions.item_line`.
pub(super) fn written(line: &Line, due: Option<&str>) -> String {
    let dated = if line.date.is_empty() { String::new() } else { format!("{}, ", line.date) };
    let due = due.map(|day| format!(" (review due {day})")).unwrap_or_default();
    format!("- position ({dated}{}): {}{due} [{}]", line.title, line.text, line.reference)
}

/// `positions.overflow_line`.
pub(super) fn overflow(references: &[&str]) -> String {
    let named: Vec<String> = references.iter().map(|reference| format!("[{reference}]")).collect();
    format!("- positions not shown, read by ref: {}", named.join(", "))
}
