//! What a client may send and what the engine answers. The Python client in
//! `evermatter.read_engine_client` speaks the other side; the integration test runs both.

use std::collections::BTreeMap;
use std::path::{Component, Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::json::J;

/// Bumped on any change a peer of the other version would misread. A mismatch refuses the handshake.
pub const PROTOCOL_VERSION: u64 = 1;

/// Why a request was not served, or why it failed. A closed set: the client counts by these tokens.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Reason {
    /// The frame's store id, instance id, epoch or a file's identity differs from what the engine sees.
    IdentityMismatch,
    /// The worker closed the engine's store access and has not reopened it, or its gate is closed or held.
    StoreClosed,
    /// The door closed its socket, so nothing will read the reply.
    DoorGone,
    /// The engine reached its own deadline before it could reply, or the door did with a part of the reply.
    Deadline,
    /// Saves of the caller's own login are still queued, so the store does not hold what the caller wrote.
    SavesPending,
    /// The engine does not serve this operation yet.
    NotPorted,
    /// A title search that only Python can answer: its index of row names is absent, unreadable or made by other rules,
    /// its answer goes on after one page, or a row is no longer what the index says.
    TitleNames,
    BadFrame,
    HandshakeRequired,
    VersionMismatch,
    Busy,
    /// SQLite refused a read for a reason other than the engine's own interrupt.
    StoreError,
    /// A ported operation serves the vault owner only (plan D3).
    NotOwner,
    /// The connector ceiling may withhold something from this caller, or the door sent no ceiling.
    ConnectorBoundary,
    /// The reply depends on a surface or capability setting the port does not render.
    Surface,
    /// An argument or option the port does not serve.
    ArgsUnported,
    /// The same with the argument's own name, which [`unported`] gives.
    Unported(&'static str),
    /// The grouped REST arguments ask for a search outside the hook's form.
    SearchRestArgsUnported,
    /// A REST search shows a link, as it is written, to a page that no release record can name.
    SearchRestLinksUnported,
    /// A search continuation belongs to the worker's governed projection runtime.
    SearchMoreUnported,
    /// A nonpositive search limit cannot be represented exactly in the query log.
    SearchLimitUnported,
    /// A category or kind search needs an interpretation, option or candidate window the port cannot prove.
    UnitSearchUnported,
    /// The history log or a retained snapshot needs the worker's admission.
    HistoryUnported,
    /// The vault reads from files, not from the store.
    FileMode,
    /// The vault's layout, custody or file tree is one the port does not read.
    VaultLayout,
    /// The worker's held-filesystem probe failed for this vault, so the Python read would not see the
    /// reserved paths it guards, and the engine cannot tell what that read would have decided.
    HeldFs,
    /// Governance state is present that the port does not decide on.
    Governance,
    /// The page has approvals, or whether it has any is not known.
    Approval,
    /// The page has a shape, field or type the port does not render.
    PageUnported,
    /// Another page stands for this Source, or a receipt that says so cannot be checked.
    Replaced,
    /// The shipped note-type pack differs from the one the engine was built with.
    RegistrySkew,
    /// A page waits to be derived, and the reply depends on its derived rows.
    DerivationBehind,
    /// The store has another schema than the one that this engine knows.
    StoreSchema,
    /// The same, and the derivation of a page has failed, so the wait can last.
    DerivationFailed,
    /// The derived rows are of another parser, schema or admission rule than the worker's.
    RowsOutdated,
    /// A vocabulary or a convention changed, and the rows that were read by it are not derived again yet.
    RegistryBehind,
    /// The names that a link resolves by do not cover every page.
    LinksBehind,
    /// The graph holds a page of the reply in another text than the stored one, or not at all.
    GraphBehind,
    /// The units of a page are of another text than the stored one, or not whole.
    UnitsBehind,
    /// The vectors do not say up to which write they are current, or too many writes came after them.
    VectorsBehind,
    /// A committed write waits to be shown by a search or a recall.
    PendingWrites,
    /// Whether a committed write is still in custody is not known.
    CustodyUnknown,
    /// The recall's index or catalogue is not there, or no build of it has finished.
    IndexMissing,
    /// The recall frame does not carry the worker's complete language rules.
    RecallLanguageUnavailable,
    /// The worker's deadline cue has semantics the engine does not implement.
    RecallDeadlineUnported,
    /// The index of anchors has not followed the pages, the project registry or a collection that it could not read.
    IndexBehind,
    /// The catalogue has not followed the pages, or the index that it takes its anchors from.
    CatalogueBehind,
    /// Pages wait for the catalogue to take them in, and it says which.
    EntriesBehind,
    /// The catalogue has no row of a page that the reply depends on.
    EntryMissing,
    /// A page of a skill waits for the catalogue.
    SkillsBehind,
    /// A new collection waits to be published.
    CollectionPending,
    /// The name is not one the port resolves (a title, a stem, an ambiguous or unknown name).
    NameUnresolved,
    /// The citations of the page are ones that the port does not render, or are not ready.
    Citations,
    /// The worker ranks by embeddings in a way that the engine does not carry.
    VectorLane,
    /// The worker ranks pictures by what they show.
    ImageLane,
    /// A record of a small dataset holds what the query asks for, or its index waits for Python.
    DatasetValues,
    /// The people restriction needs a form of search or media membership the engine does not carry.
    PeopleUnported,
    /// The face stores are disabled, unavailable, unreadable or changed since the door admitted the request.
    PeopleStore,
    /// A name has no named group. Python words the refusal.
    PeopleUnknown,
    /// Resolving the complete membership would exceed the search's bounded read.
    PeopleDepth,
    /// The engine is still loading a model or the vectors that the request ranks by.
    Warming,
    /// What the request ranks by does not fit the memory that the worker granted.
    MemoryGrant,
    /// The worker may rerank this search.
    Reranker,
    /// A page's file does not hold the store's bytes yet, and Python names a hit by its file.
    ProjectionBehind,
    /// SQLite would rank by this question for longer than one look at the clock may take (`search::lexical`).
    QuestionTooLong,
    /// A Unicode version can change a search question’s word edges or spelling.
    QuestionUnicodeVersion,
    /// A zero byte is not a literal needle the SQLite port can compare.
    QuestionNul,
    /// The worker’s all-needles expression can exceed SQLite’s expression depth.
    QuestionLiteralLimit,
    /// A spaced word needs a Snowball stemmer that the engine does not carry.
    QuestionStemmer,
    /// The cue may read a non-ASCII number as the requested count.
    QuestionNumericCue,
    /// The collection's storage or schema is one the port does not read.
    CollectionShape,
    /// A row that the reply depends on holds a link, whose text Python derives.
    ProjectedLinks,
    /// The worker's upkeep pass has findings to deliver, which Python serves and records.
    UpkeepDue,
    EpisodeDue,
    /// The due state covers an older commit than the last one that touched a page.
    DueStateBehind,
    /// The door did not say in time, or could not say, what is due on the pages that the recall reaches.
    DueRowsLate,
    /// Python shows the stored links of this unit, or reports that it could not check them.
    UnitLinks,
    /// The page has stored links, and the vocabulary that says what they are cannot be read.
    LinkVocabulary,
    /// A stored link of the page ends at a place that is none of the store's plainly named pages.
    LinkPlace,
    /// The units at an end of a stored link have a form that the port does not read.
    LinkPage,
    /// A stored link leads through a replaced Source, and the way to the page that speaks now is not a plain one.
    LinkCorrection,
    /// More pages link the page than the door decides within one read.
    LinkingPages,
    /// A link spells the path of the page in another letter case, and Python finds the page that it leads to.
    LinkCase,
    /// A link keeps the name of the page as a quoted header writes it, and Python reads it as the name.
    LinkEscaped,
}

macro_rules! named {
    ($($name:literal)*) => { &[$(($name, concat!("args_unported_", $name))),*] };
}

/// What the tools' descriptions offer and the port does not serve, so that the shadow counts each by itself. A name
/// that is not here comes from the caller, and no count may carry it.
const NAMED: &[(&str, &str)] = named!(
    "brief" "categories" "continuation" "detail" "expand_child" "expand_children" "expand_embeds" "filters"
    "include_agent_history" "item_key" "kinds" "links" "mode" "more" "options" "output_format" "pending_write_refs"
    "people" "projects" "query" "relations" "relationship_after" "relationship_limit" "result_level" "timeline" "unit_ref"
    "view"
);

/// The refusal of the argument or option `name`.
pub fn unported(name: &str) -> Reason {
    NAMED.iter().find(|(known, _)| *known == name).map_or(Reason::ArgsUnported, |(_, token)| Reason::Unported(token))
}

impl Serialize for Reason {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(self.as_str())
    }
}

impl Reason {
    /// The wire token; the one place each reason is spelled.
    pub fn as_str(self) -> &'static str {
        match self {
            Reason::IdentityMismatch => "identity_mismatch",
            Reason::StoreClosed => "store_closed",
            Reason::Deadline => "deadline",
            Reason::SavesPending => "saves_pending",
            Reason::NotPorted => "not_ported",
            Reason::TitleNames => "title_names",
            Reason::BadFrame => "bad_frame",
            Reason::HandshakeRequired => "handshake_required",
            Reason::VersionMismatch => "version_mismatch",
            Reason::Busy => "busy",
            Reason::StoreError => "store_error",
            Reason::DoorGone => "door_gone",
            Reason::NotOwner => "not_owner",
            Reason::ConnectorBoundary => "connector_boundary",
            Reason::Surface => "surface",
            Reason::ArgsUnported => "args_unported",
            Reason::Unported(token) => token,
            Reason::SearchRestArgsUnported => "search_rest_args_unported",
            Reason::SearchRestLinksUnported => "search_rest_links_unported",
            Reason::SearchMoreUnported => "search_more_unported",
            Reason::SearchLimitUnported => "search_limit_unported",
            Reason::UnitSearchUnported => "unit_search_unported",
            Reason::HistoryUnported => "history_unported",
            Reason::FileMode => "file_mode",
            Reason::VectorLane => "vector_lane",
            Reason::ImageLane => "image_lane",
            Reason::DatasetValues => "dataset_values",
            Reason::PeopleUnported => "people_unported",
            Reason::PeopleStore => "people_store",
            Reason::PeopleUnknown => "people_unknown",
            Reason::PeopleDepth => "people_depth",
            Reason::Warming => "warming",
            Reason::MemoryGrant => "memory_grant",
            Reason::Reranker => "reranker",
            Reason::ProjectionBehind => "projection_behind",
            Reason::VaultLayout => "vault_layout",
            Reason::HeldFs => "held_fs",
            Reason::Governance => "governance",
            Reason::Approval => "approval",
            Reason::PageUnported => "page_unported",
            Reason::Replaced => "replaced",
            Reason::RegistrySkew => "registry_skew",
            Reason::DerivationBehind => "derivation_behind",
            Reason::StoreSchema => "store_schema",
            Reason::DerivationFailed => "derivation_failed",
            Reason::RowsOutdated => "rows_outdated",
            Reason::RegistryBehind => "registry_behind",
            Reason::LinksBehind => "links_behind",
            Reason::GraphBehind => "graph_behind",
            Reason::UnitsBehind => "units_behind",
            Reason::VectorsBehind => "vectors_behind",
            Reason::PendingWrites => "pending_writes",
            Reason::CustodyUnknown => "custody_unknown",
            Reason::IndexMissing => "index_missing",
            Reason::RecallLanguageUnavailable => "recall_language_unavailable",
            Reason::RecallDeadlineUnported => "recall_deadline_unported",
            Reason::IndexBehind => "index_behind",
            Reason::CatalogueBehind => "catalogue_behind",
            Reason::EntriesBehind => "entries_behind",
            Reason::EntryMissing => "entry_missing",
            Reason::SkillsBehind => "skills_behind",
            Reason::CollectionPending => "collection_pending",
            Reason::NameUnresolved => "name_unresolved",
            Reason::Citations => "citations",
            Reason::QuestionTooLong => "question_too_long",
            Reason::QuestionUnicodeVersion => "question_unicode_version",
            Reason::QuestionNul => "question_nul",
            Reason::QuestionLiteralLimit => "question_literal_limit",
            Reason::QuestionStemmer => "question_stemmer",
            Reason::QuestionNumericCue => "question_numeric_cue",
            Reason::CollectionShape => "collection_shape",
            Reason::ProjectedLinks => "projected_links",
            Reason::UpkeepDue => "upkeep_due",
            Reason::EpisodeDue => "episode_due",
            Reason::DueStateBehind => "due_state_behind",
            Reason::DueRowsLate => "due_rows_late",
            Reason::UnitLinks => "unit_links",
            Reason::LinkVocabulary => "link_vocabulary",
            Reason::LinkPlace => "link_place",
            Reason::LinkPage => "link_page",
            Reason::LinkCorrection => "link_correction",
            Reason::LinkingPages => "linking_pages",
            Reason::LinkCase => "link_case",
            Reason::LinkEscaped => "link_escaped",
        }
    }

    /// A deliberate refusal is `not_served`; anything that went wrong is `error`. Python serves either way.
    pub fn status(self) -> Status {
        match self {
            Reason::BadFrame
            | Reason::HandshakeRequired
            | Reason::VersionMismatch
            | Reason::Busy
            | Reason::StoreError => Status::Error,
            _ => Status::NotServed,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Served,
    NotServed,
    Error,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Op {
    Read,
    Records,
    /// The procedures with approval entries, the one review list that is ported.
    Reviews,
    Recall,
    Search,
}

/// A device and inode pair. A file replaced by rename gets a new one, which is what the window checks.
/// On the wire it is the token `"<dev>:<ino>"`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FileIdentity {
    pub dev: u64,
    pub ino: u64,
}

impl FileIdentity {
    pub fn parse(token: &str) -> Option<FileIdentity> {
        let (dev, ino) = token.split_once(':')?;
        Some(FileIdentity {
            dev: dev.parse().ok()?,
            ino: ino.parse().ok()?,
        })
    }

    pub fn of(path: &Path) -> Option<FileIdentity> {
        use std::os::unix::fs::MetadataExt;
        let metadata = std::fs::metadata(path).ok()?;
        Some(FileIdentity {
            dev: metadata.dev(),
            ino: metadata.ino(),
        })
    }
}

/// The store a request reads, as the worker pinned it when it granted the window.
#[derive(Clone, Debug, Deserialize)]
#[serde(try_from = "WireStore")]
pub struct StoreRef {
    pub root: PathBuf,
    pub store_id: String,
    pub instance_id: String,
    /// The worker's read gate, whose lock the window holds and whose state it reads itself.
    pub gate: GateRef,
    /// Each file the request may open, by its name under `root`, with the identity the worker pinned.
    pub files: BTreeMap<PathBuf, FileIdentity>,
}

/// Where a file lies, and which one it is: a file that is renamed to that path is another one.
pub type Place = (PathBuf, Option<FileIdentity>);

impl StoreRef {
    /// The place of the file `name`. What is kept of its rows between requests is kept under it.
    pub fn place(&self, name: &Path) -> Place {
        (self.root.join(name), self.files.get(name).copied())
    }
}

/// The files of a vault's read gate (`read_gate` in Python).
#[derive(Clone, Debug, Deserialize)]
pub struct GateRef {
    pub lock: PathBuf,
    pub state: PathBuf,
}

#[derive(Debug, Deserialize)]
struct WireStore {
    root: String,
    store_id: String,
    instance_id: String,
    gate: GateRef,
    files: BTreeMap<String, String>,
}

impl TryFrom<WireStore> for StoreRef {
    type Error = &'static str;

    fn try_from(wire: WireStore) -> Result<StoreRef, &'static str> {
        let root = PathBuf::from(wire.root);
        if !root.is_absolute() || !wire.gate.lock.is_absolute() || !wire.gate.state.is_absolute() {
            return Err("a store's paths are absolute");
        }
        let mut files = BTreeMap::new();
        for (name, token) in &wire.files {
            let name = contained(name).ok_or("a store file lies under its root")?;
            files.insert(name, FileIdentity::parse(token).ok_or("a store file has an identity")?);
        }
        Ok(StoreRef {
            root,
            store_id: wire.store_id,
            instance_id: wire.instance_id,
            gate: wire.gate,
            files,
        })
    }
}

/// Who asks, as the door resolved it. Principal resolution is door auth, not an engine stage: the
/// door computes `unrestricted` and `ceiling` with the worker's own functions, and the engine only
/// serves when they leave nothing to withhold.
#[derive(Debug, Deserialize)]
pub struct Principal {
    #[allow(dead_code)] // logged by the door; no decision reads it
    pub kind: String,
    pub is_owner: bool,
    #[allow(dead_code)] // logged by the door; no decision reads it
    pub hash: String,
    /// `raw_protection.is_owner`, `has_unrestricted_access` and `connector_boundary.unrestricted`, all true.
    #[serde(default)]
    pub unrestricted: bool,
    #[serde(default)]
    pub ceiling: Option<Ceiling>,
}

/// `connector_boundary.ceiling` for the caller: what it withholds. Absent means the door did not say.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Ceiling {
    pub denied_scope_ids: Vec<String>,
    pub read_view_scope: Value,
    pub restricts: bool,
}

impl Principal {
    /// The caller may read every page, by the door's own decision: nothing is withheld from it.
    pub fn reads_everything(&self) -> bool {
        self.unrestricted
            && self.ceiling.as_ref().is_some_and(|ceiling| {
                !ceiling.restricts
                    && ceiling.denied_scope_ids.is_empty()
                    && ceiling.read_view_scope.is_null()
            })
    }
}

/// Digests of the non-SQLite inputs. The engine reads a file only at the digest the worker sent.
#[derive(Debug, Deserialize)]
pub struct Digests {
    #[allow(dead_code)] // no ported operation reads the due state
    pub due_state: Option<String>,
    #[allow(dead_code)] // the door re-checks it live (plan D4)
    pub governance: Option<String>,
    #[allow(dead_code)] // the door re-checks it live (plan D4)
    pub access: Option<String>,
    #[allow(dead_code)] // the door re-checks it live (plan D4)
    pub registry: Option<String>,
    /// `connector_boundary.release_stamp` as the door read it; the door re-checks it before the receipt.
    #[serde(default)]
    pub connector_boundary: Option<String>,
}

#[derive(Debug, Deserialize)]
struct WireRequest {
    id: String,
    op: Op,
    args: Value,
    principal: Principal,
    budget_ms: u64,
    guard_reserve_ms: u64,
    store: StoreRef,
    digests: Digests,
    state: Map<String, Value>,
    #[serde(default)]
    answers: bool,
    #[serde(default)]
    rehearsal: bool,
}

/// One read request.
#[derive(Debug)]
pub struct Request {
    pub id: String,
    pub op: Op,
    pub args: Value,
    pub principal: Principal,
    pub budget_ms: u64,
    pub guard_reserve_ms: u64,
    pub store: StoreRef,
    pub digests: Digests,
    pub state: Map<String, Value>,
    /// Whether the client answers a question that the engine asks before it replies.
    pub answers: bool,
    /// Whether a door that starts up asks this for nobody. Then it is in no count.
    pub rehearsal: bool,
}

/// One unit the reply serves, which the door re-decides before the reply leaves (plan D4).
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Record {
    pub path: String,
    pub unit: String,
    pub revision: i64,
    /// The text to decide by, where the reply shows it otherwise.
    pub fragment: String,
    /// The unit is raw content, such as a dataset's values: the door releases it at the full level or not at all.
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub whole: bool,
}

#[derive(Debug, Default, Serialize)]
pub struct Timings {
    pub wall_ms: f64,
    pub cpu_ms: f64,
}

#[derive(Debug, Serialize)]
pub struct Reply {
    pub id: Option<String>,
    pub status: Status,
    pub reason: Option<Reason>,
    /// Ordered as Python orders it, so the door relays the bytes as they are.
    pub reply: J,
    pub records: Vec<Record>,
    pub intents: Vec<J>,
    pub revision: Option<i64>,
    pub timings: Timings,
}

impl Reply {
    pub fn refused(id: Option<String>, reason: Reason, revision: Option<i64>) -> Reply {
        Reply {
            id,
            status: reason.status(),
            reason: Some(reason),
            reply: J::Null,
            records: Vec::new(),
            intents: Vec::new(),
            revision,
            timings: Timings::default(),
        }
    }
}

pub const MAX_ID_CHARS: usize = 128;

/// A file name the window may open: relative, and made only of plain components, so it stays under the root.
fn contained(name: &str) -> Option<PathBuf> {
    let path = Path::new(name);
    let plain = !name.is_empty()
        && path
            .components()
            .all(|part| matches!(part, Component::Normal(_)));
    plain.then(|| path.to_path_buf())
}

impl Request {
    /// Validate a request frame. Any shape the engine cannot rely on is `bad_frame`.
    pub fn parse(frame: Map<String, Value>) -> Result<Request, Reason> {
        let wire: WireRequest =
            serde_json::from_value(Value::Object(frame)).map_err(|_| Reason::BadFrame)?;
        if wire.id.is_empty() || wire.id.chars().count() > MAX_ID_CHARS {
            return Err(Reason::BadFrame);
        }
        Ok(Request {
            id: wire.id,
            op: wire.op,
            args: wire.args,
            principal: wire.principal,
            budget_ms: wire.budget_ms,
            guard_reserve_ms: wire.guard_reserve_ms,
            store: wire.store,
            digests: wire.digests,
            state: wire.state,
            answers: wire.answers,
            rehearsal: wire.rehearsal,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn frame(store_files: Value) -> Map<String, Value> {
        let value = json!({
            "v": 1, "id": "r-1", "op": "read", "args": {"path": "a.md"},
            "principal": {"kind": "owner", "is_owner": true, "hash": "p"},
            "budget_ms": 1000, "guard_reserve_ms": 100,
            "store": {"root": "/state/vault", "store_id": "s", "instance_id": "i",
                      "gate": {"lock": "/run/read-gate.lock", "state": "/run/read-gate.json"}, "files": store_files},
            "digests": {"due_state": null, "governance": "g", "access": null, "registry": null},
            "state": {},
        });
        value.as_object().unwrap().clone()
    }

    #[test]
    fn a_request_names_only_files_under_its_root_by_their_identity() {
        let request = Request::parse(frame(json!({"collections.sqlite": "2049:77"}))).unwrap();
        assert_eq!(request.op, Op::Read);
        assert_eq!(
            request.store.files[Path::new("collections.sqlite")],
            FileIdentity { dev: 2049, ino: 77 }
        );
        for escape in ["../collections.sqlite", "/etc/passwd", "", "a/../../b"] {
            let files = json!({escape: "1:2"});
            assert_eq!(
                Request::parse(frame(files)).unwrap_err(),
                Reason::BadFrame,
                "{escape}"
            );
        }
        for token in ["", "12", "a:b", "1:2:3", "-1:2"] {
            let files = json!({"collections.sqlite": token});
            assert_eq!(
                Request::parse(frame(files)).unwrap_err(),
                Reason::BadFrame,
                "{token}"
            );
        }
    }

    #[test]
    fn a_missing_or_mistyped_field_is_a_bad_frame() {
        let mut missing = frame(json!({}));
        missing.remove("principal");
        assert_eq!(Request::parse(missing).unwrap_err(), Reason::BadFrame);
        let mut negative = frame(json!({}));
        negative.insert("budget_ms".into(), json!(-5));
        assert_eq!(Request::parse(negative).unwrap_err(), Reason::BadFrame);
        let mut unknown = frame(json!({}));
        unknown.insert("op".into(), json!("write"));
        assert_eq!(Request::parse(unknown).unwrap_err(), Reason::BadFrame);
    }

    #[test]
    fn a_refusal_carries_the_wire_names_the_client_reads() {
        let reply = Reply::refused(Some("r-1".into()), Reason::IdentityMismatch, Some(9));
        assert_eq!(
            serde_json::to_value(&reply).unwrap(),
            json!({
                "id": "r-1", "status": "not_served", "reason": "identity_mismatch", "reply": null,
                "records": [], "intents": [], "revision": 9, "timings": {"wall_ms": 0.0, "cpu_ms": 0.0},
            })
        );
        assert_eq!(Reason::StoreError.status(), Status::Error);
    }
}
