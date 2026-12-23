//! The turn slice: what the turn reached, beside the map (`context_views._turn_slice`).

use std::collections::HashSet;
use std::sync::Arc;

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;
use crate::sha256;

use super::asked::Asked;
use super::catalogue::{Row, World, ANCHOR, COLLECTION};
use super::map::{length, Reserve, Spelling as Lines, State};
use super::parts::{Draft, Entry, Part};
use super::pyjson;
use super::resolve::Evidence;
use super::Recall;

pub const PART: Entry = Entry::ported("turn_slice", &["map"], admit);

struct Reached;

fn admit(asked: &Asked, _: Option<&serde_json::Value>) -> Result<Box<dyn Part>, Reason> {
    // Its excerpts and references reach pages too.
    asked.refuse(&["conversation"])?;
    Ok(Box::new(Reached))
}

impl Part for Reached {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let Reserve(reserve) = *draft.held()?;
        let lines = &recall.frame.map;
        let slice = slice(&recall.world, &recall.frame.slice, lines, reserve, || recall.leads(), |row| recall.state(row))?;
        for line in &slice.lines {
            recall.serves(draft, &line.row, line.state.as_ref(), line.text(lines))?;
        }
        draft.used += slice.chars;
        draft.put("turn_slice", J::Obj(slice.block))
    }
}

/// `read_engine_recall_state._slice`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Spelling {
    /// The part of the packet that the slice and the task context may take together.
    pub share: f64,
    description: String,
    /// The description of a slice that the turn reached nothing for.
    empty: String,
}

/// How the turn reached a page, in the order that the slice serves (`context_views.MATCHES`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Match {
    Resolved,
    Ambiguous,
    Partial,
    Named,
    Related,
}

impl Match {
    fn name(self) -> &'static str {
        match self {
            Match::Resolved => "resolved",
            Match::Ambiguous => "ambiguous",
            Match::Partial => "partial",
            Match::Named => "named",
            Match::Related => "related",
        }
    }
}

/// `context_views.Lead`.
#[derive(Clone, Debug, PartialEq)]
pub struct Lead {
    /// The anchor's or the page's reference, or its path without one.
    pub reference: String,
    pub matched: Match,
    pub evidence: Evidence,
}

/// What the turn reached, and the state of the lanes that say so.
#[derive(Debug, Default)]
pub struct Leads {
    pub leads: Vec<Lead>,
    /// `lexical_evidence` and `semantic_evidence` of the generation, where they say anything.
    pub evidence: Vec<(&'static str, String)>,
}

impl Leads {
    /// Add a lead, unless its reference already leads.
    pub fn add(&mut self, reference: &str, matched: Match, evidence: Evidence) {
        if !reference.is_empty() && self.leads.iter().all(|lead| lead.reference != reference) {
            self.leads.push(Lead { reference: reference.to_owned(), matched, evidence });
        }
    }
}

struct Line {
    row: Arc<Row>,
    matched: Match,
    evidence: Vec<&'static str>,
    state: Option<State>,
}

/// The slice block, the lines that it serves, and the characters that they take.
struct Slice {
    block: Vec<(String, J)>,
    lines: Vec<Line>,
    chars: i64,
}

/// `leads` is read only when a line can fit.
fn slice(
    world: &World,
    spelling: &Spelling,
    lines: &Lines,
    reserve: i64,
    leads: impl FnOnce() -> Result<Leads, Reason>,
    mut state: impl FnMut(&Row) -> Result<Option<State>, Reason>,
) -> Result<Slice, Reason> {
    let Leads { mut leads, evidence } = if reserve > 0 { leads()? } else { Leads::default() };
    leads.sort_by_key(|lead| lead.matched);
    let mut seen = HashSet::new();
    let rows: Vec<(Arc<Row>, &Lead)> = leads
        .iter()
        .filter_map(|lead| Some((world.named.get(&lead.reference)?.clone(), lead)))
        .filter(|(row, _)| seen.insert(row.id.clone()))
        .collect();
    let available = reserve - 1 - length(&spelling.description);
    let footer = length(&hidden(rows.len())) + 1;
    let mut chosen: Vec<Line> = Vec::new();
    let mut used = 0;
    for (at, (row, lead)) in rows.iter().enumerate() {
        let remaining = available - used - if at + 1 == rows.len() { 0 } else { footer };
        let mut line = Line {
            row: row.clone(),
            matched: lead.matched,
            evidence: lead.evidence.names().collect(),
            state: None,
        };
        if length(&line.text(lines)) + 1 > remaining {
            break;
        }
        if row.kind == ANCHOR || row.kind == COLLECTION {
            line.state = state(row)?;
        }
        let size = length(&line.text(lines)) + 1;
        if size > remaining {
            break;
        }
        used += size;
        chosen.push(line);
    }
    let overflow = rows.len() - chosen.len();
    let mut name = match (reserve > 0, rows.is_empty(), chosen.is_empty()) {
        (true, true, _) => "empty",
        (true, false, false) => "ready",
        _ => "skipped",
    };
    let mut description = None;
    let mut chars = 0;
    if name == "ready" {
        description = Some(&spelling.description);
        chars = length(&spelling.description) + 1 + used;
    } else if name == "empty" {
        if length(&spelling.empty) < reserve {
            description = Some(&spelling.empty);
            chars = length(&spelling.empty) + 1;
        } else {
            name = "skipped";
        }
    }
    let mut block = vec![("state".to_owned(), J::str(name))];
    if let Some(description) = description {
        block.push(("description".to_owned(), J::str(description)));
    }
    if name == "ready" && overflow > 0 {
        block.push(("overflow".to_owned(), J::Int(overflow as i64)));
        chars += length(&hidden(overflow)) + 1;
    }
    for (lane, said) in &evidence {
        block.push(((*lane).to_owned(), J::str(said)));
    }
    let digested = J::Arr(vec![
        J::str(name),
        J::Arr(chosen.iter().map(|line| line.digested(lines)).collect::<Result<_, Reason>>()?),
        J::Int(overflow as i64),
        J::Arr(evidence.iter().map(|(lane, said)| J::Arr(vec![J::str(*lane), J::str(said)])).collect()),
    ]);
    block.push(("generation".to_owned(), J::Str(digest(&digested)?)));
    block.push(("items".to_owned(), J::Arr(chosen.iter().map(|line| J::Obj(line.item(lines))).collect())));
    Ok(Slice { block, lines: chosen, chars })
}

impl Line {
    /// `slice_item_line`.
    fn text(&self, lines: &Lines) -> String {
        let mut text = format!("{}: {}", self.matched.name(), lines.line(&self.row, self.state.as_ref()));
        if !self.evidence.is_empty() {
            text.push_str(&format!(" (evidence: {})", self.evidence.join(", ")));
        }
        text
    }

    fn extras(&self) -> Vec<(String, J)> {
        let evidence = self.evidence.iter().map(|lane| J::str(*lane)).collect();
        vec![("match".to_owned(), J::str(self.matched.name())), ("evidence".to_owned(), J::Arr(evidence))]
    }

    fn item(&self, lines: &Lines) -> Vec<(String, J)> {
        let mut item = lines.item(&self.row, self.state.as_ref());
        item.extend(self.extras());
        item
    }

    fn digested(&self, lines: &Lines) -> Result<J, Reason> {
        // A row's digest covers what is served of the row alone.
        let row = J::Arr(vec![J::str(&self.row.id), J::Obj(lines.item(&self.row, None))]);
        let state = self.state.as_ref().map_or(J::Null, State::written);
        Ok(J::Arr(vec![J::Str(digest(&row)?), J::Obj(self.extras()), state]))
    }
}

fn digest(value: &J) -> Result<String, Reason> {
    Ok(sha256::hex_digest(pyjson::sorted(value)?.as_bytes())[..32].to_owned())
}

/// `_slice_overflow`.
fn hidden(count: usize) -> String {
    format!("Not shown: {count}.")
}
