//! The one next step that a recall names, and the room that it keeps until the Records rows are in
//! (`read_next_action.attach` and `settle_records`).

use std::collections::HashMap;

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::asked::Asked;
use crate::recall::handed::{Cuts, Linked};
use crate::recall::map::length;
use crate::recall::parts::{rules, Draft, Entry, Part};
use crate::recall::Recall;

use super::{items, truthy};

pub const PART: Entry = Entry::ported(
    "next_action",
    &["stance", "turn_slice", "task_context", "skills", "records_links"],
    admit,
);
pub const SETTLED: Entry = Entry::ported("next_action_settled", &["next_action", "records"], admit_settled);

const RECORDS_QUERY: &str = "records_query";
/// The moves that outrank the one that reads a collection's rows.
const BEFORE_RECORDS: [&str; 2] = ["method_reset", "review_due"];
/// The characters of a collection's title that the move may show, longest first (`_records_say`).
const TITLE_CHARS: [usize; 3] = [60, 40, 24];

/// What a move says, with the tool that it names.
#[derive(Deserialize)]
pub struct Move(pub String, pub Option<String>);

impl Move {
    pub fn written(&self, state: &str) -> J {
        let mut action = vec![("state", J::str(state)), ("say", J::str(&self.0))];
        action.extend(self.1.as_ref().map(|tool| ("tool", J::str(tool))));
        J::obj(action)
    }
}

/// `read_engine_recall_units._next_action`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Next {
    /// The most characters that a move takes.
    most: i64,
    /// The selection of a method that fits the turn.
    fits: String,
    /// The move of each state. None where the caller's surface has no tool for it.
    moves: HashMap<String, Option<Move>>,
}

/// What `next_action` took, for `next_action_settled` (`next_action_held`).
struct Held(i64);

fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<Next>(sent)?))
}

impl Part for Next {
    fn attach(&self, _: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let hold = draft.held::<Linked>()?.strongly;
        let state = self.state(draft);
        let action = match state {
            None => None,
            Some(state) => self.moves.get(state).ok_or(Reason::BadFrame)?.as_ref(),
        };
        let mut charged = if hold { self.most } else { action.map_or(0, |action| length(&action.0)) };
        if charged > 0 && draft.used + charged > draft.limit {
            draft.diagnose("next_action_unavailable")?;
            charged = 0;
        } else if let (Some(state), Some(action)) = (state, action) {
            draft.put("next_action", action.written(state))?;
        }
        draft.used += charged;
        draft.hold(Held(charged));
        Ok(())
    }
}

impl Next {
    /// `read_next_action.state`, for a packet with a map that no clock cut.
    fn state(&self, draft: &Draft) -> Option<&'static str> {
        let task = draft.get("task_context");
        let methods = task.and_then(|task| task.get("methods"));
        let skills = draft.get("skills");
        let listed = matches!(skills.and_then(|skills| skills.get("state")), Some(J::Str(state)) if state == "ready" || state == "behind");
        let fits = |item: &J| matches!(item.get("selection"), Some(J::Str(selection)) if *selection == self.fits);
        if methods.is_some_and(|methods| truthy(methods.get("reset"))) {
            Some("method_reset")
        } else if items(draft.get("stance"), "items").iter().any(|item| truthy(item.get("review_due"))) {
            Some("review_due")
        } else if items(methods, "items").iter().any(fits) {
            Some("method_selected")
        } else if listed && !items(skills, "items").is_empty() {
            Some("skill_check")
        } else if !items(task, "candidates").is_empty() || !items(methods, "items").is_empty() {
            Some("task_read")
        } else {
            let slice = draft.get("turn_slice").and_then(|slice| slice.get("state"));
            matches!(slice, Some(J::Str(state)) if state == "empty").then_some("slice_empty")
        }
    }
}

/// `read_engine_recall_units._next_action_settled`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Settled {
    most: i64,
    /// None where the caller's surface has no tool that reads a collection.
    records: Option<Rows>,
}

/// The move that reads a collection's rows.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rows {
    tool: String,
    /// What it says before and after the collection's title.
    say: (String, String),
    /// What it says when no part of the title fits.
    untitled: String,
}

fn admit_settled(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<Settled>(sent)?))
}

impl Part for Settled {
    fn attach(&self, _: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let held = draft.held::<Held>()?.0;
        // Only the room that was held for this move is released.
        if held != self.most {
            return Ok(());
        }
        let outranked = matches!(draft.get("next_action").and_then(|action| action.get("state")),
            Some(J::Str(state)) if BEFORE_RECORDS.contains(&state.as_str()));
        let found = match (draft.held::<Cuts>()?.0.first(), &self.records) {
            (Some((title, args)), Some(rows)) if !outranked => Some(J::obj([
                ("state", J::str(RECORDS_QUERY)),
                ("say", J::Str(self.say(rows, title))),
                ("tool", J::str(&rows.tool)),
                ("args", args.clone()),
            ])),
            _ => None,
        };
        if let Some(found) = found {
            // Python adds the key here, after the rows, when the packet had no move before them.
            if draft.get("next_action").is_none() {
                return Err(Reason::NotPorted);
            }
            draft.put("next_action", found)?;
        }
        let said = match draft.get("next_action").and_then(|action| action.get("say")) {
            Some(J::Str(say)) => length(say),
            _ => 0,
        };
        draft.used += said - held;
        Ok(())
    }
}

impl Settled {
    /// `_records_say`.
    fn say(&self, rows: &Rows, title: &str) -> String {
        let (before, after) = &rows.say;
        TITLE_CHARS
            .iter()
            .map(|most| {
                let mut quoted = String::new();
                J::Str(shortened(title, *most)).write_compact(&mut quoted, false);
                format!("{before}{quoted}{after}")
            })
            .find(|say| length(say) <= self.most)
            .unwrap_or_else(|| rows.untitled.clone())
    }
}

/// `_shortened`: whole words up to `most` characters.
fn shortened(title: &str, most: usize) -> String {
    let Some((end, _)) = title.char_indices().nth(most) else { return title.to_owned() };
    let cut = &title[..end];
    format!("{}...", cut.rsplit_once(' ').map_or(cut, |(words, _)| words))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a title that is cut inside a word, one that is cut although it fits, and a move that is longer than the
    /// room that the packet kept for it.
    #[test]
    fn the_records_move_fits_the_room_that_was_kept() {
        let settled = Settled { most: 60, records: None };
        let rows = Rows { tool: "t".to_owned(), say: ("Part of ".to_owned(), ". Read it.".to_owned()), untitled: "Read it.".to_owned() };
        assert_eq!(settled.say(&rows, "Tide log"), "Part of \"Tide log\". Read it.");
        assert_eq!(
            settled.say(&rows, "Mooring lines and shackles of the outer harbour wall"),
            "Part of \"Mooring lines and...\". Read it."
        );
        assert_eq!(settled.say(&rows, &"\u{1}".repeat(24)), "Read it.");
        assert_eq!(shortened(&"x".repeat(25), 24), format!("{}...", "x".repeat(24)));
    }
}
