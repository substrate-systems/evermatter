//! What Python stores as the result of a committed `create_note` (`note._build_write_feedback`,
//! `mutation_terminal.committed_terminal`).

use super::draft::NamedIn;
use super::relations::{Cited, Direction};
use super::review::{CONNECTIVITY, QUALIFYING, REVIEWED_NONE, TYPED, UNREVIEWED};
use super::rules::{Bound, NewType};
use super::terminal::{none, object, text, texts, Note, Route};
use crate::json::J;
use crate::save::{terminal, Given, Refusal};

/// The most sources that an answer tells the caller to read, and the longest path among them
/// (`source_coverage.COMPILATION_SOURCES_LISTED`, `COMPILATION_PATH_CHARS`).
const MAX_READ: usize = 5;
const MAX_PATH_CHARS: usize = 2_048;

const COUNT_BASIS: &str = "registered relation syntax, including generic associations; not semantic specificity";
const RESOLVE: &str = "resolve or intentionally leave unresolved wikilinks";
const CONNECT: &str = "connect this page now: cite the `Sources/` page it draws from in `sources:`, or link the \
    prior conclusions it builds on — it currently has no outbound connection of any kind";
const CITE: &str = "cite the `Sources/` page this drew from in `sources:` — each entry appends this note's wikilink \
    to that source's `ingested_into:`. A live citing derivative clears the citation backlog; semantic compilation \
    remains unassessed";
/// The call as the public tools spell it. Another door spells it otherwise, and its saves differ here.
const RELATE: &str = "review relation debt with `inspect_memory(operation='connections.suggest_relations')`";
const NOTHING: &str = "no immediate structural follow-up";

/// What connects the new note to the vault, or why it may stand alone.
#[derive(Clone, Copy)]
pub enum Ground<'a> {
    /// These relations do, with what they say of the note.
    Related(&'static str, &'a [(Direction, J)]),
    /// Its prose links to this many pages.
    Linked(usize),
    /// The caller says why, and the receipt keeps it.
    Reviewed { reason: &'a str, receipt: &'a str },
}

/// What the answer takes from the save.
pub struct Saved<'a> {
    pub given: &'a Given,
    pub note: Note<'a>,
    /// The file name without its ending, and without its number.
    pub slug: &'a str,
    pub made: &'a NewType,
    /// What the save tells of the project and of the file name.
    pub warnings: Vec<String>,
    /// What it tells of the links in the text.
    pub unresolved: &'a [String],
    pub named_in: &'a NamedIn,
    /// The pages that the note cites, and what the answer says of each.
    pub cited: &'a [Cited],
    pub rejected: Vec<J>,
    pub ground: Ground<'a>,
    /// Whether the caller said why the note stands alone.
    pub has_reason: bool,
    pub fingerprint: &'a str,
    pub sealed: &'a str,
    pub after: &'a str,
    pub written: &'a [String],
    pub sensitivity: &'a J,
    pub bound: Option<Bound<'a>>,
    /// What it tells of the log whose oldest entries moved.
    pub rotated: Option<String>,
}

/// What an answer says of the domain that filed the page.
pub(super) fn resolution(bound: &Option<Bound>) -> Option<(&'static str, J)> {
    bound.map(|bound| ("vocabulary_resolution", J::obj(bound.map(|(name, value)| (name, J::str(value))))))
}

/// What Python tells the caller of a note without a source, of a type that asks for one.
pub(super) fn unsourced(note_type: &str) -> String {
    format!(
        "no `sources:` cited — frontmatter marks provenance required for {note_type}. If this came from live work with \
         nothing captured, that is an honest empty list; otherwise cite the `Sources/` page it draws from (each entry \
         also appends this note to that source's `ingested_into:`)."
    )
}

impl Saved<'_> {
    pub fn terminal(&self, route: &Route) -> Result<J, Refusal> {
        let side = self.note.side;
        let mut warnings: Vec<String> = self.warnings.iter().chain(self.unresolved).cloned().collect();
        if self.made.needs_sources && self.cited.is_empty() {
            warnings.push(unsourced(&side.note_type));
        }
        warnings.extend(self.rotated.clone());
        if self.has_reason && !matches!(self.ground, Ground::Reviewed { .. }) {
            warnings.push(UNREVIEWED.to_owned());
        }
        let mut leaf = vec![
            ("path", J::str(&side.path)),
            ("ref", J::Str(side.reference(None))),
            ("warnings", texts(&warnings)),
            ("slug", J::str(self.slug)),
            ("write_feedback", self.feedback()),
            ("creation", self.creation(route)?),
        ];
        leaf.extend(resolution(&self.bound));
        leaf.push(("sensitivity", self.sensitivity.clone()));
        let (path, leaf) = (("path", J::str(&side.path)), object(leaf));
        Ok(terminal::committed(self.given, path, warnings.len(), leaf, &[route.mark()]))
    }

    fn creation(&self, route: &Route) -> Result<J, Refusal> {
        let (side, contract) = (self.note.side, self.contract()?);
        let (kind, receipt) = match self.ground {
            Ground::Reviewed { receipt, .. } => (REVIEWED_NONE, Some(receipt)),
            _ => (QUALIFYING, None),
        };
        let draft = object(vec![
            ("draft_id", J::str(&side.id)),
            ("draft_hash", J::str(self.sealed)),
            ("content_fingerprint", J::str(self.fingerprint)),
            ("destination", J::str(&side.path)),
            ("mutated", J::Bool(true)),
            ("relation_disposition", J::str(kind)),
            ("review_reference", text(receipt)),
            ("review_state_current", J::Bool(receipt.is_some())),
            ("resumed_prepared", J::Bool(false)),
            ("written_paths", texts(self.written)),
            ("contract_result", contract.clone()),
        ]);
        let mut creation = vec![
            ("applicability", J::str("full")),
            ("mutated", J::Bool(true)),
            ("written_paths", texts(self.written)),
            ("contract_result", contract),
            ("creation", draft),
        ];
        if let Route::Known(Some(route)) = *route {
            creation.push(("records_routing", route.clone()));
        }
        creation.push(("_relation_advisory_context", self.note.registry()));
        creation.extend(resolution(&self.bound));
        creation.push(("after_hash", J::str(self.after)));
        Ok(object(creation))
    }

    /// `ContractResult.as_dict`, which this command answers whole.
    fn contract(&self) -> Result<J, Refusal> {
        let (mut directions, mut facts, mut review) = (Vec::new(), Vec::new(), (None, None));
        let (kind, signal) = match self.ground {
            Ground::Related(signal, found) => {
                (directions, facts) = found.iter().cloned().unzip();
                (QUALIFYING, signal)
            }
            Ground::Linked(pages) => {
                directions = vec![Direction::Outbound; pages];
                (QUALIFYING, CONNECTIVITY)
            }
            Ground::Reviewed { reason, receipt } => {
                review = (Some(reason), Some(receipt));
                (REVIEWED_NONE, TYPED)
            }
        };
        let findings = J::Arr(self.note.findings((signal == CONNECTIVITY).then_some(&self.note.rules.untyped)));
        let disposition = object(vec![
            ("kind", J::str(kind)),
            ("satisfied", J::Bool(true)),
            ("current", J::Bool(true)),
            ("qualifying_directions", J::Arr(directions.iter().map(|direction| J::str(direction.name())).collect())),
            ("qualifying_facts", J::Arr(facts)),
            ("rejected_facts", J::Arr(self.rejected.clone())),
            ("actions", none()),
            ("qualifying_signal", J::str(signal)),
            ("review_reason", text(review.0)),
            ("review_reference", text(review.1)),
            ("review_renewed", J::Bool(false)),
        ]);
        let mut contract = self.note.contract("create", findings.clone(), findings)?;
        contract.extend([("relation_disposition", disposition), ("actions", none())]);
        contract.extend(self.note.feedback()?);
        Ok(object(contract))
    }

    /// `note._build_write_feedback`.
    fn feedback(&self) -> J {
        let count = |count: usize| J::Int(count as i64);
        let (cited, NamedIn { kinds, related, targets }) = (self.cited.len(), self.named_in);
        // The type, the status and the name of a new page never spare it a link, and `draft` gives back one whose tags do.
        let is_alone = *related == [0, 0] && targets[1] == 0;
        let mut next = Vec::new();
        next.extend((!self.unresolved.is_empty()).then_some(RESOLVE));
        next.extend((cited == 0).then_some(if targets[0] == 0 { CONNECT } else { CITE }));
        next.extend(is_alone.then_some(RELATE));
        if next.is_empty() {
            next.push(NOTHING);
        }
        object(vec![
            ("contract", J::str("compiled-note")),
            ("note_type", J::str(&self.note.side.note_type)),
            ("semantic_blocks", object(vec![
                ("total", J::Int(kinds.iter().map(|(_, count)| count).sum())),
                ("by_kind", J::Obj(kinds.iter().map(|(kind, count)| (kind.clone(), J::Int(*count))).collect())),
                ("errors", none()),
                ("warnings", none()),
            ])),
            ("sources", object(vec![
                ("cited", count(cited)),
                ("present", J::Bool(cited > 0)),
                ("backrefs_planned", count(cited)),
                ("required", J::Bool(self.made.needs_sources)),
                ("missing", J::Bool(self.made.needs_sources && cited == 0)),
                ("semantic_compilation", self.readings()),
            ])),
            ("links", object(vec![
                ("body_wikilinks", count(targets[0])),
                ("generic_wikilinks", count(targets[1])),
                ("source_wikilinks", count(cited)),
                ("unresolved_count", count(self.unresolved.len())),
                ("unresolved", texts(self.unresolved)),
            ])),
            ("relations", object(vec![
                ("typed_note", count(related[0])),
                ("typed_block", count(related[1])),
                ("count_basis", J::str(COUNT_BASIS)),
                ("errors", none()),
                ("relation_debt", J::Bool(is_alone)),
            ])),
            ("suggestions", object(vec![
                ("related_pages", J::Int(0)),
                ("computed", J::Bool(false)),
                ("route", call("create_note", vec![
                    ("suggestions", J::Bool(true)),
                    ("response_detail", J::str("full")),
                ])),
            ])),
            ("next_actions", J::Arr(next.into_iter().map(J::str).collect())),
        ])
    }

    /// `source_coverage.compilation_guidance`: the sources to read whole.
    fn readings(&self) -> J {
        let paths = self.cited.iter().map(|cited| &cited.path);
        let paths: Vec<&String> =
            paths.filter(|path| path.chars().count() <= MAX_PATH_CHARS).take(MAX_READ).collect();
        let mut out = vec![("state", J::str("unassessed"))];
        if !paths.is_empty() {
            let read = |path: &&String| {
                call("read_memory", vec![("path", J::str(path.as_str())), ("include_raw", J::Bool(true))])
            };
            let all = J::Arr(paths.iter().map(|path| J::str(path.as_str())).collect());
            out.push(("full_source_reads", J::Arr(paths.iter().map(read).collect())));
            out.push(("preparation_route", call("compile_source", vec![("sources", all)])));
        }
        if paths.len() < self.cited.len() {
            out.push(("truncated", J::Bool(true)));
        }
        object(out)
    }
}

/// A call that the caller may make next.
fn call(tool: &str, args: Vec<(&str, J)>) -> J {
    object(vec![("tool", J::str(tool)), ("args", object(args))])
}
