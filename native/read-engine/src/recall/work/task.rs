//! The pages that lead the agent to the work which the turn asks for, with their links (`context_task.compile_context`
//! over `working_set.task_candidates`).
//!
//! Three readings find them among the catalogue's pages: the words of the turn, its vector, and the units of a method.
//! A Records collection whose claims the turn covers leads before them. A replaced Source is no page of the catalogue
//! (`catalogue::world`), so it neither leads nor counts for how rare a word is.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::asked::Asked;
use crate::recall::handed::{Listed, Reached};
use crate::recall::map::{length, Reserve};
use crate::recall::parts::{self, Draft, Part};
use crate::recall::reach::{names, placed, select, Budget, Reach};
use crate::recall::state::States;
use crate::recall::text::bare;
use crate::recall::{pyjson, tokens, Recall};
use crate::records::{header_text, header_value, PENDING_CREATE};
use crate::search::query::space;
use crate::search::rank::{calendar_day, fuse};
use crate::search::words;
use crate::sha256;
use crate::yaml::Y;

use super::links::{Basis, Reasons};
use super::near::{Reading, Recordings};
use super::ordering::Ordering;
use super::packing::{pack, Item, Lead, Link, Packed};
use super::routing::{Target, Vocabulary};
use super::skills::Modes;
use super::{links, methods, near, ordering};

/// `read_engine_recall_work._task_context`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    /// How many pages may lead (`context_task.MAX_CANDIDATES`).
    most: usize,
    /// What a lead tells the agent, and the line that a block with links ends with.
    advice: String,
    links_advice: String,
    /// How much of a long turn the readings ask for (`working_set_runtime.material_term_budget`).
    most_units: usize,
    most_stems: usize,
    claims: Vocabulary,
    notes: ordering::Rules,
    recordings: near::Rules,
    links: links::Rules,
    /// None where the units of a method are not told by the shared registry alone.
    methods: Option<methods::Methods>,
    skills: Skills,
    /// The identities of the pages that a person approved or refused as a method (`procedure_approval.listed_refs`).
    decided: HashSet<String>,
}

/// How a skill leads (`vault_skills`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Skills {
    /// The name of the kind.
    kind: String,
    modes: Modes,
}

pub struct Task {
    rules: Rules,
    methods: methods::Methods,
}

/// The parts of the block's gaps that this port meets.
const TRUNCATED: &str = "lane_truncated";
const FAILED: &str = "lane_failed";
const ROOM: &str = "budget";
/// More orders of the pages that score alike than this cost more than Python's own answer.
const ORDERS: usize = 24;

pub fn admit(asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    // A model may choose the methods and order the leads, and a held token has methods to check again.
    if asked.host.judged {
        return Err(Reason::NotPorted);
    }
    asked.refuse(&["continuity"])?;
    let mut rules: Rules = parts::rules(sent)?;
    let methods = rules.methods.take().ok_or(Reason::NotPorted)?;
    Ok(Box::new(Task { rules, methods }))
}

/// Whose words a query has (`conversation`).
const TURN: &str = "turn";
const FOCUS: &str = "focus";

/// What the readings are asked for: the turn, or the agent's own line of what the turn is about.
struct Query<'a> {
    origin: &'static str,
    text: &'a str,
    near: Option<&'a Reading>,
}

/// What the readings of the words of a query found.
struct Worded {
    routed: Option<String>,
    /// The stems that the reading of its words kept.
    said: Vec<String>,
    words: Vec<String>,
    methods: Vec<String>,
}

/// What the readings found.
struct Found {
    /// The pages that lead, best first.
    leads: Vec<String>,
    /// Whose words found each page, in the order in which the readings ran.
    origins: HashMap<String, Vec<&'static str>>,
    /// The collections that the words of a query cover.
    routed: Vec<String>,
    /// The stems of the turn that the reading of its words kept.
    said: HashSet<String>,
    truncated: bool,
}

/// A page that leads, as the packet names it.
struct Named {
    path: String,
    reference: String,
    version: String,
    title: String,
    label: String,
    carrier: Option<String>,
    current: bool,
    item: Item,
}

impl Part for Task {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let Recall { reader, pages, world, search, .. } = recall;
        let rules = &self.rules;
        let allowance = draft.held::<Reserve>()?.0;
        let sliced: HashSet<String> =
            draft.held::<Listed>()?.0.iter().map(|(_, reference)| reference.clone()).collect();
        let covered = |path: &str| {
            sliced.contains(path) || world.carriers.get(path).is_some_and(|carrier| sliced.contains(&carrier.reference))
        };
        let focus = &recall.frame.conversation.focus;
        let said = [(TURN, &recall.asked.turn), (FOCUS, focus)];
        let said: Vec<_> = said.into_iter().filter(|(_, text)| !text.trim_matches(space).is_empty()).collect();
        let mut readings = Vec::new();
        for (origin, text) in &said {
            readings.push(match &recall.meaning {
                Some(meaning) if *origin == TURN => Reading::of(recall, meaning)?,
                Some(meaning) => Reading::of(recall, &meaning.of(text))?,
                None => None,
            });
        }
        let queries: Vec<Query> = said
            .iter()
            .zip(&readings)
            .map(|((origin, text), near)| Query { origin, text: text.as_str(), near: near.as_ref() })
            .collect();
        let found = self.find(recall, &queries)?;
        let mut gaps = Vec::new();
        if found.truncated {
            gaps.push(TRUNCATED);
        }
        let recordings = Recordings {
            recall,
            rules: &rules.recordings,
            types: &rules.notes,
            sliced: &covered,
            limit: rules.most,
            depth: search.ranking.depth(rules.most),
        };
        let outcome = recordings.outcome(recall.meaning.as_ref(), queries.first().and_then(|query| query.near), &found.leads)?;
        let leads = self.named(recall, &found)?;

        let paths: Vec<String> = leads.iter().map(|lead| lead.path.clone()).collect();
        let basis = Basis {
            reader,
            pages,
            graph: &search.graph,
            units: search.units(),
            today: calendar_day(&search.today).ok_or(Reason::BadFrame)?,
            carriers: &world.carriers,
            rules: &rules.links,
        };
        let connected = if paths.is_empty() { Some(Default::default()) } else { basis.connections(&paths)? };
        let gap = connected.is_none().then(|| FAILED.to_owned());
        gaps.extend(connected.is_none().then_some(FAILED));
        let connected = connected.unwrap_or_default();
        let reasons = RefCell::new(Reasons::new(&basis, &paths));
        let packed = pack(
            leads
                .iter()
                .map(|lead| {
                    let mut item = lead.item.clone();
                    let mut links = Vec::new();
                    if let Some(connected) = connected.get(&lead.path) {
                        if connected.omitted > 0 {
                            item.push(("links_omitted".to_owned(), J::Int(connected.omitted as i64)));
                        }
                        if connected.truncated {
                            item.push(("links_truncated".to_owned(), J::Bool(true)));
                        }
                        links.extend(connected.listed.iter().map(|link| {
                            let reasons = &reasons;
                            Link {
                                item: linked(link),
                                title: link.title.clone(),
                                reference: link.reference.clone(),
                                why: Box::new(move || reasons.borrow_mut().of(&lead.path, link)),
                            }
                        }));
                    }
                    let line = length(&format!("{}: {}", lead.label, rules.advice));
                    Lead { item, covered: covered(&lead.path), line, links }
                })
                .collect(),
            allowance,
            length(&rules.links_advice),
        )?;
        let Packed { items, served, cut, chars } = packed;
        gaps.extend(cut.then_some(ROOM));

        let mut reached = Reached { pages: Default::default(), gap };
        for (lead, (_, links)) in leads.iter().zip(&served).filter(|(_, (served, _))| *served) {
            let listed = connected.get(&lead.path).map_or(&[][..], |connected| &connected.listed[..*links]);
            // A page of the slice comes back only to list its links.
            if *links > 0 || !covered(&lead.path) {
                super::record(recall, draft, &lead.path, &lead.reference, format!("{}: {}", lead.label, rules.advice))?;
            }
            reached.pages.insert(lead.path.clone());
            for link in listed {
                super::record(recall, draft, &link.path, &link.reference, link.title.clone())?;
                reached.pages.insert(link.path.clone());
            }
        }
        draft.hold(reached);
        draft.used += chars;
        draft.prose += chars;
        draft.put("task_context", block(items, &gaps, outcome)?)
    }
}

/// The block with its digest.
fn block(items: Vec<J>, gaps: &[&str], outcome: &str) -> Result<J, Reason> {
    let state = match (gaps.is_empty(), items.is_empty()) {
        (false, _) => "partial",
        (true, false) => "ready",
        (true, true) => "empty",
    };
    let missing = gaps.iter().map(|gap| J::obj([("role", J::str("task_context")), ("reason", J::str(*gap))])).collect();
    let off = || J::obj([("state", J::str("disabled"))]);
    let mut block = J::obj([
        ("state", J::str(state)),
        ("candidates", J::Arr(items)),
        ("methods", J::obj([("reset", J::Bool(false)), ("items", J::Arr(Vec::new()))])),
        ("missing", J::Arr(missing)),
        ("interpretation", off()),
        ("method_fit", off()),
        ("cited_recording", J::obj([("outcome", J::str(outcome))])),
    ]);
    let generation = sha256::hex_digest(pyjson::sorted(&block)?.as_bytes())[..32].to_owned();
    if let J::Obj(block) = &mut block {
        block.push(("generation".to_owned(), J::Str(generation)));
    }
    Ok(block)
}

/// A link without its reason, which the packing adds.
fn linked(link: &links::Connection) -> Item {
    let mut item: Item = [
        ("relation", J::str(&link.relation)),
        ("direction", J::str(link.direction)),
        ("origin", J::str(&link.origin)),
        ("target_ref", J::str(&link.reference)),
        ("title", J::str(&link.title)),
        ("tier", J::Int(link.rank)),
    ]
    .into_iter()
    .map(|(key, value)| (key.to_owned(), value))
    .collect();
    if link.ended {
        item.push(("history".to_owned(), J::Bool(true)));
    }
    item
}

impl Task {
    fn find(&self, recall: &Recall, queries: &[Query]) -> Result<Found, Reason> {
        let Recall { reader, pages, world, search, .. } = recall;
        let rules = &self.rules;
        let depth = search.ranking.depth(rules.most);
        let mut worded = Vec::new();
        for query in queries {
            worded.push(self.worded(recall, query.text, depth)?);
        }
        let deeper = worded.iter().any(|one| one.words.len() > depth);
        let words = |one: &Worded| -> Vec<String> { one.words.iter().take(depth).cloned().collect() };
        let methods = |one: &Worded| -> Vec<String> { one.methods.iter().take(rules.most).cloned().collect() };

        let ordering =
            Ordering { reader, states: States { reader, pages, rules: &recall.frame.states }, rules: &rules.notes };
        // Every order of the first query's near pages with every order of the second's.
        let mut orders: Vec<Vec<Vec<String>>> = vec![Vec::new()];
        for query in queries {
            let these = query.near.map_or_else(|| Ok(vec![Vec::new()]), |reading| reading.orders(depth))?;
            orders = orders
                .iter()
                .flat_map(|before| {
                    these.iter().map(|near| {
                        let mut all = before.clone();
                        all.push(near.iter().map(|path| (*path).to_owned()).collect());
                        all
                    })
                })
                .collect();
            if orders.len() > ORDERS {
                return Err(Reason::VectorLane);
            }
        }
        let routed: Vec<String> = worded.iter().filter_map(|one| one.routed.clone()).collect();
        let mut found: Option<Found> = None;
        for near in orders {
            let mut lists: Vec<(&'static str, Vec<String>)> = Vec::new();
            let mut origins: HashMap<String, Vec<&'static str>> = HashMap::new();
            let mut add = |path: &String, origin: &'static str| {
                let origins = origins.entry(path.clone()).or_default();
                if !origins.contains(&origin) {
                    origins.push(origin);
                }
            };
            for ((query, one), near) in queries.iter().zip(&worded).zip(near) {
                one.routed.iter().for_each(|path| add(path, query.origin));
                lists.extend([(query.origin, words(one)), (query.origin, near)]);
            }
            lists.extend(queries.iter().zip(&worded).map(|(query, one)| (query.origin, methods(one))));
            for (origin, list) in &lists {
                list.iter().for_each(|path| add(path, origin));
            }
            let lists: Vec<&[String]> = lists.iter().map(|(_, list)| list.as_slice()).collect();
            let fused = fuse(&lists, &vec![1.0; lists.len()], &search.ranking);
            let mut leading: Vec<String> = Vec::new();
            for path in routed.iter().chain(fused.iter().map(|(path, _)| path)) {
                if world.carriers.contains_key(path) && !leading.contains(path) {
                    leading.push(path.clone());
                }
            }
            let more = leading.len() > rules.most;
            leading.truncate(depth);
            let mut leads = ordering.compiled_first(leading)?;
            leads.truncate(rules.most);
            origins.retain(|path, _| leads.contains(path));
            let this = (leads, origins, deeper || more);
            // Pages that score alike must lead alike in every order, or the worker's own order decides.
            match &found {
                Some(found) if (&found.leads, &found.origins, &found.truncated) != (&this.0, &this.1, &this.2) => {
                    return Err(Reason::VectorLane);
                }
                Some(_) => {}
                None => {
                    let said = queries.iter().zip(&worded).find(|(query, _)| query.origin == TURN);
                    let said = said.map(|(_, one)| one.said.iter().cloned().collect()).unwrap_or_default();
                    let (leads, origins, truncated) = this;
                    found = Some(Found { leads, origins, routed: routed.clone(), said, truncated });
                }
            }
        }
        found.ok_or(Reason::VectorLane)
    }

    /// What the words of a query find. One more page than is read tells that there are others.
    fn worded(&self, recall: &Recall, text: &str, depth: usize) -> Result<Worded, Reason> {
        let Recall { reader, language, world, search, .. } = recall;
        let rules = &self.rules;
        let reach = recall.frame.leads.reach();
        let mut said = tokens::tokens_of(text)?;
        let routed = self.routed(recall, &said)?;
        said.retain(|word| !language.stopword(word));
        let units = words::units(&said.join(" "), true).map_err(|_| Reason::NotPorted)?;
        let budget = Budget { most_units: rules.most_units, most_stems: rules.most_stems, ..reach.budget() };
        // The rarest words of the query, by how many of these documents hold each.
        let rarest = |held: &dyn Fn(&str) -> usize, count: usize| -> Result<Vec<String>, Reason> {
            let (kept, _) = select(&units, &budget, 1, |stem| Ok(held(stem) as i64), || Ok(count as i64))?;
            let mut stems: Vec<String> = Vec::new();
            for stem in kept.into_iter().flat_map(|unit| unit.stems) {
                if !stems.contains(&stem) {
                    stems.push(stem);
                }
            }
            Ok(stems)
        };
        let methods = methods::Rules { vocabulary: search.units().clone(), methods: self.methods.clone() };
        recall.resident.words(reader.conn, recall.store, world, &Arc::new(methods), recall.control, |held| {
            let said = rarest(&|stem| held.pages.frequency(stem), held.pages.len())?;
            let words = held.pages.best(&said, depth + 1, |path| !reach.lists(path), Ord::cmp);
            let mut methods = Vec::new();
            if self.methods.wanted() {
                let said = rarest(&|stem| held.units.frequency(stem), held.units.len())?;
                methods = held.units.best(&said, rules.most + 1)?.iter().map(|path| path.to_string()).collect();
            }
            let words = words.into_iter().map(|(path, _)| path.to_string()).collect();
            Ok(Worded { routed: routed.clone(), said, words, methods })
        })
    }

    /// The Records collection whose claims these words cover, by its manifest's path.
    fn routed(&self, recall: &Recall, said: &[String]) -> Result<Option<String>, Reason> {
        let Recall { reader, world, .. } = recall;
        if !reader.has_table("collections")? {
            return Ok(None);
        }
        // Only the store's own collections have a manifest here.
        if recall.frame.states.records_in_files {
            return Err(Reason::CollectionShape);
        }
        let lost = |_: rusqlite::Error| reader.control.stop_reason().unwrap_or(Reason::StoreError);
        let pending: bool = reader
            .conn
            .prepare_cached(&format!("SELECT EXISTS({PENDING_CREATE})"))
            .and_then(|mut statement| statement.query_row([], |row| row.get(0)))
            .map_err(lost)?;
        if pending {
            return Err(Reason::DerivationBehind);
        }
        let claims = Claims::held(recall, &self.rules.claims)?;
        if claims.known.iter().any(|(path, _)| !world.carriers.contains_key(path)) {
            return Err(Reason::DerivationBehind);
        }
        Ok(self.rules.claims.route(said, &claims.targets).map(|target| target.collection.clone()))
    }

    /// The leads as the packet names them, the ones that the turn names by their title before the others.
    fn named(&self, recall: &Recall, found: &Found) -> Result<Vec<Named>, Reason> {
        let Recall { asked, reader, pages, language, .. } = recall;
        let rules = recall.frame.leads.reach();
        let reach = Reach::new(reader, pages, language, rules, &asked.turn);
        let mut leads: Vec<Named> = Vec::new();
        for path in &found.leads {
            let origins = found.origins.get(path).map(Vec::as_slice).unwrap_or_default();
            let Some(lead) = self.lead(recall, &reach, path, origins)? else { continue };
            // Two pages of one identity lead once.
            if leads.iter().all(|one| (&one.reference, &one.version) != (&lead.reference, &lead.version)) {
                leads.push(lead);
            }
        }
        if leads.len() < 2 {
            return Ok(leads);
        }
        let sentences = placed(&language.subject(&asked.turn))?;
        let mut places = Vec::new();
        for lead in leads {
            let place = if found.routed.contains(&lead.path) {
                0
            } else if lead.current
                && self.rules.notes.compiled(lead.carrier.as_deref())?
                && names(&sentences, &lead.title, rules.window(), Some(&found.said))?
            {
                1
            } else {
                2
            };
            places.push((place, lead));
        }
        places.sort_by_key(|(place, _)| *place);
        Ok(places.into_iter().map(|(_, lead)| lead).collect())
    }

    /// `context_task.project_source`, as an item. None for a skill that is not offered on its own.
    fn lead(&self, recall: &Recall, reach: &Reach, path: &str, origins: &[&str]) -> Result<Option<Named>, Reason> {
        let Recall { pages, world, .. } = recall;
        let Rules { advice, skills, .. } = &self.rules;
        let carrier = world.carriers.get(path).ok_or(Reason::DerivationBehind)?;
        let skill = Some(&carrier.skill).filter(|name| !name.is_empty());
        if skill.is_some() && !skills.modes.offers(&carrier.skill_mode, carrier.class.as_ref()) {
            return Ok(None);
        }
        // An approved page serves its method, and a manifest that names one serves that.
        let id = carrier.reference.rsplit('/').next().unwrap_or_default();
        if self.rules.decided.contains(id) || self.guides(recall, path)? {
            return Err(Reason::NotPorted);
        }
        let page = pages.page(path)?;
        let version = pages.version(path)?;
        let current = reach.current(path)?;
        if current {
            self.whole(recall, path, &version)?;
        }
        let title = bare(&page.title);
        let written = [
            ("ref", J::str(&carrier.reference)),
            ("source_ref", J::str(path)),
            ("origins", J::Arr(origins.iter().map(|origin| J::str(*origin)).collect())),
            ("source_version", J::str(&version)),
            ("reason", J::str(advice)),
            ("read_ref", J::str(path)),
        ];
        let mut item: Item = written.into_iter().map(|(key, value)| (key.to_owned(), value)).collect();
        if !title.is_empty() {
            item.push(("title".to_owned(), J::str(&title)));
        }
        let mut label = title.clone();
        if let Some(name) = skill {
            item.push(("kind".to_owned(), J::str(&skills.kind)));
            item.push(("name".to_owned(), J::str(name)));
            let quoted = serde_json::to_string(name).map_err(|_| Reason::NotPorted)?;
            label = format!("{} {quoted}", skills.kind);
        }
        if let Some(kind) = page.page_type.as_ref().filter(|kind| !kind.is_empty()) {
            item.push(("carrier".to_owned(), J::str(kind)));
        }
        Ok(Some(Named {
            path: path.to_owned(),
            reference: carrier.reference.clone(),
            version,
            title,
            label,
            carrier: page.page_type.clone(),
            current,
            item,
        }))
    }

    /// Whether the page is the manifest of a collection that names a method for what it keeps
    /// (`context_task._declared_methods`).
    fn guides(&self, recall: &Recall, path: &str) -> Result<bool, Reason> {
        if !recall.pages.in_layer(path) {
            return Ok(false);
        }
        let text = manifest(recall, path)?.ok_or(Reason::PageUnported)?;
        let declared = header_value(&text, "capture").ok_or(Reason::CollectionShape)?;
        Ok(declared.is_some_and(|declared| declared != Y::Null))
    }

    /// Refuses a page whose units the worker would read again, or could not read.
    fn whole(&self, recall: &Recall, path: &str, version: &str) -> Result<(), Reason> {
        let Recall { reader, pages, .. } = recall;
        type Read = (Option<bool>, Option<String>);
        let (whole, of): Read = reader
            .conn
            .prepare_cached(
                "SELECT json_extract(structure_json, '$.structural_complete'), \
                 json_extract(structure_json, '$.parent_source_hash') FROM pages WHERE path = ?",
            )
            .and_then(|mut statement| statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))))
            .map_err(reader.fail(Reason::PageUnported))?;
        // The view that the store publishes of a manifest is written in an order of its own.
        let same = pages.in_layer(path) || of.as_deref() == Some(version);
        if whole == Some(true) && same {
            Ok(())
        } else {
            Err(Reason::DerivationBehind)
        }
    }
}

fn manifest(recall: &Recall, path: &str) -> Result<Option<String>, Reason> {
    let Recall { reader, .. } = recall;
    reader
        .conn
        .prepare_cached(
            "SELECT m.manifest_text FROM collections c JOIN collection_manifests m \
             ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version \
             WHERE c.manifest_path = ?",
        )
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::StoreError))
}

/// What each Records collection claims, held by the digest of its manifest: a turn reads the manifests that changed.
#[derive(Default)]
struct Claims {
    known: Vec<(String, String)>,
    targets: Vec<Target>,
}

impl Claims {
    fn held(recall: &Recall, vocabulary: &Vocabulary) -> Result<Arc<Claims>, Reason> {
        static HELD: Mutex<Option<(Vocabulary, Arc<Claims>)>> = Mutex::new(None);
        let Recall { reader, .. } = recall;
        let current: Vec<(String, String)> = reader
            .conn
            .prepare_cached(
                "SELECT c.manifest_path, m.manifest_hash FROM collections c JOIN collection_manifests m \
                 ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version \
                 WHERE c.type_name = 'records' ORDER BY c.manifest_path",
            )
            .and_then(|mut statement| {
                let rows = statement.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?;
                rows.collect()
            })
            .map_err(reader.fail(Reason::StoreError))?;
        let mut held = HELD.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let before =
            held.as_ref().filter(|(by, _)| by == vocabulary).map(|(_, claims)| claims.clone()).unwrap_or_default();
        if before.known == current {
            return Ok(before);
        }
        let mut targets = Vec::new();
        for known in &current {
            if before.known.contains(known) {
                targets.extend(before.targets.iter().find(|target| target.collection == known.0).cloned());
                continue;
            }
            let text = manifest(recall, &known.0)?.ok_or(Reason::StoreError)?;
            let title = header_text(&text, "title").ok_or(Reason::CollectionShape)?;
            let claims = claims(&text)?;
            targets.extend(vocabulary.target(&known.0, &title, claims.iter().map(String::as_str)));
        }
        let claims = Arc::new(Claims { known: current, targets });
        *held = Some((vocabulary.clone(), claims.clone()));
        Ok(claims)
    }
}

/// The words in the lists of a manifest's `claims`. The rules of `match` hold for a page, not for a turn.
fn claims(manifest: &str) -> Result<Vec<String>, Reason> {
    let lists = match header_value(manifest, "claims").ok_or(Reason::CollectionShape)? {
        None | Some(Y::Null) => return Ok(Vec::new()),
        Some(Y::Map(lists)) => lists,
        Some(_) => return Err(Reason::CollectionShape),
    };
    let mut words = Vec::new();
    for (_, list) in lists.into_iter().filter(|(name, _)| name != "match") {
        let Y::Seq(list) = list else { return Err(Reason::CollectionShape) };
        for word in list {
            let Y::Str(word) = word else { return Err(Reason::CollectionShape) };
            words.push(word);
        }
    }
    Ok(words)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A claim that is lost sends the turn to no collection, and the packet does not say that it is missing.
    #[test]
    fn a_manifest_claims_the_words_of_its_lists() {
        let manifest =
            "---\ntitle: Tide log\nclaims:\n  terms: [tide, moon phase]\n  tags:\n    - harbour\n  match:\n    \
                        type: [note]\ncapture: null\n---\n\n# Tide log\n";
        assert_eq!(claims(manifest), Ok(vec!["tide".to_owned(), "moon phase".to_owned(), "harbour".to_owned()]));
        assert_eq!(claims("---\ntitle: Bare\n---\n"), Ok(Vec::new()));
        assert_eq!(claims("---\nclaims: tide\n---\n"), Err(Reason::CollectionShape));
    }

    /// The block's digest is what a caller holds to know it again, so a change of its spelling would resend it.
    #[test]
    fn a_block_says_what_it_lacks() {
        let written =
            |gaps: &[&str], items: Vec<J>| serde_json::to_string(&block(items, gaps, "not_cited").unwrap()).unwrap();
        assert!(written(&[], Vec::new()).starts_with(r#"{"state":"empty","candidates":[],"#));
        assert!(written(&[], vec![J::Null]).starts_with(r#"{"state":"ready","#));
        let cut = written(&[ROOM], vec![J::Null]);
        assert!(cut.starts_with(r#"{"state":"partial","#), "{cut}");
        assert!(cut.contains(r#""missing":[{"role":"task_context","reason":"budget"}]"#), "{cut}");
    }
}
