//! What a save of a note that takes the place of an older page stores and answers (`replace.replace`).
//!
//! The note is a new one like that of `create_note`, and its header names the older page. That page stays, and its
//! header names the note (`save::plan::Write::Superseded`). No history entry keeps the older text, as Python keeps none.

use rusqlite::{params, Connection};
use serde::Deserialize;
use serde_json::{Map, Value};

use super::args::{self, NewCall};
use super::create::{activity, ADVICE_SKIPPED};
use super::created::{resolution, unsourced, Ground};
use super::draft::{draft, named_page, Draft, Older};
use super::links::shown_as;
use super::logged::Record;
use super::names::{settled, Resolver};
use super::page::{check, note_type, stored, with, Side, Stored};
use super::relations::{loosely, stored_edges, told, Fact, Reached, CORE, FILE};
use super::review::{QUALIFYING, TYPED, UNREVIEWED};
use super::rules::Rules;
use super::stated::rows;
use super::terminal::{none, object, texts, Note, Route};
use super::{back, intents, is_shared, require, units_in, Vault};
use crate::derive::edges::{FRONTMATTER, NAME_MENTION, WIKILINK};
use crate::derive::inputs::Direction;
use crate::derive::lineage;
use crate::derive::page::Page;
use crate::derive::pyjson::{dumps, UNICODE_COMPACT_SORTED};
use crate::derive::unicode::strip;
use crate::edge::text::prepared::Prepared;
use crate::edge::text::{superseded, SharedEdit};
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported, RegistrySkew, VaultLayout};
use crate::save::plan::{Plan, Stage, Write};
use crate::save::rotation::rotate;
use crate::save::terminal::committed;
use crate::save::{Given, Refusal, Request};
use crate::sha256::hex_digest;

/// What the new note keeps of the older page when the call says nothing of it (`replace.replace`, `held_topics`).
const TOPICS: &str = "topics";

/// How the audit rows name the save, how the log does, and how the receipt and the answer do.
const COMMAND: &str = "replace_memory";
const LOGGED: &str = "replace";
const OPERATION: &str = "replacement";

/// The field of the header with what a page cites, the one relation that an older page and those that name it may have.
const SOURCES: &str = "sources";

/// What the call says besides the words of the new note.
struct Asked<'a> {
    /// The older page, as the caller names it.
    older: String,
    why: String,
    new: NewCall<'a>,
}

/// The public tool's arguments (`public_tools.SupersedeNote`), for the shape alone. `Asked` reads their values, and gives a
/// call back to Python that names a page which is there already (`by`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(dead_code)]
struct Wire {
    note: String,
    by: Option<String>,
    title: Option<String>,
    content: Option<String>,
    why: String,
    #[serde(rename = "type")]
    note_type: Option<String>,
    project: Option<String>,
    projects: Option<Vec<String>>,
    sources: Option<Vec<String>>,
    tags: Option<Vec<String>>,
    fields: Option<Map<String, Value>>,
    unlinked_reason: Option<String>,
    vocabulary_decision: Option<args::VocabularyDecision>,
    preview: Option<bool>,
    detail: Option<args::Detail>,
}

pub(super) fn check_frame(args: &Value) -> Result<(), crate::save::wire::BadField> {
    crate::save::wire::check::<Wire>(args, "args")
}

impl<'a> Asked<'a> {
    fn read(args: &Value, rules: &'a Rules) -> Result<Asked<'a>, Refusal> {
        let new = rules.new.as_ref().ok_or_else(|| back(VaultLayout))?;
        let mut args = args.as_object().cloned().ok_or_else(|| back(ArgsUnported))?;
        let mut take = |name: &str| match args.remove(name) {
            Some(Value::String(text)) if !text.is_empty() => Ok(text),
            _ => Err(back(ArgsUnported)),
        };
        let (older, why) = (take("note")?, take("why")?);
        // `create_note` has fields that this command has not, and Python refuses them here.
        require(!["domain", "sensitivity", "suggest_links"].iter().any(|name| args.contains_key(*name)), ArgsUnported)?;
        // The log would hold a link in another spelling.
        require(args::is_plain(&why, rules) && args::has_plain_lines(&why) && !why.contains("[["), ArgsUnported)?;
        Ok(Asked { older, why: strip(&why).to_owned(), new: args::created(&Value::Object(args), rules, new)? })
    }
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules) = (&*vault.inputs, &vault.rules);
    let asked = Asked::read(&request.args, rules)?;
    settled(store, inputs, rules)?;
    let names = Resolver::over(store, inputs, rules)?;
    let path = names.page(&asked.older)?;
    require(!path.starts_with(&rules.entities), PageUnported)?;
    let held = stored(store, &path)?.ok_or_else(|| back(NameUnresolved))?;
    // The link is the one from before the new note is there.
    let link = shown_as(&path, names.names(), &inputs.layout, &rules.editor)?;
    require(stored_edges(store, &path)?.is_empty(), PageUnported)?;
    let key = inputs.layout.file_key(&path);
    let mut related = store.prepare(
        "SELECT EXISTS (SELECT 1 FROM graph_edges WHERE (dst_page_key = ?1 OR src_key = ?1) AND source_path != ?2 \
         AND origin NOT IN (?3, ?4) AND NOT (origin = ?5 AND source_anchor IS ?6))",
    )?;
    let place = params![key, path, WIKILINK, NAME_MENTION, FRONTMATTER, SOURCES];
    require(!related.query_row(place, |row| row.get::<_, bool>(0))?, PageUnported)?;
    with(store, &path, held.text.clone(), inputs, |page| {
        let older = replaceable(store, page, rules)?;
        // Python also keeps a topic that no registry holds. `args` lets none of those in.
        let sent = request.args.get("fields").and_then(|fields| fields.get(TOPICS));
        require(page.field(TOPICS).is_none() || sent.is_some_and(|topics| !topics.is_null()), PageUnported)?;
        Save { request, store, vault: &vault, page, older: &older, held: &held, link: &link }.plan(asked)
    })
}

/// The older page, if a note may take its place and nothing of it must go over to the note.
fn replaceable(store: &Connection, page: &Page, rules: &Rules) -> Result<Side, Refusal> {
    check(page, rules)?;
    require(!note_type(page, rules)?.1.is_profile, PageUnported)?;
    require(rows(page, rules)?.0.iter().all(|row| row.is_field(SOURCES)), PageUnported)?;
    // The note would keep the classes of the page.
    require(page.field(lineage::FIELD).is_none(), PageUnported)?;
    let side = Side::of(page, rules)?;
    require(!is_shared(store, &side.id, page.path)?, PageUnported)?;
    require(loosely(store, page.path, &page.title, page.inputs)?.is_empty(), PageUnported)?;
    Ok(side)
}

/// A save with the page whose place the note takes.
struct Save<'a> {
    request: &'a Request,
    store: &'a Connection,
    vault: &'a Vault,
    page: &'a Page<'a>,
    older: &'a Side,
    held: &'a Stored,
    /// The text of a link to the older page.
    link: &'a str,
}

impl Save<'_> {
    fn plan(&self, asked: Asked) -> Result<Plan, Refusal> {
        let Save { request, store, vault, page, older, held, link } = *self;
        let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
        let new = rules.new.as_ref().ok_or_else(|| back(VaultLayout))?;
        let mut draft = draft(vault, new, store, given, asked.new, OPERATION, Some(Older { page, link }))?;
        require(!rules.note_type(draft.call.key).is_none_or(|meaning| meaning.is_profile), PageUnported)?;

        let record = self.record(&draft);
        let mut writes = activity(store, vault, &draft, &given.day, record.clone())?;
        let rotated = self.log(&mut writes, &draft, &asked.why, &record)?;
        // Python shows the new page by its path, because its names do not have it yet.
        let successor = inputs.layout.linked(&draft.path, rules.editor.is_inside).to_owned();
        let is_sound = !successor.contains(['"', '\\']);
        require(is_sound && superseded::marked(&held.text, &successor, &draft.second).is_some(), PageUnported)?;
        writes.push(Write::Superseded {
            page: named_page(page.path)?,
            base: held.base.clone(),
            by: named_page(&draft.path)?,
            link: successor,
            second: draft.second.clone(),
        });
        let is_uncited = draft.sources.is_empty();
        let mut gains = Vec::new();
        for (source, base, gain) in std::mem::take(&mut draft.sources) {
            gains.push(Write::Anchors { page: named_page(&source.path)?, base, gains: vec![gain] });
        }
        gains.sort_by(|one, other| one.page().as_str().cmp(other.page().as_str()));
        writes.extend(gains);
        let covers = writes.iter().map(|write| write.page().clone()).collect();
        // The header's relation connects the note, whatever its prose links to.
        let record = Prepared::new(draft.receipt(&Ground::Linked(draft.linked)), covers);
        writes.insert(0, Write::Prepared { page: named_page(&draft.receipt_path)?, base: None, record });
        let (plain, body) = (draft.plain.clone(), draft.body.clone());
        writes.push(Write::Create { page: named_page(&draft.path)?, plain, body });

        let written: Vec<String> = writes.iter().map(|write| write.page().as_str().to_owned()).collect();
        let units = units_in(&draft.reading, inputs)?;
        let saved = Saved {
            given,
            note: Note { rules, inputs, side: &draft.side, units: &units },
            older,
            warnings: self.warnings(&draft, is_uncited, rotated),
            fact: self.fact(&draft)?,
            rejected: std::mem::take(&mut draft.rejected),
            draft: &draft,
            written: &written,
        };
        let answer = saved.terminal(&Route::Known(draft.route.as_ref()))?;
        let moved = if draft.basis.is_empty() { J::Null } else { saved.terminal(&Route::Moved)? };
        let mut intents = intents(&ADVICE_SKIPPED, &draft.side, draft.named_before);
        let logged = J::obj([("tool", J::str(LOGGED)), ("cited_sources", texts(&draft.call.cited))]);
        intents.push(J::obj([("logged", logged)]));
        let basis = draft.basis;
        Ok(Plan {
            operation: COMMAND.to_owned(),
            writes,
            reads: Vec::new(),
            relations: None,
            landings: Vec::new(),
            entities: rules.entities.clone(),
            meta: Vec::new(),
            records: Some(Stage::Routing(basis)),
            derived: Some(vault.inputs.clone()),
            collection_free: true,
            governed: Some(draft.side.path.clone()),
            intents,
            finish: Box::new(move |committed| if committed.records == J::Bool(false) { moved } else { answer }),
        })
    }

    /// What the log keeps below the line of the save.
    fn record(&self, draft: &Draft) -> String {
        let record = Record {
            token: &draft.token,
            kind: "creation",
            path: &draft.path,
            before: None,
            predecessor: Some(&self.page.source_hash),
            after: &draft.after,
            at: &draft.at,
            placement: Some("type_default"),
        };
        record.block([&[], &draft.told], draft.gained.clone())
    }

    /// Puts the line of this save in the place of the one that a new note has in the log. Returns what Python tells of
    /// the log's archive: it plans one for each of the two lines and speaks of the first, which it drops.
    fn log(&self, writes: &mut Vec<Write>, draft: &Draft, why: &str, record: &str) -> Result<Option<String>, Refusal> {
        let Vault { inputs, rules, .. } = self.vault;
        let layout = &inputs.layout;
        let space = if why.is_empty() { "" } else { " " };
        let older = self.page.path.strip_suffix(".md").unwrap_or(self.page.path);
        let text = format!("Supersedes `{older}` via evermatter.{space}{why}").replace('\n', "\n> ");
        let name = layout.relative(&draft.path);
        let heading = format!("## [{}] {LOGGED} | {}", draft.second, name.strip_suffix(".md").unwrap_or(name));
        let line = SharedEdit::Log { heading, text: format!("> {text}{record}"), names_trim: false };
        let log = writes.iter_mut().find(|write| write.page().as_str() == rules.log);
        let Some(Write::Shared { page, edits }) = log else { return Err(back(VaultLayout)) };
        let first = Write::Shared { page: page.clone(), edits: std::mem::replace(edits, vec![line]) };
        let rotates = |writes: &mut Vec<Write>| rotate(self.store, inputs, writes, &rules.log, Some(&draft.token));
        let told = rotates(&mut vec![first])?;
        rotates(writes)?;
        Ok(told)
    }

    /// What the save tells the caller, in Python's order.
    fn warnings(&self, draft: &Draft, is_uncited: bool, rotated: Option<String>) -> Vec<String> {
        let (call, named) = (&draft.call, &draft.named);
        let mut warnings: Vec<String> =
            call.warning.iter().chain(&named.warning).chain(&draft.unresolved).cloned().collect();
        if call.made.needs_sources && is_uncited {
            warnings.push(unsourced(&draft.side.note_type));
        }
        warnings.extend(rotated);
        warnings.extend(call.reason.is_some().then(|| UNREVIEWED.to_owned()));
        warnings
    }

    /// What the answer says of the relation in the note's header, which connects it (`qualify_relation`).
    fn fact(&self, draft: &Draft) -> Result<J, Refusal> {
        let Save { vault, older, link, .. } = *self;
        let (inputs, rules, note) = (&*vault.inputs, &vault.rules, &draft.side);
        let mut fields = inputs.relations.fields.iter().filter_map(|(field, label, direction)| {
            let meaning = inputs.relations.meaning(label, FRONTMATTER)?;
            let replaces = rules.replacement.relations.contains(&meaning.canonical);
            (*direction == Direction::Forward && replaces).then_some((field, label, meaning))
        });
        let (Some((field, label, meaning)), None) = (fields.next(), fields.next()) else {
            return Err(back(RegistrySkew));
        };
        let is_active = meaning.status == CORE && meaning.replacement.is_none() && meaning.findings.is_empty();
        let relation = rules.relations.get(&meaning.canonical).ok_or_else(|| back(RegistrySkew))?;
        require(is_active && relation.unfit_in_header.is_empty(), RegistrySkew)?;
        if let Some(ends) = &relation.endpoints {
            require(ends.subject.contains(&note.role) && ends.object.contains(&older.role), PageUnported)?;
        }
        let stated = draft.reading.fields.get(field).and_then(|value| value.as_str());
        require(stated == Some(&format!("[[{link}]]")), RegistrySkew)?;
        let bound = J::obj([
            ("authored_identity_kind", J::str("exomem_id")),
            ("authored_identity", J::str(&note.id)),
            ("origin", J::str(FRONTMATTER)),
            ("relation", J::str(label)),
            ("raw_target", J::str(link)),
            ("authored_anchor", J::str(field)),
            ("authored_element_identity", J::str(field)),
            ("source_kind", J::str("file")),
            ("reverse", J::Bool(false)),
            ("occurrence", J::Int(1)),
        ]);
        Ok(told(&Fact {
            identity: &hex_digest(dumps(&bound, UNICODE_COMPACT_SORTED).as_bytes()),
            by: note,
            line: None,
            anchor: Some(field),
            kind: FILE,
            label,
            canonical: &meaning.canonical,
            status: CORE,
            relation,
            origin: FRONTMATTER,
            source: (&note.path, Some(note.reference(None))),
            target: (&older.path, Some(older.reference(None))),
            raw_target: link,
            reached: Reached {
                status: "resolved",
                path: Some(older.path.clone()),
                fragment: None,
                alias: None,
                note_type: Some(&older.note_type),
                unit: None,
                kind: FILE,
            },
        }))
    }
}

/// What the answer takes from the save.
struct Saved<'a> {
    given: &'a Given,
    note: Note<'a>,
    older: &'a Side,
    warnings: Vec<String>,
    /// The relation to the older page, and the ones that connect the note to nothing.
    fact: J,
    rejected: Vec<J>,
    draft: &'a Draft<'a>,
    written: &'a [String],
}

impl Saved<'_> {
    fn terminal(&self, route: &Route) -> Result<J, Refusal> {
        let (note, older) = (self.note.side, self.older);
        let mut leaf = vec![
            ("old_path", J::str(&older.path)),
            ("new_path", J::str(&note.path)),
            ("warnings", texts(&self.warnings)),
            ("old_ref", J::Str(older.reference(None))),
            ("new_ref", J::Str(note.reference(None))),
            ("creation", self.creation(route)?),
        ];
        leaf.extend(resolution(&self.draft.call.bound));
        let paths = ("paths", J::Arr(vec![J::str(&older.path), J::str(&note.path)]));
        Ok(committed(self.given, paths, self.warnings.len(), object(leaf), &[route.mark()]))
    }

    fn creation(&self, route: &Route) -> Result<J, Refusal> {
        let (side, draft, contract) = (self.note.side, self.draft, self.contract()?);
        let made = object(vec![
            ("draft_id", J::str(&side.id)),
            ("draft_hash", J::str(&draft.sealed)),
            ("content_fingerprint", J::str(&draft.fingerprint)),
            ("destination", J::str(&side.path)),
            ("mutated", J::Bool(true)),
            ("relation_disposition", J::str(QUALIFYING)),
            ("review_reference", J::Null),
            ("review_state_current", J::Bool(false)),
            ("resumed_prepared", J::Bool(false)),
            ("written_paths", texts(self.written)),
            ("contract_result", contract.clone()),
        ]);
        let mut creation = vec![
            ("applicability", J::str("full")),
            ("mutated", J::Bool(true)),
            ("written_paths", texts(self.written)),
            ("contract_result", contract),
            ("creation", made),
        ];
        if let Route::Known(Some(route)) = *route {
            creation.push(("records_routing", route.clone()));
        }
        creation.push(("_relation_advisory_context", self.note.registry()));
        creation.extend(resolution(&draft.call.bound));
        creation.push(("after_hash", J::str(&draft.after)));
        Ok(object(creation))
    }

    /// `ContractResult.as_dict` of a note that a typed relation connects.
    fn contract(&self) -> Result<J, Refusal> {
        let disposition = object(vec![
            ("kind", J::str(QUALIFYING)),
            ("satisfied", J::Bool(true)),
            ("current", J::Bool(true)),
            ("qualifying_directions", J::Arr(vec![J::str("outbound")])),
            ("qualifying_facts", J::Arr(vec![self.fact.clone()])),
            ("rejected_facts", J::Arr(self.rejected.clone())),
            ("actions", none()),
            ("qualifying_signal", J::str(TYPED)),
            ("review_reason", J::Null),
            ("review_reference", J::Null),
            ("review_renewed", J::Bool(false)),
        ]);
        let findings = J::Arr(self.note.findings(None));
        let mut contract = self.note.contract(OPERATION, findings.clone(), findings)?;
        contract.extend([("relation_disposition", disposition), ("actions", none())]);
        contract.extend(self.note.feedback()?);
        Ok(object(contract))
    }
}
