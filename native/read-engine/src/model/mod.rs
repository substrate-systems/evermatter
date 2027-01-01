//! What the core knows by its own id: units, relations, history entries and the pages that show them.
//!
//! An id is an opaque string. A page is one place where a unit stands, so a unit names its pages and no page owns a
//! unit. Page text is read and written only in `edge::text`.

/// A page, by its vault-relative path with forward slashes, as the store keys it.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct PageRef(String);

impl PageRef {
    /// None for a path that the store never keys: empty, absolute, or with an empty, `.` or `..` part.
    pub fn new(path: impl Into<String>) -> Option<PageRef> {
        let path = path.into();
        let plain = path.split('/').all(|part| !matches!(part, "" | "." | "..")) && !path.contains(['\\', '\0']);
        plain.then_some(PageRef(path))
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }

    /// `ownership.is_markdown`.
    pub fn is_markdown(&self) -> bool {
        self.0.to_lowercase().ends_with(".md")
    }
}

macro_rules! id {
    ($(#[$doc:meta])* $name:ident) => {
        $(#[$doc])*
        #[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
        pub struct $name(pub String);
    };
}

id!(/// `store_unit_ids.id`.
    UnitId);
id!(/// `store_relationships.id`.
    RelationId);
id!(/// The transition id that a history entry carries.
    HistoryId);

/// One place where a unit stands.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Placement {
    pub page: PageRef,
    pub anchor: String,
    /// The stored reference of the page, which outlives a move.
    pub page_ref: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Unit {
    pub id: UnitId,
    pub placements: Vec<Placement>,
}

impl Unit {
    /// The unit's one placement. The store has one per unit today, so None refuses a unit with none or several.
    pub fn placed(&self) -> Option<&Placement> {
        match self.placements.as_slice() {
            [only] => Some(only),
            _ => None,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum End {
    Unit(UnitId),
    Page { page: PageRef, page_ref: Option<String> },
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Relation {
    pub id: RelationId,
    pub source: UnitId,
    /// The relation's label, from the vocabulary registry. The core branches on no label.
    pub label: String,
    pub target: End,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Retirement {
    pub id: RelationId,
    pub successor: Option<RelationId>,
}

/// What a save changes in the relations and in the units that they join.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct RelationChange {
    pub actor: String,
    /// None takes the reason of the save's audit rows.
    pub reason: Option<String>,
    /// Units that the store does not know yet. The commit refuses `conflict` when another save took the placement.
    pub units: Vec<Unit>,
    /// The page of each end is among the plan's `writes` or `reads`: nothing else says that it moved.
    pub added: Vec<Relation>,
    pub retired: Vec<Retirement>,
    /// The units whose relations the decision rests on, such as the source of an added one or a claim that is
    /// superseded. The commit refuses `conflict` when one of them changed its relations after the revision `seen_at`.
    pub seen: Vec<UnitId>,
    pub seen_at: i64,
}

/// A unit whose page gains its anchor in this save, with the older references that must still find it, as the store
/// spells them. The placement keeps the unit that it has, if it has one.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Landing {
    pub unit: Unit,
    pub old_refs: Vec<String>,
}
