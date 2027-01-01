//! The units that a whole conversation is served, from pages that an index names (`session_units.py`): the stance, the
//! rules in force, the recorded positions and the profiles each take some of them. A unit stands on its own here: its
//! words, its dates and its standing, with its page as a reference.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::sync::LazyLock;

use regex::Regex;
use rusqlite::Connection;
use serde::Deserialize;
use serde_json::Value;
use unicode_properties::{GeneralCategory, UnicodeGeneralCategory};

use crate::fold;
use crate::json::J;
use crate::links::stored;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::recall::{pyjson, Recall};
use crate::search::links::{Found, Links};
use crate::search::pages::Pages;
use crate::search::query::space;
use crate::search::{calendar_day, graph, rank};
use crate::sha256;
use crate::search::unit_hit::{self, Address, Image};
use crate::search::units::{self, Form, Relation, Unit, Vocabulary};
use crate::units::vault_ref;

/// `read_engine_recall_units._session`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The types of the pages that hold compiled notes, and those of a person's profiles.
    compiled: HashSet<String>,
    profiles: HashSet<String>,
    /// Names of pages, endings of names and tags that say a page is a list or an overview (`structurally_placed`).
    lists: HashSet<String>,
    broad_endings: Vec<String>,
    broad_tags: HashSet<String>,
    /// The folders that only take new text, lower-case.
    append_only: HashSet<String>,
    /// The folders that the vault's access file closes to writes, whose pages Python leaves out. Nothing when that file
    /// hides a folder or could not be read.
    closed_folders: Option<Vec<String>>,
    /// Whether each status is one of a page in force. A page without one goes by `""`.
    live: HashMap<String, bool>,
    /// Whether a relation of each kind says that its source replaces its target.
    replaces: HashMap<String, bool>,
    /// What each known category is served as.
    categories: HashMap<String, String>,
    /// Categories that hold only for some projects or types.
    scoped: HashSet<String>,
    /// Rows of a unit that a rule of their own governs. Python judges those.
    governed: HashSet<String>,
    /// Whether the worker has the graph that knows of a replacement by another page.
    graph: bool,
    /// The day on which a dated unit starts or ends (`working_set_currency.owner_day`).
    today: String,
}

/// One admitted unit.
#[derive(Clone, Debug, PartialEq)]
pub struct Line {
    pub reference: String,
    /// The unit as its author wrote it: its sentence, then its tags and its `(context)`.
    pub text: String,
    /// Its sentence alone.
    pub sentence: String,
    /// The title of its page.
    pub title: String,
    /// The day that its author gave it, or nothing.
    pub date: String,
    /// The kind that its heading opens. None for an observation in one line.
    pub kind: Option<String>,
    /// Its categories, the main one first.
    pub categories: Vec<String>,
    /// How it turned out, for a caller that asks (`Wanted`).
    pub verdict: Option<String>,
    /// The day by which it asks to be looked at again.
    check_by: Option<String>,
    /// Whether its page is in force and no other unit replaced it.
    live: bool,
    /// Whether the day on which it ends has come.
    ended: bool,
    pub path: String,
    pub revision: i64,
}

/// The units that a caller of `Session::admit_only` asks for.
pub struct Wanted<'a> {
    /// Their references as the store keeps them.
    pub references: HashSet<String>,
    /// The verdict that each folded spelling names. Without these a recorded verdict is left to Python.
    pub verdicts: &'a HashMap<String, String>,
}

/// The units that a trait of the registry marks: `read_engine_recall_units._marked`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Marked {
    categories: HashSet<String>,
    kinds: HashSet<String>,
    /// Whether every observation in one line is marked.
    compact: bool,
    /// Each label under which a page may write one of them, as the index spells it.
    labels: String,
}

impl Marked {
    pub fn is_empty(&self) -> bool {
        self.categories.is_empty() && self.kinds.is_empty()
    }

    pub fn holds(&self, line: &Line) -> bool {
        line.kind.as_ref().map_or(self.compact, |kind| self.kinds.contains(kind))
            || line.categories.iter().any(|category| self.categories.contains(category))
    }
}

/// The units of some pages, and those of them that one of the same page replaced.
#[derive(Default)]
pub struct Admitted {
    pub lines: Vec<Line>,
    /// A unit and the one that it replaced, by their places in `lines`, in the order of the replaced ones.
    pub pairs: Vec<(usize, usize)>,
}

/// What a set of units yields within a bound (`Served`).
#[derive(Default)]
pub struct Served {
    /// Each unit, with the date of its review when that has passed.
    pub lines: Vec<(Line, Option<String>)>,
    pub omitted: i64,
    pub expired: i64,
}

/// The properties of a page that decide whether its units count.
pub struct Page {
    pub path: String,
    own: serde_json::Map<String, Value>,
}

impl Page {
    pub fn is_true(&self, name: &str) -> bool {
        self.own.get(name) == Some(&Value::Bool(true))
    }

    /// `vocabulary_resolution.declared_topics`, of which a value may come twice.
    pub fn declared(&self, name: &str) -> Result<Vec<String>, Reason> {
        let values = match self.own.get(name) {
            Some(Value::Array(values)) => values.as_slice(),
            Some(value @ Value::String(_)) => std::slice::from_ref(value),
            _ => return Ok(Vec::new()),
        };
        let mut declared = Vec::new();
        for value in values {
            match value {
                Value::String(text) => declared.push(text.trim_matches(space).to_owned()),
                Value::Number(number) if number.is_f64() => return Err(Reason::PageUnported),
                Value::Number(number) => declared.push(number.to_string()),
                _ => {}
            }
        }
        declared.retain(|value| !value.is_empty());
        Ok(declared)
    }

    /// `activation.normalized_page_type`.
    fn kind(&self) -> Result<Option<String>, Reason> {
        match self.own.get("type") {
            None | Some(Value::Null) => Ok(None),
            Some(Value::String(kind)) => {
                let kind = fold::casefold(kind.trim_matches(space)).ok_or(Reason::PageUnported)?;
                Ok(Some(kind).filter(|kind| !kind.is_empty()))
            }
            _ => Err(Reason::PageUnported),
        }
    }
}

/// The most rows of marked units that one block reads.
const MOST_ROWS: i64 = 512;

/// `semantic_units.MAX_CATEGORIES`.
const MOST_CATEGORIES: usize = 32;

pub struct Session<'a> {
    pub reader: &'a Reader<'a>,
    pub pages: &'a Pages<'a>,
    pub rules: &'a Rules,
    pub units: &'a Vocabulary,
    pub graph: &'a graph::Config,
    pub today: (u32, u32, u32),
    deadline: &'a Regex,
}

/// A unit and what the units of its page say of it.
struct Candidate {
    line: Line,
    /// Its key in the graph (`epistemic_graph.unit_node_key`) is not needed: a replacement by another page refuses.
    anchor: String,
    targets: Vec<String>,
    /// The days that its author gave for its start and its end, as written.
    from: Option<String>,
    until: Option<String>,
}

impl Candidate {
    fn start(&self) -> Option<(u32, u32, u32)> {
        self.from.as_deref().and_then(calendar_day)
    }

    fn starts_later(&self, today: (u32, u32, u32)) -> bool {
        self.start().is_some_and(|day| day > today)
    }
}

/// `working_set_currency._called_off`: the replacements, each `(replaced, successor)`, that began before the start of
/// the unit that they replace. Such a unit never holds, and the day that it names decides nothing.
fn called_off(units: &[Candidate], edges: &BTreeSet<(usize, usize)>, today: (u32, u32, u32)) -> BTreeSet<(usize, usize)> {
    let mut found: BTreeSet<(usize, usize)> = BTreeSet::new();
    loop {
        let off: HashSet<usize> = found.iter().map(|&(to, _)| to).collect();
        let more: Vec<(usize, usize)> = edges
            .difference(&found)
            .copied()
            .filter(|&(to, from)| match (units[from].start(), units[to].start()) {
                (_, None) => false,
                // A replacement without a start holds since it was saved.
                (None, Some(planned)) => planned > today,
                (Some(start), Some(planned)) if off.contains(&from) => start <= planned,
                (Some(start), Some(planned)) => start <= today && start < planned,
            })
            .collect();
        if more.is_empty() {
            return found;
        }
        found.extend(more);
    }
}

/// `working_set_currency._effective`: the replacements that hold on `today`, each `(replaced, successor)`.
fn effective(
    units: &[Candidate],
    edges: &BTreeSet<(usize, usize)>,
    called_off: &BTreeSet<(usize, usize)>,
    today: (u32, u32, u32),
) -> BTreeSet<(usize, usize)> {
    let off: HashSet<usize> = called_off.iter().map(|&(to, _)| to).collect();
    let started: BTreeSet<(usize, usize)> = edges
        .iter()
        .copied()
        .filter(|&(to, from)| {
            called_off.contains(&(to, from))
                || (!units[from].starts_later(today) && !off.contains(&from))
                || (units[to].starts_later(today) && units[from].start() <= units[to].start())
        })
        .collect();
    let mut holds: BTreeSet<(usize, usize)> =
        started.iter().copied().filter(|&(_, from)| !units[from].line.ended).collect();
    loop {
        let handed_on: HashSet<usize> = holds.iter().map(|&(to, _)| to).collect();
        let more: Vec<(usize, usize)> =
            started.difference(&holds).copied().filter(|(_, from)| handed_on.contains(from)).collect();
        if more.is_empty() {
            return holds;
        }
        holds.extend(more);
    }
}

/// `working_set_currency._marked`: say in front of the text that a unit does not hold yet, or that a change to it ran
/// or was called off. A unit that was replaced says neither, whatever its days are.
fn mark(
    units: &mut [Candidate],
    edges: &BTreeSet<(usize, usize)>,
    called_off: &BTreeSet<(usize, usize)>,
    today: (u32, u32, u32),
) {
    let off: HashSet<usize> = called_off.iter().map(|&(to, _)| to).collect();
    for at in 0..units.len() {
        let unit = &units[at];
        let changes = || edges.iter().filter(move |&&(to, from)| to == at && from != at).map(|&(_, from)| from);
        let mark = if !unit.line.live {
            None
        } else if unit.starts_later(today) {
            unit.from.as_deref().map(|from| format!("[Not in force before {from}]"))
        } else if unit.line.ended {
            // A unit that ended itself does not come back when a change to it ends.
            None
        } else if let Some(planned) =
            changes().filter(|from| off.contains(from)).filter_map(|from| units[from].from.as_deref()).max()
        {
            Some(format!(
                "[Not confirmed in force: a change to this from {planned} was itself replaced from an earlier day; \
                 first read what replaced it]"
            ))
        } else {
            changes()
                .map(|from| &units[from])
                .filter(|change| !change.starts_later(today) && change.line.ended)
                .filter_map(|change| change.until.as_deref().map(|until| (until, change.from.as_deref().unwrap_or(""))))
                .max()
                .map(|(until, since)| {
                    let ran = if since.is_empty() { format!("ended {until}") } else { format!("ran from {since} to {until}") };
                    format!("[Not confirmed in force: a change to this {ran}; read that change first]")
                })
        };
        if let Some(mark) = mark.filter(|_| !units[at].line.text.is_empty()) {
            units[at].line.text = format!("{mark} {}", units[at].line.text);
        }
    }
}

/// `working_set_currency._MARKS`: how the text of a unit begins that does not hold yet, or may not hold any more.
const MARKS: [&str; 2] = ["[Not in force before ", "[Not confirmed in force: "];

/// `working_set_currency.may_not_hold`, of a unit's served text.
pub fn may_not_hold(text: &str) -> bool {
    MARKS.iter().any(|mark| text.starts_with(mark))
}

/// The row in which a unit records how it turned out.
const VERDICT: &str = "verdict";

impl<'a> Session<'a> {
    pub fn new(recall: &'a Recall<'a>, rules: &'a Rules) -> Result<Session<'a>, Reason> {
        let search = recall.search;
        Ok(Session {
            reader: recall.reader,
            pages: recall.pages,
            rules,
            deadline: &recall.language.deadline,
            units: search.units(),
            graph: &search.graph,
            today: calendar_day(&rules.today).ok_or(Reason::BadFrame)?,
        })
    }

    /// The pages of `paths` that may hold a marked unit, each with its own date. The index only names the page: its
    /// text says which units it holds.
    pub fn holding(&self, marked: &Marked, paths: &BTreeSet<&str>) -> Result<BTreeMap<String, String>, Reason> {
        let conn: &Connection = self.reader.conn;
        let lost = |error| self.reader.fail(Reason::StoreError)(error);
        let mut statement = conn
            .prepare_cached(
                "SELECT count(*), max(u.updated) FROM semantic_units u WHERE u.parent_path = ?1 AND u.in_kb = 1 AND (\
                 u.category IN (SELECT value FROM json_each(?2)) OR u.kind IN (SELECT value FROM json_each(?2)) OR \
                 EXISTS (SELECT 1 FROM unit_categories c WHERE c.parent_path = u.parent_path \
                 AND c.occurrence_key = u.unit_ref AND c.category_key IN (SELECT value FROM json_each(?2))))",
            )
            .map_err(lost)?;
        let mut found = BTreeMap::new();
        let mut rows = 0;
        for path in paths {
            let (count, day): (i64, Option<String>) =
                statement.query_row((path, &marked.labels), |row| Ok((row.get(0)?, row.get(1)?))).map_err(lost)?;
            rows += count;
            if count > 0 {
                // The day of a page that has none sorts as no day at all.
                let day = day.filter(|day| day != "0000-00-00");
                found.insert((*path).to_owned(), day.unwrap_or_default());
            }
        }
        if rows > MOST_ROWS {
            // Python says so in the block, and which rows it read decides what it serves.
            return Err(Reason::PageUnported);
        }
        Ok(found)
    }

    /// `session_units.admit`, for every unit of the pages that `accepts` takes.
    pub fn admit<'p>(
        &self,
        paths: impl IntoIterator<Item = &'p String>,
        accepts: impl Fn(&Page) -> Result<bool, Reason>,
    ) -> Result<Admitted, Reason> {
        self.admitted(paths, accepts, None)
    }

    /// The same for the units with these references alone. Others of their pages come too where they may change
    /// whether one of these holds.
    pub fn admit_only<'p>(
        &self,
        paths: impl IntoIterator<Item = &'p String>,
        accepts: impl Fn(&Page) -> Result<bool, Reason>,
        wanted: &Wanted,
    ) -> Result<Admitted, Reason> {
        self.admitted(paths, accepts, Some(wanted))
    }

    fn admitted<'p>(
        &self,
        paths: impl IntoIterator<Item = &'p String>,
        accepts: impl Fn(&Page) -> Result<bool, Reason>,
        wanted: Option<&Wanted>,
    ) -> Result<Admitted, Reason> {
        let mut admitted = Admitted::default();
        let mut read = Vec::new();
        for path in paths {
            let Some(page) = self.page(path)? else { continue };
            if !accepts(&page)? {
                continue;
            }
            let mut units = self.of(path, wanted)?;
            if units.is_empty() {
                continue;
            }
            let pairs = self.replaced_here(path, &mut units)?;
            read.push((path, units.iter().map(|unit| unit.anchor.clone()).collect::<HashSet<_>>()));
            let before = admitted.lines.len();
            admitted.pairs.extend(pairs.into_iter().map(|(from, to)| (before + from, before + to)));
            admitted.lines.extend(units.into_iter().map(|unit| unit.line));
        }
        self.none_replaced_elsewhere(&read)?;
        Ok(admitted)
    }

    /// The page at `path` when it is a compiled note in force that no page replaced (`eligible_compiled`).
    fn page(&self, path: &str) -> Result<Option<Page>, Reason> {
        let rules = self.rules;
        let prefix = &self.reader.state.vault.managed_prefix;
        let Some(below) = path.strip_prefix(prefix.as_str()) else { return Err(Reason::PageUnported) };
        let name = below.rsplit('/').next().unwrap_or(below);
        let lower = name.to_lowercase();
        let stem = lower.strip_suffix(".md").ok_or(Reason::PageUnported)?;
        let folder = below.split('/').next().unwrap_or(below);
        // These names are ASCII, so a name that this build cannot fold is none of them.
        let among = |names: &HashSet<String>, name: &str| fold::casefold(name).is_some_and(|name| names.contains(&name));
        let closed = rules.closed_folders.as_ref().ok_or(Reason::PageUnported)?;
        if closed.iter().any(|folder| below.strip_prefix(folder.as_str()).is_some_and(|rest| rest.starts_with('/'))) {
            return Ok(None);
        }
        if among(&rules.lists, name)
            || among(&rules.append_only, folder)
            || rules.broad_endings.iter().any(|ending| stem.ends_with(ending.as_str()))
        {
            return Ok(None);
        }
        let own = self.reader.stored_frontmatter(path)?.ok_or(Reason::PageUnported)?;
        let page = Page { path: path.to_owned(), own };
        if !page.kind()?.is_some_and(|kind| rules.compiled.contains(&kind)) || self.broad(&page) {
            return Ok(None);
        }
        let status = match page.own.get("status") {
            None | Some(Value::Null) => String::new(),
            Some(Value::String(status)) => rank::registry_token(status)?,
            Some(_) => return Err(Reason::PageUnported),
        };
        if !*rules.live.get(&status).ok_or(Reason::PageUnported)? {
            return Ok(None);
        }
        let replaced = match page.own.get("superseded_by") {
            None | Some(Value::Null | Value::Bool(false)) => false,
            Some(Value::String(by)) => !by.is_empty(),
            Some(Value::Array(by)) => !by.is_empty(),
            Some(_) => return Err(Reason::PageUnported),
        };
        Ok((!replaced).then_some(page))
    }

    /// Python reads a list alone (`activation.structurally_placed`): `tags: hub` makes no hub. Neither does a tag that is
    /// a number or a day.
    fn broad(&self, page: &Page) -> bool {
        let Some(Value::Array(tags)) = page.own.get("tags") else { return false };
        tags.iter().filter_map(Value::as_str).filter_map(|tag| fold::casefold(tag.trim_matches(space))).any(|tag| {
            self.rules.broad_tags.contains(tag.trim_start_matches('#'))
        })
    }

    /// The units of a page that have an address and no fault. With `wanted`, one that replaces nothing and is not asked
    /// for stays unread, so that a shape which the port does not follow stops only the recalls that depend on it.
    fn of(&self, path: &str, wanted: Option<&Wanted>) -> Result<Vec<Candidate>, Reason> {
        let page = units::of_page(self.reader, self.units, path)?.ok_or(Reason::PageUnported)?;
        if page.units.is_empty() {
            return Ok(Vec::new());
        }
        let (hash, revision) = self.image(path)?;
        let image = Image { path, hash: &hash, revision };
        // A page without a reference of its own goes by its path.
        let parent = page.parent_ref.clone().unwrap_or_else(|| vault_ref(path));
        let texts = self.texts(path, &hash)?;
        let replacing: HashSet<String> = match wanted {
            Some(_) => self.stored_edges(path)?.into_iter().map(|(from, _)| from).collect(),
            None => HashSet::new(),
        };
        let mut found: Vec<Candidate> = Vec::new();
        for unit in &page.units {
            // Two units with one name have no address, so Python reads neither.
            if wanted.is_some() && unit_hit::doubled(&page, unit) {
                continue;
            }
            let Some(Address { reference, anchor }) = unit_hit::address(self.reader, &page, unit, &parent, &image)? else {
                continue;
            };
            let asked = wanted.is_none_or(|wanted| wanted.references.contains(&stored(&reference)));
            if !asked && unit.relations.is_empty() && !replacing.contains(&anchor) {
                continue;
            }
            let verdict = match wanted.filter(|_| unit.rows.contains_key(VERDICT)) {
                // Python leaves out a unit whose verdict no registry has.
                Some(wanted) => Some(unit_hit::verdict(wanted.verdicts, unit)?.ok_or(Reason::PageUnported)?.clone()),
                None => None,
            };
            let (rows, targets) = self.rows(unit, verdict.is_some())?;
            let (content, tags, context) = texts.get(&unit.key).ok_or(Reason::PageUnported)?;
            let tags: &[String] = if unit.form == Form::Compact { tags } else { &[] };
            let date = match rows.as_of {
                Some(day) => day,
                None => own_time(context.as_deref().unwrap_or_default(), self.deadline)?,
            };
            // A context that says only the unit's date is not said again beside that date.
            let said = context.as_deref().filter(|context| *context != date);
            found.push(Candidate {
                line: Line {
                    reference,
                    text: authored(content, tags, said).trim_matches(space).to_owned(),
                    sentence: content.trim_matches(space).to_owned(),
                    title: self.pages.page(path)?.title.clone(),
                    date,
                    kind: unit.kind.clone(),
                    categories: self.categories(unit)?,
                    verdict,
                    check_by: rows.check_by,
                    live: true,
                    ended: self.units.ended(&unit.rows, self.today),
                    path: path.to_owned(),
                    revision,
                },
                anchor,
                targets,
                from: rows.as_of_written,
                until: rows.until,
            });
        }
        Ok(found)
    }

    /// The bytes that the store holds of the page: their digest, and the revision that wrote them.
    fn image(&self, path: &str) -> Result<(String, i64), Reason> {
        self.reader
            .conn
            .prepare_cached("SELECT sha256, revision FROM store_pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))))
            .map_err(self.reader.fail(Reason::PageUnported))
    }

    /// The sentence, the tags and the context of each unit, by the key of its occurrence.
    fn texts(&self, path: &str, hash: &str) -> Result<HashMap<String, Words>, Reason> {
        let lost = |error| self.reader.fail(Reason::StoreError)(error);
        let mut statement = self
            .reader
            .conn
            .prepare_cached(
                "SELECT unit_ref, content, tags_json, context FROM semantic_units \
                 WHERE parent_path = ? AND parent_source_hash = ? AND parser_version = ?",
            )
            .map_err(lost)?;
        let rows = statement
            .query_map((path, hash, self.reader.parser_version()), |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?, row.get::<_, String>(2)?, row.get(3)?))
            })
            .map_err(lost)?;
        let mut texts = HashMap::new();
        for row in rows {
            let (key, content, tags, context) = row.map_err(lost)?;
            let tags: Vec<String> = serde_json::from_str(&tags).map_err(|_| Reason::PageUnported)?;
            texts.insert(key, (content, tags, context));
        }
        Ok(texts)
    }

    /// The rows of a unit that say when it holds and what it replaces. A row that Python would report refuses.
    fn rows(&self, unit: &Unit, judged: bool) -> Result<(Rows, Vec<String>), Reason> {
        if unit.form == Form::Compact {
            return Ok((Rows::default(), Vec::new()));
        }
        if unit.rows.keys().any(|name| self.rules.governed.contains(name) && !(judged && name == VERDICT)) {
            return Err(Reason::PageUnported);
        }
        let row = |name: &str| match unit.rows.get(name) {
            None => Ok(None),
            Some(Value::String(text)) => Ok(Some(text.trim_matches(space))),
            Some(_) => Err(Reason::PageUnported),
        };
        let date = |name: &str| match row(name)? {
            Some(text) if text.len() != 10 || calendar_day(text).is_none() => Err(Reason::PageUnported),
            text => Ok(text.map(str::to_owned)),
        };
        let (from, until) = (date("as_of")?, date("until")?);
        let ended = until.clone();
        if from.as_ref().zip(until).is_some_and(|(from, until)| until < *from)
            || !self.units.accepts("as_of", row("as_of_precision")?)
            || !self.units.accepts("until", row("until_precision")?)
            || row("context")?.is_some_and(|context| context.is_empty() || context.contains(['\r', '\n', '\u{b}', '\u{c}']))
            || row("tags")?.is_some_and(|tags| !tags.split(',').all(is_tag))
        {
            return Err(Reason::PageUnported);
        }
        let mut targets = Vec::new();
        for Relation { kind, target, has_colon } in &unit.relations {
            if !has_colon || target.is_empty() {
                return Err(Reason::PageUnported);
            }
            if *self.rules.replaces.get(kind).ok_or(Reason::PageUnported)? {
                targets.push(target.trim_matches(space).to_owned());
            }
        }
        Ok((Rows { check_by: date("check_by")?, as_of_written: from.clone(), until: ended, as_of: from }, targets))
    }

    /// `session_units.served_categories`.
    fn categories(&self, unit: &Unit) -> Result<Vec<String>, Reason> {
        let written = match (&unit.kind, unit.rows.get("category")) {
            (None, _) => unit.categories.iter().map(|(_, key)| (key.clone(), None)).collect(),
            (Some(_), Some(Value::String(categories))) => {
                let mut seen = HashSet::new();
                let mut written = Vec::new();
                for label in categories.split(',') {
                    if written.len() == MOST_CATEGORIES || !is_label(label) {
                        return Err(Reason::PageUnported);
                    }
                    let key = units::label(label)?;
                    // Compare authored keys before resolving aliases, as the parser's list validator does.
                    if !seen.insert(key.clone()) {
                        return Err(Reason::PageUnported);
                    }
                    written.push((key, None));
                }
                written
            }
            (Some(_), Some(_)) => return Err(Reason::PageUnported),
            (Some(kind), None) => vec![(units::label(&unit.title)?, Some(kind))],
        };
        let mut served = Vec::new();
        for (key, kind) in written {
            if self.rules.scoped.contains(&key) {
                return Err(Reason::PageUnported);
            }
            // A heading outside the vocabulary goes by the kind of unit that it opens.
            let category = self.rules.categories.get(&key).or(kind).cloned().unwrap_or(key);
            if !category.is_empty() {
                served.push(category);
            }
        }
        Ok(served)
    }

    /// Mark the units that another unit of the page replaces, and return who replaced whom
    /// (`working_set_currency.annotate`).
    fn replaced_here(&self, path: &str, units: &mut [Candidate]) -> Result<Vec<(usize, usize)>, Reason> {
        let mut edges: BTreeSet<(usize, usize)> = BTreeSet::new();
        for (from, to) in self.stored_edges(path)? {
            let place = |name: &String| units.iter().position(|unit| unit.anchor == *name);
            if let (Some(from), Some(to)) = (place(&from), place(&to)) {
                edges.insert((to, from));
            }
        }
        for (at, unit) in units.iter().enumerate() {
            for target in &unit.targets {
                let inside = target.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).unwrap_or(target);
                let named = inside.split('|').next().unwrap_or_default().trim_matches(space);
                let Some((page, fragment)) = named.rsplit_once('#') else { continue };
                let fragment = fragment.trim_matches(space);
                if fragment.is_empty() || !self.names_here(page.trim_matches(space), path)? {
                    continue;
                }
                // Currency resolves against admitted references. Its synthetic structure has no legacy fingerprints,
                // so even a `unit-` fragment must name a current anchor exactly.
                let anchor = fragment.strip_prefix('^').unwrap_or(fragment);
                let to = units.iter().position(|unit| unit.anchor == anchor).filter(|to| *to != at);
                edges.extend(to.map(|to| (to, at)));
            }
        }
        let called_off = called_off(units, &edges, self.today);
        let holds = effective(units, &edges, &called_off, self.today);
        for (to, _) in &holds {
            units[*to].line.live = false;
        }
        mark(units, &edges, &called_off, self.today);
        Ok(holds.into_iter().map(|(to, from)| (from, to)).collect())
    }

    /// `working_set_currency._target_fragment` compares the resolved page before it reads any unit anchor.
    fn names_here(&self, page: &str, path: &str) -> Result<bool, Reason> {
        if page.is_empty() {
            return Ok(true);
        }
        // A URI or percent-encoded name passes through Python's reference and URL decoders before the lookup.
        if page.contains(['%', ':', '#', '[', ']', '\\']) {
            return Err(Reason::PageUnported);
        }
        let links = Links::new(self.reader, self.pages.silence()?, self.pages.behind()?, self.pages.passages).with_files();
        match links.resolve(page)? {
            Found::One(found) => Ok(found.path == path),
            Found::Nothing => Ok(false),
            Found::Unsure(_) => Err(Reason::PageUnported),
        }
    }

    /// The replacements on one page that the store holds (`relationships.same_page_pairs`).
    fn stored_edges(&self, path: &str) -> Result<Vec<(String, String)>, Reason> {
        if !self.reader.has_table("store_relationships")? {
            return Ok(Vec::new());
        }
        let lost = |error| self.reader.fail(Reason::StoreError)(error);
        let mut statement = self
            .reader
            .conn
            .prepare_cached(
                "SELECT src.anchor, dst.anchor, r.relation_type FROM store_unit_ids src \
                 JOIN store_relationships r ON r.source_unit_id = src.id \
                 JOIN store_unit_ids dst ON dst.id = r.target_unit_id AND dst.parent_path = src.parent_path \
                 WHERE src.parent_path = ? AND r.retired_revision IS NULL \
                 AND src.parent_ref IS NOT NULL AND dst.parent_ref IS NOT NULL AND src.id != dst.id",
            )
            .map_err(lost)?;
        let rows = statement
            .query_map([path], |row| Ok((row.get(0)?, row.get(1)?, row.get::<_, String>(2)?)))
            .map_err(lost)?;
        let mut found = Vec::new();
        for row in rows {
            let (from, to, kind) = row.map_err(lost)?;
            if self.rules.replaces.get(&kind) == Some(&true) {
                found.push((from, to));
            }
        }
        Ok(found)
    }

    /// Whether `fragment` is the name of one unit of the page, and not of one of those that were `read`.
    fn another(&self, path: &str, read: &HashSet<String>, fragment: &str) -> Result<bool, Reason> {
        let name = fragment.strip_prefix('^').unwrap_or(fragment);
        if read.iter().any(|anchor| anchor.eq_ignore_ascii_case(name)) {
            return Ok(false);
        }
        let page = units::of_page(self.reader, self.units, path)?.ok_or(Reason::PageUnported)?;
        Ok(page.units.iter().filter(|unit| unit.anchor.as_deref() == Some(name)).count() == 1)
    }

    /// Refuses when another page may replace a unit of these pages: the exact unit is the graph's to say
    /// (`unit_corrections.replaced_units`).
    fn none_replaced_elsewhere(&self, read: &[(&String, HashSet<String>)]) -> Result<(), Reason> {
        if read.is_empty() {
            return Ok(());
        }
        if !self.rules.graph {
            return Err(Reason::PageUnported);
        }
        let conn: &Connection = self.reader.conn;
        let lost = |error| self.reader.fail(Reason::StoreError)(error);
        for (path, anchors) in read {
            let page = format!("file:{path}");
            let known: Option<String> = {
                use rusqlite::OptionalExtension;
                conn.prepare_cached("SELECT source_hash FROM graph_nodes WHERE node_key = ?")
                    .and_then(|mut statement| statement.query_row([&page], |row| row.get(0)).optional())
                    .map(Option::flatten)
                    .map_err(lost)?
            };
            if known.as_deref() != Some(self.image(path)?.0.as_str()) {
                return Err(Reason::GraphBehind);
            }
            let mut statement = conn
                .prepare_cached(
                    "SELECT DISTINCT source_path, relation_type, raw_relation, json_extract(metadata, '$.target_fragment') \
                     FROM graph_edges \
                     WHERE dst_page_key = ? AND origin = 'semantic_relation' AND source_path <> ? \
                     AND json_extract(metadata, '$.target_fragment') IS NOT NULL",
                )
                .map_err(lost)?;
            type Edge = (String, Option<String>, Option<String>, String);
            let edges = statement
                .query_map((&page, path), |row| -> rusqlite::Result<Edge> {
                    Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
                })
                .map_err(lost)?;
            for edge in edges {
                let (from, kind, raw, fragment) = edge.map_err(lost)?;
                // The meaning of what a page wrote is decided when it is read. A name that no registry has replaces
                // nothing.
                let kind = match kind {
                    None => self.graph.meaning(&raw.unwrap_or_default())?,
                    kind => kind,
                };
                let Some(kind) = kind else { continue };
                // A name that surely is another unit's says nothing of the units that were read.
                if self.rules.replaces.get(&kind) != Some(&false)
                    && !self.another(path, anchors, &fragment)?
                    && self.pages.speaks(&from)?
                {
                    return Err(Reason::PageUnported);
                }
            }
        }
        Ok(())
    }
}

impl Rules {
    /// Whether the page is of a type that holds a profile.
    pub fn profile(&self, page: &Page) -> Result<bool, Reason> {
        Ok(page.kind()?.is_some_and(|kind| self.profiles.contains(&kind)))
    }

    /// Whether the page is of a type that holds a person's profile and names no subject.
    pub fn global_profile(&self, page: &Page) -> Result<bool, Reason> {
        Ok(self.profile(page)? && page.declared("topics")?.is_empty())
    }

    /// `positions.framed_elsewhere`: whether the page is read by the stance or by a profile, as such.
    pub fn framed_elsewhere(&self, page: &Page) -> Result<bool, Reason> {
        Ok(page.is_true("stance") || self.profile(page)?)
    }
}

/// A unit's sentence, the tags of an observation in one line and its context.
type Words = (String, Vec<String>, Option<String>);

/// `session_units.authored_text`: a unit's sentence with the tags and the `(context)` that the parser takes off its
/// end, so that a rule keeps the exception in its brackets. A unit without a sentence has no text, whatever stands
/// after it.
fn authored(content: &str, tags: &[String], context: Option<&str>) -> String {
    if content.is_empty() {
        return String::new();
    }
    let mut text = content.to_owned();
    for tag in tags {
        text.push_str(" #");
        text.push_str(tag);
    }
    if let Some(context) = context.filter(|context| !context.is_empty()) {
        text.push_str(" (");
        text.push_str(context);
        text.push(')');
    }
    text
}

/// `session_units.current`: a unit in force, with the date of its review when that has passed.
pub enum Standing {
    Gone,
    Ended,
    Current(Option<String>),
}

pub fn standing(line: &Line, today: (u32, u32, u32)) -> Standing {
    if !line.live {
        Standing::Gone
    } else if line.ended {
        Standing::Ended
    } else {
        Standing::Current(line.check_by.clone().filter(|day| calendar_day(day).is_some_and(|day| day < today)))
    }
}

/// `session_units.serve`: whole lines within `limit`, in the order given.
pub fn serve(
    admitted: Vec<Line>,
    today: (u32, u32, u32),
    limit: i64,
    cost: impl Fn(&Line, Option<&str>) -> i64,
) -> Served {
    let mut served = Served::default();
    let mut used = 0;
    for line in admitted {
        let due = match standing(&line, today) {
            Standing::Gone => continue,
            Standing::Ended => {
                served.expired += 1;
                continue;
            }
            Standing::Current(due) => due,
        };
        let taken = cost(&line, due.as_deref()) + 1;
        if line.text.is_empty() || used + taken > limit {
            served.omitted += 1;
            continue;
        }
        used += taken;
        served.lines.push((line, due));
    }
    served
}

/// A served line as the stance and the profiles show it.
pub fn item(line: &Line, due: Option<&str>) -> J {
    let mut item = vec![("ref", J::str(&line.reference)), ("text", J::str(&line.text))];
    if !line.categories.is_empty() {
        item.push(("categories", J::Arr(line.categories.iter().map(J::str).collect())));
    }
    item.extend(due.map(|day| ("review_due", J::str(day))));
    J::obj(item)
}

/// `domain_profiles._digest`: the name of what a block holds.
pub fn digest(value: &J) -> Result<String, Reason> {
    let mut digest = sha256::hex_digest(pyjson::sorted_as_written(value)?.as_bytes());
    digest.truncate(24);
    Ok(digest)
}

/// `" ".join(text.split())`.
pub fn collapsed(text: &str) -> String {
    text.split(space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")
}

#[derive(Default)]
struct Rows {
    check_by: Option<String>,
    as_of: Option<String>,
    /// `as_of` again, for the start: the other is spent on the date of the line.
    as_of_written: Option<String>,
    until: Option<String>,
}

/// `working_set_currency.own_time`: the first day that a unit's context names, unless something is due on it.
fn own_time(context: &str, deadline: &Regex) -> Result<String, Reason> {
    static DAY: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[0-9]{4}-[0-9]{2}-[0-9]{2}").expect("a fixed pattern"));
    let text: String = context.chars().take(512).collect();
    // Python's date parser takes ASCII alone, but the regexp bounds a match by Unicode decimal digits.
    let digit = |edge: Option<char>| -> Result<bool, Reason> {
        match edge {
            Some(c) if fold::recent(c) => Err(Reason::PageUnported),
            Some(c) => Ok(c.general_category() == GeneralCategory::DecimalNumber),
            None => Ok(false),
        }
    };
    let mut from = 0;
    while let Some(found) = DAY.find_at(&text, from) {
        let (before, after) = (&text[..found.start()], &text[found.end()..]);
        if digit(before.chars().next_back())? || digit(after.chars().next())? {
            // The pattern may start again within these digits.
            from = found.start() + 1;
            continue;
        }
        from = found.end();
        let start = before.char_indices().rev().nth(31).map_or(0, |(at, _)| at);
        let prefix = &before[start..];
        if prefix.chars().any(fold::recent) {
            return Err(Reason::PageUnported);
        }
        if !deadline.is_match(&fold::caseless(prefix)) && calendar_day(found.as_str()).is_some() {
            return Ok(found.as_str().to_owned());
        }
    }
    Ok(String::new())
}

/// A label that `canonicalize_category` accepts, in plain letters.
fn is_label(written: &str) -> bool {
    let label = written.trim_matches(space);
    label.len() <= 64
        && label.starts_with(|c: char| c.is_ascii_alphabetic())
        && label.chars().all(|c| c.is_ascii_alphanumeric() || " _-".contains(c))
}

/// A tag that `_is_valid_tag` accepts, in plain letters.
fn is_tag(written: &str) -> bool {
    let tag = written.trim_matches(space);
    tag.len() <= 64
        && !tag.is_empty()
        && tag.split('/').all(|part| part.starts_with(|c: char| c.is_ascii_alphanumeric()))
        && tag.chars().all(|c| c.is_ascii_alphanumeric() || "_-/".contains(c))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(text: &str, check_by: Option<&str>, live: bool, ended: bool) -> Line {
        Line {
            reference: format!("ref#{text}"),
            text: text.to_owned(),
            sentence: text.to_owned(),
            title: String::new(),
            date: String::new(),
            kind: None,
            categories: Vec::new(),
            verdict: None,
            check_by: check_by.map(str::to_owned),
            live,
            ended,
            path: "Knowledge Base/Notes/a.md".to_owned(),
            revision: 1,
        }
    }

    /// Catches a line cut to fit, one that hides those after it, and a replaced unit that is counted.
    #[test]
    fn whole_lines_within_the_bound() {
        let lines = vec![
            line("four", Some("2026-01-01"), true, false),
            line("a line that is too long", None, true, false),
            line("gone", None, false, false),
            line("over", None, true, true),
            line("five", Some("2026-01-02"), true, false),
        ];
        let served = serve(lines, (2026, 1, 2), 10, |line, _| line.text.len() as i64);
        let read: Vec<_> = served.lines.iter().map(|(line, due)| (line.text.as_str(), due.as_deref())).collect();
        assert_eq!(read, [("four", Some("2026-01-01")), ("five", None)]);
        assert_eq!((served.omitted, served.expired), (1, 1));
    }

    /// What a chain of units, each of which replaces the one before, serves on the 20th. A unit is its start and its
    /// end as days of the month, 0 for none.
    fn chain(units: &[(u32, u32)]) -> Vec<String> {
        let today = (2026, 11, 20);
        let day = |day: u32| (day > 0).then(|| format!("2026-11-{day:02}"));
        let mut units: Vec<Candidate> = units
            .iter()
            .enumerate()
            .map(|(at, &(from, until))| Candidate {
                line: line(&format!("line {at}"), None, true, until > 0 && until < today.2),
                anchor: format!("line{at}"),
                targets: Vec::new(),
                from: day(from),
                until: day(until),
            })
            .collect();
        let edges: BTreeSet<(usize, usize)> = (1..units.len()).map(|at| (at - 1, at)).collect();
        let called_off = called_off(&units, &edges, today);
        for (to, _) in effective(&units, &edges, &called_off, today) {
            units[to].line.live = false;
        }
        mark(&mut units, &edges, &called_off, today);
        units.into_iter().filter(|unit| unit.line.live && !unit.line.ended).map(|unit| unit.line.text).collect()
    }

    /// Catches a change that is served before its day, and a line that is claimed to hold after its change was replaced
    /// early or has ended. `tests/test_standing_rules.py` asks Python the same.
    #[test]
    fn a_chain_of_changes_serves_what_holds_today() {
        let dropped = |day: u32| format!(
            "[Not confirmed in force: a change to this from 2026-11-{day:02} was itself replaced from an earlier day; \
             first read what replaced it] line 0"
        );
        let later = |day: u32, at: usize| format!("[Not in force before 2026-11-{day:02}] line {at}");
        let plain = |at: usize| format!("line {at}");
        for (units, served) in [
            (vec![(0, 0), (22, 0)], vec![plain(0), later(22, 1)]),
            (vec![(0, 0), (1, 0)], vec![plain(1)]),
            (vec![(0, 0), (22, 0), (29, 0)], vec![plain(0), later(22, 1), later(29, 2)]),
            (vec![(0, 0), (29, 0), (22, 0)], vec![plain(0), later(22, 2)]),
            (vec![(0, 0), (29, 0), (0, 0)], vec![dropped(29), plain(2)]),
            (vec![(0, 0), (29, 0), (15, 0)], vec![dropped(29), plain(2)]),
            (vec![(0, 0), (19, 0), (15, 0)], vec![dropped(19), plain(2)]),
            (vec![(0, 0), (15, 0), (15, 0)], vec![plain(2)]),
            (vec![(0, 0), (25, 0), (23, 0), (19, 0)], vec![dropped(25), plain(3)]),
            (vec![(0, 0), (29, 0), (25, 0), (19, 0)], vec![dropped(29), plain(3)]),
            // What replaced the planned change has ended since.
            (vec![(0, 0), (29, 0), (15, 18)], vec![dropped(29), later(29, 1)]),
            (vec![(0, 0), (1, 10)], vec![
                "[Not confirmed in force: a change to this ran from 2026-11-01 to 2026-11-10; read that change first] line 0"
                    .to_owned(),
            ]),
            (vec![(0, 0), (1, 10), (11, 0)], vec![plain(2)]),
        ] {
            assert_eq!(chain(&units), served, "{units:?}");
        }
    }

    #[test]
    fn a_unit_is_served_with_what_its_author_wrote_after_its_sentence() {
        let tags = ["kiln".to_owned(), "glaze".to_owned()];
        let rule = "Fire on weekdays only";
        for (content, tags, context, text) in [
            (rule, &tags[..0], Some("except a commission"), "Fire on weekdays only (except a commission)"),
            (rule, &tags[..], Some("2026-03-01"), "Fire on weekdays only #kiln #glaze (2026-03-01)"),
            (rule, &tags[..1], None, "Fire on weekdays only #kiln"),
            (rule, &tags[..0], Some(""), "Fire on weekdays only"),
            // A unit without a sentence is not served, so nothing stands in for one.
            ("", &tags[..], Some("except a commission"), ""),
        ] {
            assert_eq!(authored(content, tags, context), text);
        }
    }

    /// `working_set_currency._DEADLINE_CUE`: what the worker sends with each recall.
    const DUE: &str =
        r"(?:\bdue|\bby|\bbefore|\buntil|\btill|\bdeadline|\bexpir\w*|\bno later than)(?:\s+on)?[\s:,-]*$";

    /// Catches a rule dated by the day on which something else is due, or by digits that are no day.
    #[test]
    fn a_unit_is_dated_by_its_context() {
        let deadline = crate::recall::turn::deadline(DUE).unwrap();
        for (context, day) in [
            ("2026-01-02", "2026-01-02"),
            ("due on 2026-01-02, said 2026-01-01", "2026-01-01"),
            ("expires: 2026-01-02", ""),
            // `re.IGNORECASE` takes a dotless i for an i.
            ("deadl\u{131}ne 2026-01-02", ""),
            ("nearby 2026-01-02", "2026-01-02"),
            ("no later than 2026-01-02", ""),
            // Python's white space holds the information separators, and its words hold no combining mark.
            ("due\u{1c}2026-01-02", ""),
            ("e\u{301}by 2026-01-02", ""),
            ("expire\u{301} 2026-01-02", "2026-01-02"),
            // A newer pictograph is no letter in any version.
            ("\u{1fae8}by 2026-01-02", ""),
            ("12026-01-02", ""),
            ("\u{663} 2026-01-02", "2026-01-02"),
            ("\u{663}2026-01-02", ""),
            ("2026-01-02\u{663}", ""),
            ("\u{b2}2026-01-02", "2026-01-02"),
            ("2026-13-01 2026-02-28", "2026-02-28"),
        ] {
            assert_eq!(own_time(context, &deadline).unwrap(), day, "{context}");
        }
        // A digit and a letter that the oldest Python does not know.
        for context in ["\u{11f53}2026-01-02", "\u{1e030}by 2026-01-02"] {
            assert_eq!(own_time(context, &deadline), Err(Reason::PageUnported), "{context}");
        }
    }
}
