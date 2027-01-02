//! The lines that match the message on the pages that the turn reached, whatever their kind
//! (`matching_lines.compile_block`).

use std::collections::{BTreeSet, HashMap, HashSet};

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::recall::asked::Asked;
use crate::recall::handed::{Listed, Profiled, Reached};
use crate::recall::parts::{rules, Draft, Entry, Part};
use crate::recall::reach::Reach;
use crate::recall::Recall;
use crate::search::words;

use super::positions::{overflow, written};
use super::ranked::{self, fill};
use super::session::{self, standing, Line, Session, Standing};
use super::items;
use super::summary::text;

pub const PART: Entry = Entry::ported(
    "matching_lines",
    &["turn_slice", "task_context", "positions", "standing_rules", "stance", "domain_profiles"],
    admit,
);

/// `read_engine_recall_units._matching_lines`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Matching {
    about: String,
    /// The characters that it may take.
    room: i64,
    /// The lines that one page and one reply serve at most.
    per_page: usize,
    per_reply: usize,
    /// The ranked rows that one recall reads at most.
    rows: usize,
    /// The words and the stems of the message that it searches for at most.
    most_units: usize,
    most_stems: usize,
    session: session::Rules,
}

/// A line by its rank, with the date of its review when that has passed.
type Ranked = (usize, Line, Option<String>);

fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<Matching>(sent)?))
}

impl Part for Matching {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let said = words::units(&recall.language.content(&recall.said())?, true).map_err(|_| Reason::NotPorted)?;
        let Reached { pages, gap } = draft.held()?;
        let gap = gap.clone();
        let Listed(listed) = draft.held()?;
        let Profiled(profiled) = draft.held()?;
        let paths: BTreeSet<&str> = pages
            .iter()
            .chain(listed.iter().map(|(path, _)| path))
            .chain(profiled)
            .map(String::as_str)
            .filter(|path| !path.is_empty())
            .collect();
        if said.is_empty() || paths.is_empty() {
            return Ok(());
        }
        let chosen = self.chosen(recall, &said, &paths, &shown(draft))?;
        if chosen.is_empty() {
            return Ok(());
        }
        let units: Vec<ranked::Asked> = chosen
            .iter()
            .map(|(place, line, review_due)| ranked::Asked { line, place: *place, review_due: review_due.clone() })
            .collect();
        let filled = fill(
            &units,
            self.room,
            |unit| {
                let due = unit.review_due.as_deref();
                let text = written(unit.line, due);
                Ok(vec![((item(unit.line, due), unit.line, text.clone()), text)])
            },
            overflow,
        )?;
        let served = filled.lines.iter().map(|(_, line, text)| (*line, text.clone()));
        let named = filled.references.iter().map(|line| (*line, format!("[{}]", line.reference)));
        for (line, fragment) in served.chain(named) {
            draft.records.push(Record {
                path: line.path.clone(),
                unit: line.reference.clone(),
                revision: line.revision,
                fragment,
                whole: false,
            });
        }
        let references: Vec<J> = filled.references.iter().map(|line| J::str(&line.reference)).collect();
        let mut block = vec![
            ("about", J::str(&self.about)),
            ("state", J::str(if gap.is_some() { "partial" } else { "ready" })),
        ];
        block.extend(gap.map(|gap| ("reason", J::str(gap))));
        block.push(("items", J::Arr(filled.lines.into_iter().map(|(item, ..)| item).collect())));
        if !references.is_empty() {
            block.push(("overflow_refs", J::Arr(references)));
        }
        if filled.omitted > 0 {
            block.push(("omitted", J::Int(filled.omitted)));
        }
        draft.put("matching_lines", J::obj(block))
    }
}

impl Matching {
    /// The best current lines of these pages that the packet does not show yet, best first.
    fn chosen(
        &self,
        recall: &Recall,
        said: &[words::Unit],
        paths: &BTreeSet<&str>,
        shown: &HashSet<&str>,
    ) -> Result<Vec<Ranked>, Reason> {
        let reach = Reach::new(recall.reader, recall.pages, &recall.language, recall.frame.leads.reach(), "", &[]);
        let Some(query) = reach.line_query(said, self.most_units, self.most_stems)? else { return Ok(Vec::new()) };
        let session = Session::new(recall, &self.session)?;
        let rows = session.matched(&query, paths, self.rows)?;
        if rows.len() == self.rows {
            // Python says so in the block where its lines are few.
            return Err(Reason::PageUnported);
        }
        // Each page's own rows by rank, the page of the best row first.
        let mut order: Vec<(&String, usize)> = Vec::new();
        let mut ranks: HashMap<&String, HashMap<&str, usize>> = HashMap::new();
        for (rank, (path, key)) in rows.iter().enumerate() {
            let of_page = ranks.entry(path).or_insert_with(|| {
                order.push((path, rank));
                HashMap::new()
            });
            of_page.entry(key).or_insert(rank);
        }
        let mut chosen: Vec<Ranked> = Vec::new();
        for (path, best) in order {
            if chosen.len() == self.per_reply && chosen.last().is_some_and(|(rank, ..)| *rank < best) {
                // Every row still unread ranks after the last one chosen.
                break;
            }
            let of_page = &ranks[path];
            let mut found: Vec<Ranked> = Vec::new();
            for line in session.admit([path], |_| Ok(true))?.lines {
                let Some(rank) = of_page.get(line.key.as_str()).copied() else { continue };
                if shown.contains(line.reference.as_str()) {
                    continue;
                }
                if let Standing::Current(due) = standing(&line, session.today) {
                    found.push((rank, line, due));
                }
            }
            found.sort_by_key(|(rank, ..)| *rank);
            found.truncate(self.per_page);
            chosen.append(&mut found);
            chosen.sort_by_key(|(rank, ..)| *rank);
            chosen.truncate(self.per_reply);
        }
        Ok(chosen)
    }
}

/// `_shown`: the references of the units whose text another block of the packet holds.
fn shown(draft: &Draft) -> HashSet<&str> {
    let rules = items(draft.get("standing_rules"), "items");
    let profiles = items(draft.get("domain_profiles"), "profiles");
    [items(draft.get("positions"), "items"), items(draft.get("stance"), "items"), rules]
        .into_iter()
        .flatten()
        .chain(rules.iter().filter_map(|rule| rule.get("replaced")))
        .chain(profiles.iter().flat_map(|profile| items(Some(profile), "lines")))
        .map(|line| text(line, "ref"))
        .filter(|reference| !reference.is_empty())
        .collect()
}

fn item(line: &Line, due: Option<&str>) -> J {
    let page = line.reference.split('#').next().unwrap_or_default();
    let mut item = vec![
        ("ref", J::str(&line.reference)),
        ("text", J::str(&line.text)),
        ("title", J::str(&line.title)),
        ("page_ref", J::str(page)),
    ];
    if !line.date.is_empty() {
        item.push(("date", J::str(&line.date)));
    }
    item.extend(due.map(|day| ("review_due", J::str(day))));
    J::obj(item)
}
