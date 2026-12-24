//! What a save of a new page that the caller wrote stores and answers (`create_file.create_file`,
//! `semantic_writes.commit_creation`), as the operation `files.create` of the public tool asks for it.

use rusqlite::Connection;

use super::draft::named_page;
use super::file::{draft, Compiled, Draft, Kind, OPERATION, WRITER};
use super::links::repr;
use super::page::stored;
use super::relations::Direction;
use super::review::{CONNECTIVITY, QUALIFYING};
use super::terminal::{none, object, texts, Note, Route};
use super::{back, intents, require, units_in, Vault, ADVICE_SKIPPED};
use crate::derive::units::Unit;
use crate::edge::text::append::grouped;
use crate::edge::text::filed::page;
use crate::edge::text::prepared::Prepared;
use crate::edge::text::SharedEdit;
use crate::json::J;
use crate::protocol::Reason::PageUnported;
use crate::save::plan::{Plan, Write};
use crate::save::{terminal, Given, Refusal, Request};
use crate::source::keeps_links;

/// How the audit rows name the save.
const COMMAND: &str = "manage_memory_file";
/// What an index page says of the vault as a whole.
const ACTIVITY: &str = "## Recent activity";
const COUNTS: &str = "## Counts";

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules) = (&*vault.inputs, &vault.rules);
    let draft = draft(request, &vault, store)?;
    let units = units_in(&draft.reading, inputs)?;
    let mut writes = activity(store, &vault, &draft, &request.given.day)?;
    if let Kind::Compiled(made) = &draft.kind {
        let covers = writes.iter().map(|write| write.page().clone()).collect();
        let record = Prepared::new(made.receipt(&draft.path, &draft.at), covers);
        writes.insert(0, Write::Prepared { page: named_page(&made.receipt_path)?, base: None, record });
    }
    writes.push(Write::Create { page: named_page(&draft.path)?, body: page(&draft.text) });

    let written: Vec<String> = writes.iter().map(|write| write.page().as_str().to_owned()).collect();
    let saved = Saved { given: &request.given, vault: &vault, draft: &draft, units: &units, written: &written };
    let answer = saved.terminal(false)?;
    let moved = if draft.basis.is_empty() { J::Null } else { saved.terminal(true)? };
    let intents = match &draft.kind {
        Kind::Compiled(made) => intents(&[], &made.side, draft.named_before.clone()),
        // Without an identity the page has no reference by which a reminder could name it.
        _ => {
            let skipped = J::Arr(ADVICE_SKIPPED.iter().map(|name| J::str(*name)).collect());
            let named = draft.named_before.as_ref().map(|names| ("named_before", texts(names)));
            vec![J::obj([Some(("advice_skipped", skipped)), named].into_iter().flatten())]
        }
    };
    let entities = rules.entities.clone();
    let basis = draft.basis;
    Ok(Plan {
        operation: COMMAND.to_owned(),
        writes,
        reads: Vec::new(),
        relations: None,
        landings: Vec::new(),
        entities,
        meta: Vec::new(),
        records: Some(Box::new(move |store, _| Ok(J::Bool(basis.stands(store)?)))),
        derived: Some(vault.inputs.clone()),
        collection_free: true,
        intents,
        finish: Box::new(move |committed| if committed.records == J::Bool(false) { moved } else { answer }),
    })
}

/// The lines of the index pages, which name no page without a type, and the line of the log.
fn activity(store: &Connection, vault: &Vault, draft: &Draft, day: &str) -> Result<Vec<Write>, Refusal> {
    let (inputs, rules) = (&*vault.inputs, &vault.rules);
    let bare = draft.path.strip_suffix(".md").unwrap_or(&draft.path);
    let mut pages = Vec::new();
    if !matches!(draft.kind, Kind::Unread) {
        let listing = rules.listing.as_ref().ok_or_else(|| back(PageUnported))?;
        // One more is right only while the pages are as many as Python found.
        listing.check(store)?;
        for page in listing.pages.keys() {
            keeps_links(store, inputs, rules.editor.is_inside, page)?;
        }
        let has = |page: &String| listing.pages.contains_key(page);
        require([&listing.top, &listing.sources, &listing.entities].into_iter().all(has), PageUnported)?;
        let line = format!("- {day} — `{bare}` (Tier 2 create)");
        let mut top = vec![SharedEdit::Recent { section: ACTIVITY.to_owned(), line }];
        let mut count = Vec::new();
        if let Some(token) = &draft.counted.row {
            let rows = listing.rows.get(token).ok_or_else(|| back(PageUnported))?;
            top.extend(rows.iter().map(|row| SharedEdit::Count { section: COUNTS.to_owned(), row: row.clone() }));
            if listing.notes.is_some() {
                let heading = listing.headings.get(token).ok_or_else(|| back(PageUnported))?;
                let row = &draft.counted.below;
                let counted = |heading: &String| SharedEdit::Heading { heading: heading.clone(), row: row.clone() };
                count.extend(heading.iter().map(counted));
            }
        }
        pages.extend([(&listing.top, top), (&listing.sources, vec![])]);
        pages.extend(listing.notes.iter().map(|notes| (notes, std::mem::take(&mut count))));
        pages.push((&listing.entities, vec![]));
    }
    require(stored(store, &rules.log)?.is_some(), PageUnported)?;
    let mut text = format!("> Created via evermatter Tier 2. {} chars.", grouped(draft.text.chars().count()));
    if let Some(field) = &draft.field {
        text.push_str(&format!(" Frontmatter keys: [{}].", repr(field)?));
    }
    let heading = format!("## [{}] {WRITER} | {}", draft.second, inputs.layout.relative(bare));
    pages.push((&rules.log, vec![SharedEdit::Log { heading, text, names_trim: false }]));
    pages.into_iter().map(|(page, edits)| Ok(Write::Shared { page: named_page(page)?, edits })).collect()
}

/// What the answer takes from the save (`CreateFileResult.as_dict`, `CreationCommit.as_dict`).
struct Saved<'a> {
    given: &'a Given,
    vault: &'a Vault,
    draft: &'a Draft,
    units: &'a [&'a Unit],
    written: &'a [String],
}

impl Saved<'_> {
    /// `has_moved` says that a commit moved the rows that the answer on the page's collection rests on.
    fn terminal(&self, has_moved: bool) -> Result<J, Refusal> {
        let (draft, rules) = (self.draft, &self.vault.rules);
        let (applicability, contract, own, route) = match &draft.kind {
            Kind::Compiled(made) => {
                let contract = self.contract(made)?;
                ("full", contract.clone(), self.creation(made, contract), made.route.as_ref())
            }
            Kind::Structural => ("structural", unread(), J::Null, None),
            Kind::Unread => ("not_semantic", unread(), J::Null, None),
        };
        let mut creation = vec![
            ("applicability", J::str(applicability)),
            ("mutated", J::Bool(true)),
            ("written_paths", texts(self.written)),
            ("contract_result", contract),
            ("creation", own),
        ];
        let route = if has_moved { Route::Moved } else { Route::Known(route) };
        if let Route::Known(Some(route)) = route {
            creation.push(("records_routing", route.clone()));
        }
        let registry = J::obj([("vault", J::str(&rules.vault)), ("registry_hash", J::str(&rules.registry))]);
        creation.extend([("_relation_advisory_context", registry), ("after_hash", J::str(&draft.after))]);
        let leaf =
            object(vec![("path", J::str(&draft.path)), ("warnings", none()), ("creation", object(creation))]);
        Ok(terminal::committed(self.given, ("path", J::str(&draft.path)), 0, leaf, &[route.mark()]))
    }

    /// What the answer says of the creation that the receipt binds.
    fn creation(&self, made: &Compiled, contract: J) -> J {
        object(vec![
            ("draft_id", J::str(&made.side.id)),
            ("draft_hash", J::str(&made.sealed)),
            ("content_fingerprint", J::str(&made.fingerprint)),
            ("destination", J::str(&self.draft.path)),
            ("mutated", J::Bool(true)),
            ("relation_disposition", J::str(QUALIFYING)),
            ("review_reference", J::Null),
            ("review_state_current", J::Bool(false)),
            ("resumed_prepared", J::Bool(false)),
            ("written_paths", texts(self.written)),
            ("contract_result", contract),
        ])
    }

    /// `ContractResult.as_dict` of a note that a relation or a link connects.
    fn contract(&self, made: &Compiled) -> Result<J, Refusal> {
        let rules = &self.vault.rules;
        let note = Note { rules, inputs: &self.vault.inputs, side: &made.side, units: self.units };
        let (signal, facts) = &made.connecting;
        let (directions, facts, signal) = if facts.is_empty() {
            (vec![Direction::Outbound; made.linked], Vec::new(), CONNECTIVITY)
        } else {
            let (directions, facts): (Vec<_>, Vec<_>) = facts.iter().cloned().unzip();
            (directions, facts, *signal)
        };
        let findings = J::Arr(note.findings((signal == CONNECTIVITY).then_some(&rules.untyped)));
        let disposition = object(vec![
            ("kind", J::str(QUALIFYING)),
            ("satisfied", J::Bool(true)),
            ("current", J::Bool(true)),
            ("qualifying_directions", J::Arr(directions.iter().map(|direction| J::str(direction.name())).collect())),
            ("qualifying_facts", J::Arr(facts)),
            ("rejected_facts", J::Arr(made.rejected.clone())),
            ("actions", none()),
            ("qualifying_signal", J::str(signal)),
            ("review_reason", J::Null),
            ("review_reference", J::Null),
            ("review_renewed", J::Bool(false)),
        ]);
        let mut contract = note.contract(OPERATION, findings.clone(), findings)?;
        contract.extend([("relation_disposition", disposition), ("actions", none())]);
        contract.extend(note.feedback()?);
        Ok(object(contract))
    }
}

/// `ContractResult.as_dict` of a page without a unit, of which Python asks nothing.
fn unread() -> J {
    let nothing = || J::Obj(Vec::new());
    object(vec![
        ("mode", J::str("precommit")),
        ("operation", J::str(OPERATION)),
        ("findings", none()),
        ("errors", none()),
        ("warnings", none()),
        ("blocking_findings", none()),
        ("should_block", J::Bool(false)),
        ("semantic_unit_count", J::Int(0)),
        ("compact_unit_count", J::Int(0)),
        ("rich_unit_count", J::Int(0)),
        ("kind_counts", nothing()),
        ("category_counts", nothing()),
        ("relation_disposition", J::Null),
        ("actions", none()),
        ("category_feedback", none()),
        ("category_feedback_omitted", J::Int(0)),
    ])
}
