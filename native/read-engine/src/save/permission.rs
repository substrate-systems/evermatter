//! Ask the worker about the paths of this plan before staging a file or entering the write transaction.
//! A second plan gets its own answers. The policy must still stand when the worker confirms the commit.

use std::collections::BTreeSet;
use std::time::Instant;

use serde::Serialize;
use serde_json::json;

use super::plan::{Plan, Stage, Write};
use super::txn::Order;
use super::Refusal;
use crate::protocol::Reason;

pub const MAY_WRITE: &str = "may_write";

#[derive(Serialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(tag = "kind", content = "path", rename_all = "snake_case")]
enum Target<'a> {
    Page(&'a str),
    Original(&'a str),
    Folder(&'a str),
    Collection(&'a str),
    Row(&'a str),
    Projection(&'a str),
}

/// The only plans that reach the journal, the file stage and the store.
pub(super) struct Admitted(Plan);

impl Admitted {
    pub(super) fn take(self) -> Plan {
        self.0
    }

    pub(super) fn ask(order: &Order, plan: Plan, until: Instant) -> Result<Self, Refusal> {
        let digest = order.governance.filter(|s| !s.is_empty()).ok_or(Reason::Governance)?;
        let targets = targets(&plan);
        if targets.is_empty() {
            return Err(Reason::Governance.into());
        }
        let question = json!({
            "op": MAY_WRITE, "id": order.id, "token": order.token.as_str(),
            "governance": digest, "targets": targets,
        });
        let answer = (order.ask)(&question, until).ok_or(Reason::Deadline)?;
        if !["op", "id", "token", "governance"].iter().all(|key| answer.get(*key) == question.get(*key))
            || answer.get("allowed") != question.get("targets")
        {
            return Err(Reason::Governance.into());
        }
        Ok(Self(plan))
    }
}

fn targets<'a>(plan: &'a Plan) -> BTreeSet<Target<'a>> {
    let mut found = BTreeSet::new();
    let mut add = |path: &'a str| {
        let mut parent = path;
        while let Some((folder, _)) = parent.rsplit_once('/') {
            if !found.insert(Target::Folder(folder)) {
                break;
            }
            parent = folder;
        }
    };
    for write in &plan.writes {
        add(write.page().as_str());
        if let Write::Moved { from, side, .. } = write {
            add(from.as_str());
            if let Some(side) = side {
                add(side.page.as_str());
            }
        }
    }
    match &plan.records {
        None | Some(Stage::Routing(_)) => {}
        Some(Stage::Rows(rows, _)) => {
            add(&rows.manifest);
            add(&rows.source);
            for page in &rows.pages {
                add(page);
            }
            // Every supported row is a summary row. Python places it at the manifest, even on a first append.
            found.insert(Target::Collection(&rows.manifest));
            found.insert(Target::Row(&rows.manifest));
            found.insert(Target::Folder(&rows.source));
            found.extend(rows.pages.iter().map(|page| Target::Projection(page)));
        }
    }
    for write in &plan.writes {
        if let Write::Create { plain: Some(plain), .. } = write {
            found.insert(Target::Page(plain.as_str()));
        }
        let path = write.page().as_str();
        // A move takes the page from one place and gives it to another, and its side file goes with it.
        if let Write::Moved { from, side, .. } = write {
            found.insert(Target::Page(from.as_str()));
            found.extend(side.iter().map(|side| Target::Page(side.page.as_str())));
        }
        found.insert(match write {
            Write::Original { .. } | Write::Beside { .. } => Target::Original(path),
            Write::Create { .. } | Write::Replace { .. } | Write::Kept { .. } | Write::History(_) | Write::Shared { .. }
            | Write::Anchors { .. } | Write::Superseded { .. } | Write::State { .. } | Write::Prepared { .. }
            | Write::Pointed { .. } | Write::Moved { .. } | Write::Relinked { .. } | Write::Registry(_) => {
                Target::Page(path)
            }
        });
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::edge::text::Body;
    use crate::model::PageRef;
    use crate::save::canonical;

    /// Without the plain name a numbered page is saved beside a protected one, where Python refuses the save.
    #[test]
    fn a_numbered_page_also_asks_about_its_name_without_the_number() {
        let page = |path: &str| PageRef::new(path).unwrap();
        let asked = |plain: Option<PageRef>| {
            let create = Write::Create { page: page("Notes/Rope (2).md"), plain, body: Body::whole("text") };
            json!(targets(&canonical::tests::plan(vec![create])))
        };
        let own = [json!({"kind": "page", "path": "Notes/Rope (2).md"}), json!({"kind": "folder", "path": "Notes"})];
        assert_eq!(asked(None), json!(own));
        assert_eq!(asked(Some(page("Notes/Rope.md"))), json!([own[0], {"kind": "page", "path": "Notes/Rope.md"}, own[1]]));
    }
}
