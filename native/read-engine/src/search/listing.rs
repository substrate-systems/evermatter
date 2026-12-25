//! The cursor of a complete, paged list of units (`unit_listing.py`). The list orders its units by a key alone, so a
//! page continues from the last key shown. `paging.rs` holds the spelling of the `more` value.
//!
//! A list is what a search without words gives for exact categories or kinds. Any other search of units refuses.

use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use rusqlite::types::Value as Sql;
use serde::Deserialize;
use serde_json::Value;
use unicode_properties::{GeneralCategory, GeneralCategoryGroup, UnicodeGeneralCategory};

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;

use super::paging::{count, request_digest, short_digest, spell, text, unspell, Refusal, DIGEST_CHARS, VERSION};
use super::query::space;
use super::{categories, units, Paging};

const PREFIX: &str = "ul1.";

/// The most values that one list of a filter names (`structured_filters.MAX_LIST_VALUES`), and the most characters of a
/// category (`semantic_units.canonicalize_category`). Python words the refusal of more.
const MOST_VALUES: usize = 64;
const MOST_CHARS: usize = 64;
/// The furthest place that a list's value may name. A list holds far fewer units, and the place, what follows it and
/// the numbers of the first line then stay far inside an i64.
const MOST_POSITION: i64 = 1 << 53;
/// The names that a list reads, and so the only ones that may be sent as null: Python refuses a null under any other.
const ARGUMENTS: [&str; 6] = ["query", "limit", "detail", "filters", "more", "options"];
const OPTIONS: [&str; 5] = ["categories", "kinds", "list_categories", "rerank", "scope"];

/// `read_engine_search_state._listing`: how a list is cut, and what its categories and kinds mean. A label that no map
/// names stands for itself.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Vocabulary {
    /// `unit_listing.PAGE_CAP`.
    page_cap: i64,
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
}

/// The list that a request asks for.
#[derive(Debug)]
pub(super) struct Asked {
    /// The digest that its `more` values carry.
    pub request: String,
    /// The query as the caller wrote it: nothing, or only white space.
    pub query: String,
    pub limit: i64,
    pub never_rerank: bool,
    pub vault: bool,
    pub size: usize,
    pub cursor: Option<Cursor>,
    pub categories: Option<BTreeSet<String>>,
    pub kinds: Option<BTreeSet<String>>,
    pub labels: Labels,
    /// The asked categories in the order of the request, each once.
    pub named: Vec<String>,
    /// The request counts categories instead of listing their units (`list_categories`).
    pub counted: bool,
}

/// A label as `semantic_units.canonicalize_category` takes it. The class of a rare sign can differ in the worker, so only
/// letters, decimal digits and spaces pass, and `units::label` refuses a character that folds otherwise there. Only
/// ASCII passes: Python checks a label again after its NFKC form and case fold, which can refuse it or make it longer.
fn label(written: &str) -> Option<String> {
    let written = written.trim_matches(space);
    let letter = |c: char| c.general_category_group() == GeneralCategoryGroup::Letter;
    let plain = |c: char| {
        letter(c)
            || c == '_'
            || c == '-'
            || matches!(c.general_category(), GeneralCategory::DecimalNumber | GeneralCategory::SpaceSeparator)
    };
    let valid = written.is_ascii()
        && written.starts_with(letter)
        && written.chars().all(plain)
        && written.chars().count() <= MOST_CHARS;
    units::label(written).ok().filter(|label| valid && !label.is_empty())
}

impl Vocabulary {
    /// The list that `args` asks for, or None when they name neither a category nor a kind and count none. Every argument that this list
    /// does not read refuses.
    pub fn asked(&self, args: &Value, default_limit: i64, paging: &Paging) -> Result<Option<Asked>, Reason> {
        let options = args.get("options").and_then(Value::as_object);
        let named = |name: &str| options.and_then(|options| options.get(name)).filter(|value| !value.is_null());
        let counted = named("list_categories").is_some_and(|value| *value == Value::Bool(true));
        if named("categories").is_none() && named("kinds").is_none() && !counted {
            return Ok(None);
        }
        let (mut query, mut limit, mut never_rerank, mut vault) = ("", default_limit, false, false);
        for (key, value) in args.as_object().into_iter().flatten() {
            match (key.as_str(), value) {
                (key, Value::Null) if ARGUMENTS.contains(&key) => {}
                ("query", Value::String(text)) if text.trim_matches(space).is_empty() => query = text,
                ("limit", value) => limit = value.as_i64().filter(|limit| *limit > 0).ok_or(Reason::ArgsUnported)?,
                ("detail", Value::String(detail)) if detail == "compact" => {}
                ("filters", Value::Object(filters)) if filters.is_empty() => {}
                // Python words the error of a list of categories that a value continues.
                ("more", Value::String(_)) if counted => return Err(Reason::ArgsUnported),
                ("more", Value::String(_)) | ("options", Value::Object(_)) => {}
                _ => return Err(Reason::ArgsUnported),
            }
        }
        for (option, value) in options.into_iter().flatten() {
            match (option.as_str(), value) {
                (option, Value::Null) if OPTIONS.contains(&option) => {}
                ("categories" | "kinds", _) | ("list_categories", Value::Bool(_)) => {}
                ("rerank", Value::Bool(false)) => never_rerank = true,
                ("scope", Value::String(scope)) if scope == "vault" => vault = true,
                ("scope", Value::String(scope)) if scope == "kb" => {}
                _ => return Err(Reason::ArgsUnported),
            }
        }
        if self.invalid {
            return Err(Reason::ArgsUnported);
        }
        if counted {
            // `op_ask_memory` searches the categories that it counts for one unit.
            limit = 1;
        }
        let values = |name: &str, known: &HashMap<String, String>| -> Result<Option<Vec<String>>, Reason> {
            let Some(value) = named(name) else { return Ok(None) };
            let values = value.as_array().filter(|values| (1..=MOST_VALUES).contains(&values.len()));
            let mut found = Vec::new();
            for value in values.ok_or(Reason::ArgsUnported)? {
                let label = value.as_str().and_then(label).filter(|label| name != "categories" || !self.scoped.contains(label));
                let label = label.ok_or(Reason::ArgsUnported)?;
                let key = known.get(&label).cloned().unwrap_or(label);
                if !found.contains(&key) {
                    found.push(key);
                }
            }
            Ok(Some(found))
        };
        let (categories, kinds) = (values("categories", &self.categories)?, values("kinds", &self.kinds)?);
        let named = categories.clone().unwrap_or_default();
        let set = |keys: Option<Vec<String>>| keys.map(|keys| keys.into_iter().collect::<BTreeSet<_>>());
        let (categories, kinds) = (set(categories), set(kinds));
        let labels = self.labels(categories.as_ref(), kinds.as_ref());
        let mut fields = paging.fields(args, limit)?;
        fields.retain(|name, _| !RANKING.contains(&name.as_str()));
        let request = request_digest(&fields.iter().map(|(name, value)| (name.as_str(), value.clone())).collect::<Vec<_>>());
        let more = args.get("more").and_then(Value::as_str);
        let cursor = more.map(|more| continued(more, &request)).transpose().map_err(|_| Reason::ArgsUnported)?;
        if cursor.as_ref().is_some_and(|cursor| cursor.position > MOST_POSITION) {
            return Err(Reason::ArgsUnported);
        }
        let size = usize::try_from(limit.clamp(1, self.page_cap)).map_err(|_| Reason::BadFrame)?;
        let query = query.to_owned();
        Ok(Some(Asked {
            request, query, limit, never_rerank, vault, size, cursor, categories, kinds, labels, named, counted,
        }))
    }

    fn labels(&self, categories: Option<&BTreeSet<String>>, kinds: Option<&BTreeSet<String>>) -> Labels {
        // `UnitQueryPlan`: a block without a category that the registry knows goes by its kind.
        Labels {
            categories: categories.map(|asked| (spelled(asked, &self.category_labels), spelled(asked, &self.heading_labels))),
            kinds: kinds.map(|asked| spelled(asked, &self.heading_labels)),
        }
    }

    /// The first page of the same request with these resolved categories in place of its own (`find._store_counts`).
    pub fn over(&self, asked: &Asked, keys: &[String]) -> Asked {
        let categories = Some(keys.iter().cloned().collect());
        Asked {
            request: asked.request.clone(),
            query: asked.query.clone(),
            labels: self.labels(categories.as_ref(), asked.kinds.as_ref()),
            categories,
            kinds: asked.kinds.clone(),
            named: keys.to_vec(),
            cursor: None,
            ..*asked
        }
    }

    /// `usage.categories_in_use`: how many units of `scope` each category has. The store may hold units of a page that
    /// recall leaves out, and Python counts those here too.
    pub fn in_use(&self, reader: &Reader, rules: &categories::Rules, scope: &str) -> Result<BTreeMap<String, i64>, Reason> {
        let lost = |error| reader.fail(Reason::StoreError)(error);
        // `lexstore.unit_category_labels`
        let sql = format!(
            "WITH extra AS (SELECT parent_path, occurrence_key, json_group_array(category_key) AS labels \
             FROM unit_categories GROUP BY parent_path, occurrence_key) \
             SELECT u.category, u.form = 'rich' AND u.category = u.kind, e.labels, COUNT(*) FROM semantic_units u \
             LEFT JOIN extra e ON e.parent_path = u.parent_path AND e.occurrence_key = u.unit_ref \
             WHERE u.{scope} = 1 GROUP BY 1, 2, 3"
        );
        let mut statement = reader.conn.prepare(&sql).map_err(lost)?;
        let mut rows = statement.query([]).map_err(lost)?;
        let mut counts = BTreeMap::new();
        while let Some(row) = rows.next().map_err(lost)? {
            type Columns = (String, Option<bool>, Option<String>, i64);
            let read = || -> rusqlite::Result<Columns> { Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)) };
            let (primary, titled, others, units) = read().map_err(lost)?;
            let mut keys = BTreeSet::new();
            // A block that names no category goes by its heading, which is one only when the registry has it.
            keys.extend(self.key(rules, &primary, titled == Some(true))?);
            let others: Vec<String> = others.map_or(Ok(Vec::new()), |text| serde_json::from_str(&text)).map_err(|_| Reason::StoreError)?;
            for label in others {
                keys.extend(self.key(rules, &label, false)?);
            }
            for key in keys {
                *counts.entry(key).or_insert(0) += units;
            }
        }
        Ok(counts)
    }

    /// The category that a stored label counts under: one that the registry has, or, unless it is only a heading, one that
    /// `semantic_units.canonicalize_category` takes as it is. Refuses a label that Pythons may read differently.
    fn key(&self, rules: &categories::Rules, stored: &str, heading: bool) -> Result<Option<String>, Reason> {
        // `semantic_language_registry.normalize_label`
        let label = fold::label_key(stored.trim_matches(space).trim_end_matches(':').trim_matches(space)).ok_or(Reason::PageUnported)?;
        let parts = label.split(|c: char| space(c) || c == '_' || c == '-').filter(|part| !part.is_empty());
        let label = parts.collect::<Vec<_>>().join("_");
        let key = self.categories.get(&label).cloned().unwrap_or(label);
        if rules.registered.contains(&key) {
            return Ok(Some(key));
        }
        let letter = |c: char| c.general_category_group() == GeneralCategoryGroup::Letter;
        let number = |c: char| matches!(c.general_category(), GeneralCategory::DecimalNumber | GeneralCategory::OtherNumber);
        let named = key.starts_with(letter) && key.chars().all(|c| letter(c) || number(c) || c == '_') && key.chars().count() <= MOST_CHARS;
        if heading || !named {
            return Ok(None);
        }
        // Python takes some of the other numbers for digits, and a key that folds again is none.
        let other = |c: char| c.general_category() == GeneralCategory::OtherNumber;
        if key.contains(other) || fold::label_key(&key).as_ref() != Some(&key) {
            return Err(Reason::PageUnported);
        }
        Ok(Some(key))
    }

    /// Whether Python would say more of this list: the categories near those of a short one.
    pub fn short(&self, asked: &Asked, total: i64) -> bool {
        asked.categories.is_some() && total < self.short_total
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

/// The ranking switches of a request, which a complete list does not read (`listing_request` in `commands.op_find`).
const RANKING: [&str; 4] = ["graph", "rerank", "rerank_max_candidates", "explain"];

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

/// `unit_listing.follows`: whether `key` comes after `mark` in the list's order. The tier and the demotion ascend,
/// then the newest page comes first, then the path descends, then a page's units are in source order.
pub(super) fn follows(key: &Key, mark: &Key) -> bool {
    (key.tier, key.demoted)
        .cmp(&(mark.tier, mark.demoted))
        .then_with(|| mark.updated.cmp(&key.updated))
        .then_with(|| mark.parent_path.cmp(&key.parent_path))
        .then_with(|| key.source_order.cmp(&mark.source_order))
        == Ordering::Greater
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
}

impl Listing<'_> {
    /// `UnitListing.place` with a count: `keys` are what the store read after the cursor, in the list's order, and
    /// `count` the store's count of the whole list's candidates. `exhausted` says that the read reached the list's end.
    pub fn place(&self, keys: &[Key], count: i64, exhausted: bool) -> Placed {
        let first = self.cursor.map_or(0, |cursor| keys.iter().take_while(|key| !follows(key, &cursor.after)).count());
        let following = keys.len() - first;
        let shown = following.min(self.size);
        let offset = self.cursor.map_or(0, |cursor| cursor.position);
        let changed = self.cursor.is_some_and(|cursor| cursor.changed || cursor.revision != self.revision);
        let exact = exhausted && !changed;
        let reached = offset.saturating_add(following as i64);
        let next = (following > shown).then(|| Cursor {
            position: offset.saturating_add(shown as i64),
            revision: self.revision.clone(),
            after: keys[first + shown - 1].clone(),
            changed,
        });
        Placed { first, shown, total: if exact { reached } else { count.max(reached) }, exact, offset, changed, next }
    }
}

impl Placed {
    /// `commands._agent_search_reply`: the first line of a page, which counts the list when there is anything to say of it.
    pub fn summary(&self) -> String {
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
        if changed {
            summary += " The memory changed since the first page, so a match saved or edited since then may be missing.";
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
        fields
    }
}

/// The raw labels that propose a unit (`semantic_language_registry.UnitQueryPlan`): its own category or a further one, the
/// heading of a unit that goes by its kind, and the heading of an asked kind. None where the search names no category or
/// no kind.
#[derive(Debug)]
pub(super) struct Labels {
    pub categories: Option<(Vec<String>, Vec<String>)>,
    pub kinds: Option<Vec<String>>,
}

impl Labels {
    /// What the store proposes in `scope`, a column of `semantic_units` (`UnitQueryPlan.predicate`), and the values it
    /// takes.
    fn proposed(&self, scope: &str) -> (String, Vec<Sql>) {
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

    /// How many units each page of the whole list proposes (the `count_out` of `lexstore._semantic_unit_query`, before its
    /// bound to the released pages).
    pub fn count(&self, scope: &str) -> (String, Vec<Sql>) {
        let (proposed, values) = self.proposed(scope);
        (format!("SELECT u.parent_path, COUNT(*) FROM semantic_units u WHERE {proposed} GROUP BY u.parent_path"), values)
    }

    /// The proposed units after a key, in the list's order.
    pub fn rows(&self, scope: &str, after: Option<&Key>) -> (String, Vec<Sql>) {
        let (mut proposed, mut values) = self.proposed(scope);
        if let Some(Key { updated, parent_path, source_order, .. }) = after {
            proposed += " AND (u.updated < ? OR (u.updated = ? AND (u.parent_path < ? \
                         OR (u.parent_path = ? AND u.source_order > ?))))";
            let text = |text: &String| Sql::Text(text.clone());
            values.extend([text(updated), text(updated), text(parent_path), text(parent_path), Sql::Integer(*source_order)]);
        }
        let sql = format!(
            "SELECT u.unit_ref, u.parent_path, u.source_order, u.updated, u.category, u.content, u.parent_source_hash \
             FROM semantic_units u WHERE {proposed} ORDER BY u.updated DESC, u.parent_path DESC, u.source_order"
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
        let path = format!("Notes/{}.md", "a".repeat(9000));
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
        let place = |cursor: Option<&Cursor>, keys: &[Key], count: i64, exhausted: bool| {
            let listing = Listing { size: 2, cursor, revision: "now".to_owned() };
            let placed = listing.place(keys, count, exhausted);
            let summary = placed.summary();
            (placed, summary)
        };
        let after = |position: i64, revision: &str, changed: bool| cursor(position, revision, keys[0].clone(), changed);
        let said = |(placed, summary): (Placed, String)| {
            let next = placed.next.map(|next| (next.position, next.after.source_order, next.changed));
            ((placed.first, placed.shown, placed.total, placed.exact, placed.offset), next, summary)
        };
        let changed = "The memory changed since the first page, so a match saved or edited since then may be missing.";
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
        ] {
            assert_eq!(said(found), wanted);
        }
    }

    #[test]
    fn a_page_says_only_the_fields_that_apply() {
        let keys: Vec<Key> = (0..3).map(|at| key(None, 0, "2026-03-01", "a.md", at)).collect();
        let names = |cursor: Option<&Cursor>, keys: &[Key]| {
            let placed = Listing { size: 2, cursor, revision: "now".to_owned() }.place(keys, 3, true);
            placed.fields("r").into_iter().map(|(name, _)| name).collect::<Vec<_>>()
        };
        assert_eq!(names(None, &keys[..1]), ["total", "total_exact"]);
        let then = cursor(4, "then", key(None, 0, "2026-04-01", "a.md", 0), false);
        assert_eq!(names(Some(&then), &keys), ["total", "total_exact", "offset", "continuation", "list_changed"]);
    }

    /// Catches a heading or a dated line that counts as a category, a unit that counts twice under one, an alias that keeps a
    /// count of its own, and a label read on although its category is not sure.
    #[test]
    fn a_stored_label_counts_under_the_category_that_python_names() {
        let labels: HashMap<String, Vec<String>> = HashMap::new();
        let vocabulary = Vocabulary {
            page_cap: 100, undated: String::new(), short_total: 3, limit_pass: String::new(), excerpt: 320,
            compact_kind: String::new(), invalid: false, scoped: HashSet::new(), kinds: HashMap::new(),
            categories: [("fact", "fact"), ("facts", "fact")].map(|(label, key)| (label.to_owned(), key.to_owned())).into(),
            category_labels: labels.clone(), heading_labels: labels, verdicts: HashMap::new(),
        };
        let rules: categories::Rules = serde_json::from_value(serde_json::json!({
            "max_near": 5, "most_used": 16, "pool_cap": 64, "count_seconds": 1.5, "shared_part_chars": 3, "one_edit_chars": 5,
            "max_categories": 64, "registered": ["fact"], "tie_kinds": {}, "ties": [],
        }))
        .unwrap();
        let long = "x".repeat(65);
        for (stored, heading, key) in [
            ("facts", false, Some("fact")), ("Facts:", true, Some("fact")), ("quay  rule", false, Some("quay_rule")),
            ("quay_rule", true, None), ("2025_01_02", false, None), ("what's_next", false, None), ("\u{1f600}_day", false, None),
            ("stra\u{df}e", false, Some("strasse")), ("\u{43f}\u{440}\u{438}\u{447}\u{430}\u{43b}", false, Some("\u{43f}\u{440}\u{438}\u{447}\u{430}\u{43b}")),
            ("level_\u{b2}", false, Some("level_2")), (&long[..], false, None), (&long[1..], false, Some(&long[1..])), ("", false, None),
        ] {
            assert_eq!(vocabulary.key(&rules, stored, heading), Ok(key.map(str::to_owned)), "{stored}");
        }
        for unsure in ["level_\u{2776}", "\u{13a0}"] {
            assert_eq!(vocabulary.key(&rules, unsure, false), Err(Reason::PageUnported), "{unsure}");
        }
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
            let mut statement = conn.prepare(&sql).unwrap();
            let rows = statement.query_map(rusqlite::params_from_iter(values), |row| row.get::<_, String>(0)).unwrap();
            rows.collect::<Result<Vec<_>, _>>().unwrap().concat()
        };
        let labels = Labels { categories: finding(), kinds: None };
        assert_eq!(read(&labels, "in_kb", None), "cabd");
        assert_eq!(read(&labels, "in_vault", None), "ecabd");
        assert_eq!(read(&labels, "in_kb", Some(&key(None, 0, "2026-01-02", "b.md", 0))), "abd");
        assert_eq!(read(&labels, "in_kb", Some(&key(None, 0, "2026-01-02", "a.md", 0))), "bd");
        assert_eq!(read(&labels, "in_kb", Some(&key(None, 0, "2026-01-02", "a.md", 1))), "d");
        let decisions = Some(vec!["decision".to_owned()]);
        assert_eq!(read(&Labels { categories: finding(), kinds: decisions.clone() }, "in_kb", None), "c");
        assert_eq!(read(&Labels { categories: None, kinds: decisions }, "in_kb", None), "c");
        let (sql, values) = labels.count("in_kb");
        let mut statement = conn.prepare(&sql).unwrap();
        let counts = statement.query_map(rusqlite::params_from_iter(values), |row| Ok((row.get(0)?, row.get(1)?))).unwrap();
        let counts: Vec<(String, i64)> = counts.collect::<Result<_, _>>().unwrap();
        assert_eq!(counts, [("a.md".to_owned(), 2), ("b.md".to_owned(), 1), ("c.md".to_owned(), 1)]);
    }
}
