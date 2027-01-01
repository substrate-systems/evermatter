//! What Python's contract makes of each page that a move changes (`semantic_writes.preflight_move`,
//! `_evaluate_relocation`, `_plan_relocation_lifecycle`): the page itself, the pages whose links follow it, and each
//! note with a relation that now reads otherwise.
//!
//! A page is read twice, in the store as it is and in the store as the move leaves it (`after`). The engine answers for
//! a page only where the same rules let it save a note, and any other page among them gives the call back.

use std::collections::BTreeSet;

use rusqlite::Connection;
use serde_json::json;

use super::after::{after, Written};
use crate::derive::interpret::recognised;
use crate::derive::page::Page;
use crate::derive::parse::Reading;
use crate::derive::resolve::Names;
use crate::derive::value::V;
use crate::edge::text::prepared::Prepared;
use crate::json::J;
use crate::model::PageRef;
use crate::note::existing::Held;
use crate::note::names::Resolver;
use crate::note::page::{check, is_reviewed, read_text, relates, sound_lines, stored, with, Side};
use crate::note::relations::{naming, relating, stored_edges, Direction, Edge, Others, Relations};
use crate::note::review::{base64url, fingerprint, Reviews, Standing, Transition, Version};
use crate::note::stated::stated;
use crate::note::terminal::{none, Note, Saved, MAX_ANSWER_BYTES};
use crate::note::rules::Rules;
use crate::note::{back, clock, is_shared, links, require, units, Vault};
use crate::protocol::Reason::PageUnported;
use crate::save::plan::{Base, Write};
use crate::save::terminal::dashed;
use crate::save::{Refusal, Request};
use crate::sha256::hex_digest;

/// How the token, the lifecycle records and the answer name the save.
pub const OPERATION: &str = "move";

/// One page that the move writes, with its text before and after.
pub struct Changed {
    pub before: String,
    pub after: String,
    /// The text that it has from now on.
    pub text: String,
    /// Whether nothing but links in it changes, though its path does not.
    pub is_relinked: bool,
}

/// One page of the answer.
pub struct Judged {
    pub path: String,
    pub id: String,
    pub contract: J,
    /// Whether a lifecycle record stood there, for a page that gets one.
    pub replaces: Option<bool>,
    pub writes: Vec<Write>,
    pub reads: Vec<(PageRef, Base)>,
}

/// What the store says of a page before the move.
struct Before {
    held: Held,
    after: String,
    /// The text after the move, or None for a page that keeps its bytes.
    text: Option<String>,
    id: String,
    relating: BTreeSet<String>,
    /// For a note that takes reviews: what the store keeps of them, and whether anything connected it.
    reviews: Option<(Reviews, bool)>,
    /// For a page that keeps its bytes: its relations, to tell whether the move changes one.
    facts: Vec<(Direction, J, Vec<String>)>,
}

/// Whether Python's contract has nothing to say of the page: one without a header, outside the folders of notes, in which
/// nobody wrote a unit or a relation. It has no id, and its answer goes by its path.
fn is_plain(page: &Page, rules: &Rules) -> bool {
    let place = page.place;
    let is_beside = !place.routed && !place.structured && place.lane.is_none() && page.skill.is_none();
    let has_header = !matches!(&page.reading.fields, V::Map(fields) if fields.is_empty()) || page.identity.present;
    let has_units = page.reading.semantics.as_ref().is_none_or(|found| {
        recognised(&found.units, &page.inputs.headings).into_iter().next().is_some()
    });
    let is_judged = rules.has_contracts || !rules.registry_findings.is_empty();
    is_beside && place.admitted && !has_header && !has_units && !is_judged && !relates(page) && sound_lines(page)
}

/// `ContractResult.as_dict` of a page of which Python's contract has nothing to say, as an answer holds it.
fn nothing_said() -> J {
    let empty = || J::Obj(Vec::new());
    J::obj([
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
        ("kind_counts", empty()),
        ("category_counts", empty()),
        ("category_feedback", none()),
        ("category_feedback_omitted", J::Int(0)),
        ("relation_disposition", J::Null),
        ("actions", none()),
        ("omitted_counts", empty()),
        ("truncation", J::obj([
            ("byte_budget", J::Int(MAX_ANSWER_BYTES as i64)),
            ("strings_truncated", J::Int(0)),
            ("string_bytes_omitted", J::Int(0)),
            ("nested_items_omitted", J::Int(0)),
            ("budget_items_omitted", J::Int(0)),
        ])),
    ])
}

/// The move, for its judge.
pub struct Question<'a> {
    pub request: &'a Request,
    pub store: &'a Connection,
    pub vault: &'a Vault,
    pub from: &'a str,
    pub to: &'a str,
    /// The page's title, which the move keeps.
    pub title: &'a str,
}

fn facts(relations: &Relations) -> Vec<(Direction, J, Vec<String>)> {
    relations.0.iter().map(|said| (said.direction, said.fact.clone(), said.reasons.clone())).collect()
}

impl Question<'_> {
    /// Every page of the answer, in the order of their paths. `covers` are the pages that a lifecycle record binds.
    pub fn judged(&self, changed: &[Changed], covers: &[PageRef]) -> Result<Vec<Judged>, Refusal> {
        let Question { store, vault, from, to, .. } = *self;
        let (inputs, rules) = (&*vault.inputs, &vault.rules);
        let (mut pages, mut judged) = (Vec::new(), Vec::new());
        {
            let names = Resolver::over(store, inputs, rules)?;
            for page in changed {
                if page.before != from && self.is_plain(page)? {
                    // Its transition is judged as any other, and takes an id of the save that nothing stores.
                    judged.push(Judged {
                        path: page.after.clone(), id: page.after.clone(), contract: nothing_said(), replaces: None,
                        writes: Vec::new(), reads: Vec::new(),
                    });
                    continue;
                }
                pages.push(self.before(&page.before, Some(page), names.names())?.ok_or_else(|| back(PageUnported))?);
            }
            let mut others = relating(store, from, self.title, inputs)?;
            others.extend(naming(store, to, self.title, inputs)?);
            let moved = pages.iter().find(|page: &&Before| page.held.path == from).ok_or_else(|| back(PageUnported))?;
            for Edge { source, target, .. } in &moved.held.edges {
                others.extend([source.0.clone(), target.0.clone()]);
            }
            for path in others.iter().filter(|path| !changed.iter().any(|page| page.before == **path)) {
                pages.extend(self.before(path, None, names.names())?);
            }
        }
        pages.sort_by(|one, other| one.after.cmp(&other.after));
        let hashes: Vec<String> = changed.iter().map(|page| hex_digest(page.text.as_bytes())).collect();
        let written: Vec<Written> = changed.iter().zip(&hashes).map(|(page, sha256)| {
            Written { before: &page.before, after: &page.after, text: &page.text, sha256 }
        }).collect();
        let mut ids = self.request.given.ids();
        let more = after(store, (from, to), &written, || {
            let mut names = Resolver::over(store, inputs, rules)?;
            names.add(to, self.title);
            let mut judged = Vec::new();
            for page in &pages {
                judged.extend(self.after(page, names.names(), covers, &mut ids)?);
            }
            Ok(judged)
        })?;
        judged.extend(more);
        judged.sort_by(|one, other| one.path.cmp(&other.path));
        Ok(judged)
    }

    /// Whether the contract has nothing to say of a page before and after its links follow the move.
    fn is_plain(&self, page: &Changed) -> Result<bool, Refusal> {
        let Question { store, vault, .. } = *self;
        let (inputs, rules) = (&*vault.inputs, &vault.rules);
        let held = stored(store, &page.before)?.ok_or_else(|| back(PageUnported))?;
        for text in [held.text, page.text.clone()] {
            if !with(store, &page.before, text, inputs, |page| Ok(is_plain(page, rules)))? {
                return Ok(false);
            }
        }
        Ok(true)
    }

    /// The page as it stands. None for a page beside the move that Python judges in no move.
    fn before(&self, path: &str, changed: Option<&Changed>, names: &Names) -> Result<Option<Before>, Refusal> {
        let Question { store, vault, .. } = *self;
        let (inputs, rules) = (&*vault.inputs, &vault.rules);
        if changed.is_none() {
            // A path that a relation or a link names, and that no page has any more.
            let Some(held) = stored(store, path)? else { return Ok(None) };
            let is_judged = with(store, path, held.text, inputs, |page| {
                Ok(page.place.placed && page.text_field("type")?.is_some() && is_reviewed(page, rules)?)
            })?;
            if !is_judged {
                return Ok(None);
            }
        }
        let held = Held::load(store, inputs, path.to_owned())?;
        let page = held.page(store, vault, &held.text)?;
        let note = Side::of(&page, rules)?;
        require(!is_shared(store, &note.id, path)?, PageUnported)?;
        let is_reviewed = is_reviewed(&page, rules)?;
        // Python gives the relations of a page that takes no review to nobody.
        let relating = if is_reviewed { relating(store, path, &page.title, inputs)? } else { BTreeSet::new() };
        let mut others = Others::new(store, inputs, rules);
        let own = stated(store, (&page, &note), &relating, names, &mut others)?;
        let edges = held.edges.iter().filter(|edge| is_reviewed || edge.source.0 == path);
        let relations = Relations::of(edges, own, &note, &mut others)?;
        let reviews = is_reviewed.then(|| {
            let print = fingerprint(&note.id, &held.text.stored);
            let was = Version { path, sha256: &held.base.sha256, fingerprint: &print };
            let reviews = Reviews::load(store, rules, &note.id, &was)?;
            let decided = reviews.decision_page(&print)?;
            // Python files a decision for exactly this text again, for the text that the move makes.
            let is_filed = stored(store, decided.as_str())?.is_some();
            require(!is_filed || !changed.is_some_and(|page| page.is_relinked), PageUnported)?;
            let is_connected =
                !relations.connecting().1.is_empty() || links::connecting(store, &page, rules, names)? > 0;
            Ok::<_, Refusal>((reviews, is_connected))
        });
        Ok(Some(Before {
            after: changed.map_or(path, |page| &page.after).to_owned(),
            text: changed.map(|page| page.text.clone()),
            id: note.id.clone(),
            reviews: reviews.transpose()?,
            facts: facts(&relations),
            relating,
            held,
        }))
    }

    fn renamed(&self, path: &str) -> String {
        if path == self.from { self.to } else { path }.to_owned()
    }

    /// The page as the move leaves it, over the store as the move leaves it. None for one that the move does not touch.
    fn after(
        &self, was: &Before, names: &Names, covers: &[PageRef], ids: &mut crate::save::Ids,
    ) -> Result<Option<Judged>, Refusal> {
        let Question { store, vault, .. } = *self;
        let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &self.request.given);
        let path = was.after.as_str();
        let place = inputs.place(store, path)?;
        let made: Option<Reading> = was.text.clone().map(|text| read_text(text, place, inputs)).transpose()?;
        let reading = made.as_ref().unwrap_or(&was.held.text);
        let page = Page::new(path, place, reading, inputs)?;
        check(&page, rules)?;
        let (note, units) = (Side::of(&page, rules)?, units(&page)?);
        require(!is_shared(store, &note.id, path)? && note.id == was.id, PageUnported)?;
        // A place that lets the page be reviewed or not may change what Python asks of it.
        require(is_reviewed(&page, rules)? == was.reviews.is_some(), PageUnported)?;
        let relating: BTreeSet<String> = was.relating.iter().map(|path| self.renamed(path)).collect();
        let mut others = Others::new(store, inputs, rules);
        let own = stated(store, (&page, &note), &relating, names, &mut others)?;
        let mut edges = Vec::new();
        for edge in stored_edges(store, &was.held.path)? {
            if was.reviews.is_some() || edge.source.0 == was.held.path {
                let source = (self.renamed(&edge.source.0), edge.source.1);
                edges.push(Edge { source, target: (self.renamed(&edge.target.0), edge.target.1), ..edge });
            }
        }
        let relations = Relations::of(edges.iter(), own, &note, &mut others)?;
        if was.text.is_none() && facts(&relations) == was.facts {
            return Ok(None);
        }
        let prints = [&was.held.text.stored, &reading.stored].map(|text| fingerprint(&note.id, text));
        let mut told = None;
        let mut judged = Judged {
            path: path.to_owned(), id: note.id.clone(), contract: J::Null, replaces: None,
            writes: Vec::new(), reads: Vec::new(),
        };
        if let Some((reviews, was_connected)) = &was.reviews {
            let connecting = relations.connecting();
            let connected = if connecting.1.is_empty() { links::connecting(store, &page, rules, names)? } else { 0 };
            let standing =
                Standing::of(store, reviews, connecting, connected, &prints[1], None, || Ok(*was_connected))?;
            let is_needless = matches!(
                &standing,
                Standing::Related { is_review_needless: true, .. } | Standing::Linked { is_review_needless: true, .. }
            );
            // The advice about a review of exactly this text has other words.
            require(was.text.is_some() || !is_needless && reviews.current.is_none(), PageUnported)?;
            if was.text.is_some() {
                let [now, _] = clock(given)?;
                let id = dashed(ids.take()?)?;
                let sides = [
                    Version { path: &was.held.path, sha256: &was.held.base.sha256, fingerprint: &prints[0] },
                    Version { path, sha256: &page.source_hash, fingerprint: &prints[1] },
                ];
                // `_existing_transition_token`: a move names the path that it leaves, and no stamp.
                let bound = json!({
                    "version": 1, "history_at": now, "transition_id": id, "operation": OPERATION,
                    "path": was.held.path, "before_hash": sides[0].sha256, "after_hash": sides[1].sha256,
                    "exomem_version": given.release,
                });
                let token = base64url(bound.to_string().as_bytes());
                let [before, after] = sides;
                let transition = Transition {
                    at: &now, now: &now, id: &id, operation: OPERATION, before, after, day: &given.day, relations: None,
                    release: &given.release,
                };
                // Python writes the record of a move without the server's time.
                let mut slot = transition.slot(&note, &token, &standing);
                slot.remove("provenance_server_at");
                judged.writes.push(Write::Prepared {
                    page: reviews.slot_page()?,
                    base: reviews.slot.clone(),
                    record: Prepared::new(slot, covers.to_vec()),
                });
                judged.reads.extend(reviews.read());
                judged.replaces = Some(reviews.slot.is_some());
            }
            told = Some(standing);
        }
        let saved = Saved {
            operation: OPERATION,
            note: Note { rules, inputs, side: &note, units: &units },
            after: &page.source_hash,
            written: Vec::new(),
            standing: told.as_ref().map(|standing| (standing, judged.replaces == Some(false))),
            relations: &relations,
            token: "",
        };
        judged.contract = saved.contract()?;
        Ok(Some(judged))
    }
}
