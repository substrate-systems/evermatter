//! The rules in force that the pages of the turn slice record (`standing_rules.compile_block`).

use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::recall::asked::Asked;
use crate::recall::handed::Listed;
use crate::recall::parts::{rules, Draft, Entry, Part};
use crate::recall::Recall;

use super::ranked::{self, fill, ranked};
use super::session::{self, standing, Admitted, Line, Marked, Session, Standing};

pub const PART: Entry = Entry::ported("standing_rules", &["turn_slice"], admit);

/// `read_engine_recall_units._standing_rules`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    /// None for a recall without a turn, which no rule can bind yet.
    about: Option<String>,
    /// The characters that it may take (`budgets.standing_rules_max_chars`).
    room: i64,
    standing: Marked,
    /// A unit that is a position too is served by that block.
    position: Marked,
    /// How the block says whether a later unit was looked for, by whether it was.
    checked: String,
    unchecked: String,
    session: session::Rules,
}

fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<Rules>(sent)?))
}

/// A served rule: its item, and its records.
struct Rule<'l> {
    item: Vec<(String, J)>,
    units: Vec<(&'l Line, String)>,
}

impl Part for Rules {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        if self.room == 0 {
            return draft.put("standing_rules", self.block("unavailable", Some("disabled"), &self.unchecked, Vec::new(), &[], 0));
        }
        // A slice without room for a line has pages that it does not list, whose rules nobody looked for.
        let listed = draft.get("turn_slice").and_then(|slice| slice.get("state"));
        let (state, reason) = match listed {
            Some(J::Str(state)) if state == "ready" => ("ready", None),
            Some(J::Str(state)) if state == "empty" => ("empty", None),
            _ => ("unavailable", Some("slice_unavailable")),
        };
        if state != "ready" {
            return draft.put("standing_rules", self.block(state, reason, &self.unchecked, Vec::new(), &[], 0));
        }
        let mut leads: BTreeMap<&str, &str> = BTreeMap::new();
        let Listed(read) = draft.held()?;
        for (path, reference) in read.iter().filter(|(path, _)| !path.is_empty()) {
            leads.entry(path).or_insert(reference);
        }
        if leads.is_empty() || self.standing.is_empty() {
            return draft.put("standing_rules", self.block("empty", None, &self.unchecked, Vec::new(), &[], 0));
        }
        let session = Session::new(recall, &self.session)?;
        let page_dates = session.holding(&self.standing, &leads.keys().copied().collect::<BTreeSet<_>>())?;
        let Admitted { lines, pairs, .. } =
            session.admit(page_dates.keys(), |page| Ok(!self.session.framed_elsewhere(page)?))?;
        let asked = |line: &Line| self.standing.holds(line) && !self.position.holds(line);
        let mut units: Vec<ranked::Asked> = Vec::new();
        for (place, line) in lines.iter().enumerate().filter(|(_, line)| asked(line)) {
            if let Standing::Current(review_due) = standing(line, session.today) {
                units.push(ranked::Asked { line, place, review_due });
            }
        }
        // What a rule replaced may be of any category. An earlier rule comes before the others.
        let mut earlier: HashMap<&str, Vec<&Line>> = HashMap::new();
        for wanted in [true, false] {
            for (from, to) in pairs.iter().filter(|(_, to)| asked(&lines[*to]) == wanted) {
                earlier.entry(&lines[*from].reference).or_default().push(&lines[*to]);
            }
        }
        let said = recall.language.content_stems(&recall.said())?;
        ranked(&mut units, &said, &page_dates, false, &recall.language)?;
        let filled = fill(&units, self.room, |unit| {
            let line = unit.line;
            // The rule's own sentence: its tags and its context are served with it and are not what it says.
            let shares = !recall.language.content_stems(&line.sentence)?.is_disjoint(&said);
            let page = leads.get(line.path.as_str()).copied().unwrap_or_default();
            let mut item = vec![("text", J::str(&line.text))];
            if !line.date.is_empty() {
                item.push(("date", J::str(&line.date)));
            }
            item.extend([
                ("ref", J::str(&line.reference)),
                ("title", J::str(&line.title)),
                ("page_ref", J::str(page)),
                ("shares_turn_terms", J::Bool(shares)),
            ]);
            let item: Vec<(String, J)> = item.into_iter().map(|(name, value)| (name.to_owned(), value)).collect();
            let with = |replaced: J| item.iter().cloned().chain([("replaced".to_owned(), replaced)]).collect();
            let bare = written(line);
            let mut found = Vec::new();
            if let Some((first, others)) = earlier.get(line.reference.as_str()).and_then(|earlier| earlier.split_first()) {
                let text = replaced(first, others.len());
                let mut was = vec![("text", J::str(&first.text))];
                if !first.date.is_empty() {
                    was.push(("date", J::str(&first.date)));
                }
                was.push(("ref", J::str(&first.reference)));
                if !others.is_empty() {
                    was.push(("more", J::Int(others.len() as i64)));
                }
                let whole = format!("{bare}\n{text}");
                let was = was.into_iter().map(|(name, value)| (name.to_owned(), value)).collect();
                found.push((Rule { item: with(J::Obj(was)), units: vec![(line, bare.clone()), (*first, text)] }, whole));
            }
            found.push((Rule { item: with(J::Null), units: vec![(line, bare.clone())] }, bare));
            Ok(found)
        }, overflow)?;
        let shown = filled.lines.iter().flat_map(|rule| rule.units.iter().map(|(line, text)| (*line, text.clone())));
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
        let items = filled.lines.into_iter().map(|rule| J::Obj(rule.item)).collect();
        let state = if served { "ready" } else { "empty" };
        draft.put("standing_rules", self.block(state, None, &self.checked, items, &filled.references, filled.omitted))
    }
}

impl Rules {
    fn block(
        &self,
        state: &str,
        reason: Option<&str>,
        supersession: &str,
        items: Vec<J>,
        references: &[&Line],
        omitted: i64,
    ) -> J {
        let about = self.about.as_ref().map(|about| ("about", J::str(about)));
        let mut block: Vec<(&str, J)> = about.into_iter().collect();
        block.extend([("state", J::str(state)), ("supersession", J::str(supersession))]);
        block.extend(reason.map(|reason| ("reason", J::str(reason))));
        let references = references.iter().map(|line| J::str(&line.reference)).collect();
        block.extend([("items", J::Arr(items)), ("overflow_refs", J::Arr(references)), ("omitted", J::Int(omitted))]);
        J::obj(block)
    }
}

/// `standing_rules.item_line`, without what the rule replaced.
fn written(line: &Line) -> String {
    let dated = if line.date.is_empty() { String::new() } else { format!("{}, ", line.date) };
    format!("- rule ({dated}{}): {} [{}]", line.title, line.text, line.reference)
}

/// The second line of a rule that replaced another.
fn replaced(line: &Line, others: usize) -> String {
    let was = if line.date.is_empty() { String::new() } else { format!(" ({})", line.date) };
    let more = if others == 0 { String::new() } else { format!(" (+{others} more)") };
    format!("  replaced{was}: {} [{}]{more}", line.text, line.reference)
}

/// `standing_rules.overflow_line`.
fn overflow(references: &[&str]) -> String {
    let named: Vec<String> = references.iter().map(|reference| format!("[{reference}]")).collect();
    format!("- rules not shown, read by ref: {}", named.join(", "))
}
