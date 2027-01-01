//! The pages that lead the agent to the work which the turn asks for, with their links (`context_task.compile_context`
//! over `working_set.task_candidates`).
//!
//! Three readings find them among the catalogue's pages: the words of the turn, its vector, and the units of a method.
//! A Records collection whose claims the turn covers leads before them. A replaced Source is no page of the catalogue
//! (`catalogue::world`), so it neither leads nor counts for how rare a word is.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::sync::Arc;

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::asked::Asked;
use crate::recall::handed::{Listed, Message, Reached};
use crate::recall::map::{length, Reserve};
use crate::recall::parts::{self, Draft, Part};
use crate::recall::reach::{distinct, names, placed, select, Budget, Reach};
use crate::recall::text::bare;
use crate::recall::{pyjson, tokens, Corpora, Recall};
use crate::records::header_value;
use crate::search::links::{page_part, Links};
use crate::search::query::space;
use crate::search::rank::{calendar_day, fuse, StandIns};
use crate::search::words;
use crate::sha256;
use crate::yaml::Y;

use super::links::{Basis, Reasons};
use super::near::{Reading, Recordings};
use super::ordering::Ordering;
use super::packing::{pack, Item, Lead, Link, Packed};
use super::routing::{manifest, Claims};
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
    /// The same of a page that is no longer current, alone and with the page that stands for it now.
    replaced_advice: String,
    replaced_by_advice: String,
    /// How many replacements such a page is followed through.
    most_successors: usize,
    /// How much of a long turn the readings ask for (`working_set_runtime.material_term_budget`).
    most_units: usize,
    most_stems: usize,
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
    let mut rules: Rules = parts::rules(sent)?;
    // A session fetch without a turn stops before discovery, including on a host that uses a model.
    if asked.turn.is_empty() {
        return Ok(Box::new(NoTurn));
    }
    // A model may choose the methods and order the leads.
    if asked.host.judged {
        return Err(Reason::NotPorted);
    }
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
    /// What the block of fitting lines needs to know of these words.
    message: Message,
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
    /// What the readings learnt of the turn.
    message: Message,
}

/// A page that leads, as the packet names it.
struct Named {
    path: String,
    reference: String,
    version: String,
    title: String,
    carrier: Option<String>,
    current: bool,
    /// The path and the reference of the page that replaced it.
    successor: Option<(String, String)>,
    /// The line that the packet serves of it, without its links.
    line: String,
    item: Item,
    /// The turn names the page.
    asked: bool,
}

struct NoTurn;

impl Part for NoTurn {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        if !recall.frame.conversation.focus.is_empty() {
            return Err(Reason::BadFrame);
        }
        draft.hold(Reached { pages: Default::default(), gap: None });
        draft.hold(Message::default());
        draft.put("task_context", block(Vec::new(), &[], None, None)?)
    }
}

impl Part for Task {
    fn warm(&self, recall: &Recall) -> Result<(), Reason> {
        self.corpora(recall, |_| Ok(()))
    }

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
        let mut found = self.find(recall, &queries)?;
        let mut gaps = Vec::new();
        if found.truncated {
            gaps.push(TRUNCATED);
        }
        let recordings = Recordings {
            recall,
            rules: &rules.recordings,
            sliced: &covered,
            limit: rules.most,
            depth: search.ranking.depth(rules.most),
        };
        let mut brought = None;
        let outcome = recordings.outcome(
            recall.meaning.as_ref(), queries.first().and_then(|query| query.near), &found.leads, &mut brought,
        )?;
        let mut displaced = None;
        if let Some(path) = brought {
            if found.leads.len() == rules.most {
                let last = found.leads.pop().ok_or(Reason::BadFrame)?;
                let reference = &world.carriers.get(&last).ok_or(Reason::EntryMissing)?.reference;
                // The report still names the displaced page, so the door must decide its release too.
                super::record(recall, draft, &last, reference, String::new())?;
                displaced = Some(reference.as_str());
                if !found.truncated {
                    gaps.push(TRUNCATED);
                }
            }
            found.origins.insert(path.clone(), vec![TURN]);
            found.leads.push(path);
        }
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
        // Discovery and link placement can both miss the same graph. The packet names that gap once.
        let failed = outcome == near::READ_FAILED || connected.is_none();
        let gap = failed.then(|| FAILED.to_owned());
        gaps.extend(failed.then_some(FAILED));
        let connected = connected.unwrap_or_default();
        let reasons = RefCell::new(Reasons::new(&basis, &paths)?);
        // The other pages that the reason of a link names, by the paths of its lead and of its own page.
        let beside: RefCell<HashMap<(&str, &str), Vec<String>>> = RefCell::default();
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
                            let (reasons, beside) = (&reasons, &beside);
                            Link {
                                item: linked(link),
                                title: link.title.clone(),
                                reference: link.reference.clone(),
                                why: Box::new(move || {
                                    let (why, named) = reasons.borrow_mut().of(&lead.path, link)?;
                                    let of_link = (lead.path.as_str(), link.path.as_str());
                                    beside.borrow_mut().entry(of_link).or_default().extend(named);
                                    Ok(why)
                                }),
                            }
                        }));
                    }
                    Lead { item, covered: covered(&lead.path), named: lead.asked, line: length(&lead.line), links }
                })
                .collect(),
            allowance,
            recall.asked.limit - recall.asked.choice,
            length(&rules.links_advice),
        )?;
        let Packed { items, served, cut, chars } = packed;
        gaps.extend(cut.then_some(ROOM));

        let mut reached = Reached { pages: Default::default(), gap };
        let near = queries.first().is_some_and(|query| query.near.is_some());
        let mut message = Message { near, decided: rules.decided.clone(), ..found.message };
        for (lead, (_, links)) in leads.iter().zip(&served).filter(|(_, (served, _))| *served) {
            let listed = connected.get(&lead.path).map_or(&[][..], |connected| &connected.listed[..*links]);
            // A page of the slice comes back only to list its links.
            if *links > 0 || !covered(&lead.path) {
                super::record(recall, draft, &lead.path, &lead.reference, lead.line.clone())?;
                if let Some((path, reference)) = &lead.successor {
                    super::record(recall, draft, path, reference, String::new())?;
                }
            }
            reached.pages.insert(lead.path.clone());
            message.leads.push(lead.path.clone());
            for link in listed {
                super::record(recall, draft, &link.path, &link.reference, link.title.clone())?;
                reached.pages.insert(link.path.clone());
                for path in beside.borrow().get(&(lead.path.as_str(), link.path.as_str())).into_iter().flatten() {
                    super::record(recall, draft, path, path, String::new())?;
                }
            }
        }
        draft.hold(reached);
        draft.hold(message);
        draft.used += chars;
        draft.prose += chars;
        draft.put("task_context", block(items, &gaps, Some(outcome), displaced)?)
    }
}

/// The block with its digest. It has no `outcome` when no page was looked for.
fn block(items: Vec<J>, gaps: &[&str], outcome: Option<&str>, displaced: Option<&str>) -> Result<J, Reason> {
    let state = match (gaps.is_empty(), items.is_empty()) {
        (false, _) => "partial",
        (true, false) => "ready",
        (true, true) => "empty",
    };
    let missing = gaps.iter().map(|gap| J::obj([("role", J::str("task_context")), ("reason", J::str(*gap))])).collect();
    let off = || J::obj([("state", J::str("disabled"))]);
    let cited = outcome.map(|outcome| {
        let lost = displaced.map(|reference| ("displaced", J::str(reference)));
        ("cited_recording", J::obj([("outcome", J::str(outcome))].into_iter().chain(lost)))
    });
    let mut block = J::obj([
        ("state", J::str(state)),
        ("candidates", J::Arr(items)),
        ("methods", J::obj([("reset", J::Bool(false)), ("items", J::Arr(Vec::new()))])),
        ("missing", J::Arr(missing)),
        ("interpretation", off()),
        ("method_fit", off()),
    ].into_iter().chain(cited));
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
        let Recall { reader, world, search, .. } = recall;
        let rules = &self.rules;
        let depth = search.ranking.depth(rules.most);
        let mut worded = Vec::new();
        for query in queries {
            worded.push(self.worded(recall, query.text, depth)?);
        }
        let deeper = worded.iter().any(|one| one.words.len() > depth);
        // A thread leads as its newest revision, at the best rank that any of its revisions reached.
        let newest = |paths: &mut dyn Iterator<Item = &str>| -> Vec<String> {
            let mut listed: Vec<String> = Vec::new();
            for path in paths.map(|path| world.newest.get(path).map_or(path, String::as_str)) {
                if listed.iter().all(|one| one != path) {
                    listed.push(path.to_owned());
                }
            }
            listed
        };
        let words = |one: &Worded| newest(&mut one.words.iter().take(depth).map(String::as_str));
        let methods = |one: &Worded| newest(&mut one.methods.iter().take(rules.most).map(String::as_str));

        let ordering = Ordering { reader, states: recall.states(), rules: &rules.notes };
        // Every order of the first query's near pages with every order of the second's.
        let mut orders: Vec<Vec<Vec<String>>> = vec![Vec::new()];
        for query in queries {
            let these = query.near.map_or_else(|| Ok(vec![Vec::new()]), |reading| reading.orders(depth))?;
            orders = orders
                .iter()
                .flat_map(|before| {
                    these.iter().map(|near| {
                        let mut all = before.clone();
                        all.push(newest(&mut near.iter().copied()));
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
            let mut lists: Vec<Vec<String>> = Vec::new();
            let mut origins: HashMap<String, Vec<&'static str>> = HashMap::new();
            let mut add = |path: &String, origin: &'static str| {
                let origins = origins.entry(path.clone()).or_default();
                if !origins.contains(&origin) {
                    origins.push(origin);
                }
            };
            for ((query, one), near) in queries.iter().zip(&worded).zip(near) {
                let words = words(one);
                one.routed.iter().chain(&words).chain(&near).for_each(|path| add(path, query.origin));
                lists.extend([words, near]);
            }
            for (query, one) in queries.iter().zip(&worded) {
                let methods = methods(one);
                methods.iter().for_each(|path| add(path, query.origin));
                lists.push(methods);
            }
            let lists: Vec<&[String]> = lists.iter().map(Vec::as_slice).collect();
            let fused = fuse(&lists, &vec![1.0; lists.len()], &StandIns::new(), &search.ranking);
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
                    let message = Message::default();
                    found = Some(Found { leads, origins, routed: routed.clone(), said, truncated, message });
                }
            }
        }
        let mut found = found.ok_or(Reason::VectorLane)?;
        // The turn comes first, and only a turn gets here.
        found.message = worded.into_iter().next().map(|one| one.message).unwrap_or_default();
        Ok(found)
    }

    /// What `read` makes of the words that the engine keeps.
    fn corpora<T>(&self, recall: &Recall, read: impl FnOnce(&Corpora) -> Result<T, Reason>) -> Result<T, Reason> {
        let Recall { reader, world, search, .. } = recall;
        let methods = methods::Rules { vocabulary: search.units().clone(), methods: self.methods.clone() };
        recall.resident.words(reader.conn, recall.store, world, &Arc::new(methods), recall.control, read)
    }

    /// What the words of a query find. One more page than is read tells that there are others.
    fn worded(&self, recall: &Recall, text: &str, depth: usize) -> Result<Worded, Reason> {
        let Recall { language, .. } = recall;
        let rules = &self.rules;
        let reach = recall.frame.leads.reach();
        let mut said = tokens::tokens_of(text)?;
        let routed = Claims::of(recall)?.route(recall.frame.leads.claims(), &said).map(str::to_owned);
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
        self.corpora(recall, |held| {
            let said = rarest(&|stem| held.pages.frequency(stem), held.pages.len())?;
            let words = held.pages.best(&said, depth + 1, |path| !reach.lists(path), Ord::cmp);
            let mut methods = Vec::new();
            if self.methods.wanted() {
                let said = rarest(&|stem| held.units.frequency(stem), held.units.len())?;
                methods = held.units.best(&said, rules.most + 1)?.iter().map(|path| path.to_string()).collect();
            }
            let words = words.into_iter().map(|(path, _)| path.to_string()).collect();
            let pages = held.pages.len();
            let looked_up = units.iter().flat_map(distinct);
            let frequencies: HashMap<String, usize> =
                looked_up.map(|stem| (stem.clone(), held.pages.frequency(stem))).collect();
            let common = frequencies.iter().filter(|(_, held)| budget.common(**held, pages));
            let common = common.map(|(stem, _)| stem.clone()).collect();
            let message = Message { units: units.clone(), pages, frequencies, common, ..Message::default() };
            Ok(Worded { routed: routed.clone(), said, words, methods, message })
        })
    }

    /// The leads as the packet names them, the ones that the turn names by their title before the others.
    fn named(&self, recall: &Recall, found: &Found) -> Result<Vec<Named>, Reason> {
        let Recall { asked, reader, pages, language, .. } = recall;
        let rules = recall.frame.leads.reach();
        let reach = Reach::new(reader, pages, language, rules, &asked.turn, &[]);
        let links = Links::new(reader, pages.silence()?, pages.behind()?, pages.passages).with_files();
        let mut leads: Vec<Named> = Vec::new();
        for path in &found.leads {
            let origins = found.origins.get(path).map(Vec::as_slice).unwrap_or_default();
            let Some(lead) = self.lead(recall, &reach, &links, path, origins)? else { continue };
            // Two pages of one identity lead once, for whatever found either.
            let same = |one: &&mut Named| (&one.reference, &one.version) == (&lead.reference, &lead.version);
            let Some(before) = leads.iter_mut().find(same) else {
                leads.push(lead);
                continue;
            };
            if let Some((_, J::Arr(held))) = before.item.iter_mut().find(|(key, _)| key == "origins") {
                for origin in origins {
                    if !held.iter().any(|one| matches!(one, J::Str(one) if one == origin)) {
                        held.push(J::str(*origin));
                    }
                }
            }
        }
        if leads.len() < 2 {
            return Ok(leads);
        }
        let sentences = placed(&language.subject(&asked.turn))?;
        let mut places = Vec::new();
        for mut lead in leads {
            let named = |window| names(&sentences, &lead.title, window, Some(&found.said));
            let place = if found.routed.contains(&lead.path) {
                0
            } else if lead.current && self.rules.notes.compiled(lead.carrier.as_deref())? && named(usize::MAX)? {
                // Its words may stand anywhere in one sentence. Only those that stand near one another bring it forward.
                if named(rules.window())? { 1 } else { 2 }
            } else {
                3
            };
            lead.asked = place < 3;
            let place = place.min(2);
            places.push((place, lead));
        }
        places.sort_by_key(|(place, _)| *place);
        Ok(places.into_iter().map(|(_, lead)| lead).collect())
    }

    /// `context_task.project_source`, as an item. None for a skill that is not offered on its own.
    fn lead(
        &self,
        recall: &Recall,
        reach: &Reach,
        links: &Links,
        path: &str,
        origins: &[&str],
    ) -> Result<Option<Named>, Reason> {
        let Recall { pages, world, .. } = recall;
        let Rules { advice, skills, .. } = &self.rules;
        let carrier = world.carriers.get(path).ok_or(Reason::EntryMissing)?;
        let skill = Some(&carrier.skill).filter(|name| !name.is_empty());
        if skill.is_some() && !skills.modes.offers(&carrier.skill_mode, carrier.class.as_ref()) {
            return Ok(None);
        }
        if self.guides(recall, path)? {
            return Err(Reason::NotPorted);
        }
        let page = pages.page(path)?;
        let version = pages.version(path)?;
        let current = reach.current(path)?;
        if current {
            self.whole(recall, path, &version)?;
        }
        // Only sources offering methods reach the approval check. A retired page offers no units, and a
        // live skill can offer itself even without units.
        let id = carrier.reference.rsplit('/').next().unwrap_or_default();
        if self.rules.decided.contains(id) && (skill.is_some() || (current && !unitless(recall, path)?)) {
            return Err(Reason::NotPorted);
        }
        let successor = if current { None } else { self.successor(recall, reach, links, path)? };
        let advice = match &successor {
            Some((_, successor)) => {
                let quoted = serde_json::to_string(successor).map_err(|_| Reason::NotPorted)?;
                self.rules.replaced_by_advice.replace("{successor}", &quoted)
            }
            None if current => advice.clone(),
            None => self.rules.replaced_advice.clone(),
        };
        let title = bare(&page.title);
        let written = [
            ("ref", J::str(&carrier.reference)),
            ("source_ref", J::str(path)),
            ("origins", J::Arr(origins.iter().map(|origin| J::str(*origin)).collect())),
            ("source_version", J::str(&version)),
            ("reason", J::str(&advice)),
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
        if !current {
            item.push(("current".to_owned(), J::Bool(false)));
        }
        item.extend(successor.as_ref().map(|(_, successor)| ("successor_ref".to_owned(), J::str(successor))));
        Ok(Some(Named {
            path: path.to_owned(),
            reference: carrier.reference.clone(),
            version,
            title,
            carrier: page.page_type.clone(),
            current,
            successor,
            line: format!("{label}: {advice}"),
            item,
            asked: false,
        }))
    }

    /// The current page at the end of the chain of replacements, by its path and its reference
    /// (`context_task._current_successor`).
    fn successor(
        &self,
        recall: &Recall,
        reach: &Reach,
        links: &Links,
        path: &str,
    ) -> Result<Option<(String, String)>, Reason> {
        let Recall { pages, world, .. } = recall;
        let mut seen = vec![path.to_owned()];
        let mut last = path.to_owned();
        while let Some(link) = pages.page(&last)?.superseded_by.first() {
            if seen.len() > self.rules.most_successors {
                return Ok(None);
            }
            match links.target(page_part(link), |_| Ok(true))? {
                Some(next) if !seen.contains(&next) => {
                    // A correction can silence even an intermediate Source. Never follow it to a visible page.
                    if !pages.speaks(&next)? {
                        return Err(Reason::Replaced);
                    }
                    if !pages.recalled(&next)? {
                        return Err(Reason::PageUnported);
                    }
                    seen.push(next.clone());
                    last = next;
                }
                _ => return Ok(None),
            }
        }
        if last == path || !reach.in_use(&last)? {
            return Ok(None);
        }
        // Python reads the reference of a page outside the catalogue, such as a Source, from the page itself.
        let reference = match world.carriers.get(&last) {
            Some(carrier) => carrier.reference.clone(),
            None => page_ref(recall, &last)?,
        };
        Ok(Some((last, reference)))
    }

    /// Whether the page is the manifest of a collection that names a method for what it keeps
    /// (`context_task._declared_methods`).
    fn guides(&self, recall: &Recall, path: &str) -> Result<bool, Reason> {
        if !recall.pages.in_layer(path)? {
            return Ok(false);
        }
        let text = manifest(recall, path)?.ok_or(Reason::PageUnported)?;
        let declared = header_value(&text, "capture", recall.control)
            .ok_or_else(|| recall.control.refusal(Reason::CollectionShape))?;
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
        let same = pages.in_layer(path)? || of.as_deref() == Some(version);
        if whole == Some(true) && same {
            Ok(())
        } else {
            Err(Reason::UnitsBehind)
        }
    }
}

/// Only a complete reading by the worker's parser proves that a current page offers no unit.
fn unitless(recall: &Recall, path: &str) -> Result<bool, Reason> {
    let page = crate::search::units::of_page(recall.reader, recall.search.units(), path)?;
    Ok(page.is_some_and(|page| page.units.is_empty()))
}

/// `working_set_index._page_ref` reads this page's own identity, even when another page has the same one.
fn page_ref(recall: &Recall, path: &str) -> Result<String, Reason> {
    let reader = recall.reader;
    let (status, id): (String, Option<String>) = reader
        .conn
        .prepare_cached("SELECT status, exomem_id FROM identities WHERE path = ?")
        .and_then(|mut statement| statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))))
        .map_err(reader.fail(Reason::PageUnported))?;
    match (status.as_str(), id) {
        ("valid", Some(id)) if crate::read::canonical_uuid(&id) => Ok(format!("evermatter://memory/{id}")),
        ("missing" | "malformed" | "conflict", None) => Ok(path.to_owned()),
        _ => Err(Reason::PageUnported),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The block's digest is what a caller holds to know it again, so a change of its spelling would resend it.
    #[test]
    fn a_block_says_what_it_lacks() {
        let written =
            |gaps: &[&str], items: Vec<J>| serde_json::to_string(&block(items, gaps, Some("not_cited"), None).unwrap()).unwrap();
        assert!(written(&[], Vec::new()).starts_with(r#"{"state":"empty","candidates":[],"#));
        assert!(written(&[], vec![J::Null]).starts_with(r#"{"state":"ready","#));
        let cut = written(&[ROOM], vec![J::Null]);
        assert!(cut.starts_with(r#"{"state":"partial","#), "{cut}");
        assert!(cut.contains(r#""missing":[{"role":"task_context","reason":"budget"}]"#), "{cut}");
    }
}
