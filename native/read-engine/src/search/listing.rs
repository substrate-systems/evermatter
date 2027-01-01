//! The cursor of a complete, paged list of units (`unit_listing.py`). The list orders its units by a key alone, so a
//! page continues from the last key shown. `paging.rs` holds the spelling of the `more` value.
//!
//! A list is what a search gives for exact categories or kinds when it has no words, or when it takes them literally
//! (`keyword`). Any other search of units refuses.

use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use rusqlite::types::Value as Sql;
use serde::Deserialize;
use serde_json::{json, Map, Value};
use unicode_properties::{GeneralCategory, GeneralCategoryGroup, UnicodeGeneralCategory};

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;

use super::category_ties::{self, Expansion};
use super::paging::{count, is_token as is_ranked, request_digest, short_digest, spell, text, unspell, Refusal, DIGEST_CHARS, VERSION};
use super::refusal::Stop;
use super::query::space;
use super::{query, units, Filters, Paging};

const PREFIX: &str = "ul1.";

/// The furthest place that a list's value may name. A list holds far fewer units, and the place, what follows it and
/// the numbers of the first line then stay far inside an i64.
const MOST_POSITION: i64 = 1 << 53;
/// The names that a list reads, and so the only ones that may be sent as null: Python refuses a null under any other.
const ARGUMENTS: [&str; 6] = ["query", "limit", "detail", "filters", "more", "options"];
/// Python refuses a null for `scope`, as the ranked arguments say.
const OPTIONS: [&str; 3] = ["categories", "kinds", "rerank"];
/// The levels that a request can ask for, `mixed` apart.
const LEVELS: [&str; 4] = ["auto", "page", "unit", "passage"];

/// `read_engine_search_state._listing`: how a list is cut, and what its categories and kinds mean. A label that no map
/// names stands for itself.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Vocabulary {
    /// `unit_listing.PAGE_CAP`.
    page_cap: i64,
    /// The most units that a widened list which the store cannot page may propose (`unit_listing.WIDENED_WHOLE_MAX`).
    pub widened_whole: i64,
    /// The day that a page without one sorts under (`unit_listing.UNDATED`).
    pub undated: String,
    /// Below this total Python names near categories too (`category_counts.SHORT_TOTAL`).
    short_total: i64,
    /// The key that `store_meta` holds while pages wait to be read under a higher limit of categories.
    limit_pass: String,
    /// The most characters of a unit that a hit shows.
    pub excerpt: usize,
    /// The kind of an observation in one line.
    pub compact_kind: String,
    /// Whether the registry has an error, so that no label can be trusted.
    invalid: bool,
    /// Categories that hold only for some projects or types.
    pub scoped: HashSet<String>,
    /// What each known label is resolved to.
    pub categories: HashMap<String, String>,
    kinds: HashMap<String, String>,
    /// The labels under which a page may write a category, and the headings that a kind goes by.
    category_labels: HashMap<String, Vec<String>>,
    heading_labels: HashMap<String, Vec<String>>,
    /// The verdict that each folded spelling names.
    pub verdicts: HashMap<String, String>,
    /// The most values of a list filter (`structured_filters.MAX_LIST_VALUES`).
    most_values: usize,
    /// The most code points of a category label (`semantic_units.CATEGORY_MAX_CHARS`).
    most_chars: usize,
    pub ties: category_ties::Config,
}

/// The list that a request asks for.
#[derive(Debug, Default)]
pub(super) struct Asked {
    /// The digest that its `more` values carry.
    pub request: String,
    /// The query as the caller wrote it.
    pub query: String,
    /// Whether the query has words, which then stand in each unit of the list.
    pub words: bool,
    pub filters: Filters,
    /// Whether the caller asked for the literal reading, which without words changes the log alone.
    pub keyword: bool,
    pub limit: i64,
    pub never_rerank: bool,
    pub vault: bool,
    pub size: usize,
    pub cursor: Option<Cursor>,
    /// The categories that the caller named, resolved, in the caller's order.
    pub named: Vec<String>,
    /// What accepted ties add to them (`widen_categories`). The list then holds both, those of the named ones first.
    pub widening: Option<Expansion>,
    /// What the first line says of categories that are not added.
    pub note: Option<String>,
    /// Every category of the list.
    pub categories: Option<BTreeSet<String>>,
    pub kinds: Option<BTreeSet<String>>,
    pub labels: Labels,
    /// In place of `labels.others`: what holds for the matches that only the asked project keeps out, when a reply counts
    /// them.
    pub unfiled: Option<(String, Vec<Sql>)>,
}

fn letter(c: char) -> bool {
    c.general_category_group() == GeneralCategoryGroup::Letter
}

/// Whether a category's name can hold this character.
fn plain(c: char) -> bool {
    let class = c.general_category();
    letter(c) || matches!(c, '_' | '-') || matches!(class, GeneralCategory::DecimalNumber | GeneralCategory::SpaceSeparator)
}

/// `structured_filters._resolve_scalar_language` validates a category on both sides of resolution. A compatibility
/// fold can insert marks or make its key longer, so the caller also checks the returned key.
fn category_spelling(written: &str, most_chars: usize) -> bool {
    written.starts_with(letter)
        && written.chars().count() <= most_chars
        && written.chars().all(|c| fold::settled(c) && plain(c))
}

/// What an option says, or None when it says nothing.
pub(super) fn option<'a>(args: &'a Value, name: &str) -> Option<&'a Value> {
    args.get("options").and_then(|options| options.get(name)).filter(|value| !value.is_null())
}

/// What the arguments of a list say but for its categories, its kinds and its place, and the level that they ask for. The
/// caller reads the options that name categories. Any argument that a list does not read refuses.
pub(super) fn arguments(args: &Value, default_limit: i64) -> Result<(Asked, &str), Reason> {
    let (mut asked, mut level) = (Asked { limit: default_limit, ..Asked::default() }, "auto");
    for (key, value) in args.as_object().into_iter().flatten() {
        match (key.as_str(), value) {
            (key, Value::Null) if ARGUMENTS.contains(&key) => {}
            ("query", Value::String(text)) => asked.query.clone_from(text),
            ("limit", value) => asked.limit = value.as_i64().filter(|limit| *limit > 0).ok_or(Reason::ArgsUnported)?,
            ("detail", Value::String(detail)) if detail == "compact" => {}
            ("filters", Value::Object(filters)) if filters.is_empty() => {}
            ("filters", written) => asked.filters.express(written)?,
            ("types" | "tags" | "projects" | "file_types", Value::Null) => {}
            ("deep", Value::Null | Value::Bool(false)) => {}
            (name @ ("types" | "tags" | "projects" | "file_types"), written) => asked.filters.set(name, written)?,
            ("more", Value::String(_)) | ("options", Value::Object(_)) => {}
            _ => return Err(Reason::ArgsUnported),
        }
    }
    asked.words = !asked.query.trim_matches(space).is_empty();
    let mut shortcuts = Map::new();
    for (option, value) in args.get("options").and_then(Value::as_object).into_iter().flatten() {
        match (option.as_str(), value) {
            (option, Value::Null) if OPTIONS.contains(&option) => {}
            ("file_types", written) if args.get("file_types").is_none_or(Value::is_null) => {
                if !written.is_null() {
                    asked.filters.set("file_types", written)?;
                }
            }
            ("exclude_file_types", Value::Null) => {}
            ("exclude_file_types", written) => asked.filters.set("exclude_file_types", written)?,
            ("speakers" | "source_kinds" | "domains", Value::Null) => {}
            // Python also finds the speakers whose voice profile is linked to a named person's page. This port does not read
            // the profiles, so it refuses a name.
            ("speakers", Value::Array(names)) if !asked.words && names.is_empty() => {}
            (name @ ("source_kinds" | "domains"), Value::Array(values)) if !asked.words => {
                let field = if name == "source_kinds" { "page.source_kind" } else { "page.domain" };
                if !values.is_empty() {
                    shortcuts.insert(field.to_owned(), json!({"$in": values}));
                }
            }
            ("graph", Value::Bool(true))
            | ("graph_enrich" | "include_timings" | "explain" | "prefer_used" | "widen_outside_kb", Value::Bool(false))
            | ("purpose", Value::Null) if !asked.words => {}
            // A filter-only list orders by its key without applying recency boosts or demotion.
            ("prefer_active" | "temporal", Value::Bool(_)) if !asked.words => {}
            ("categories" | "kinds", Value::Array(names)) => asked.filters.beside(names.len())?,
            ("list_categories" | "widen_categories", Value::Bool(_)) => {}
            ("rerank", Value::Bool(false)) => asked.never_rerank = true,
            ("scope", Value::String(scope)) if scope == "vault" => asked.vault = true,
            ("scope", Value::String(scope)) if scope == "kb" => {}
            ("result_level", Value::String(named)) if LEVELS.contains(&named.as_str()) => level = named,
            ("mode", Value::String(mode)) if mode == "keyword" => asked.keyword = true,
            ("mode", Value::String(mode)) if mode == "hybrid" => {}
            _ => return Err(Reason::ArgsUnported),
        }
    }
    if !shortcuts.is_empty() {
        // The worker conjoins its page shortcuts with the written expression. The cursor still digests the wire fields.
        let shortcuts = Value::Object(shortcuts);
        let expression = match args.get("filters").and_then(Value::as_object) {
            Some(written) if !written.is_empty() => json!({"$and": [written, shortcuts]}),
            _ => shortcuts,
        };
        asked.filters.express(&expression)?;
    }
    Ok((asked, level))
}

impl Vocabulary {
    /// The list that `args` asks for, or None when they name neither a category nor a kind. Every argument that this list
    /// does not read refuses.
    pub fn asked(&self, args: &Value, default_limit: i64, paging: &Paging) -> Result<Option<Asked>, Stop> {
        // The companion of a complete list can be empty without changing how category counts admit their operands.
        let listed = |name| option(args, name).filter(|value| !value.as_array().is_some_and(Vec::is_empty));
        let (categories, kinds) = (listed("categories"), listed("kinds"));
        if categories.is_none() && kinds.is_none() {
            return Ok(None);
        }
        let (asked, level) = arguments(args, default_limit)?;
        if !matches!(level, "auto" | "unit") {
            return Err(Reason::ArgsUnported.into());
        }
        let Asked { query, words, filters, keyword, limit, never_rerank, vault, .. } = asked;
        // Beside words Python also counts the matches that belong to no project.
        let probes = words && filters.of_projects();
        let plain = query.len() <= MOST_QUERY && !query.contains('\0') && (!probes || (1..=100).contains(&limit));
        if self.invalid || words && !(keyword && plain) {
            return Err(Reason::ArgsUnported.into());
        }
        // SQLite folds the case of ASCII alone. A unit that holds the words in lower case then holds them for Python too,
        // and Python takes no other one from the store.
        let lower = fold::lower(&query).ok_or(Reason::ArgsUnported)?;
        let needles = if words { query::needles(&lower) } else { Vec::new() };
        let mut list = self.proposing(categories, kinds)?;
        let widens = option(args, "widen_categories") == Some(&Value::Bool(true));
        let request = digest(&paging.fields(args, limit)?);
        let cursor = match super::more(args)? {
            None => None,
            // Python ranks the units for such a value and makes no list.
            Some(more) if is_ranked(more) => {
                paging.page(args, limit)?;
                return Err(Reason::ArgsUnported.into());
            }
            Some(more) => {
                let cursor = if widens { decode(more, &request) } else { continued(more, &request) };
                Some(cursor.map_err(|refusal| paging.stop(refusal, more))?)
            }
        };
        if cursor.as_ref().is_some_and(|cursor| cursor.position > MOST_POSITION) {
            return Err(Reason::ArgsUnported.into());
        }
        // A place without a tier is in the exact list that Python gives for one that is too long to widen.
        let exact = cursor.as_ref().is_some_and(|cursor| cursor.after.tier.is_none());
        let widening = if widens && !exact { Some(self.ties.expansion(&list.named)?) } else { None };
        let note = match &widening {
            Some(widening) => widening.note(),
            None => widens.then(|| self.ties.too_long.clone()),
        };
        if let Some(widening) = &widening {
            // Python then searches for these as well, so they count among the values that one search takes.
            filters.clone().beside(widening.added.len())?;
            let every = list.named.iter().chain(&widening.added).cloned().collect();
            let kinds = list.kinds.take();
            list = Asked { named: list.named, ..self.of(Some(every), kinds) };
        }
        list.labels.others = others(&needles, &filters)?;
        // A later page says nothing of what no page of the search will show.
        list.unfiled = (probes && cursor.is_none()).then(|| filters.unfiled()).transpose()?.map(|wanted| holding(&needles, wanted));
        let size = usize::try_from(limit.clamp(1, self.page_cap.max(1))).map_err(|_| Reason::BadFrame)?;
        Ok(Some(Asked { request, query, words, filters, keyword, limit, never_rerank, vault, size, cursor, widening, note, ..list }))
    }

    /// The list of every unit of these categories and kinds, each a list of names or none.
    pub fn proposing(&self, categories: Option<&Value>, kinds: Option<&Value>) -> Result<Asked, Reason> {
        type Values = Result<Option<Vec<String>>, Reason>;
        let values = |value: Option<&Value>, known: &HashMap<String, String>, category: bool| -> Values {
            let Some(value) = value else { return Ok(None) };
            let values = value.as_array().filter(|values| (1..=self.most_values).contains(&values.len()))
                .ok_or(Reason::ArgsUnported)?;
            let mut found = Vec::new();
            for value in values {
                let written = value.as_str().ok_or(Reason::ArgsUnported)?;
                // A new spelling must fit within the same byte budget as the former ASCII labels.
                let spelling = written.trim_matches(space);
                let spelling = if category { spelling } else { spelling.trim_end_matches(':').trim_matches(space) };
                if !category_spelling(spelling, self.most_chars)
                    || (!written.is_ascii() && written.len() > self.most_chars)
                {
                    return Err(Reason::ArgsUnported);
                }
                let label = units::label(spelling).ok().filter(|label| category_spelling(label, self.most_chars))
                    .ok_or(Reason::ArgsUnported)?;
                if category && self.scoped.contains(&label) {
                    return Err(Reason::ArgsUnported);
                }
                let key = known.get(&label).cloned().unwrap_or(label);
                if category && !category_spelling(&key, self.most_chars) {
                    return Err(Reason::ArgsUnported);
                }
                if !found.contains(&key) {
                    found.push(key);
                }
            }
            Ok(Some(found))
        };
        let categories = values(categories, &self.categories, true)?;
        let kinds = values(kinds, &self.kinds, false)?;
        let named = categories.clone().unwrap_or_default();
        let each = |names: Vec<String>| names.into_iter().collect();
        Ok(Asked { named, ..self.of(categories.map(each), kinds.map(each)) })
    }

    /// The list of every unit of these resolved categories and kinds.
    pub fn of(&self, categories: Option<BTreeSet<String>>, kinds: Option<BTreeSet<String>>) -> Asked {
        // `UnitQueryPlan`: a block without a category that the registry knows goes by its kind.
        let labels = Labels {
            categories: categories.as_ref().map(|asked| {
                (spelled(asked, &self.category_labels), spelled(asked, &self.heading_labels))
            }),
            kinds: kinds.as_ref().map(|asked| spelled(asked, &self.heading_labels)),
            ..Labels::default()
        };
        Asked { categories, kinds, labels, ..Asked::default() }
    }

    /// What `semantic_language_registry.resolve_category` makes of a label that no page bears: a known category, or the
    /// label itself. Refuses one that the worker may read otherwise.
    pub fn resolved(&self, written: &str) -> Result<String, Reason> {
        let label = units::label(written)?;
        Ok(self.categories.get(&label).cloned().unwrap_or(label))
    }

    /// Whether `semantic_units.canonicalize_category` gives this resolved name back, so that a search can name it.
    pub fn nameable(&self, key: &str) -> Result<bool, Reason> {
        if !key.starts_with(letter) || key.chars().count() > self.most_chars {
            return Ok(false);
        }
        if key.chars().any(|c| c.general_category() == GeneralCategory::OtherNumber) {
            // Python takes some of these as digits.
            return Err(Reason::PageUnported);
        }
        Ok(key.chars().all(plain) && units::label(key)? == key)
    }

    /// Whether the registry has no error, so that its labels can be trusted.
    pub fn valid(&self) -> bool {
        !self.invalid
    }

    /// Whether Python names the categories near those of this list. One that asked for the tied categories holds them, or
    /// says why it does not.
    pub fn short(&self, asked: &Asked, total: i64) -> bool {
        !asked.named.is_empty() && asked.widening.is_none() && asked.note.is_none() && total < self.short_total
    }

    /// Refuses while pages wait to be read again for the categories that an earlier limit left out.
    pub fn settled(&self, reader: &Reader) -> Result<(), Reason> {
        let waits: bool = reader
            .conn
            .query_row("SELECT EXISTS(SELECT 1 FROM store_meta WHERE key = ?)", [&self.limit_pass], |row| row.get(0))
            .map_err(reader.fail(Reason::StoreError))?;
        if waits { Err(Reason::RowsOutdated) } else { Ok(()) }
    }
}

/// The most bytes of words that a list takes.
const MOST_QUERY: usize = 512;

/// What a unit `u` of a list must hold beside its labels, as conditions that each start with AND, and their values: every
/// one of the `needles`, and a page that passes the filters.
pub(super) fn others(needles: &[String], filters: &Filters) -> Result<(String, Vec<Sql>), Reason> {
    Ok(holding(needles, filters.wanted()?))
}

/// The same with what a page must hold, given as `Filters::wanted` gives it.
fn holding(needles: &[String], (wanted, held): (String, Vec<Sql>)) -> (String, Vec<Sql>) {
    let mut sql = " AND instr(lower(u.content), ?) > 0".repeat(needles.len());
    let mut values: Vec<Sql> = needles.iter().cloned().map(Sql::Text).collect();
    if !wanted.is_empty() {
        sql += &format!(" AND EXISTS(SELECT 1 FROM pages p WHERE p.path = u.parent_path{wanted})");
        values.extend(held);
    }
    (sql, values)
}

/// The ranking switches of a request, which a complete list does not read (`listing_request` in `commands.op_find`).
const RANKING: [&str; 4] = ["graph", "rerank", "rerank_max_candidates", "explain"];

/// The digest that the values of a complete list carry, from the `fields` of a request.
pub(super) fn digest(fields: &BTreeMap<String, J>) -> String {
    let listed = fields.iter().filter(|(name, _)| !RANKING.contains(&name.as_str()));
    request_digest(&listed.map(|(name, value)| (name.as_str(), value.clone())).collect::<Vec<_>>())
}

/// Each label that proposes one of `asked`. A key that has no others goes by itself.
fn spelled(asked: &BTreeSet<String>, labels: &HashMap<String, Vec<String>>) -> Vec<String> {
    let all = asked.iter().flat_map(|key| labels.get(key).map_or(std::slice::from_ref(key), Vec::as_slice));
    all.cloned().collect::<BTreeSet<_>>().into_iter().collect()
}

/// `vault_store.read._triple`, digested: the memory in `scope` as the store's snapshot holds it. Its revision counts the
/// writes of pages, where the window's own counts the commits.
pub(super) fn memory(reader: &Reader, scope: &str) -> Result<String, Reason> {
    let (pages, rows, revision): (i64, Option<String>, i64) = reader
        .conn
        .query_row(
            &format!(
                "SELECT COUNT(*), (SELECT value FROM meta WHERE key = 'frequency_revision'), \
                 (SELECT revision FROM store_mode WHERE id = 1) FROM pages WHERE {scope} = 1"
            ),
            [],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .map_err(reader.fail(Reason::StoreError))?;
    let rows = rows.ok_or(Reason::RowsOutdated)?;
    let stamp = format!("store:{revision}:{rows}:parser:{}", reader.parser_version());
    Ok(self::revision(&J::Arr(vec![J::Int(pages), J::Int(revision), J::Str(stamp)])))
}

/// `unit_listing.Key`, with the tier that a widened list puts in front of it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Key {
    /// 0 for the exact tier and 1 for the related one; None in an exact list. One list holds one kind.
    pub tier: Option<i64>,
    /// 1 for a superseded unit, else 0.
    pub demoted: i64,
    pub updated: String,
    pub parent_path: String,
    pub source_order: i64,
}

/// The order of a list. The tier and the demotion ascend, then the newest page comes first, then the path descends, then
/// a page's units are in source order (`unit_listing.ordered`).
pub(super) fn order(key: &Key, mark: &Key) -> Ordering {
    (key.tier, key.demoted)
        .cmp(&(mark.tier, mark.demoted))
        .then_with(|| mark.updated.cmp(&key.updated))
        .then_with(|| mark.parent_path.cmp(&key.parent_path))
        .then_with(|| key.source_order.cmp(&mark.source_order))
}

/// `unit_listing.follows`: whether `key` comes after `mark` in the list's order.
pub(super) fn follows(key: &Key, mark: &Key) -> bool {
    order(key, mark) == Ordering::Greater
}

/// `unit_listing.revision`: a short digest of the memory's revision. The keys of an object keep their own order.
pub(super) fn revision(freshness: &J) -> String {
    let mut text = String::new();
    freshness.write_compact(&mut text, false);
    short_digest(&text, DIGEST_CHARS)
}

/// `unit_listing.Cursor`: the next page starts after `after`, the `position`-th unit of the list at `revision`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Cursor {
    pub position: i64,
    pub revision: String,
    /// The key of the last unit shown (`Cursor.mark`), so it carries the cursor's tier.
    pub after: Key,
    /// The memory had already changed under an earlier page of this walk.
    pub changed: bool,
}

/// `unit_listing.encode`.
pub(super) fn encode(cursor: &Cursor, request: &str) -> String {
    let after = &cursor.after;
    let mut payload = vec![
        ("v", J::Int(VERSION)),
        ("r", J::str(request)),
        ("p", J::Int(cursor.position)),
        ("g", J::str(&cursor.revision)),
        (
            "a",
            J::Arr(vec![
                J::Int(after.demoted),
                J::str(&after.updated),
                J::str(&after.parent_path),
                J::Int(after.source_order),
            ]),
        ),
    ];
    if cursor.changed {
        payload.push(("c", J::Int(1)));
    }
    if let Some(tier) = after.tier {
        payload.push(("t", J::Int(tier)));
    }
    format!("{PREFIX}{}", spell(&J::obj(payload)))
}

/// `unit_listing.decode`: the cursor that `token` carries for this exact search.
pub(super) fn decode(token: &str, request: &str) -> Result<Cursor, Refusal> {
    let payload = unspell(token, PREFIX)?;
    let (cursor, minted_for) = read(&payload).ok_or(Refusal::NotReturned)?;
    if encode(&cursor, minted_for) != token {
        return Err(Refusal::NotReturned);
    }
    if minted_for != request {
        return Err(Refusal::DifferentSearch);
    }
    Ok(cursor)
}

/// The cursor of a payload and the request it was minted for, by Python's type checks.
fn read(payload: &J) -> Option<(Cursor, &str)> {
    if payload.get("v") != Some(&J::Int(VERSION)) {
        return None;
    }
    let Some(J::Arr(after)) = payload.get("a") else {
        return None;
    };
    let [demoted, J::Str(updated), J::Str(parent_path), source_order] = after.as_slice() else {
        return None;
    };
    let tier = match payload.get("t") {
        None => None,
        Some(J::Int(tier @ (0 | 1))) => Some(*tier),
        Some(_) => return None,
    };
    let cursor = Cursor {
        position: count(payload.get("p")?)?,
        revision: text(payload, "g")?.to_owned(),
        after: Key {
            tier,
            demoted: count(demoted)?,
            updated: updated.clone(),
            parent_path: parent_path.clone(),
            source_order: count(source_order)?,
        },
        // Any other mark reads as unchanged here and then fails the comparison.
        changed: payload.get("c") == Some(&J::Int(1)),
    };
    Some((cursor, text(payload, "r")?))
}

/// `unit_listing.decode`, for a list that no category ties widen (`unit_listing.for_request`): a value of a widened list
/// continues another search.
pub(super) fn continued(token: &str, request: &str) -> Result<Cursor, Refusal> {
    decode(token, request).and_then(|cursor| if cursor.after.tier.is_some() { Err(Refusal::DifferentSearch) } else { Ok(cursor) })
}

/// `unit_listing.UnitListing`: one page of a list, as a request asks for it from the memory at `revision`.
pub(super) struct Listing<'a> {
    pub size: usize,
    pub cursor: Option<&'a Cursor>,
    pub revision: String,
}

/// What `Listing::place` says of the list.
#[derive(Debug, PartialEq)]
pub(super) struct Placed {
    /// The first key that the page shows and how many it shows, among the keys that were read.
    pub first: usize,
    pub shown: usize,
    pub total: i64,
    pub exact: bool,
    pub offset: i64,
    pub changed: bool,
    pub next: Option<Cursor>,
    /// How many units of a widened list carry a category that the caller named, and how many only an added one.
    pub tiers: Option<[usize; 2]>,
}

impl Listing<'_> {
    /// `UnitListing.place`. With a `count`, that of the whole list's candidates by the store, `keys` are what it read after
    /// the cursor, in the list's order, and `exhausted` says that the read reached the list's end. Without one, `keys` are
    /// the whole list.
    pub fn place(&self, keys: &[Key], count: Option<i64>, exhausted: bool) -> Placed {
        let first = self.cursor.map_or(0, |cursor| keys.iter().take_while(|key| !follows(key, &cursor.after)).count());
        let following = keys.len() - first;
        let shown = following.min(self.size);
        let offset = match count {
            Some(_) => self.cursor.map_or(0, |cursor| cursor.position),
            None => first as i64,
        };
        let changed = self.cursor.is_some_and(|cursor| cursor.changed || cursor.revision != self.revision);
        let exact = count.is_none() || exhausted && !changed;
        let reached = offset.saturating_add(following as i64);
        let next = (following > shown).then(|| Cursor {
            position: offset.saturating_add(shown as i64),
            revision: self.revision.clone(),
            after: keys[first + shown - 1].clone(),
            changed,
        });
        let total = count.filter(|_| !exact).map_or(reached, |count| count.max(reached));
        Placed { first, shown, total, exact, offset, changed, next, tiers: None }
    }
}

impl Placed {
    /// `commands._agent_search_reply`: the first line of a page, which counts the list when there is anything to say of it.
    pub fn summary(&self, changed_summary: &str) -> String {
        let Placed { shown, total, exact, offset, changed, .. } = *self;
        if shown == 0 && offset == 0 && !changed {
            return "Found no matches.".to_owned();
        }
        // `commands._listing_summary`
        let of = if exact { total.to_string() } else { format!("up to {total}") };
        let mut summary = match (offset, &self.next, shown) {
            (0, None, 1) => "Found 1 match.".to_owned(),
            (0, None, _) => format!("Found {shown} matches."),
            (0, Some(_), _) => format!("Found {shown} of {of} {}.", if total == 1 && exact { "match" } else { "matches" }),
            (_, _, 0) => format!("No matches left after the first {offset}."),
            _ => format!("Showing matches {} to {} of {of}.", offset + 1, offset + shown as i64),
        };
        if let Some([exact, related]) = self.tiers {
            summary = format!("{}: {exact} exact, {related} related.", summary.trim_end_matches('.'));
        }
        if changed {
            summary = format!("{summary} {changed_summary}");
        }
        summary
    }

    /// `unit_listing.reply_fields`.
    pub fn fields(&self, request: &str) -> Vec<(String, J)> {
        let mut fields = vec![("total".to_owned(), J::Int(self.total)), ("total_exact".to_owned(), J::Bool(self.exact))];
        if self.offset > 0 {
            fields.push(("offset".to_owned(), J::Int(self.offset)));
        }
        fields.extend(self.next.iter().map(|next| ("continuation".to_owned(), J::Str(encode(next, request)))));
        if self.changed {
            fields.push(("list_changed".to_owned(), J::Bool(true)));
        }
        if let Some([exact, related]) = self.tiers {
            let tiers = J::obj([("exact", J::Int(exact as i64)), ("related", J::Int(related as i64))]);
            fields.push(("tiers".to_owned(), tiers));
        }
        fields
    }
}

/// The raw labels that propose a unit (`semantic_language_registry.UnitQueryPlan`): its own category or a further one, the
/// heading of a unit that goes by its kind, and the heading of an asked kind. None where the search names no category or
/// no kind.
#[derive(Debug, Default)]
pub(super) struct Labels {
    /// What a unit must hold beside its labels (`others`).
    pub others: (String, Vec<Sql>),
    pub categories: Option<(Vec<String>, Vec<String>)>,
    pub kinds: Option<Vec<String>>,
}

impl Labels {
    /// What the store proposes in `scope`, a column of `semantic_units`, and the values it takes.
    fn proposed(&self, scope: &str) -> (String, Vec<Sql>) {
        let (sql, mut values) = self.labelled(scope);
        values.extend(self.others.1.iter().cloned());
        (sql + &self.others.0, values)
    }

    /// The units of `scope` that bear one of the labels (`UnitQueryPlan.predicate`).
    fn labelled(&self, scope: &str) -> (String, Vec<Sql>) {
        let list = |labels: &[String]| Sql::Text(serde_json::Value::from(labels.to_vec()).to_string());
        let mut sql = format!("u.{scope} = 1");
        let mut values = Vec::new();
        if let Some((categories, headings)) = &self.categories {
            sql += &format!(
                " AND (u.category IN ({EACH}) OR u.kind IN ({EACH}) OR u.rowid IN (SELECT su.rowid FROM unit_categories c \
                 JOIN semantic_units su ON su.parent_path = c.parent_path AND su.unit_ref = c.occurrence_key \
                 WHERE c.category_key IN ({EACH})))"
            );
            values.extend([list(categories), list(headings), list(categories)]);
        }
        if let Some(kinds) = &self.kinds {
            sql += &format!(" AND u.kind IN ({EACH})");
            values.push(list(kinds));
        }
        (sql, values)
    }

    /// How many units bear one of the labels, whatever else the list asks of them, counted up to `most`.
    pub fn bearing(&self, scope: &str, most: i64) -> (String, Vec<Sql>) {
        let (labelled, mut values) = self.labelled(scope);
        values.push(Sql::Integer(most));
        (format!("SELECT COUNT(*) FROM (SELECT 1 FROM semantic_units u WHERE {labelled} LIMIT ?)"), values)
    }

    /// How many units each page of the whole list proposes (the `count_out` of `lexstore._semantic_unit_query`, before its
    /// bound to the released pages).
    pub fn count(&self, scope: &str) -> (String, Vec<Sql>) {
        let (proposed, values) = self.proposed(scope);
        (format!("SELECT u.parent_path, COUNT(*) FROM semantic_units u WHERE {proposed} GROUP BY u.parent_path"), values)
    }

    /// The proposed row IDs after a key, in the list's order. Keep the sort separate from the lookups that
    /// hydrate the candidates as the caller consumes them (`OFFSET 0` prevents SQLite from flattening the subquery).
    pub fn rows(&self, scope: &str, after: Option<&Key>) -> (String, Vec<Sql>) {
        let (mut proposed, mut values) = self.proposed(scope);
        if let Some(Key { updated, parent_path, source_order, .. }) = after {
            proposed += " AND (u.updated < ? OR (u.updated = ? AND (u.parent_path < ? \
                         OR (u.parent_path = ? AND u.source_order > ?))))";
            let text = |text: &String| Sql::Text(text.clone());
            values.extend([text(updated), text(updated), text(parent_path), text(parent_path), Sql::Integer(*source_order)]);
        }
        let sql = format!(
            "SELECT u.rowid, NULL AS score FROM semantic_units u WHERE {proposed} \
             ORDER BY u.updated DESC, u.parent_path DESC, u.source_order LIMIT -1 OFFSET 0"
        );
        (sql, values)
    }
}

/// The values of a JSON list.
const EACH: &str = "SELECT value FROM json_each(?)";

/// The vectors are the frozen ones of `tests/test_search_token_vectors.py`.
#[cfg(test)]
mod tests {
    use super::super::paging::tests::{payload_of, respelled, token_of, unwritten};
    use super::*;
    use crate::recall::pyjson;
    use serde_json::json;

    const LIST_DIGEST: &str = "a056bd2a4534e6c6";
    const UNICODE_PATH: &str = "Insights/Naïve café — 港口 notes.md";

    fn key(tier: Option<i64>, demoted: i64, updated: &str, parent_path: &str, source_order: i64) -> Key {
        Key { tier, demoted, updated: updated.to_owned(), parent_path: parent_path.to_owned(), source_order }
    }

    fn cursor(position: i64, revision: &str, after: Key, changed: bool) -> Cursor {
        Cursor { position, revision: revision.to_owned(), after, changed }
    }

    fn vectors() -> Vec<(Cursor, &'static str, &'static str)> {
        vec![
            (
                cursor(2, "0123456789abcdef", key(None, 0, "2026-03-01", "Insights/Harbor tide log.md", 0), false),
                r#"{"a": [0, "2026-03-01", "Insights/Harbor tide log.md", 0], "g": "0123456789abcdef", "p": 2, "r": "a056bd2a4534e6c6", "v": 1}"#,
                "ul1.pmrgcir2ebntalbaeizdamrwfuydgljqgercyibcjfxhg2lhnb2hgl2imfzge33seb2gszdfebwg6zzonvscelbagbosyibc\
                 m4rduibcgaytemzugu3doobzmfrggzdfmyrcyibcoarduibsfqqce4rchiqceyjqgu3gezbsme2dkmzumu3ggnrcfqqce5rchiqd\
                 c7i",
            ),
            (
                cursor(4, "0123456789abcdef", key(None, 0, "2026-03-01", UNICODE_PATH, 3), false),
                r#"{"a": [0, "2026-03-01", "Insights/Na\u00efve caf\u00e9 \u2014 \u6e2f\u53e3 notes.md", 3], "g": "0123456789abcdef", "p": 4, "r": "a056bd2a4534e6c6", "v": 1}"#,
                "ul1.pmrgcir2ebntalbaeizdamrwfuydgljqgercyibcjfxhg2lhnb2hgl2omfohkmbqmvthmzjamnqwmxdvgaygkojalr2tembr\
                 gqqfy5jwmuzgmxdvguzwkmzanzxxizltfzwwiirmeazv2lbaejtseoraeiydcmrtgq2tmnzyhfqwey3emvtcelbaejyceoragqwc\
                 aitsei5caitbga2tmytegjqtinjtgrstmyzweiwcaitwei5caml5",
            ),
            (
                cursor(100, "fedcba9876543210", key(None, 1, "0000-00-00", "Patterns/Dockside mooring checklist.md", 12), true),
                r#"{"a": [1, "0000-00-00", "Patterns/Dockside mooring checklist.md", 12], "c": 1, "g": "fedcba9876543210", "p": 100, "r": "a056bd2a4534e6c6", "v": 1}"#,
                "ul1.pmrgcir2ebntclbaeiydambqfuydaljqgarcyibckbqxi5dfojxhgl2en5rww43jmrssa3lpn5zgs3thebrwqzldnnwgs43u\
                 fzwwiirmeaytexjmearggir2eaysyibcm4rduibcmzswiy3cme4tqnzwgu2dgmrrgarcyibcoarduibrgaycyibcoirduibcmeyd\
                 kntcmqzgcnbvgm2gkntdgyrcyibcoyrduibrpu",
            ),
            (
                cursor(3, "0123456789abcdef", key(Some(1), 0, "2026-02-11", "Insights/Quay sighting notes.md", 1), false),
                r#"{"a": [0, "2026-02-11", "Insights/Quay sighting notes.md", 1], "g": "0123456789abcdef", "p": 3, "r": "a056bd2a4534e6c6", "t": 1, "v": 1}"#,
                "ul1.pmrgcir2ebntalbaeizdamrwfuydeljrgercyibcjfxhg2lhnb2hgl2rovqxsidtnftwq5djnztsa3tporsxgltnmqrcyibr\
                 luwcaithei5cairqgezdgnbvgy3tqolbmjrwizlgeiwcaitqei5camzmearheir2eargcmbvgzrgimtbgq2tgndfgzrtmirmearh\
                 iir2eaysyibcoyrduibrpu",
            ),
            (
                cursor(7, "0123456789abcdef", key(Some(0), 0, "2026-01-04", UNICODE_PATH, 42), true),
                r#"{"a": [0, "2026-01-04", "Insights/Na\u00efve caf\u00e9 \u2014 \u6e2f\u53e3 notes.md", 42], "c": 1, "g": "0123456789abcdef", "p": 7, "r": "a056bd2a4534e6c6", "t": 0, "v": 1}"#,
                "ul1.pmrgcir2ebntalbaeizdamrwfuydcljqgqrcyibcjfxhg2lhnb2hgl2omfohkmbqmvthmzjamnqwmxdvgaygkojalr2tembr\
                 gqqfy5jwmuzgmxdvguzwkmzanzxxizltfzwwiirmea2dexjmearggir2eaysyibcm4rduibcgaytemzugu3doobzmfrggzdfmyrc\
                 yibcoarduibxfqqce4rchiqceyjqgu3gezbsme2dkmzumu3ggnrcfqqce5bchiqdalbaej3ceoragf6q",
            ),
        ]
    }

    #[test]
    fn a_list_token_is_frozen_byte_for_byte_and_decodes_to_its_cursor() {
        for (cursor, payload, token) in vectors() {
            assert_eq!(encode(&cursor, LIST_DIGEST), token);
            assert_eq!(payload_of(token), payload);
            assert_eq!(decode(token, LIST_DIGEST), Ok(cursor));
        }
    }

    #[test]
    fn a_character_above_the_first_plane_is_a_surrogate_pair() {
        let after = key(None, 0, "2026-03-01", "Notes/\u{1f600}\u{7f}\"\\.md", 0);
        let cursor = cursor(1, "0123456789abcdef", after, false);
        let token = encode(&cursor, LIST_DIGEST);
        assert!(payload_of(&token).contains(r#""Notes/\ud83d\ude00\u007f\"\\.md""#));
        assert_eq!(decode(&token, LIST_DIGEST), Ok(cursor));
    }

    #[test]
    fn a_list_token_decodes_only_in_the_spelling_that_encode_writes() {
        for (spelling, token) in respelled(vectors()[0].2) {
            assert_eq!(decode(&token, LIST_DIGEST), Err(Refusal::NotReturned), "{spelling}");
        }
    }

    /// Catches a decoder that takes any JSON once its base32 is right.
    #[test]
    fn a_list_token_decodes_only_from_the_payload_bytes_that_encode_writes() {
        let escaped = vectors()[1].1;
        let mut forms = unwritten(vectors()[0].1);
        forms.push(("an escape in upper-case hex", escaped.replacen("\\u00ef", "\\u00EF", 1).into_bytes()));
        let unescaped = pyjson::sorted_as_written(&serde_json::from_str(escaped).unwrap()).unwrap();
        forms.push(("a character left unescaped", unescaped.into_bytes()));
        for (form, raw) in forms {
            assert_ne!(raw, escaped.as_bytes(), "{form}");
            assert_eq!(decode(&token_of(PREFIX, &raw), LIST_DIGEST), Err(Refusal::NotReturned), "{form}");
        }
    }

    #[test]
    fn a_list_payload_of_another_type_or_shape_is_refused() {
        let payload = vectors()[3].1;
        for (from, to) in [
            ("\"v\": 1", "\"v\": 2"),
            ("\"p\": 3", "\"p\": -1"),
            ("\"p\": 3", "\"p\": true"),
            ("\"p\": 3", "\"p\": 3.0"),
            ("\"g\": \"0123456789abcdef\"", "\"g\": 1"),
            ("\"r\": \"a056bd2a4534e6c6\"", "\"r\": null"),
            ("[0, ", "[-1, "),
            ("[0, ", "[false, "),
            ("[0, ", "["),
            ("[0, ", "[0, 0, "),
            ("\"2026-02-11\"", "20260211"),
            ("\"Insights/Quay sighting notes.md\"", "null"),
            ("md\", 1]", "md\", -1]"),
            ("md\", 1]", "md\", \"1\"]"),
            ("\"t\": 1", "\"t\": 2"),
            ("\"t\": 1", "\"t\": -1"),
            ("\"t\": 1", "\"t\": true"),
            ("\"t\": 1", "\"t\": null"),
            ("\"t\": 1", "\"t\": 1.0"),
        ] {
            let edited = payload.replacen(from, to, 1);
            assert_ne!(edited, payload, "{from}");
            let token = token_of(PREFIX, edited.as_bytes());
            assert_eq!(decode(&token, LIST_DIGEST), Err(Refusal::NotReturned), "{from} to {to}");
        }
    }

    #[test]
    fn a_list_token_of_another_kind_cut_short_or_of_another_search_is_refused() {
        let token = vectors()[0].2;
        assert_eq!(decode(token, "a54ceca71187fdb8"), Err(Refusal::DifferentSearch));
        let other_kind = token.replacen(PREFIX, "rp1.", 1);
        for edited in ["", PREFIX, &token[..token.len() - 1], &token[4..], &other_kind] {
            assert_eq!(decode(edited, LIST_DIGEST), Err(Refusal::NotReturned), "{edited}");
        }
    }

    /// Catches a decoder that keeps a float tier, which encodes back to the same bytes.
    #[test]
    fn a_list_tier_written_as_a_float_is_refused() {
        let payload = vectors()[4].1;
        let edited = payload.replacen("\"t\": 0", "\"t\": 0.0", 1);
        assert_ne!(edited, payload);
        assert_eq!(decode(&token_of(PREFIX, edited.as_bytes()), LIST_DIGEST), Err(Refusal::NotReturned));
    }

    /// Catches a parser without a depth limit: the payload is inside the size bound, but it nests deeper than the stack
    /// of an engine thread may hold. `serde_json` stops at depth 128, so `unspell` itself refuses it.
    #[test]
    fn a_list_token_that_nests_too_deep_is_refused() {
        let token = token_of(PREFIX, ("[".repeat(4000) + &"]".repeat(4000)).as_bytes());
        assert_eq!(unspell(&token, PREFIX), Err(Refusal::NotReturned));
        assert_eq!(decode(&token, LIST_DIGEST), Err(Refusal::NotReturned));
    }

    /// Catches a decoder without its size bound.
    #[test]
    fn a_list_token_past_the_payload_bound_is_refused() {
        let path = format!("Notes/{}.md", "a".repeat(18000));
        let token = encode(&cursor(1, "0123456789abcdef", key(None, 0, "2026-03-01", &path, 0), false), LIST_DIGEST);
        assert_eq!(decode(&token, LIST_DIGEST), Err(Refusal::TooLong));
    }

    #[test]
    fn a_key_follows_by_tier_demotion_newest_page_path_and_source_order() {
        // In the list's order, so each key follows exactly the ones before it.
        let listed = [
            key(Some(0), 0, "2026-03-01", "b.md", 0),
            key(Some(0), 0, "2026-03-01", "b.md", 7),
            key(Some(0), 0, "2026-03-01", "a.md", 0),
            key(Some(0), 0, "2026-02-01", "é.md", 0),
            key(Some(0), 0, "2026-02-01", "z.md", 0),
            key(Some(0), 0, "0000-00-00", "z.md", 0),
            key(Some(0), 1, "2026-03-02", "z.md", 0),
            key(Some(1), 0, "2026-03-03", "z.md", 0),
            key(Some(1), 1, "2026-03-04", "z.md", 0),
        ];
        let exact = listed.iter().take(7).map(|key| Key { tier: None, ..key.clone() }).collect::<Vec<_>>();
        for listed in [&listed[..], &exact] {
            for (at, one) in listed.iter().enumerate() {
                for (before, mark) in listed.iter().enumerate() {
                    assert_eq!(follows(one, mark), at > before, "{one:?} after {mark:?}");
                }
            }
        }
    }

    /// Values from Python's `unit_listing.revision`.
    #[test]
    fn a_revision_is_the_digest_of_the_compact_text_in_its_own_key_order() {
        for (freshness, digest) in [
            (J::obj([("b", J::Int(7)), ("a", J::str("café"))]), "c6bdc536f7b68ac7"),
            (J::Arr(vec![J::str("0123456789abcdef"), J::str("3d86387d96094d9c")]), "77099e3c40ad1861"),
            (J::Arr(vec![J::Int(1), J::Null, J::Bool(true), J::Float(1.5)]), "e4ffb3d0e8d5b382"),
        ] {
            assert_eq!(revision(&freshness), digest);
        }
    }

    #[test]
    fn a_value_of_a_widened_list_continues_no_other_list() {
        let [exact, .., tiered] = &vectors()[..] else { unreachable!() };
        assert_eq!(continued(exact.2, LIST_DIGEST), Ok(exact.0.clone()));
        assert_eq!(continued(tiered.2, LIST_DIGEST), Err(Refusal::DifferentSearch));
    }

    /// Catches a page that repeats the unit it continues from, a total that promises what the read did not see, and a
    /// value that points past a unit nobody was shown. The numbers and the lines are those of Python's `UnitListing.place`
    /// and `_listing_summary`.
    #[test]
    fn a_page_shows_what_follows_and_counts_the_list() {
        let keys: Vec<Key> = (0..4).map(|at| key(None, 0, "2026-03-01", "a.md", at)).collect();
        let placed = |cursor: Option<&Cursor>, keys: &[Key], count: Option<i64>, exhausted: bool| {
            let listing = Listing { size: 2, cursor, revision: "now".to_owned() };
            let placed = listing.place(keys, count, exhausted);
            let summary = placed.summary("The list changed.");
            (placed, summary)
        };
        let place = |cursor: Option<&Cursor>, keys: &[Key], count: i64, exhausted: bool| placed(cursor, keys, Some(count), exhausted);
        let after = |position: i64, revision: &str, changed: bool| cursor(position, revision, keys[0].clone(), changed);
        let said = |(placed, summary): (Placed, String)| {
            let next = placed.next.map(|next| (next.position, next.after.source_order, next.changed));
            ((placed.first, placed.shown, placed.total, placed.exact, placed.offset), next, summary)
        };
        let changed = "The list changed.";
        for (found, wanted) in [
            (place(None, &[], 0, true), ((0, 0, 0, true, 0), None, "Found no matches.".to_owned())),
            (place(None, &keys[..1], 1, true), ((0, 1, 1, true, 0), None, "Found 1 match.".to_owned())),
            (place(None, &keys[..2], 3, true), ((0, 2, 2, true, 0), None, "Found 2 matches.".to_owned())),
            (place(None, &keys, 4, true), ((0, 2, 4, true, 0), Some((2, 1, false)), "Found 2 of 4 matches.".to_owned())),
            (place(None, &keys, 9, false), ((0, 2, 9, false, 0), Some((2, 1, false)), "Found 2 of up to 9 matches.".to_owned())),
            (
                place(Some(&after(1, "now", false)), &keys, 9, true),
                ((1, 2, 4, true, 1), Some((3, 2, false)), "Showing matches 2 to 3 of 4.".to_owned()),
            ),
            (
                place(Some(&after(1, "then", false)), &keys[1..2], 9, true),
                ((0, 1, 9, false, 1), None, format!("Showing matches 2 to 2 of up to 9. {changed}")),
            ),
            (
                place(Some(&after(5, "now", true)), &[], 3, true),
                ((0, 0, 5, false, 5), None, format!("No matches left after the first 5. {changed}")),
            ),
            (
                place(Some(&after(0, "then", false)), &[], 0, true),
                ((0, 0, 0, false, 0), None, format!("Found 0 matches. {changed}")),
            ),
            // A list that was read whole counts itself, whatever place the value names.
            (
                placed(Some(&after(9, "then", false)), &keys, None, true),
                ((1, 2, 4, true, 1), Some((3, 2, true)), format!("Showing matches 2 to 3 of 4. {changed}")),
            ),
        ] {
            assert_eq!(said(found), wanted);
        }
    }

    #[test]
    fn a_page_says_only_the_fields_that_apply() {
        let keys: Vec<Key> = (0..3).map(|at| key(None, 0, "2026-03-01", "a.md", at)).collect();
        let names = |cursor: Option<&Cursor>, keys: &[Key]| {
            let placed = Listing { size: 2, cursor, revision: "now".to_owned() }.place(keys, Some(3), true);
            placed.fields("r").into_iter().map(|(name, _)| name).collect::<Vec<_>>()
        };
        assert_eq!(names(None, &keys[..1]), ["total", "total_exact"]);
        let then = cursor(4, "then", key(None, 0, "2026-04-01", "a.md", 0), false);
        assert_eq!(names(Some(&then), &keys), ["total", "total_exact", "offset", "continuation", "list_changed"]);
    }

    /// Catches a seek that skips or repeats a unit at the edge of a page or of a day, a unit that only its second category
    /// or its heading proposes, and a kind that is read beside a category instead of within it.
    #[test]
    fn the_store_proposes_units_by_label_and_in_the_lists_order() {
        let conn = rusqlite::Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE semantic_units(unit_ref, parent_path, source_order, updated, category, kind, content, parent_source_hash, in_kb, in_vault);
             CREATE TABLE unit_categories(parent_path, occurrence_key, position, category_key);
             INSERT INTO semantic_units VALUES
                 ('a', 'a.md', 0, '2026-01-02', 'finding', 'observation', '', '', 1, 1), ('b', 'a.md', 1, '2026-01-02', 'fact', 'observation', '', '', 1, 1),
                 ('c', 'b.md', 0, '2026-01-02', 'finding', 'decision', '', '', 1, 1), ('d', 'c.md', 0, '2026-01-01', 'other', 'finding', '', '', 1, 1),
                 ('e', 'z.md', 0, '2026-01-03', 'finding', 'observation', '', '', 0, 1), ('f', 'd.md', 0, '0000-00-00', 'fact', 'observation', '', '', 1, 1);
             INSERT INTO unit_categories VALUES ('a.md', 'b', 1, 'finding');",
        )
        .unwrap();
        let finding = || Some((vec!["finding".to_owned()], vec!["finding".to_owned()]));
        let read = |labels: &Labels, scope: &str, after: Option<&Key>| {
            let (sql, values) = labels.rows(scope, after);
            let mut statement = conn.prepare(&format!(
                "SELECT u.unit_ref FROM ({sql}) candidates CROSS JOIN semantic_units u ON u.rowid = candidates.rowid",
            )).unwrap();
            let rows = statement.query_map(rusqlite::params_from_iter(values), |row| row.get::<_, String>(0)).unwrap();
            rows.collect::<Result<Vec<_>, _>>().unwrap().concat()
        };
        let labels = Labels { categories: finding(), ..Labels::default() };
        assert_eq!(read(&labels, "in_kb", None), "cabd");
        assert_eq!(read(&labels, "in_vault", None), "ecabd");
        assert_eq!(read(&labels, "in_kb", Some(&key(None, 0, "2026-01-02", "b.md", 0))), "abd");
        assert_eq!(read(&labels, "in_kb", Some(&key(None, 0, "2026-01-02", "a.md", 0))), "bd");
        assert_eq!(read(&labels, "in_kb", Some(&key(None, 0, "2026-01-02", "a.md", 1))), "d");
        let decisions = Some(vec!["decision".to_owned()]);
        assert_eq!(read(&Labels { categories: finding(), kinds: decisions.clone(), ..Labels::default() }, "in_kb", None), "c");
        assert_eq!(read(&Labels { kinds: decisions, ..Labels::default() }, "in_kb", None), "c");
        let (sql, values) = labels.count("in_kb");
        let mut statement = conn.prepare(&sql).unwrap();
        let counts = statement.query_map(rusqlite::params_from_iter(values), |row| Ok((row.get(0)?, row.get(1)?))).unwrap();
        let counts: Vec<(String, i64)> = counts.collect::<Result<_, _>>().unwrap();
        assert_eq!(counts, [("a.md".to_owned(), 2), ("b.md".to_owned(), 1), ("c.md".to_owned(), 1)]);
    }

    /// Catches a widened list that the engine gives where Python refuses it for the number of its values, of which the
    /// ties bring the last ones.
    #[test]
    fn the_categories_that_ties_add_count_among_all_values() {
        let ties: Vec<Value> = (0..63).map(|at| json!([format!("part_{at:02}"), "whole"])).collect();
        let vocabulary: Vocabulary = serde_json::from_value(json!({
            "page_cap": 50, "widened_whole": 100, "undated": "0000-00-00", "short_total": 0, "limit_pass": "",
            "excerpt": 100, "compact_kind": "observation", "invalid": false, "scoped": [], "categories": {}, "kinds": {},
            "category_labels": {}, "heading_labels": {}, "verdicts": {}, "most_values": 64, "most_chars": 64,
            "ties": {"kinds": [{"label": "a kind of", "directed": true, "ties": ties}], "ranked": "", "too_long": "",
                     "most_categories": 64},
        }))
        .unwrap();
        let paging: Paging = serde_json::from_value(json!({
            "depth": 100, "defaults": {}, "more": null, "more_changed": null, "narrow": null, "list_more": null,
            "list_more_changed": null, "list_changed": null, "list_changed_summary": "",
            "refused": {"not_returned": null, "different_search": null, "not_continuable": null},
        }))
        .unwrap();
        // Three lists of 64, one category and the 63 that are tied to it are as many as one search takes: 256.
        let full = vec![""; 64];
        let listed = |options: Value| {
            let args = json!({"types": full, "projects": full, "tags": full, "options": options});
            vocabulary.asked(&args, 10, &paging).map(|asked| asked.is_some())
        };
        assert_eq!(listed(json!({"categories": ["whole"], "widen_categories": true})), Ok(true));
        assert_eq!(listed(json!({"categories": ["whole"], "kinds": ["rule"]})), Ok(true));
        assert_eq!(
            listed(json!({"categories": ["whole"], "kinds": ["rule"], "widen_categories": true})),
            Err(Stop::HandBack(Reason::ArgsUnported))
        );
    }
}
