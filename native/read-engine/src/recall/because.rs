//! Why each note lead, rule in force, position and followed link is in the packet (`recall_reasons.py`).
//!
//! It runs when those parts stand in the packet, and it adds `because` to their items. What it reads beside them is the
//! other names and the indexed words of the pages that the packet leads with.

use std::collections::{BTreeSet, HashMap, HashSet};

use rusqlite::OptionalExtension;
use serde_json::Value;

use crate::json::J;
use crate::links::{emitted, unschemed};
use crate::protocol::Reason;
use crate::search::words::{self, Unit};
use crate::units::unquoted;

use super::asked::Asked;
use super::parts::{Draft, Entry, Part};
use super::resolve::places;
use super::tokens::{name, tokens_again, unpossessed};
use super::turn::{Language, Turn};
use super::work::{stamp, TEXT};
use super::Recall;

pub const PART: Entry =
    Entry::ported("because", &["turn_slice", "standing_rules", "task_context", "positions"], admit);

/// `recall_reasons.MOST_WORDS`.
const MOST_WORDS: usize = 8;

struct Because;

fn admit(_: &Asked, _: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Because))
}

impl Part for Because {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let found = Reasons::new(recall, draft)?.all(draft)?;
        for (at, because) in found {
            if let Some(J::Obj(entries)) = at.item(draft) {
                entries.push(("because".to_owned(), because));
            }
        }
        // The digest of this block covers what its items say (`context_task.pin`).
        if let Some(block) = draft.get_mut(TASK.0).filter(|block| block.get("generation").is_some()) {
            stamp(block)?;
        }
        Ok(())
    }
}

const SLICE: (&str, &str) = ("turn_slice", "items");
const TASK: (&str, &str) = ("task_context", "candidates");
const RULES: (&str, &str) = ("standing_rules", "items");
const POSITIONS: (&str, &str) = ("positions", "items");

/// Where an item stands: its block and list, its place, and the place of a link in it.
struct At(&'static str, &'static str, usize, Option<usize>);

impl At {
    fn item<'d>(&self, draft: &'d mut Draft) -> Option<&'d mut J> {
        let item = entry(draft.get_mut(self.0)?, self.1, self.2)?;
        match self.3 {
            None => Some(item),
            Some(link) => entry(item, "links", link),
        }
    }
}

fn entry<'j>(held: &'j mut J, list: &str, at: usize) -> Option<&'j mut J> {
    let J::Obj(entries) = held else { return None };
    match &mut entries.iter_mut().find(|(key, _)| key == list)?.1 {
        J::Arr(items) => items.get_mut(at),
        _ => None,
    }
}

fn listed<'j>(held: Option<&'j J>, list: &str) -> &'j [J] {
    if let Some(J::Arr(items)) = held.and_then(|held| held.get(list)) { items } else { &[] }
}

fn text<'j>(item: &'j J, key: &str) -> &'j str {
    if let Some(J::Str(text)) = item.get(key) { text } else { "" }
}

/// The words of the turn and of its focus, each text on its own.
struct Message<'a> {
    language: &'a Language,
    texts: Vec<Turn>,
    words: Vec<(String, Vec<Unit>)>,
}

impl<'a> Message<'a> {
    fn new(language: &'a Language, texts: &[&str]) -> Result<Message<'a>, Reason> {
        let texts: Vec<Turn> =
            texts.iter().filter(|text| !text.is_empty()).map(|text| language.analyse(text)).collect::<Result<_, _>>()?;
        let mut seen = HashSet::new();
        let mut words = Vec::new();
        for said in texts.iter().flat_map(|text| &text.tokens).filter(|word| !language.stopword(word)) {
            let word = unpossessed(said);
            if language.stopword(word) || !seen.insert(word) {
                continue;
            }
            let units = words::units(word, true).map_err(|_| Reason::NotPorted)?;
            if !units.is_empty() {
                words.push((word.to_owned(), units));
            }
        }
        Ok(Message { language, texts, words })
    }

    /// The words that say one of `names` in full and inside one clause.
    fn naming<'n>(&self, names: impl IntoIterator<Item = &'n str>) -> Option<String> {
        for written in names {
            let words = tokens_again(&name(written));
            if words.iter().all(|word| self.language.stopword(word)) {
                continue;
            }
            for text in &self.texts {
                let whole = |&(start, end): &(usize, usize)| text.clauses.range(start + 1..end).next().is_none();
                if let Some((start, end)) = places(&text.tokens, &words).into_iter().find(whole) {
                    return Some(text.tokens[start..end].join(" "));
                }
            }
        }
        None
    }

    /// The reason `words`, when the message shares some with `texts` or with the stems of a page.
    fn shared(&self, texts: &[&str], stems: Option<&HashSet<String>>) -> Result<Option<J>, Reason> {
        let mut held = HashSet::new();
        for text in texts {
            stems_of(text, &mut held)?;
        }
        let present =
            |unit: &Unit| words::present(unit, &held) || stems.is_some_and(|stems| words::present(unit, stems));
        let shared: Vec<J> = self
            .words
            .iter()
            .filter(|(_, units)| units.iter().all(present))
            .take(MOST_WORDS)
            .map(|(word, _)| J::str(word))
            .collect();
        Ok((!shared.is_empty()).then(|| because("words", J::Arr(shared))))
    }
}

/// `bm25.tokenize` of a page's text. A word in a script whose stemmer is not ported equals none of the message's words.
fn stems_of(text: &str, held: &mut HashSet<String>) -> Result<(), Reason> {
    if let Ok(units) = words::units(text, false) {
        held.extend(units.into_iter().flat_map(|unit| unit.stems));
        return Ok(());
    }
    for word in text.split(|c: char| !words::letter_or_number(c) && !words::mark(c)) {
        match words::units(word, false) {
            Ok(units) => held.extend(units.into_iter().flat_map(|unit| unit.stems)),
            Err(_) if words::foreign(word) => {}
            Err(_) => return Err(Reason::PageUnported),
        }
    }
    Ok(())
}

fn because(reason: &str, of: J) -> J {
    J::obj([("reason", J::str(reason)), ("of", of)])
}

/// `recall_reasons._ref`: a page without an identity goes by its path, which a unit's reference encodes.
fn page_of(reference: &str) -> String {
    let path = unschemed(reference).and_then(|rest| rest.split_at_checked("vault/".len()));
    let path = path.filter(|(head, _)| head.eq_ignore_ascii_case("vault/"));
    path.and_then(|(_, path)| unquoted(path)).unwrap_or_else(|| emitted(reference))
}

/// A page that the packet leads with, the words of the message that name it, and its indexed words.
struct Page {
    /// What the packet shows, and what `page_of` makes of it.
    shown: String,
    reference: String,
    path: String,
    named: Option<String>,
}

struct Reasons<'a> {
    message: Message<'a>,
    pages: Vec<Page>,
    /// The pages that each lead is linked to, of those that the activation index holds.
    beside: HashMap<String, BTreeSet<String>>,
    /// The links that the packet lists, by the references of both ends.
    links: HashSet<(String, String)>,
    stems: HashMap<String, HashSet<String>>,
}

impl<'a> Reasons<'a> {
    fn new(recall: &'a Recall, draft: &Draft) -> Result<Reasons<'a>, Reason> {
        let message = Message::new(&recall.language, &[&recall.asked.turn, &recall.frame.conversation.focus])?;
        let leads: Vec<(&J, String, &str)> =
            leads(draft).map(|(_, item, path)| (item, page_of(text(item, "ref")), path)).collect();
        let paths: HashSet<&str> = leads.iter().map(|(.., path)| *path).filter(|path| !path.is_empty()).collect();
        let mut names: HashMap<&str, Vec<String>> = HashMap::new();
        for path in &paths {
            // A name that is no text, or a day, leaves the page without the names in its front matter.
            let held = match recall.pages.aliases(path) {
                Err(Reason::PageUnported) => Vec::new(),
                held => held?,
            };
            names.insert(*path, held);
        }
        let mut beside: HashMap<String, BTreeSet<String>> = HashMap::new();
        for row in &recall.anchors.rows {
            if let Some(names) = names.get_mut(row.path.as_str()) {
                names.extend(row.aliases.iter().cloned());
                beside.entry(row.path.clone()).or_default().extend(row.neighbourhood.iter().cloned());
            }
        }
        let mut pages: Vec<Page> = Vec::new();
        for (item, reference, path) in &leads {
            if pages.iter().all(|page| page.reference != *reference) {
                let others = names.get(path).into_iter().flatten().map(String::as_str);
                let named = message.naming([text(item, "title")].into_iter().chain(others));
                let shown = emitted(text(item, "ref"));
                pages.push(Page { shown, reference: reference.clone(), path: (*path).to_owned(), named });
            }
        }
        let mut links = HashSet::new();
        for item in listed(draft.get(TASK.0), TASK.1) {
            for link in listed(Some(item), "links") {
                links.insert((page_of(text(item, "ref")), page_of(text(link, "target_ref"))));
            }
        }
        let mut stems = HashMap::new();
        if !message.words.is_empty() {
            for path in paths {
                let held: Option<String> = recall
                    .reader
                    .conn
                    .prepare_cached(TEXT)
                    .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
                    .map_err(recall.reader.fail(Reason::StoreError))?;
                let held = held.unwrap_or_default();
                stems.insert(path.to_owned(), held.split_whitespace().map(str::to_owned).collect());
            }
        }
        Ok(Reasons { message, pages, beside, links, stems })
    }

    fn all(&self, draft: &Draft) -> Result<Vec<(At, J)>, Reason> {
        let mut found = Vec::new();
        let mut add = |at: At, because: Option<J>| found.extend(because.map(|because| (at, because)));
        for (at, item, path) in leads(draft) {
            let words = || self.message.shared(&[text(item, "title"), text(item, "description")], self.stems.get(path));
            add(at, self.reason(&page_of(text(item, "ref")), "", "", words)?);
        }
        for (place, item) in listed(draft.get(TASK.0), TASK.1).iter().enumerate() {
            for (link, listed) in listed(Some(item), "links").iter().enumerate() {
                let (target, title) = (page_of(text(listed, "target_ref")), text(listed, "title"));
                let words = || self.message.shared(&[title], None);
                add(
                    At(TASK.0, TASK.1, place, Some(link)),
                    self.reason(&target, title, &page_of(text(item, "ref")), words)?,
                );
            }
        }
        for (place, item) in listed(draft.get(RULES.0), RULES.1).iter().enumerate() {
            // The flag says that the message reached the rule by its own words, and not by its page alone.
            let reached = matches!(item.get("shares_turn_terms"), Some(J::Bool(true)));
            let words = || if reached { self.message.shared(&[text(item, "text")], None) } else { Ok(None) };
            let page = page_of(text(item, "page_ref"));
            add(At(RULES.0, RULES.1, place, None), self.reason(&page, text(item, "title"), "", words)?);
        }
        for (place, item) in listed(draft.get(POSITIONS.0), POSITIONS.1).iter().enumerate() {
            let title = text(item, "title");
            let words = || self.message.shared(&[title, text(item, "text")], None);
            let page = page_of(text(item, "ref").split('#').next().unwrap_or_default());
            add(At(POSITIONS.0, POSITIONS.1, place, None), self.reason(&page, title, "", words)?);
        }
        Ok(found)
    }

    /// The strongest reason for what stands on the page `reference`, which the packet may or may not lead with. `lead`
    /// is the lead that lists it as a link, which speaks for it before any other.
    fn reason(
        &self, reference: &str, title: &str, lead: &str, words: impl FnOnce() -> Result<Option<J>, Reason>,
    ) -> Result<Option<J>, Reason> {
        let page = self.pages.iter().find(|page| page.reference == reference);
        let named = page.and_then(|page| page.named.clone()).or_else(|| self.message.naming([title]));
        if let Some(named) = named {
            return Ok(Some(because("named", J::str(named))));
        }
        // A page without an identity goes by its path.
        let path = page.map_or(reference, |page| page.path.as_str());
        let listed = |from: &str, to: &str| self.links.contains(&(from.to_owned(), to.to_owned()));
        let linked = |from: &str, to: &str| self.beside.get(from).is_some_and(|others| others.contains(to));
        let named = || self.pages.iter().filter(|page| page.named.is_some());
        let first = named().filter(|other| other.reference == lead);
        for other in first.chain(named().filter(|other| other.reference != lead)) {
            if other.reference != reference
                && (listed(&other.reference, reference)
                    || listed(reference, &other.reference)
                    || linked(&other.path, path)
                    || linked(path, &other.path))
            {
                return Ok(Some(because("belongs", J::str(&other.shown))));
            }
        }
        words()
    }
}

/// The note leads of the packet with where each one stands and its path.
fn leads(draft: &Draft) -> impl Iterator<Item = (At, &J, &str)> {
    [(SLICE, "path"), (TASK, "source_ref")].into_iter().flat_map(move |((block, list), key)| {
        let items = listed(draft.get(block), list).iter().enumerate();
        items.map(move |(place, item)| (At(block, list, place, None), item, text(item, key)))
    })
}
