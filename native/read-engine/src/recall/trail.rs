//! A recall from rows that are older than the store.
//!
//! After a save the activation index and the catalogue stand still until the background jobs follow it. Python answers
//! in that time from the older rows, reads the few changed ones among them again, and says that the reply is stale. The
//! engine makes no row of a page itself: a second copy of that code could differ from Python's. It asks the store's
//! change log which pages changed since the older of the two files was built, and answers when none of them can touch
//! this recall. Then Python's reply has no such page in it either.
//!
//! A change that touches the recall refuses it, and so does a log that cannot name the changes.

use std::collections::{BTreeSet, HashSet};

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{Map, Value};

use crate::fold;
use crate::listing::is_page;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::search::pages::Pages;

use super::anchors::{self, Anchor, Anchors};
use super::catalogue::{self, Lag, Row, World, COLLECTION};
use super::resolve;
use super::text::unlinked;
use super::tokens::{name, run, tokens};
use super::turn::Language;

/// How many entries of the change log may be newer than the rows.
const CHANGES: usize = 256;
/// One entry of the change log as a text: `vault_store.read._LOG_ENTRY`.
const ENTRY: &str = "seq || ' ' || at || ' ' || operation || ' ' || COALESCE(sha256, '') || ' ' || COALESCE(path, '')";
/// The kind of an anchor that is an item of a plan. Its page is the plan's.
const PLAN: &str = "plan";

/// `read_engine_recall_state._behind`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// Whether a recall is answered from older rows at all.
    serves: bool,
    /// The fields that make a page the stance or the owner's own when they are true.
    marks: Vec<String>,
    /// The note types of a profile.
    profiles: Vec<String>,
    /// The file name of a skill.
    skill: String,
    /// The fields that hold a page's names, and the one that says how it relates to the owner.
    names: Vec<String>,
    relation: String,
}

/// The files that a recall reads, for `Trail::of`.
pub struct Files<'a> {
    pub reader: &'a Reader<'a>,
    pub pages: &'a Pages<'a>,
    pub activation: &'a Connection,
    pub catalogue: &'a Connection,
    pub anchors: &'a Anchors,
}

/// The state that the older rows are of, and the pages that changed since.
#[derive(Debug)]
pub struct Trail {
    /// Why a recall that a change touches is refused.
    pub reason: Reason,
    /// The older recorded state, and the generation of the index that the catalogue was folded from
    /// (`context_views._built_at`).
    pub freshness_key: String,
    pub index_generation: i64,
    /// Both paths of a page that moved.
    changed: BTreeSet<String>,
    /// Those of them that the store has no more.
    gone: BTreeSet<String>,
    /// The names of those pages, by their rows and as they read now.
    names: Vec<String>,
    /// Whether one of them says, or said, how a person relates to the owner.
    related: bool,
}

impl Trail {
    /// None when the rows are current. `live` is the state that the store has now, and `projects` the hash of the
    /// project registry.
    pub fn of(lag: Lag, rules: &Rules, live: &str, projects: &str, files: &Files) -> Result<Option<Trail>, Reason> {
        let Some(reason) = lag.reason() else { return Ok(None) };
        if !rules.serves || !lag.trails() {
            return Err(reason);
        }
        let Files { reader, activation, catalogue, .. } = files;
        let lost = |_: rusqlite::Error| Reason::StoreError;
        let read = |key: &str| catalogue::meta(catalogue, key).map_err(lost);
        let (Some(indexed), Some(folded)) = (anchors::meta(activation, "freshness_key")?, read("freshness_key")?)
        else {
            return Err(reason);
        };
        // The projects are no page, so the change log does not name one that was renamed or removed.
        if read("project_registry_hash")?.as_deref() != Some(projects) {
            return Err(reason);
        }
        let mirrored = read("activation_token")?.and_then(|token| serde_json::from_str::<(i64, i64, i64)>(&token).ok());
        let (Some(index_at), Some(fold_at), Some((_, index_generation, _))) =
            (revision(&indexed, live), revision(&folded, live), mirrored)
        else {
            return Err(reason);
        };
        // A fold can stamp the catalogue with a newer state than the index had that it mirrors.
        let freshness_key = if folded == live || index_at < fold_at { indexed } else { folded };
        let changed = changed(reader.conn, [index_at, fold_at]).map_err(reader.fail(Reason::StoreError))?;
        let (changed, entries) = changed.ok_or(reason)?;
        // A store that was put back from a copy counts on from it, so a revision alone can name two states.
        if entries != [anchors::meta(activation, "freshness_entry")?, read("freshness_entry")?] {
            return Err(reason);
        }
        let (gone, names) = Default::default();
        let mut trail = Trail { reason, freshness_key, index_generation, changed, gone, names, related: false };
        trail.read(rules, files)?;
        Ok(Some(trail))
    }

    /// Read what the changed pages were and are. One that every recall reads, whatever its turn says, refuses.
    fn read(&mut self, rules: &Rules, files: &Files) -> Result<(), Reason> {
        let Files { reader, pages, catalogue, anchors, .. } = files;
        for row in anchors.rows.iter().filter(|row| self.changed.contains(&row.path)) {
            self.names.extend([&row.title].into_iter().chain(&row.aliases).cloned());
            self.related |= !row.relationship.is_empty();
        }
        let mut entry = catalogue
            .prepare_cached(
                "SELECT title, kind = ? OR stance OR self_mark OR profile OR skill != ''
                 FROM entries WHERE entry_id = ?",
            )
            .map_err(|_| Reason::StoreError)?;
        let mut heading = reader
            .conn
            .prepare_cached("SELECT title FROM pages WHERE path = ?")
            .map_err(reader.fail(Reason::StoreError))?;
        for path in &self.changed {
            let file = path.rsplit('/').next().unwrap_or_default();
            self.names.push(file.strip_suffix(".md").unwrap_or(file).to_owned());
            let was: Option<(String, bool)> = entry
                .query_row([COLLECTION, path.as_str()], |row| Ok((row.get(0)?, row.get(1)?)))
                .optional()
                .map_err(|_| Reason::StoreError)?;
            let everywhere = was.as_ref().is_some_and(|(_, everywhere)| *everywhere);
            if everywhere || file == rules.skill || pages.in_layer(path).unwrap_or(true) {
                return Err(self.reason);
            }
            self.names.extend(was.map(|(title, _)| title));
            // A page that is gone has no names now. A header that the store could not read may hold any.
            let Some(header) = reader.stored_frontmatter(path).map_err(|_| self.reason)? else {
                self.gone.insert(path.clone());
                continue;
            };
            if rules.everywhere(&header) {
                return Err(self.reason);
            }
            self.related |= header.get(&rules.relation).is_some_and(|relation| !relation.is_null());
            rules.names.iter().filter_map(|field| header.get(field)).for_each(|value| texts(value, &mut self.names));
            let heading: Option<Option<String>> =
                heading.query_row([path], |row| row.get(0)).optional().map_err(reader.fail(Reason::StoreError))?;
            self.names.extend(heading.flatten());
        }
        Ok(())
    }

    /// Refuse a row or a page that changed.
    pub fn unmoved(&self, path: &str) -> Result<(), Reason> {
        if self.changed.contains(path) { Err(self.reason) } else { Ok(()) }
    }

    /// Refuse a row whose date is from a page that is gone. A page that only changed keeps its date in the older rows.
    pub fn dated(&self, row: &Row) -> Result<(), Reason> {
        if self.gone.contains(&row.lender) { Err(self.reason) } else { Ok(()) }
    }

    /// Refuse an anchor with a link to a page that is gone. Python says how the words of a turn resolve only while the
    /// page of every such link is there (`egress.guard_working_set`).
    pub fn linked(&self, anchor: &Anchor) -> Result<(), Reason> {
        if self.gone.is_disjoint(&anchor.neighbourhood) { Ok(()) } else { Err(self.reason) }
    }

    /// Refuse an entry of the catalogue that is not as the store has it. An item of a plan has no page of its own. Its
    /// anchor is as the store has it (`manifests::unmoved`), and the catalogue may have the item of before.
    pub fn stands(&self, row: &Row, catalogue: &Connection, anchors: &Anchors) -> Result<(), Reason> {
        self.unmoved(&row.path)?;
        self.dated(row)?;
        if row.anchor_kind != PLAN {
            return Ok(());
        }
        let status: Option<String> = catalogue
            .prepare_cached("SELECT status FROM entries WHERE entry_id = ?")
            .and_then(|mut statement| statement.query_row([&row.id], |found| found.get(0)).optional())
            .map_err(|_| Reason::StoreError)?;
        let same = anchors
            .get(&row.id)
            .is_some_and(|now| status.as_ref() == Some(&now.lifecycle) && row.title == unlinked(&now.title));
        if same { Ok(()) } else { Err(self.reason) }
    }

    /// Refuse when an item of a plan that is off the map is not as the store has it. Python looks at each of them,
    /// because one that was opened again belongs on the map.
    pub fn off_the_map(&self, world: &World, catalogue: &Connection, anchors: &Anchors) -> Result<(), Reason> {
        let mapped: HashSet<&String> = world.map.iter().map(|row| &row.id).collect();
        let mut plans = world.named.iter().filter(|(name, row)| row.anchor_kind == PLAN && **name == row.id);
        plans.try_for_each(|(id, row)| if mapped.contains(id) { Ok(()) } else { self.stands(row, catalogue, anchors) })
    }

    /// Refuse a turn that may name a changed page: one word of a name is enough, because Python knows the names that
    /// such an anchor has now, and which other names a new one makes ambiguous. `said` is all that the turn, the focus
    /// and the earlier messages say (`Conversation::phrases`).
    pub fn unnamed(&self, said: &HashSet<String>, language: &Language, rules: &resolve::Rules) -> Result<(), Reason> {
        let said_words = Words::of(said, |word| language.term(word));
        let named = self.names.iter().any(|name| said_words.name(name));
        if named || (self.related && rules.speaks_of_kin(said)) { Err(self.reason) } else { Ok(()) }
    }
}

impl Rules {
    /// Whether every recall reads a page with this header.
    fn everywhere(&self, header: &Map<String, Value>) -> bool {
        // A type that the engine folds otherwise than Python could be any.
        let of_type = |kind: &str| fold::casefold(kind.trim()).is_none_or(|kind| self.profiles.contains(&kind));
        self.marks.iter().any(|mark| header.get(mark) == Some(&Value::Bool(true)))
            || header.get("type").and_then(Value::as_str).is_some_and(of_type)
    }
}

/// The revision of the store that a recorded state names (`vault_store.read.recorded_revision`). None for a state that
/// the store of `live` does not lead back to: another parser or other access rules made it, or it is newer.
fn revision(recorded: &str, live: &str) -> Option<i64> {
    let at = |key: &str| key.split_once("'store:")?.1.split_once(':')?.0.parse::<i64>().ok();
    let made_by = |key: &str| Some(key.split_once(":parser:")?.1.to_owned());
    let then = at(recorded)?;
    (made_by(recorded) == made_by(live) && then <= at(live)?).then_some(then)
}

/// The pages that changed after the older of two revisions, and the entry that the log has at each of the two. None
/// when the log does not name them all: more changes than are read, a rewrite of the whole store, or a log that does
/// not reach back to the revision.
fn changed(store: &Connection, since: [i64; 2]) -> rusqlite::Result<Option<(BTreeSet<String>, [Option<String>; 2])>> {
    let entries = format!("SELECT revision, path, from_path, {ENTRY} FROM store_audit ORDER BY seq DESC LIMIT ?");
    let mut statement = store.prepare_cached(&entries)?;
    let mut entries = statement.query([CHANGES as i64 + 1])?;
    let (mut paths, mut reached) = (BTreeSet::new(), [None, None]);
    while let Some(entry) = entries.next()? {
        let revision: i64 = entry.get(0)?;
        for (since, reached) in since.iter().zip(&mut reached) {
            if reached.is_none() && revision <= *since {
                *reached = Some(entry.get(3)?);
            }
        }
        if reached.iter().all(Option::is_some) {
            return Ok(Some((paths, reached)));
        }
        let Some(path) = entry.get::<_, Option<String>>(1)? else { return Ok(None) };
        // The rows are of notes and of manifests alone.
        let both = [Some(path), entry.get(2)?].into_iter().flatten();
        paths.extend(both.filter(|path| is_page(path)));
    }
    Ok(None)
}

/// Every text of a front matter value.
fn texts(value: &Value, into: &mut Vec<String>) {
    match value {
        Value::Null => {}
        Value::String(text) => into.push(text.clone()),
        Value::Array(values) => values.iter().for_each(|value| texts(value, into)),
        Value::Object(values) => values.values().for_each(|value| texts(value, into)),
        other => into.push(other.to_string()),
    }
}

/// What a turn says, as `resolve::candidates` compares it with a name.
struct Words<'s, T> {
    said: &'s HashSet<String>,
    term: T,
    /// The terms of the words, and those that two words together make.
    terms: HashSet<String>,
    /// Whether a word is in a script without spaces, so that it may hold a name.
    runs: bool,
}

impl<'s, T: Fn(&str) -> Option<String>> Words<'s, T> {
    fn of(said: &'s HashSet<String>, term: T) -> Words<'s, T> {
        let of_phrase = |phrase: &String| match phrase.split_once(' ') {
            None => term(phrase),
            Some((_, second)) if second.contains(' ') => None,
            Some((first, second)) => term(&format!("{first}{second}")),
        };
        let terms = said.iter().filter_map(of_phrase).collect();
        Words { said, terms, runs: said.iter().any(|word| run(word)), term }
    }

    /// Whether they say this name, or one word of it.
    fn name(&self, written: &str) -> bool {
        let name = name(written);
        let word = |word: &String| (self.term)(word).is_some_and(|word| self.terms.contains(&word));
        self.said.contains(&name) || (self.runs && run(&name)) || tokens(&name).iter().any(word)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn state(revision: &str, rows: i64, parser: i64) -> String {
        format!("(4, {revision}, 'store:{revision}:{rows}:parser:{parser}'):policy:access")
    }

    /// A state that the store does not lead back to says nothing of what changed since.
    #[test]
    fn a_recorded_state_counts_only_where_the_store_leads_back_to_it() {
        let live = state("7", 9, 2);
        assert_eq!(revision(&state("5", 8, 2), &live), Some(5));
        assert_eq!(revision(&state("7", 8, 2), &live), Some(7));
        assert_eq!(revision(&live, &live), Some(7));
        assert_eq!(revision(&state("8", 9, 2), &live), None, "newer than the store");
        assert_eq!(revision(&state("5", 8, 1), &live), None, "read by another parser");
        assert_eq!(revision(&state("5", 8, 2).replace("access", "other access"), &live), None);
        assert_eq!(revision(&state("None", 8, 2), &live), None);
        for unreadable in ["", "earlier", "(4, 5, '/a/folder'):policy:access"] {
            assert_eq!(revision(unreadable, &live), None, "{unreadable}");
        }
    }

    fn log(entries: &[(i64, Option<&str>, Option<&str>)]) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(
                "CREATE TABLE store_audit(
                    seq INTEGER PRIMARY KEY, revision INT, path TEXT, from_path TEXT, at TEXT DEFAULT 'noon',
                    operation TEXT DEFAULT 'edit', sha256 TEXT)",
            )
            .unwrap();
        for entry in entries {
            store.execute("INSERT INTO store_audit(revision, path, from_path) VALUES (?, ?, ?)", *entry).unwrap();
        }
        store
    }

    /// A page that the log leaves out is one that a reply could show as it was.
    #[test]
    fn the_log_names_every_page_that_changed_or_none() {
        let store = log(&[
            (1, None, None),
            (2, Some("old barge.md"), None),
            (3, Some("tide table.md"), Some("draft table.md")),
            (3, Some("chart.png"), None),
            (4, Some("tide table.md"), None),
        ]);
        let since = |revision| {
            let named = changed(&store, [revision, 4]).unwrap();
            named.map(|(paths, _)| paths.into_iter().collect::<Vec<_>>().join(", "))
        };
        assert_eq!(since(4).as_deref(), Some(""));
        assert_eq!(since(3).as_deref(), Some("tide table.md"));
        assert_eq!(since(2).as_deref(), Some("draft table.md, tide table.md"));
        assert_eq!(since(1).as_deref(), Some("draft table.md, old barge.md, tide table.md"));
        assert_eq!(since(0), None, "the whole store was written since");
        assert_eq!(changed(&log(&[(2, Some("old barge.md"), None)]), [1, 1]).unwrap(), None, "the log begins later");
        let capital = log(&[
            (1, Some("tide table.md"), None),
            (2, Some("Old barge.MD"), Some("Draft.Md")),
            (3, Some("a.txt"), None),
        ]);
        let found = changed(&capital, [1, 1]).unwrap().unwrap().0;
        assert_eq!(Vec::from_iter(found), ["Draft.Md", "Old barge.MD"], "a page is one in any letter case");

        let many = |newer: usize| {
            let mut entries = vec![(1, Some("first.md"), None)];
            entries.extend(vec![(2, Some("tide table.md"), None); newer]);
            changed(&log(&entries), [1, 2]).unwrap().map(|(paths, _)| paths.len())
        };
        assert_eq!((many(CHANGES), many(CHANGES + 1)), (Some(1), None));
    }

    /// Two states with one revision differ in the entry that the log has there.
    #[test]
    fn the_log_says_which_state_a_revision_names() {
        let store = log(&[(1, None, None), (2, Some("old barge.md"), None), (4, Some("tide table.md"), None)]);
        let at = |since| changed(&store, since).unwrap().unwrap().1.map(Option::unwrap);
        assert_eq!(at([2, 4]), ["2 noon edit  old barge.md", "3 noon edit  tide table.md"]);
        assert_eq!(at([3, 1]), ["2 noon edit  old barge.md", "1 noon edit  "], "between two revisions, the older");
    }

    /// A name that the turn says without a match here would be one that Python answers to and this reply does not.
    #[test]
    fn one_word_of_a_name_is_enough() {
        let said = "when/does/the/barges/tide/table/tide table/the barges tide/\u{6771}\u{4eac}\u{306b}";
        let said: HashSet<String> = said.split('/').map(str::to_owned).collect();
        let filler = |word: &str| ["the", "does", "when"].contains(&word);
        let term = |word: &str| (!filler(word)).then(|| word.trim_end_matches('s').to_owned());
        let words = Words::of(&said, term);
        for (name, named) in [
            ("Kelp Barge", true),
            ("Barges", true),
            ("Tidetable", true),
            ("Tide-table", false),
            ("The Pier", false),
            ("The", true),
            ("Kelp", false),
            ("\u{6771}\u{4eac}", true),
            ("", false),
        ] {
            assert_eq!(words.name(name), named, "{name}");
        }
        assert!(!Words::of(&HashSet::from(["tide".to_owned()]), term).name("\u{6771}\u{4eac}"));
    }

    /// The fields that make a page part of every recall are read as Python reads them.
    #[test]
    fn a_page_of_every_recall_is_told_by_its_header() {
        let rules = Rules {
            serves: true,
            marks: vec!["stance".to_owned(), "owner".to_owned()],
            profiles: vec!["profile".to_owned()],
            skill: "SKILL.md".to_owned(),
            names: Vec::new(),
            relation: "relation".to_owned(),
        };
        let of = |header: serde_json::Value| rules.everywhere(header.as_object().unwrap());
        assert!(of(serde_json::json!({"stance": true})) && of(serde_json::json!({"owner": true})));
        assert!(of(serde_json::json!({"type": " Profile "})));
        assert!(!of(serde_json::json!({"stance": false, "owner": "true", "type": "insight"})));
    }

    #[test]
    fn a_name_field_gives_each_of_its_texts() {
        let mut found = Vec::new();
        texts(&serde_json::json!(["Old Pier", {"name": "Pier"}, 7, null]), &mut found);
        assert_eq!(found, ["Old Pier", "Pier", "7"]);
    }
}
