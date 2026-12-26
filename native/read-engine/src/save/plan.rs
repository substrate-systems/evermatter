//! What a command hands to the transaction: every change of one save, decided before the turn.
//!
//! The transaction does the rest itself. As Python's writer does for any change, it writes the revision, one
//! `store_audit` row for each changed page, custody, path keys and the queues of projection and derivation. It adds the
//! rows that a second process owes (`super::rows`), and checks just before COMMIT that the lease still stands.

use std::path::PathBuf;
use std::sync::Arc;

use rusqlite::Connection;

use super::Refusal;
use crate::derive::inputs::Inputs;
use crate::edge::text::history::HistoryEntry;
use crate::edge::text::prepared::Prepared;
use crate::edge::text::{Body, Gain, SharedEdit};
use crate::json::J;
use crate::model::{HistoryId, Landing, PageRef, RelationChange};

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
    /// A file that is no page (`super::original`). `page` is its path in the vault, which nothing has yet, and `stage` is
    /// the private folder on the vault's own file system where it waits for its name (`upload_stage.stage_root`). The store
    /// keeps its hash and its size, and neither its bytes nor a derived row. It stands after the plan's pages, as in
    /// Python's commit.
    Original { page: PageRef, stage: PathBuf, bytes: Bytes, sha256: String, size: u64 },
}

impl Write {
    pub fn page(&self) -> &PageRef {
        match self {
            Write::History(entry) => entry.page(),
            Write::Create { page, .. }
            | Write::Replace { page, .. }
            | Write::Shared { page, .. }
            | Write::Anchors { page, .. }
            | Write::Superseded { page, .. }
            | Write::State { page, .. }
            | Write::Prepared { page, .. }
            | Write::Original { page, .. } => page,
        }
    }

    /// What the command read at the page, or None where it found nothing.
    pub fn base(&self) -> Option<&Base> {
        match self {
            Write::Replace { base, .. } | Write::Anchors { base, .. } | Write::Superseded { base, .. } => Some(base),
            Write::State { base, .. } | Write::Prepared { base, .. } => base.as_ref(),
            Write::Create { .. } | Write::History(_) | Write::Shared { .. } | Write::Original { .. } => None,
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
