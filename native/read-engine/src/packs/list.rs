//! The installed packs, one page of records at a time (`pack_list.page`).

use super::record::{self, Keys};
use super::{truthy, Packs, UNPORTED};
use crate::json::J;
use crate::protocol::Reason;

/// The kind of an installed pack in a pack list (`pack_list.DOMAIN`).
const DOMAIN: &str = "domain";

/// The reply of `manage_packs` with the action `list`, which is that of `inspect_memory` with `pack.list`.
pub fn page(packs: &mut Packs, cursor: &str) -> Result<J, Reason> {
    // Where Python cannot read the folders it answers with an error.
    let Keys { shown, more } = record::page_keys(packs, cursor)?.ok_or(UNPORTED)?;
    let (mut entries, mut warnings) = (Vec::new(), Vec::new());
    for key in &shown {
        match record::read_document(packs, key)? {
            Some(pack) => entries.push(summary(&pack)),
            None => warnings.push(J::Str(record::unreadable(&record::path_of(&packs.state.records, key)))),
        }
    }
    let outcome = match (&more, warnings.is_empty()) {
        (None, true) => "The installed pack list ends here.".to_owned(),
        (None, false) => "Some installed packs could not be read.".to_owned(),
        (Some(_), whole) => format!(
            "{}Call inspect_memory with operation=\"pack.list\" and arguments={{\"cursor\": next_cursor}} for more packs.",
            if whole { "" } else { "Some pack records could not be read. " }
        ),
    };
    if let Some(more) = &more {
        // The reply names this record, though it opens none of it.
        packs.rests_on(&record::path_of(&packs.state.records, more), more);
    }
    Ok(J::obj([
        ("operation", J::str(&packs.state.operation)),
        ("outcome", J::Str(outcome)),
        ("packs", J::Arr(entries)),
        ("warnings", J::Arr(warnings)),
        ("next_cursor", more.map_or(J::Null, J::Str)),
    ]))
}

/// `pack_list._summary`.
fn summary(pack: &J) -> J {
    let field = |name: &str| pack.get(name).cloned().unwrap_or(J::Null);
    let mut entry =
        vec![("kind", J::str(DOMAIN)), ("id", field("id")), ("version", field("version")), ("state", field("state"))];
    if pack.get("switch_pending").is_some_and(truthy) {
        entry.push(("switch_pending", J::Bool(true)));
    }
    if pack.get("dropped").is_some_and(truthy) {
        entry.push(("incomplete", field("dropped")));
    }
    J::obj(entry)
}
