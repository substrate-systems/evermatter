//! What a command hands to the transaction: every change of one save, decided before the turn.
//!
//! The transaction does the rest itself. As Python's writer does for any change, it writes the revision, one
//! `store_audit` row for each changed page, custody, path keys and the queues of projection and derivation. It adds the
//! rows that a second process owes (`super::rows`), and checks just before COMMIT that the lease still stands.

use std::collections::BTreeSet;
use std::path::PathBuf;
use std::sync::Arc;

use rusqlite::Connection;

use super::bin::SideFile;
use super::Refusal;
use crate::derive::inputs::Inputs;
use crate::edge::text::history::HistoryEntry;
use crate::edge::text::prepared::Prepared;
use crate::edge::text::registry::Kept;
use crate::edge::text::relocated::{Relinked, Relocated};
use crate::edge::text::{Body, Gain, SharedEdit};
use crate::json::J;
use crate::model::{HistoryId, Landing, PageRef, RelationChange};
use crate::packs::{key_of, path_of};
use crate::pointer::Record;
use crate::schema::binding::edit::Edit;

/// The bytes that the command read at a page. The commit refuses `conflict` when the store holds others in its turn.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Base {
    pub revision: i64,
    pub sha256: String,
}

/// Where the bytes of a file are before the save.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Bytes {
    Here(Body),
    /// A file that the save itself makes and that is no text, such as the zip of a pack.
    Made(Vec<u8>),
    /// A file that Python keeps for the save. The core only reads it.
    #[allow(dead_code)] // the ported command has its text in the call
    Staged(PathBuf),
}

/// One stored page that the save writes, or one file.
///
/// No variant replaces a page's text without its old text: `Replace` names the history entry that keeps it, and
/// `Shared` and `Anchors` only add to it. `Superseded` names what a page's header says of the page that takes its place.
/// `State` holds machine state, which has no text to keep.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Write {
    /// A page that the store does not hold.
    #[allow(dead_code)] // the ported command changes a page that is there
    Create { page: PageRef, body: Body },
    /// New bytes for a stored page. The plan must also hold the history entry `kept_by`, made from the bytes of `base`.
    Replace { page: PageRef, base: Base, body: Body, kept_by: HistoryId },
    /// The entry that a `Replace` names.
    History(HistoryEntry),
    /// One declared field of the page's header, and no other byte of it (`pointer::prove`). The `record` holds the text
    /// that goes, and the commit stores it beside the store before it ends. A page with a history has its entry in the plan
    /// too, which `kept_by` names; a captured page has none.
    Pointed { page: PageRef, base: Base, body: Body, record: Box<Record>, kept_by: Option<HistoryId> },
    /// Lines in a page that every save shares, applied in order to the bytes that the turn finds.
    Shared { page: PageRef, edits: Vec<SharedEdit> },
    /// Anchors that a page gains because this save links to its units, each one with its `Landing`. Python keeps no
    /// history entry for them, because no text goes.
    #[allow(dead_code)] // the ported command gives back a call that links to a unit
    Anchors { page: PageRef, base: Base, gains: Vec<Gain> },
    /// The header of a page whose place the page `by` takes, which the same plan creates: the text of the link to it, and
    /// the second of the change. The transaction makes the text itself, so nothing goes but the old values of `status` and
    /// `updated`, for which Python keeps no history entry either.
    Superseded { page: PageRef, base: Base, by: PageRef, link: String, second: String },
    /// A JSON file of the review state whose bytes the command knows, such as a relation decision. `base` is None for
    /// a file that the store does not hold.
    State { page: PageRef, base: Option<Base>, body: Body },
    /// The page's prepared transition, which each save overwrites. It holds a digest of the log as this save leaves
    /// it, so the transaction renders it once every other write has its bytes. Its row keeps its place in `writes`.
    Prepared { page: PageRef, base: Option<Base>, record: Prepared },
    /// The page at `from` stands at `to` from this commit on, and nowhere else. A plan holds one move at most, and its
    /// rows follow those of every other write, wherever it stands in `writes`.
    Moved {
        from: PageRef,
        base: Base,
        to: PageRef,
        /// Every page that may link to the old path. The turn asks its own rows again, and a link from any other page
        /// refuses the save. None asks nothing.
        linked_from: Option<BTreeSet<PageRef>>,
        /// What the move adds to the page's own text. The transaction makes the text itself.
        text: Relocated,
        /// For a move into the bin or out of it: the file beside the page's place there that says where the page came
        /// from. The same commit records it, or drops its record.
        side: Option<SideFile>,
    },
    /// The record of an installed pack, a file beside the pages. A plan has it alone, or beside the one skill whose status
    /// it tells of, with that page's history entry and its line in the log.
    #[allow(dead_code)] // no command commits a switch yet
    Pack(PackRecord),
    /// Another page that names the one that this plan moves, by its new name from this commit on. Python keeps no history
    /// entry for it. The transaction makes the text itself, from the places of the names.
    Relinked { page: PageRef, base: Base, text: Relinked },
    /// One of the two pages that change a registry, both of which the plan holds or the commit refuses, or the one list that
    /// a binding changes.
    Registry(RegistryPage),
    /// A file that is no page (`super::original`). `page` is its path in the vault, which nothing has yet, and `stage` is
    /// the private folder on the vault's own file system where it waits for its name (`upload_stage.stage_root`). The store
    /// keeps its hash and its size, and neither its bytes nor a derived row. It stands after the plan's pages, as in
    /// Python's commit.
    Original { page: PageRef, stage: PathBuf, bytes: Bytes, sha256: String, size: u64 },
    /// A file that waits for its name as an `Original` does, and of which the store holds nothing: the zip of an exported
    /// pack. It changes no page, so a save of such a file alone leaves the store's revision as it is.
    Beside { page: PageRef, stage: PathBuf, bytes: Bytes, sha256: String, size: u64 },
}

/// The record of an installed pack as a save leaves it. The store holds its hash and its size, and the disk its bytes, so
/// the engine puts no file there: whoever asks for the commit has published the bytes, or publishes them.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PackRecord {
    page: PageRef,
    base: Base,
    text: String,
}

#[allow(dead_code)] // no command commits a switch yet
impl PackRecord {
    /// The record of the pack `id`, in the folder of the records that the state of the packs names. The path follows from
    /// the two, so no plan can give another file.
    pub fn of(folder: &str, id: &str, base: Base, text: String) -> Option<PackRecord> {
        let page = PageRef::new(path_of(folder, &key_of(id)))?;
        let held: J = serde_json::from_str(&text).ok()?;
        let is_of_pack = matches!(held.get("pack").and_then(|pack| pack.get("id")), Some(J::Str(named)) if named == id);
        is_of_pack.then_some(PackRecord { page, base, text })
    }

    pub fn page(&self) -> &PageRef {
        &self.page
    }

    pub fn base(&self) -> &Base {
        &self.base
    }

    pub fn text(&self) -> &str {
        &self.text
    }

    /// Whether the record tells of a status that this pack writes at `page` in place of the bytes with this hash. Without
    /// it a page that the save did not reach would look like one whose status a person set.
    pub fn tells_of(&self, page: &PageRef, before: &str) -> bool {
        let Ok(held) = serde_json::from_str::<J>(&self.text) else { return false };
        let Some(J::Obj(parts)) = held.get("pack").and_then(|pack| pack.get("parts")) else { return false };
        let is = |part: &J, name: &str, value: &str| matches!(part.get(name), Some(J::Str(held)) if held == value);
        parts.iter().any(|(_, part)| is(part, "target", page.as_str()) && is(part, "switch_before_hash", before))
    }
}

/// What a change of a registry stores: its overlay, and the version of the overlay that it replaces.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RegistryPage {
    /// The new overlay. `base` is None for a vault that has none yet. `is_derived_from` says that derived rows may read
    /// what changed (`rederive.changes_rows`), so Python derives every page again after the commit.
    Overlay { page: PageRef, base: Option<Base>, body: Body, is_derived_from: bool },
    /// The bytes that the store holds of the overlay until this save.
    Kept(Kept),
    /// One value that comes into, or goes from, the lists of the registry of projects. Python keeps no version of this page,
    /// so the plan holds no text: the transaction makes it from the bytes that it finds, and no other page may have this.
    Listing { page: PageRef, base: Base, edit: Edit },
}

impl Write {
    /// Where the page stands after the save.
    pub fn page(&self) -> &PageRef {
        match self {
            Write::History(entry) => entry.page(),
            Write::Create { page, .. }
            | Write::Replace { page, .. }
            | Write::Pointed { page, .. }
            | Write::Shared { page, .. }
            | Write::Anchors { page, .. }
            | Write::Superseded { page, .. }
            | Write::Relinked { page, .. }
            | Write::State { page, .. }
            | Write::Prepared { page, .. }
            | Write::Original { page, .. }
            | Write::Beside { page, .. }
            | Write::Registry(RegistryPage::Overlay { page, .. } | RegistryPage::Listing { page, .. }) => page,
            Write::Registry(RegistryPage::Kept(kept)) => kept.page(),
            Write::Pack(pack) => pack.page(),
            Write::Moved { to, .. } => to,
        }
    }

    /// Where the store holds the bytes that the write replaces: the old path of a page that moves.
    pub fn held_at(&self) -> &PageRef {
        match self {
            Write::Moved { from, .. } => from,
            write => write.page(),
        }
    }

    /// Whether the write is a file, to which Python gives its name (`super::original`).
    pub fn is_file(&self) -> bool {
        matches!(self, Write::Original { .. } | Write::Beside { .. })
    }

    /// What takes the write back, for one that has a record beside the store.
    pub fn record(&self) -> Option<&Record> {
        match self {
            Write::Pointed { record, .. } => Some(record),
            _ => None,
        }
    }

    /// What the command read at the page, or None where it found nothing.
    pub fn base(&self) -> Option<&Base> {
        match self {
            Write::Moved { base, .. } => Some(base),
            Write::Pack(pack) => Some(pack.base()),
            Write::Replace { base, .. }
            | Write::Pointed { base, .. }
            | Write::Anchors { base, .. }
            | Write::Superseded { base, .. }
            | Write::Relinked { base, .. }
            | Write::Registry(RegistryPage::Listing { base, .. }) => Some(base),
            Write::State { base, .. }
            | Write::Prepared { base, .. }
            | Write::Registry(RegistryPage::Overlay { base, .. }) => base.as_ref(),
            Write::Create { .. } | Write::History(_) | Write::Shared { .. } => None,
            Write::Original { .. } | Write::Beside { .. } => None,
            Write::Registry(RegistryPage::Kept(_)) => None,
        }
    }
}

/// What a stage may use inside the turn.
#[derive(Clone, Copy, Debug)]
pub struct Turn {
    /// The store revision that this commit gives its rows.
    pub revision: i64,
    /// The clock of the commit's rows, in nanoseconds since the epoch, read inside the turn. It goes back with the
    /// machine's, as Python's does. Page text has the plan's own clock (`Given::at_ns`), which is earlier.
    pub at_ns: i64,
}

/// Rows that another module writes inside the turn. It must not begin, commit or wait, and an error rolls everything
/// back. What it returns goes to `finish`.
pub type SaveRows = Box<dyn FnOnce(&Connection, &Turn) -> Result<J, Refusal> + Send>;

pub enum Stage {
    Rows(Rows, SaveRows),
    /// A note can recheck routing advice but cannot use that check to write rows.
    Routing(crate::note::routing::Basis),
}

impl Stage {
    pub fn run(self, store: &Connection, turn: &Turn) -> Result<J, Refusal> {
        match self {
            Self::Rows(_, save) => save(store, turn),
            Self::Routing(basis) => Ok(J::Bool(basis.stands(store)?)),
        }
    }
}

/// A stage cannot write rows without naming their policy path and the projections it changes.
pub struct Rows {
    pub manifest: String,
    pub source: String,
    pub pages: Vec<String>,
}

pub struct Plan {
    /// The operation's name as the audit rows state it, such as `edit_memory`.
    pub operation: String,
    /// In the order of Python's batch, because the audit rows and their sequence follow it.
    pub writes: Vec<Write>,
    /// Pages that the decision rests on and that the save does not write.
    pub reads: Vec<(PageRef, Base)>,
    pub relations: Option<RelationChange>,
    pub landings: Vec<Landing>,
    /// The prefix of every Entity page (`entity_recurrence.entities_prefix`), whose names other pages derive from.
    pub entities: String,
    /// `store_meta` rows that the save sets.
    pub meta: Vec<(String, String)>,
    /// The rows of a records save. The chain's head is known only inside the turn, so the stage computes it there.
    pub records: Option<Stage>,
    /// What Python states of the vault, for the derived rows of the written pages. None leaves the pages in the queue of
    /// Python's derivation, as Python's own save does.
    pub derived: Option<Arc<Inputs>>,
    /// Python's own test (`vault_store.write.commit`): the save touches no collection, spreads no class and changes
    /// neither a registry nor the access policy. Python drops its release cache after a save that says false.
    pub collection_free: bool,
    /// The page that Python hands to the due state after this save, which counts it as one governed write. The other pages
    /// of the batch, such as its log, are none. None where Python hands on no page: an original that is kept as evidence,
    /// and a row, which has a step of its own there.
    pub governed: Option<String>,
    /// Work that the door does with the committed result, such as a vocabulary recovery job before the reply.
    pub intents: Vec<J>,
    /// The committed terminal, as `mutation_terminal.committed_terminal` builds it. It is stored with the save's
    /// intents and its revision as `core.result.T`, and the door makes every reply to the caller from it, also after a
    /// lost reply.
    pub finish: Box<dyn FnOnce(&Committed) -> J + Send>,
}

/// What only the turn knows, for the terminal.
#[derive(Clone, Debug, PartialEq)]
pub struct Committed {
    pub revision: i64,
    /// What the `records` stage returned; `null` without one.
    pub records: J,
}

#[cfg(test)]
mod tests {
    use super::*;

    const RECORD: &str = r#"{"pack": {"id": "tool-shelf", "parts": {
        "saw": {"target": "Skills/saw/SKILL.md", "switch_before_hash": "11"},
        "awl": {"target": "Skills/awl/SKILL.md", "switch_before_hash": null}}}}"#;

    fn record(id: &str, text: &str) -> Option<PackRecord> {
        PackRecord::of("_Packs/installed", id, Base { revision: 1, sha256: "00".to_owned() }, text.to_owned())
    }

    #[test]
    fn a_record_has_the_place_of_its_own_pack_and_no_other() {
        let made = record("tool-shelf", RECORD).expect("the record of this pack");
        assert_eq!(made.page().as_str(), path_of("_Packs/installed", &key_of("tool-shelf")));
        assert_eq!(made.text(), RECORD);
        for (id, text) in [("book-shelf", RECORD), ("tool-shelf", "{}"), ("tool-shelf", "[]"), ("tool-shelf", "no record")] {
            assert!(record(id, text).is_none(), "{id}: {text}");
        }
    }

    #[test]
    fn a_record_tells_of_a_page_only_with_the_bytes_that_stood_there() {
        let made = record("tool-shelf", RECORD).expect("the record of this pack");
        let page = |path: &str| PageRef::new(path.to_owned()).expect("a page");
        assert!(made.tells_of(&page("Skills/saw/SKILL.md"), "11"));
        assert!(!made.tells_of(&page("Skills/saw/SKILL.md"), "22"));
        // The step of this skill is over, or has not begun.
        assert!(!made.tells_of(&page("Skills/awl/SKILL.md"), "11"));
        assert!(!made.tells_of(&page("Skills/hoe/SKILL.md"), "11"));
    }
}
