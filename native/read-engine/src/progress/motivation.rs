//! The pages that motivate the items, and whether another page replaced one of them (`plan_progress._supersession`).

use std::collections::HashMap;

use serde_json::Value;

use super::{Item, Missing, Records, Review};
use crate::protocol::Reason;

/// What the review knows of the pages that its items name.
pub(super) struct Premises {
    /// How many distinct ids the review looked up.
    pub consulted: usize,
    /// The items name more ids than that.
    pub truncated: bool,
    /// Whether another page replaced the page of each id that the review looked up. None without one such page.
    known: HashMap<String, Option<bool>>,
}

/// Look up the ids that the items of the reply name, in their order, up to the limit of one review.
pub(super) fn read(review: &Review, items: &[Item], records: &mut Records) -> Result<Premises, Reason> {
    let mut premises = Premises { consulted: 0, truncated: false, known: HashMap::new() };
    for (_, id) in items.iter().flat_map(|item| &item.motivation) {
        if premises.known.contains_key(id) {
            continue;
        }
        if premises.consulted == review.admitted.state.limits.identities {
            premises.truncated = true;
            break;
        }
        if premises.consulted == 0 {
            review.reader.parser_current()?;
            review.reader.backlog_readable()?;
        }
        if review.reader.control.late() {
            return Err(Reason::Deadline);
        }
        premises.consulted += 1;
        let state = superseded(review, id, records)?;
        premises.known.insert(id.clone(), state);
    }
    Ok(premises)
}

/// Whether another page replaced the one page that holds the id. None when no page holds it, or more than one.
fn superseded(review: &Review, id: &str, records: &mut Records) -> Result<Option<bool>, Reason> {
    let reader = &review.reader;
    let (owners, _) = reader.owners(id)?;
    let mut paths = owners.iter();
    let (Some(path), None) = (paths.next(), paths.next()) else { return Ok(None) };
    // Python reads a page that waits for its rows, or whose rows are those of an older copy, by other rules.
    if reader.pending(path)? || reader.superseded(path)? {
        return Err(Reason::DerivationBehind);
    }
    if !reader.stored_frontmatter_lacks(path, &reader.state.refuse_header_keys)? {
        return Err(Reason::PageUnported);
    }
    // A collection has an id too, and its manifest is no stored page.
    let header = reader.stored_frontmatter(path)?.ok_or(Reason::PageUnported)?;
    let revision = reader
        .conn
        .query_row("SELECT revision FROM store_pages WHERE path=?", [path], |row| row.get(0))
        .map_err(reader.fail(Reason::StoreError))?;
    records.add(path, path, revision);
    Ok(Some(header.get("status").and_then(Value::as_str) == Some(&review.admitted.state.superseded)))
}

impl Premises {
    pub fn superseded(&self, id: &str) -> Result<bool, Missing> {
        match self.known.get(id) {
            Some(Some(superseded)) => Ok(*superseded),
            Some(None) => Err(Missing::Motivation),
            None => Err(Missing::MotivationBudget),
        }
    }
}
