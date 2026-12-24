//! What a command hands to the transaction: every change of one save, decided before the turn.
//!
//! The transaction does the rest itself. As Python's writer does for any change, it writes the revision, one
//! `store_audit` row for each changed page, custody, path keys and the queues of projection and derivation. It adds the
//! rows that a second process owes (`super::rows`), and checks just before COMMIT that the lease still stands.

use std::collections::BTreeSet;
use std::sync::Arc;

use rusqlite::Connection;

use super::bin::SideFile;
use super::Refusal;
use crate::derive::inputs::Inputs;
use crate::edge::text::history::HistoryEntry;
use crate::edge::text::prepared::Prepared;
use crate::edge::text::registry::Kept;
use crate::edge::text::relocated::Relocated;
use crate::edge::text::{Body, Gain, SharedEdit};
use crate::json::J;
use crate::model::{HistoryId, Landing, PageRef, RelationChange};
use crate::schema::binding::edit::Edit;

/// The bytes that the command read at a page. The commit refuses `conflict` when the store holds others in its turn.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Base {
    pub revision: i64,
    pub sha256: String,
}

/// One stored page that the save writes.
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
    /// The page at `from` stands at `to` from this commit on, and nowhere else. A plan holds one move at most, and its
    /// rows follow those of every other write, wherever it stands in `writes`.
    #[allow(dead_code)] // no ported command moves a page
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
    /// One of the two pages that change a registry, both of which the plan holds or the commit refuses, or the one list that
    /// a binding changes.
    Registry(RegistryPage),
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
            | Write::Shared { page, .. }
            | Write::Anchors { page, .. }
            | Write::Superseded { page, .. }
            | Write::State { page, .. }
            | Write::Prepared { page, .. }
            | Write::Registry(RegistryPage::Overlay { page, .. } | RegistryPage::Listing { page, .. }) => page,
            Write::Registry(RegistryPage::Kept(kept)) => kept.page(),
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

    /// What the command read at the page, or None where it found nothing.
    pub fn base(&self) -> Option<&Base> {
        match self {
            Write::Moved { base, .. } => Some(base),
            Write::Replace { base, .. }
            | Write::Anchors { base, .. }
            | Write::Superseded { base, .. }
            | Write::Registry(RegistryPage::Listing { base, .. }) => Some(base),
            Write::State { base, .. }
            | Write::Prepared { base, .. }
            | Write::Registry(RegistryPage::Overlay { base, .. }) => base.as_ref(),
            Write::Create { .. } | Write::History(_) | Write::Shared { .. } => None,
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
pub type Stage = Box<dyn FnOnce(&Connection, &Turn) -> Result<J, Refusal> + Send>;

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
