//! The map: an index of what exists, cut to its share of the packet (`context_views.map_within`).

use std::collections::BTreeMap;
use std::fmt::Write;
use std::sync::Arc;

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;
use crate::sha256;

use super::asked::Asked;
use super::catalogue::{Row, World, ANCHOR, COLLECTION, TOPIC};
use super::parts::{Draft, Entry, Part};
use super::pyjson;
use super::Recall;

pub const PART: Entry = Entry::ported("map", &[], admit);

/// What the map leaves of the packet to the turn slice and the task context.
pub struct Reserve(pub i64);

struct Index;

fn admit(_: &Asked, _: Option<&serde_json::Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Index))
}

impl Part for Index {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let spelling = &recall.frame.map;
        let packet = recall.room(draft);
        let described = spelling.room(packet);
        let reserve = (((packet + draft.reserved) as f64 * recall.frame.slice.share) as i64).min(described.max(0));
        let held = recall.asked.token.map.as_ref();
        let (graph, stale) = (&recall.graph, recall.trail.is_some());
        if let Some(trail) = &recall.trail {
            trail.off_the_map(&recall.world, recall.catalogue, &recall.anchors)?;
        }
        let map = map(&recall.world, spelling, graph, held, stale, described - reserve, |row| recall.state(row))?;
        for (row, state) in &map.lines {
            // The caller holds the lines of an unchanged map already. That they still hold is what the reply says.
            if map.unchanged {
                recall.holds(row, state.as_ref())?;
            } else {
                recall.serves(draft, row, state.as_ref(), spelling.line(row, state.as_ref()))?;
            }
        }
        draft.used += map.chars;
        draft.prose += map.chars;
        draft.hold(Reserve(reserve));
        draft.put("map", J::Obj(map.block))
    }
}

/// How the worker spells the map: `read_engine_recall_state._map`.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Spelling {
    #[serde(rename = "ref")]
    reference: String,
    description: String,
    /// What it says to a caller that holds this map already.
    unchanged: String,
    /// Each row kind's share of the budget, in the order that takes it.
    shares: Vec<(String, f64)>,
    /// The tool that reads a planning collection's items, None where the surface lists none.
    planning_tool: Option<String>,
    topic_prefix: String,
    unfiled_ref: String,
    profile_prefix: String,
}

/// The current state of an anchor or a collection (`working_set_state`), as the map serves it.
#[derive(Clone, Debug, PartialEq)]
pub struct State {
    pub statement: String,
    pub as_of: Option<String>,
    pub source: Option<String>,
    pub path: Option<String>,
}

impl State {
    /// `_served_state`.
    pub fn written(&self) -> J {
        let mut fields = vec![("statement".to_owned(), J::str(&self.statement))];
        for (name, value) in [("as_of", &self.as_of), ("source", &self.source), ("path", &self.path)] {
            if let Some(value) = value {
                fields.push((name.to_owned(), J::str(value)));
            }
        }
        J::Obj(fields)
    }
}

/// The map block, the lines that it stands for, and the characters that it takes.
struct Map {
    block: Vec<(String, J)>,
    lines: Vec<(Arc<Row>, Option<State>)>,
    /// Whether the caller holds these lines already, so that the block has none of them.
    unchanged: bool,
    chars: i64,
}

fn map(
    world: &World,
    spelling: &Spelling,
    graph: &str,
    held: Option<&String>,
    stale: bool,
    max_chars: i64,
    state: impl FnMut(&Row) -> Result<Option<State>, Reason>,
) -> Result<Map, Reason> {
    let (chosen, overflow) = Lines { spelling, rows: &world.map }.within(max_chars, state)?;
    let lines: Vec<(Arc<Row>, Option<State>)> =
        chosen.into_iter().map(|(at, state)| (world.map[at].clone(), state)).collect();
    let items: Vec<J> = lines.iter().map(|(row, state)| J::Obj(spelling.item(row, state.as_ref()))).collect();
    // `map_packet_chars`: the description and what follows it, each on a line of its own.
    let mut chars = length(&spelling.description);
    chars += lines.iter().map(|(row, state)| length(&spelling.line(row, state.as_ref())) + 1).sum::<i64>();
    if !overflow.is_empty() {
        chars += length(&overflow) + 1;
    }
    // A caller without limits always gets the graph's state; it is empty until a fold wrote one.
    let digested = J::Arr(vec![
        J::Arr(items.clone()),
        J::Bool(true),
        J::str(&overflow),
        J::Bool(world.empty),
        J::str(graph),
    ]);
    let generation = sha256::hex_digest(pyjson::sorted(&digested)?.as_bytes())[..32].to_owned();
    let unchanged = held == Some(&generation);
    let (items, description) = if unchanged { (Vec::new(), &spelling.unchanged) } else { (items, &spelling.description) };
    let mut block = vec![
        ("ref".to_owned(), J::str(&spelling.reference)),
        ("state".to_owned(), J::str("ready")),
        ("generation".to_owned(), J::Str(generation)),
        ("stale".to_owned(), J::Bool(stale)),
        ("items".to_owned(), J::Arr(items)),
        ("continuation".to_owned(), J::Null),
        ("membership_graph".to_owned(), J::str(graph)),
        ("description".to_owned(), J::str(description)),
    ];
    if unchanged {
        block.push(("unchanged".to_owned(), J::Bool(true)));
        return Ok(Map { block, lines, unchanged, chars: length(description) });
    }
    if !overflow.is_empty() {
        block.push(("overflow".to_owned(), J::Str(overflow)));
    }
    if world.empty {
        block.push(("reason".to_owned(), J::str("empty")));
    }
    Ok(Map { block, lines, unchanged, chars })
}

impl Spelling {
    /// The budget that the map's lines get beside its own description.
    pub fn room(&self, chars: i64) -> i64 {
        chars - length(&self.description) - 1
    }

    /// The reference of the map itself.
    pub fn map_ref(&self) -> &str {
        &self.reference
    }

    pub fn reference(&self, row: &Row) -> String {
        if row.kind == TOPIC {
            format!("{}{}", self.topic_prefix, row.reference)
        } else {
            row.reference.clone()
        }
    }

    fn profile(&self, row: &Row) -> Option<String> {
        (row.kind == ANCHOR).then(|| format!("{}{}", self.profile_prefix, quoted(&row.reference)))
    }

    fn reading_tool(&self, row: &Row) -> Option<&str> {
        // The profile is a closed value of the collection manifest, as in `Row.item`.
        (row.collection_profile == "planning").then_some(self.planning_tool.as_deref()).flatten()
    }

    /// `Row.item`, with the state that `_map_item` adds.
    pub fn item(&self, row: &Row, state: Option<&State>) -> Vec<(String, J)> {
        let mut item = vec![
            ("kind", J::str(&row.kind)),
            ("title", J::str(&row.title)),
            ("description", J::str(&row.description)),
            ("description_origin", J::str(&row.origin)),
            ("ref", J::Str(self.reference(row))),
        ];
        if !row.topics.is_empty() {
            item.push(("topics", J::Arr(row.topics.iter().map(J::str).collect())));
        }
        if let Some(class) = &row.class {
            item.push(("lifecycle_class", J::str(class)));
        }
        item.push(("activity", if row.activity.is_empty() { J::Null } else { J::str(&row.activity) }));
        if !row.anchor_kind.is_empty() {
            item.push(("anchor_kind", J::str(&row.anchor_kind)));
        }
        if let Some(profile) = self.profile(row) {
            item.push(("profile", J::Str(profile)));
        }
        if !row.collection_profile.is_empty() {
            item.push(("collection_profile", J::str(&row.collection_profile)));
        }
        if let Some(tool) = self.reading_tool(row) {
            item.push(("collection_read_tool", J::str(tool)));
        }
        if !row.path.is_empty() {
            item.push(("path", J::str(&row.path)));
        }
        if let Some(state) = state {
            item.push(("state", state.written()));
        }
        item.into_iter().map(|(key, value)| (key.to_owned(), value)).collect()
    }

    /// `map_item_line`.
    pub fn line(&self, row: &Row, state: Option<&State>) -> String {
        let kind = if row.collection_profile == "planning" { "Planning collection" } else { &row.kind };
        let mut text = format!("{kind} {}", row.title);
        if !row.description.is_empty() {
            let _ = write!(text, ": {}", row.description);
        }
        if let Some(tool) = self.reading_tool(row) {
            let _ = write!(text, "; read current items with {tool} when relevant");
        }
        if let Some(state) = state.filter(|state| !state.statement.is_empty()) {
            let _ = write!(text, "; {}", state.statement);
            let details: Vec<String> = [("as_of", &state.as_of), ("source", &state.source), ("path", &state.path)]
                .into_iter()
                .filter_map(|(key, value)| value.as_ref().filter(|value| !value.is_empty()).map(|value| format!("{key}: {value}")))
                .collect();
            if !details.is_empty() {
                let _ = write!(text, " ({})", details.join("; "));
            }
        }
        let named = if row.path.is_empty() { self.profile(row) } else { None };
        let _ = write!(text, " [{}]", named.unwrap_or_else(|| self.reference(row)));
        text
    }
}

struct Lines<'a> {
    spelling: &'a Spelling,
    rows: &'a [Arc<Row>],
}

impl Lines<'_> {
    /// The rows that fit with their states, in map order, and the line that counts the others. Each kind takes its
    /// share first. A state is read only for a row whose line fits without it.
    fn within(
        &self,
        max_chars: i64,
        mut state: impl FnMut(&Row) -> Result<Option<State>, Reason>,
    ) -> Result<(BTreeMap<usize, Option<State>>, String), Reason> {
        let budget = max_chars - length(&self.tail(0));
        let mut chosen = BTreeMap::new();
        if budget < 0 {
            return Ok((chosen, String::new()));
        }
        let mut costs: Vec<Option<(i64, Option<State>)>> = vec![None; self.rows.len()];
        let mut fits = |at: usize, remaining: i64| -> Result<Option<(i64, Option<State>)>, Reason> {
            let known = match costs[at].take() {
                Some(known) => known,
                None => {
                    let row = &self.rows[at];
                    let base = length(&self.spelling.line(row, None)) + 1;
                    if base > remaining {
                        return Ok(None);
                    }
                    let state = if row.kind == ANCHOR || row.kind == COLLECTION { state(row)? } else { None };
                    let whole = state.as_ref().map(|state| length(&self.spelling.line(row, Some(state))) + 1);
                    (whole.unwrap_or(base), state)
                }
            };
            if known.0 <= remaining {
                return Ok(Some(known));
            }
            costs[at] = Some(known);
            Ok(None)
        };
        let mut used = 0;
        for (kind, share) in &self.spelling.shares {
            let allowance = (budget as f64 * share) as i64;
            let mut spent = 0;
            for (at, _) in self.rows.iter().enumerate().filter(|(_, row)| row.kind == *kind) {
                let Some((size, state)) = fits(at, allowance - spent)? else {
                    break;
                };
                chosen.insert(at, state);
                spent += size;
            }
            used += spent;
        }
        for at in 0..self.rows.len() {
            if chosen.contains_key(&at) {
                continue;
            }
            let Some((size, state)) = fits(at, budget - used)? else {
                break;
            };
            chosen.insert(at, state);
            used += size;
        }
        let tail = self.tail(chosen.len());
        Ok((chosen, tail))
    }

    fn tail(&self, shown: usize) -> String {
        format!(
            "Not shown: {}. Domain maps: {}<domain key> for one domain, {} for entries with no domain.",
            self.rows.len() - shown,
            self.spelling.topic_prefix,
            self.spelling.unfiled_ref
        )
    }
}

/// Python's `len` of a text: its code points.
pub fn length(text: &str) -> i64 {
    text.chars().count() as i64
}

/// `urllib.parse.quote(text, safe="")`.
fn quoted(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for byte in text.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'.' | b'-' | b'~') {
            out.push(char::from(byte));
        } else {
            let _ = write!(out, "%{byte:02X}");
        }
    }
    out
}
