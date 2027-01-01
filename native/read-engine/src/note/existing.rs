//! A save that changes one stored note (`semantic_writes.preflight_existing`, `commit_existing`): what the note says
//! before and after it, what is stored beside the new text, and the part of the answer that every such save has.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use rusqlite::Connection;

use super::names::waiting;
use super::page::{self, check, check_edited, fingerprint, own_type, stored, Side};
use super::relations::{relating, stored_edges, unit_at, Added, Edge, Others, Relations};
use super::review::{self, Previewed, Reviews, Standing, Transition, Version};
use super::rules::Rules;
use super::stated::{rows, stated, Row};
use super::terminal::{self, name, Note, Route};
use super::{back, clock, intents, is_reserved, is_shared, links, require, units, Vault};
use crate::derive::inputs::Inputs;
use crate::derive::land::unit_key;
use crate::derive::page::Page;
use crate::derive::parse;
use crate::derive::resolve::Names;
use crate::derive::units::{Form, Unit};
use crate::derive::work;
use crate::edge::text::history::{Affected, Change, HistoryEntry};
use crate::edge::text::prepared::Prepared;
use crate::edge::text::{Body, SharedEdit};
use crate::json::J;
use crate::model::{HistoryId, Landing, PageRef, UnitId};
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported};
use crate::save::plan::{Base, Plan, Stage, Write};
use crate::save::rotation::rotate;
use crate::save::terminal::{committed, dashed};
use crate::save::{Ids, Refusal, Request};

/// The stored note that a save changes.
pub struct Held {
    pub path: String,
    pub base: Base,
    pub text: parse::Reading,
    pub(crate) edges: Vec<Edge>,
}

/// The new text of the note.
pub struct New {
    pub body: Body,
    pub text: parse::Reading,
}

impl Held {
    pub fn load(store: &Connection, inputs: &Inputs, path: String) -> Result<Held, Refusal> {
        let held = stored(store, &path)?.ok_or_else(|| back(NameUnresolved))?;
        let text = reading(store, inputs, &path, held.text)?;
        let edges = stored_edges(store, &path)?;
        Ok(Held { path, base: held.base, text, edges })
    }

    /// The note with a new text, which keeps its title: a new one gives the file another name. The first heading is
    /// the title only of a page whose header names none.
    pub fn with(&self, store: &Connection, inputs: &Inputs, body: Option<Body>) -> Result<New, Refusal> {
        let body = body.ok_or_else(|| back(PageUnported))?;
        let text = std::str::from_utf8(body.bytes()).map_err(|_| back(PageUnported))?.to_owned();
        let text = reading(store, inputs, &self.path, text)?;
        let title = |text: &parse::Reading| {
            Ok::<_, Refusal>(parse::declared_title(&text.fields, false)?.or_else(|| parse::first_heading(&text.body)))
        };
        require(title(&self.text)? == title(&text)?, PageUnported)?;
        Ok(New { body, text })
    }

    /// The note as one of its two texts gives it.
    pub fn page<'a>(
        &'a self,
        store: &Connection,
        vault: &'a Vault,
        text: &'a parse::Reading,
    ) -> Result<Page<'a>, Refusal> {
        let page = self.unchecked(store, vault, text)?;
        check(&page, &vault.rules)?;
        Ok(page)
    }

    /// The same for a save that edits the text, which may also be that of a skill.
    pub fn edited_page<'a>(
        &'a self,
        store: &Connection,
        vault: &'a Vault,
        text: &'a parse::Reading,
    ) -> Result<Page<'a>, Refusal> {
        let page = self.unchecked(store, vault, text)?;
        check_edited(&page, &vault.rules)?;
        Ok(page)
    }

    fn unchecked<'a>(
        &'a self,
        store: &Connection,
        vault: &'a Vault,
        text: &'a parse::Reading,
    ) -> Result<Page<'a>, Refusal> {
        let place = vault.inputs.place(store, &self.path)?;
        Ok(Page::new(&self.path, place, text, &vault.inputs)?)
    }

    /// Whether a relation says already that another claim replaced this unit of the note.
    pub fn is_replaced(&self, name: &str, rules: &Rules) -> bool {
        self.edges.iter().any(|edge| {
            let (path, unit) = &edge.target;
            rules.replacement.relations.contains(&edge.label) && *path == self.path && unit.as_deref() == Some(name)
        })
    }
}

/// A unit that a save drops, or only the names of it that it drops.
pub type Dropped<'a> = (&'a Unit, Option<HashSet<&'a str>>);

/// What of the units `before` the units `after` leave out (`unit_references.removed_names`). Refuses to drop a unit
/// that `related` names.
pub fn dropped<'a>(
    before: &[&'a Unit],
    after: &[&'a Unit],
    related: &HashSet<&str>,
) -> Result<Vec<Dropped<'a>>, Refusal> {
    work::add(before.len() + after.len());
    let mut kept = HashMap::<&str, Vec<&Unit>>::new();
    for (unit, anchor) in after.iter().filter_map(|unit| Some((unit, unit.anchor.as_deref()?))) {
        kept.entry(anchor).or_default().push(unit);
    }
    let mut dropped = Vec::new();
    for (unit, anchor) in before.iter().filter_map(|unit| Some((*unit, unit.anchor.as_deref()?))) {
        let [kept] = kept.get(anchor).map_or(&[][..], Vec::as_slice) else {
            require(!related.contains(anchor), PageUnported)?;
            dropped.push((unit, None));
            continue;
        };
        let names: HashSet<&str> = match kept.form {
            Form::Compact => HashSet::from([anchor]),
            Form::Rich => kept.block_names.iter().map(String::as_str).collect(),
        };
        work::add(names.len() + unit.block_names.len());
        let lost = unit.block_names.iter().map(String::as_str).filter(|name| !names.contains(name));
        let lost: HashSet<_> = lost.collect();
        if !lost.is_empty() {
            dropped.push((unit, Some(lost)));
        }
    }
    Ok(dropped)
}

/// How many warnings stand at the top of an answer. One in a part of it does not count (`mutation_terminal`).
fn counted(answer: &J) -> usize {
    let J::Obj(fields) = answer else { return 0 };
    let listed = fields.iter().find(|(name, _)| name == "warnings").map(|(_, listed)| listed);
    listed.map_or(0, |listed| if let J::Arr(listed) = listed { listed.len() } else { 0 })
}

fn reading(store: &Connection, inputs: &Inputs, path: &str, text: String) -> Result<parse::Reading, Refusal> {
    let place = inputs.place(store, path)?;
    page::read_text(text, place, inputs)
}

/// The note on both sides of a save.
#[derive(Clone, Copy)]
pub struct Sides<'a> {
    pub request: &'a Request,
    pub store: &'a Connection,
    pub vault: &'a Vault,
    pub held: &'a Held,
    pub before: &'a Page<'a>,
    pub after: &'a Page<'a>,
    /// The note as the save leaves it.
    pub note: Note<'a>,
}

/// What a command does to the note and says of it.
pub struct Edit<'a> {
    /// How the audit rows name the save.
    pub command: &'static str,
    /// How the history, the token and the answer name it.
    pub operation: &'static str,
    /// How the log names it, the time that the log gives it, and what the log says of it.
    pub logged: (&'static str, &'a str, String),
    /// What the header's `updated` says now.
    pub stamp: &'a str,
    /// Why the text changed, as the history entry keeps it.
    pub why: Option<String>,
    /// Why the note has no relation (`unlinked_reason`).
    pub reason: Option<&'a str>,
    /// The preview that the caller commits.
    pub review: Option<&'a Previewed>,
    pub relations: Option<Added>,
    /// Whether `stated::gained` judged the relations that the new text states. Without it the text states no new one.
    pub has_judged: bool,
    /// The unit that had no name before, and the references that led to it.
    pub named: Option<(String, Vec<String>)>,
    /// What the caller learns of the links in the new text, and last that a reason was not needed.
    pub warnings: &'a [String],
    pub archive: Archive,
    /// What Python may add to the answer besides what it adds to every save of a note, and this engine does not find.
    pub advice: &'a [&'a str],
}

/// What names the archive of the log's oldest entries, once the line of this save takes the log past its bound.
pub enum Archive {
    /// The token of the transition does.
    Transition,
    /// The same, and the answer says nothing of the archive.
    UntoldTransition,
    /// This token does.
    Token(String),
    /// This token does, and the answer says nothing of the archive.
    Untold(String),
}

impl Sides<'_> {
    /// Each unit that the save makes, changes, removes or marks as replaced, by its reference
    /// (`compiled_history.plan_entry`).
    fn affected(&self, gained: &[Edge]) -> Result<Vec<Affected>, Refusal> {
        let old = units(self.before)?;
        self.keeps_names(&old)?;
        let prints = |units: &[&Unit]| {
            let print = |unit: &&Unit| {
                Ok((self.note.side.reference(Some(&name(unit)?)), fingerprint(unit)?.to_owned()))
            };
            units.iter().map(print).collect::<Result<BTreeMap<_, _>, Refusal>>()
        };
        let (mut before, mut after) = (prints(&old)?, prints(self.note.units)?);
        let refs: BTreeSet<String> = before.keys().chain(after.keys()).cloned().collect();
        let was_replaced = self.replaced(&old, &[]);
        let is_replaced = self.replaced(self.note.units, gained);
        let touched: BTreeSet<_> = was_replaced.symmetric_difference(&is_replaced).collect();
        let changed = refs.into_iter().filter_map(|unit_ref| {
            let (before, after) = (before.remove(&unit_ref), after.remove(&unit_ref));
            (before != after || touched.contains(&unit_ref)).then_some(Affected { unit_ref, before, after })
        });
        Ok(changed.collect())
    }

    /// The units among `units` that another one on the note replaces (`compiled_history._superseded_refs`).
    fn replaced(&self, units: &[&Unit], gained: &[Edge]) -> BTreeSet<String> {
        let names: HashSet<&str> = units.iter().filter_map(|unit| unit.anchor.as_deref()).collect();
        let is_here = |path: &str, name: &str| path == self.held.path && names.contains(name);
        let replaced = self.held.edges.iter().chain(gained).filter_map(|edge| {
            let (Edge { label, source, target, .. }, name) = (edge, edge.target.1.as_ref()?);
            let is_replacement = self.vault.rules.replacement.relations.contains(label);
            let is_pair = is_here(&source.0, &source.1) && is_here(&target.0, name) && source.1 != *name;
            (is_replacement && is_pair).then(|| self.note.side.reference(Some(name)))
        });
        replaced.collect()
    }

    /// Refuses to drop a unit, or another name of one, that a relation or a link may name, and a name that an earlier
    /// unit had (`unit_references.require_kept`, `require_available_names`).
    fn keeps_names(&self, before: &[&Unit]) -> Result<(), Refusal> {
        let (Sides { store, held, .. }, Note { side: note, units, .. }) = (*self, self.note);
        let ends = held.edges.iter().flat_map(|Edge { source, target, .. }| {
            [(&source.0, Some(source.1.as_str())), (&target.0, target.1.as_deref())]
        });
        let related = ends.filter_map(|(path, name)| name.filter(|_| *path == held.path)).collect();
        let dropped = dropped(before, units, &related)?;
        if !dropped.is_empty() {
            // A page whose rows are still to come may hold a link that the store does not know yet.
            require(waiting(store, &self.vault.rules)?.is_empty(), PageUnported)?;
            let dropped: HashMap<_, _> =
                dropped.into_iter().map(|(unit, names)| (unit_key(&held.path, unit), names)).collect();
            let links = "SELECT dst_key, fragment FROM graph_unit_links WHERE target_path = ? AND resolution = 'unit'";
            let mut links = store.prepare(links)?;
            let mut links = links.query([&held.path])?;
            while let Some(link) = links.next()? {
                work::add(1);
                let (key, fragment): (String, String) = (link.get(0)?, link.get(1)?);
                let is_dropped = dropped.get(&key).is_some_and(|names| {
                    names.as_ref().is_none_or(|names| {
                        fragment.strip_prefix('^').is_some_and(|name| names.contains(name))
                    })
                });
                require(!is_dropped, PageUnported)?;
            }
        }
        let names = |units: &[&Unit]| -> BTreeSet<String> {
            units.iter().flat_map(|unit| unit.anchor.iter().chain(&unit.block_names)).cloned().collect()
        };
        for name in names(units).difference(&names(before)) {
            require(!is_reserved(store, note, name)?, ArgsUnported)?;
        }
        Ok(())
    }

    /// Whether something connected the note before the save, also a relation that the save retires.
    fn was_connected(&self, relating: &BTreeSet<String>, names: &Names, others: &mut Others) -> Result<bool, Refusal> {
        let (store, rules) = (self.store, &self.vault.rules);
        let note = Side::of(self.before, rules)?;
        let stated = stated(store, (self.before, &note), relating, names, others)?;
        let relations = Relations::of(stored_edges(store, &self.held.path)?.iter(), stated, &note, others)?;
        Ok(!relations.connecting().1.is_empty() || links::connecting(store, self.before, rules, names)? > 0)
    }

    /// `leaf` makes the command's own answer around the part that every save of a note has, with all that the caller
    /// learns.
    pub fn plan<'a>(
        &'a self,
        names: &Names,
        edit: Edit,
        body: Body,
        mut others: Others<'a>,
        mut ids: Ids<'_>,
        leaf: impl Fn(J, &[String]) -> Result<J, Refusal>,
    ) -> Result<Plan, Refusal> {
        let Sides { request, store, held, .. } = *self;
        let Note { side: note, units, .. } = self.note;
        let (inputs, rules, given) = (&*self.vault.inputs, &self.vault.rules, &request.given);
        require(!is_shared(store, &note.id, &held.path)?, PageUnported)?;
        // The owner sees a change of a profile before it is saved.
        let is_profile = own_type(self.after, rules)?.1.is_profile;
        require(edit.review.is_some() || !is_profile, PageUnported)?;
        // The rules of the caller's reason and of the relations are those of a note that Python asks for a relation.
        // A note that becomes one of them is judged by the reviews it had, which stays with Python.
        let is_reviewed = page::is_reviewed(self.after, rules)?;
        require(!is_reviewed || page::is_reviewed(self.before, rules)?, PageUnported)?;
        let gained = edit.relations.as_ref().map_or(&[][..], |change| &change.edges);
        require(is_reviewed || edit.reason.is_none() && (gained.is_empty() || note.is_eligible), ArgsUnported)?;
        let affected = self.affected(gained)?;
        // Python also judges a relation that the new text states and the old one did not.
        let written = |page: &Page| Ok::<Vec<Row>, Refusal>(rows(page, rules)?.0.iter().map(Row::unplaced).collect());
        require(edit.has_judged || written(self.before)? == written(self.after)?, PageUnported)?;
        // What other pages say of the note stands only in the answer of a note that is reviewed.
        let relating =
            if is_reviewed { relating(store, &held.path, &self.after.title, inputs)? } else { BTreeSet::new() };
        let stated = stated(store, (self.after, note), &relating, names, &mut others)?;
        let retired = edit.relations.iter().flat_map(|change| &change.change.retired);
        let retired: HashSet<&str> = retired.map(|retired| retired.id.0.as_str()).collect();
        let edges = held.edges.iter().filter(|edge| !retired.contains(edge.id.as_str()));
        let edges = edges.filter(|edge| is_reviewed || edge.source.0 == held.path);
        let relations = Relations::of(edges.chain(gained), stated, note, &mut others)?;
        let (route, basis) = rules.routing.advice(store, self.after, units, inputs, rules)?;

        let fingerprints = [self.before, self.after].map(|side| review::fingerprint(&note.id, &side.reading.stored));
        let was = Version { path: &held.path, sha256: &held.base.sha256, fingerprint: &fingerprints[0] };
        let is = Version { path: &held.path, sha256: &self.after.source_hash, fingerprint: &fingerprints[1] };
        let reviewed = is_reviewed.then(|| {
            let reviews = Reviews::load(store, rules, &note.id, &was)?;
            let connecting = relations.connecting();
            let connected =
                if connecting.1.is_empty() { links::connecting(store, self.after, rules, names)? } else { 0 };
            let was_connected = || self.was_connected(&relating, names, &mut others);
            let (after, reason) = (is.fingerprint, edit.reason);
            let standing = Standing::of(store, &reviews, connecting, connected, after, reason, was_connected)?;
            Ok::<_, Refusal>((reviews, standing))
        });
        let reviewed = reviewed.transpose()?;

        let [now, _] = clock(given)?;
        let (at, id) = match edit.review {
            Some(preview) => (preview.at.clone(), preview.id.clone()),
            None => (now.clone(), dashed(ids.take()?)?),
        };
        let transition = Transition {
            at: &at,
            now: &now,
            id: &id,
            operation: edit.operation,
            before: was,
            after: is,
            day: edit.stamp,
            relations: edit.relations.as_ref().map(|change| change.digest.as_str()),
            release: &given.release,
        };
        let token = transition.token();
        // Python refuses a preview of another save.
        require(edit.review.is_none_or(|preview| preview.token == token), ArgsUnported)?;
        let named = |path: &str| PageRef::new(path).ok_or_else(|| back(PageUnported));
        // A save of relations alone keeps the text, so there is no older version of it and no transition between two.
        let is_kept = held.base.sha256 == self.after.source_hash;
        require(!is_kept || edit.named.is_none() && edit.review.is_none(), PageUnported)?;
        let entry = || HistoryEntry::keep(
            Change {
                transition: HistoryId(id.clone()),
                of: named(&held.path)?,
                folder: named(&rules.history)?,
                memory: note.id.clone(),
                at: at.clone(),
                operation: edit.operation.to_owned(),
                after_sha256: self.after.source_hash.clone(),
                units: affected,
                reason: edit.why,
                audience: given.audience.clone(),
                surface: given.surface.clone(),
                binding: J::Null,
                release: given.release.clone(),
            },
            self.before.reading.stored.as_bytes(),
        );
        let entry = (!is_kept).then(entry).transpose()?;
        let title = inputs.layout.relative(held.path.strip_suffix(".md").unwrap_or(&held.path));
        let (operation, second, told) = edit.logged;
        let heading = format!("## [{second}] {operation} | {title}");
        let logged = SharedEdit::Log { heading, text: told, names_trim: false };
        let mut log = vec![Write::Shared { page: named(&rules.log)?, edits: vec![logged] }];
        let archive = match &edit.archive {
            Archive::Transition | Archive::UntoldTransition => &token,
            Archive::Token(token) | Archive::Untold(token) => token,
        };
        let rotated = rotate(store, inputs, &mut log, &rules.log, Some(archive))?;
        let covers = log.iter().map(Write::page).chain(entry.as_ref().map(HistoryEntry::page)).cloned().collect();
        let (mut writes, mut lifecycle) = (Vec::new(), None);
        if let Some((_, standing)) = reviewed.as_ref().filter(|_| is_kept) {
            require(!matches!(standing, Standing::Stated { .. }), PageUnported)?;
        } else if let Some((reviews, standing)) = &reviewed {
            if let Standing::Stated { page, body } = standing {
                writes.push(Write::State { page: page.clone(), base: None, body: body.clone() });
            }
            writes.push(Write::Prepared {
                page: reviews.slot_page()?,
                base: reviews.slot.clone(),
                record: Prepared::new(transition.slot(note, &token, standing), covers),
            });
            lifecycle = Some(if reviews.slot.is_none() { "new" } else { "replace_committed" });
        }
        writes.extend(log);
        let (page, base) = (named(&held.path)?, held.base.clone());
        writes.extend(match entry {
            None => vec![Write::Kept { page, base }],
            Some(entry) => {
                vec![Write::History(entry), Write::Replace { page, base, body, kept_by: HistoryId(id.clone()) }]
            }
        });

        let saved = terminal::Saved {
            operation: edit.operation,
            note: self.note,
            after: &self.after.source_hash,
            written: writes.iter().map(|write| write.page().as_str().to_owned()).collect(),
            standing: reviewed.as_ref().map(|(_, standing)| standing),
            lifecycle,
            relations: &relations,
            token: &token,
        };
        let mut warnings = edit.warnings.to_vec();
        if let Some(rotated) = rotated.filter(|_| !matches!(edit.archive, Archive::Untold(_) | Archive::UntoldTransition)) {
            // Python looks at the caller's reason once the log is planned.
            let last = usize::from(warnings.last().is_some_and(|last| last == review::UNREVIEWED));
            warnings.insert(warnings.len() - last, rotated);
        }
        let answer = |route: &Route| -> Result<J, Refusal> {
            let leaf = leaf(saved.semantic(route)?, &warnings)?;
            Ok(committed(given, ("path", J::str(&note.path)), counted(&leaf), leaf, &[route.mark()]))
        };
        let known = answer(&Route::Known(route.as_ref()))?;
        // The turn does not wait for a new comparison. It only looks whether the rows still stand.
        let moved = if basis.is_empty() { J::Null } else { answer(&Route::Moved)? };
        let records = (!basis.is_empty()).then_some(Stage::Routing(basis));
        let mut reads = Vec::new();
        let change = edit.relations.map(|change| {
            reads.extend(change.reads);
            change.change
        });
        reads.extend(reviewed.as_ref().and_then(|(reviews, _)| reviews.read()));
        // The commit gives the old references to the unit that a relation registers at this place, if there is one.
        let landing = edit.named.map(|(name, old_refs)| {
            let unit = unit_at(note, &name, UnitId(ids.take()?.to_owned()))?;
            Ok::<_, Refusal>(Landing { unit, old_refs })
        });
        let landing = landing.transpose()?;
        Ok(Plan {
            operation: edit.command.to_owned(),
            writes,
            reads,
            relations: change,
            landings: landing.into_iter().collect(),
            entities: rules.entities.clone(),
            meta: Vec::new(),
            records,
            derived: Some(self.vault.inputs.clone()),
            collection_free: true,
            governed: Some(self.note.side.path.clone()),
            intents: {
                let named = links::named_before(Some(self.before), self.after, rules, names)?;
                intents(edit.advice, self.note.side, named)
            },
            finish: Box::new(move |committed| if committed.records == J::Bool(false) { moved } else { known }),
        })
    }
}
