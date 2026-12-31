//! Counts the categories that the units of a search carry (`category_counts.py`): `options.list_categories` gets them in
//! place of hits, and a short list of units names the ones near its own.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::Path;
use std::sync::{Arc, Mutex};

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use crate::journal::Position;
use crate::json::J;
use crate::protocol::{Reason, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::store::{Window, STORE_FILE};

use super::listing::{self, Asked};
use super::category_ties::Expansion;
use super::refusal::{Naming, Stop};
use super::unit_hit::{Schema, Units};
use super::unit_rank::Pass;
use super::{complete, logged_list, referents, Pages, State};

/// `read_engine_search_state._category_counts`: the names of the registry, and what needs no count.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Config {
    /// The categories that the registry holds, each by its own name.
    registered: HashSet<String>,
    /// `commands._CATEGORY_LIST_NOT_COUNTABLE`.
    not_countable: String,
    /// `category_counts.WIDEN_LINE`
    widen_line: String,
    limits: Limits,
    refused: Refused,
}

/// The limits of `category_counts`, each by its name there.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    /// How many categories one request counts.
    pool_cap: usize,
    /// How many of them the first line names, and how many near ones a short list does.
    max_near: usize,
    /// How many of the most used categories can stand near any other.
    most_used: usize,
    /// The shortest part of two names that makes them close.
    shared_part_chars: usize,
    /// Up to this length of the shorter name one edit makes two names close, else two.
    one_edit_chars: usize,
}

/// The `error` of each request that Python refuses before it counts (`commands.op_ask_memory`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Refused {
    /// `widen_categories` without a category, with passages, and with a list of categories.
    widens_nothing: J,
    widens_passages: J,
    widens_list: J,
    /// A list with a query, and with `more`.
    query: J,
    more: J,
    /// More names than one request counts, around their number.
    too_many: Naming,
    /// Names that all are empty, and a name that no category can have.
    nameless: J,
    invalid: J,
}

/// A request for the numbers of the categories.
pub(super) enum Counting {
    /// The search has no complete list, so its categories have no numbers.
    Never,
    /// These categories, or without any the most used ones.
    List(Option<BTreeSet<String>>, Box<Asked>),
}

/// The counting that `args` ask for, or None when they ask for none.
pub(super) fn arguments(args: &Value, search: &State) -> Result<Option<Counting>, Stop> {
    let flag = |name: &str| match args.get("options").and_then(|options| options.get(name)) {
        None => Ok(false),
        Some(value) => value.as_bool().ok_or(Reason::ArgsUnported),
    };
    let (lists, widens) = (flag("list_categories")?, flag("widen_categories")?);
    if !lists && !widens {
        return Ok(None);
    }
    let names = |name: &str| match listing::option(args, name) {
        None => Ok(Vec::new()),
        Some(names) => {
            let names = names.as_array().and_then(|names| names.iter().map(Value::as_str).collect::<Option<Vec<_>>>());
            names.ok_or(Reason::ArgsUnported)
        }
    };
    let categories = names("categories")?;
    names("kinds")?;
    let (asked, level) = listing::arguments(args, search.default_limit)?;
    if !search.listing.valid() {
        return Err(Reason::ArgsUnported.into());
    }
    let refused = &search.category_counts.refused;
    let refuse = |error: &J| Err(Stop::Refused(error.clone()));
    if widens {
        return match level {
            _ if categories.is_empty() => refuse(&refused.widens_nothing),
            "passage" => refuse(&refused.widens_passages),
            _ if lists => refuse(&refused.widens_list),
            "page" => Err(Reason::ArgsUnported.into()),
            _ => Ok(None),
        };
    }
    if asked.words {
        return refuse(&refused.query);
    }
    if super::more(args)?.is_some() {
        return refuse(&refused.more);
    }
    match level {
        "passage" => return Ok(Some(Counting::Never)),
        // Python searches for pages before it says that they have no numbers.
        "page" => return Err(Reason::ArgsUnported.into()),
        _ => {}
    }
    let named = categories.iter().map(|name| search.listing.resolved(name)).collect::<Result<BTreeSet<_>, _>>();
    let mut named = named.map_err(|_| Reason::ArgsUnported)?;
    named.remove("");
    if named.len() > search.category_counts.limits.pool_cap {
        return refuse(&refused.too_many.of(&named.len().to_string()));
    }
    if named.is_empty() && !categories.is_empty() {
        return refuse(&refused.nameless);
    }
    for name in &named {
        if !search.names_category(name)? {
            return refuse(&refused.invalid);
        }
    }
    let kinds = search.listing.proposing(None, listing::option(args, "kinds"))?.kinds;
    let labels = listing::Labels { others: listing::others(&[], &asked.filters)?, ..listing::Labels::default() };
    let asked = Asked { kinds, labels, limit: 1, size: 1, ..asked };
    Ok(Some(Counting::List(Some(named).filter(|named| !named.is_empty()), Box::new(asked))))
}

impl State {
    /// Whether a page can carry the category `key`, a name as `Vocabulary::resolved` gives it.
    fn names_category(&self, key: &str) -> Result<bool, Reason> {
        Ok(self.category_counts.registered.contains(key) || self.listing.nameable(key)?)
    }
}

/// The reply to a request for the numbers of the categories.
pub(super) fn serve(
    request: &Request,
    state: &read::State,
    search: &State,
    counting: &Counting,
    window: &mut Window,
) -> Result<Reply, Reason> {
    let Config { not_countable, limits, .. } = &search.category_counts;
    let mut reply = Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply: J::obj([("user_summary", J::str(not_countable))]),
        records: Vec::new(),
        intents: Vec::new(),
        revision: window.commit_seq,
        timings: Timings::default(),
    };
    let Counting::List(named, asked) = counting else { return Ok(reply) };
    let control = window.control();
    read::recall_settled(window, state, &control)?;
    reply.revision = window.commit_seq;
    window.read(Path::new(STORE_FILE))?;
    let conn = window.opened(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state };
    let pages = search.pages(&reader);
    complete(&reader, search, &pages)?;
    let scope = if asked.vault { "in_vault" } else { "in_kb" };
    let (pool, beyond) = match named {
        Some(named) => (named.clone(), 0),
        None => {
            // `category_counts.list_pool`.
            let mut used: Vec<(i64, String)> = in_use(&reader, search, scope)?.into_iter().map(|(key, units)| (-units, key)).collect();
            used.sort();
            let beyond = used.len().saturating_sub(limits.pool_cap);
            used.truncate(limits.pool_cap);
            // Python then searches as if the caller had named them all.
            asked.filters.clone().beside(used.len())?;
            (used.into_iter().map(|(_, key)| key).collect(), beyond)
        }
    };
    if pool.is_empty() {
        // Python makes no search then, and so logs none.
        reply.reply = counted(&[], beyond, limits);
        return Ok(reply);
    }
    let wanted = within(search, asked, pool);
    let units = Units::new(&reader, &pages, &search.units, &search.listing, &wanted)?;
    let counts = count(&units, scope, asked)?;
    // `category_counts.list_entries`.
    let mut entries: Vec<(String, i64)> = counts.into_iter().collect();
    entries.sort_by(|(one, more), (other, less)| (less, one).cmp(&(more, other)));
    // Python searches for one unit of these categories to count them, and logs that search.
    let (first, _) = units.read(scope, None)?;
    first.iter().take(1).try_for_each(|unit| unit.shows())?;
    reply.intents.push(logged_list(asked, first.len().min(1)));
    reply.reply = counted(&entries, beyond, limits);
    Ok(reply)
}

/// The list that `asked` describes, with the categories of `pool` in place of its own.
fn within(search: &State, asked: &Asked, pool: BTreeSet<String>) -> Asked {
    let of = search.listing.of(Some(pool), asked.kinds.clone());
    Asked { labels: listing::Labels { others: asked.labels.others.clone(), ..of.labels }, size: 1, ..of }
}

/// What a short list says of the categories near its own.
pub(super) struct Near {
    /// What it adds to the first line.
    pub line: String,
    pub fields: Vec<(String, J)>,
}

/// The categories in use near those of the short list `asked`, each with the number of its units there
/// (`commands._count_categories`).
pub(super) fn near(reader: &Reader, pages: &Pages, search: &State, asked: &Asked) -> Result<Option<Near>, Reason> {
    let scope = if asked.vault { "in_vault" } else { "in_kb" };
    let Config { widen_line, limits, .. } = &search.category_counts;
    let used = in_use(reader, search, scope)?;
    let pool = candidates(&asked.named, &used, &search.listing.ties.expansion(&asked.named)?, limits);
    if pool.is_empty() {
        return Ok(None);
    }
    // The store counts no list that words cut.
    let counts = if asked.words {
        None
    } else {
        let wanted = within(search, asked, pool.iter().map(|found| found.key.to_owned()).collect());
        let units = Units::new(reader, pages, &search.units, &search.listing, &wanted)?;
        let counts = count(&units, scope, asked)?;
        Some(counts)
    };
    let entries = nearest(&pool, counts.as_ref(), limits);
    if entries.is_empty() {
        return Ok(None);
    }
    let named = |(found, units): &(&Candidate, Option<i64>)| {
        let count = units.map_or(J::Null, J::Int);
        J::obj([("category", J::str(found.key)), ("count", count), ("why", J::str(&found.why))])
    };
    let mut fields = vec![("near_categories".to_owned(), J::Arr(entries.iter().map(named).collect()))];
    if counts.is_none() {
        fields.push(("diagnostics".to_owned(), J::Arr(vec![J::str("near_categories_not_counted")])));
    }
    Ok(Some(Near { line: near_line(&asked.named, &entries, widen_line), fields }))
}

/// `category_counts.Candidate`
#[derive(Debug, PartialEq)]
struct Candidate<'u> {
    key: &'u str,
    source: Source,
    why: String,
}

/// Why a category stands near another, the best reason first.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Source {
    Tie,
    Spelling,
    Use,
}

/// `category_counts.candidates`: the categories `used` that can stand near the `asked` ones.
fn candidates<'u>(
    asked: &[String],
    used: &'u HashMap<String, i64>,
    ties: &Expansion,
    limits: &Limits,
) -> Vec<Candidate<'u>> {
    let mut by_use: Vec<(i64, &str)> = used.iter().map(|(key, units)| (-units, key.as_str())).collect();
    by_use.sort_unstable();
    let mut pool: Vec<(i64, Candidate)> = Vec::new();
    for (place, (units, key)) in by_use.into_iter().enumerate() {
        if asked.iter().any(|one| one == key) {
            continue;
        }
        let (source, why) = if let Some(why) = ties.why(key) {
            (Source::Tie, why.clone())
        } else if let Some(near) = asked.iter().find(|one| close(key, one, limits)) {
            (Source::Spelling, format!("spelled like {near}"))
        } else if place < limits.most_used {
            (Source::Use, "often used".to_owned())
        } else {
            continue;
        };
        pool.push((units, Candidate { key, source, why }));
    }
    pool.sort_by(|(more, one), (less, other)| (one.source, more, one.key).cmp(&(other.source, less, other.key)));
    pool.into_iter().take(limits.pool_cap).map(|(_, found)| found).collect()
}

/// `category_counts.close`: whether two names share a part, or are one or two edits apart.
fn close(one: &str, other: &str, limits: &Limits) -> bool {
    let shares = |part: &str| {
        part.chars().count() >= limits.shared_part_chars && other.split('_').any(|held| held == part)
    };
    let shorter = one.chars().count().min(other.chars().count());
    let most = if shorter <= limits.one_edit_chars { 1 } else { 2 };
    one.split('_').any(shares) || referents::distance(one, other, most).is_some()
}

/// `category_counts.near`: the candidates that the list names, with their numbers when they were counted.
fn nearest<'p, 'u>(
    pool: &'p [Candidate<'u>],
    counts: Option<&HashMap<String, i64>>,
    limits: &Limits,
) -> Vec<(&'p Candidate<'u>, Option<i64>)> {
    let Some(counts) = counts else { return pool.iter().take(limits.max_near).map(|found| (found, None)).collect() };
    let held = pool.iter().filter_map(|found| counts.get(found.key).map(|units| (found, *units)));
    let mut entries: Vec<(&Candidate, i64)> = held.collect();
    entries.sort_by_key(|(found, units)| (found.source, -units, found.key));
    entries.into_iter().take(limits.max_near).map(|(found, units)| (found, Some(units))).collect()
}

/// `category_counts.near_line`
fn near_line(asked: &[String], entries: &[(&Candidate, Option<i64>)], widen_line: &str) -> String {
    let named: Vec<String> = entries
        .iter()
        .map(|(found, units)| units.map_or_else(|| found.key.to_owned(), |units| format!("{} ({units})", found.key)))
        .collect();
    let mut line = format!("Categories in use near {}: {}.", asked.join(" or "), named.join(", "));
    if entries.iter().all(|(_, units)| units.is_none()) {
        line += " They were not counted in this search.";
    }
    if entries.iter().any(|(found, _)| found.source == Source::Tie) {
        line = format!("{line} {widen_line}");
    }
    line
}

/// How many units of `scope` carry each category, by all that the store holds (`vocabulary.usage.categories_in_use`).
/// The numbers decide which categories a request counts, and in which order.
fn in_use(reader: &Reader, search: &State, scope: &str) -> Result<HashMap<String, i64>, Reason> {
    let mut counts = HashMap::new();
    for labelled in labelled(reader, scope)?.iter() {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        let mut keys = HashSet::new();
        let first = search.listing.resolved(&labelled.first)?;
        // The heading of a unit without a written category stands in its place, and most headings name none.
        let registered = &search.category_counts.registered;
        let named = if labelled.titled { registered.contains(&first) } else { search.names_category(&first)? };
        if named {
            keys.insert(first);
        }
        for label in &labelled.further {
            let key = search.listing.resolved(label)?;
            if search.names_category(&key)? {
                keys.insert(key);
            }
        }
        for key in keys {
            *counts.entry(key).or_default() += labelled.units;
        }
    }
    Ok(counts)
}

/// How many units carry the same labels.
struct Labelled {
    first: String,
    /// Whether the first can be the unit's heading, in the place of a category.
    titled: bool,
    further: Vec<String>,
    units: i64,
}

/// What `labelled` read last in a scope, and the state of the store that it read. The store draws its `frequency_revision`
/// anew with each write of a unit, so the two together name one state of one store.
struct Kept {
    scope: String,
    state: (String, Position),
    rows: Arc<Vec<Labelled>>,
}

/// For the one vault that this process serves. A short list and a count both need the labels of the whole vault, and between
/// two saves they stay as they are.
static KEPT: Mutex<Vec<Kept>> = Mutex::new(Vec::new());

/// The most different labels to keep. Beyond that each request reads them.
const KEPT_LABELS: usize = 50_000;

/// The labels that the units of `scope` carry (`lexstore.unit_category_labels`).
fn labelled(reader: &Reader, scope: &str) -> Result<Arc<Vec<Labelled>>, Reason> {
    let lost = |error| reader.fail(Reason::StoreError)(error);
    let revision = reader
        .conn
        .query_row("SELECT value FROM meta WHERE key = 'frequency_revision'", [], |row| row.get::<_, String>(0))
        .optional()
        .map_err(lost)?;
    let state = revision.zip(Position::read(reader.conn).map_err(lost)?);
    let kept = || KEPT.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some(found) = kept().iter().find(|kept| kept.scope == scope && Some(&kept.state) == state.as_ref()) {
        return Ok(found.rows.clone());
    }
    let further = if Schema::read(reader)?.categories {
        "SELECT parent_path, occurrence_key, json_group_array(category_key) AS labels FROM unit_categories GROUP BY 1, 2"
    } else {
        "SELECT NULL AS parent_path, NULL AS occurrence_key, NULL AS labels WHERE 0"
    };
    let sql = format!(
        "WITH further AS ({further})
         SELECT u.category, u.form = 'rich' AND u.category = u.kind, f.labels, COUNT(*) FROM semantic_units u
         LEFT JOIN further f ON f.parent_path = u.parent_path AND f.occurrence_key = u.unit_ref
         WHERE u.{scope} = 1 GROUP BY 1, 2, 3"
    );
    let mut statement = reader.conn.prepare(&sql).map_err(lost)?;
    let mut rows = statement.query([]).map_err(lost)?;
    let mut found = Vec::new();
    while let Some(row) = rows.next().map_err(lost)? {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        let further: Option<String> = row.get(2).map_err(lost)?;
        found.push(Labelled {
            first: row.get(0).map_err(lost)?,
            titled: row.get(1).map_err(lost)?,
            further: further.map_or(Ok(Vec::new()), |labels| serde_json::from_str(&labels)).map_err(|_| Reason::RowsOutdated)?,
            units: row.get(3).map_err(lost)?,
        });
    }
    let rows = Arc::new(found);
    if let Some(state) = state.filter(|_| rows.len() <= KEPT_LABELS) {
        let mut kept = kept();
        kept.retain(|kept| kept.scope != scope);
        kept.push(Kept { scope: scope.to_owned(), state, rows: rows.clone() });
    }
    Ok(rows)
}

/// How many units of the search carry each category that `units` asks for (`lexstore._unit_counts`).
fn count(units: &Units, scope: &str, asked: &Asked) -> Result<HashMap<String, i64>, Reason> {
    let pool = units.asked.categories.as_ref().ok_or(Reason::BadFrame)?;
    let mut counts = HashMap::new();
    units.members(scope, &asked.filters, Pass::Counts, |unit| {
        let mut seen: Vec<&String> = Vec::new();
        for category in unit.categories {
            let category = category.as_ref().map_err(|reason| *reason)?;
            if pool.contains(category) && !seen.contains(&category) {
                *counts.entry(category.clone()).or_default() += 1;
                seen.push(category);
            }
        }
        Ok(())
    })?;
    Ok(counts)
}

/// `commands._category_list_counted`, for a count that no clock stopped.
fn counted(entries: &[(String, i64)], beyond: usize, limits: &Limits) -> J {
    let listed = entries.iter().map(|(key, units)| J::obj([("category", J::str(key)), ("count", J::Int(*units))]));
    J::obj([
        ("user_summary", J::Str(line(entries, beyond, limits.max_near))),
        ("categories_in_use", J::Arr(listed.collect())),
        ("categories_beyond_pool", J::Int(beyond as i64)),
        ("categories_not_counted", J::Int(0)),
    ])
}

/// `category_counts.list_line`, which names the first `most` categories.
fn line(entries: &[(String, i64)], beyond: usize, most: usize) -> String {
    let noun = |count: usize| if count == 1 { "category" } else { "categories" };
    let mut line = if !entries.is_empty() {
        let shown: Vec<String> = entries.iter().take(most).map(|(key, units)| format!("{key} ({units})")).collect();
        let more = if entries.len() > most { ", and more" } else { "" };
        format!("Found {} {} in use: {}{more}.", entries.len(), noun(entries.len()), shown.join(", "))
    } else if beyond > 0 {
        "None of the most used categories in the vault is used in this scope.".to_owned()
    } else {
        "No categories are in use in this scope.".to_owned()
    };
    if beyond > 0 {
        let were = if beyond == 1 { "was" } else { "were" };
        line += &format!(
            " {beyond} {} less used in the vault {were} not counted; name them in categories to count them.",
            noun(beyond)
        );
    }
    line
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The first line has six forms, and a drawn vault seldom has more categories than one request counts.
    #[test]
    fn the_line_says_what_was_counted_as_python_says_it() {
        let entries = |count: i64| -> Vec<(String, i64)> { (1..=count).map(|at| (format!("c{at}"), at)).collect() };
        let line = |entries: &[(String, i64)], beyond| line(entries, beyond, 5);
        assert_eq!(line(&[], 0), "No categories are in use in this scope.");
        assert_eq!(
            line(&[], 1),
            "None of the most used categories in the vault is used in this scope. 1 category less used in the vault was not \
             counted; name them in categories to count them."
        );
        assert_eq!(line(&entries(1), 0), "Found 1 category in use: c1 (1).");
        assert_eq!(line(&entries(5), 0), "Found 5 categories in use: c1 (1), c2 (2), c3 (3), c4 (4), c5 (5).");
        assert_eq!(
            line(&entries(6), 2),
            "Found 6 categories in use: c1 (1), c2 (2), c3 (3), c4 (4), c5 (5), and more. 2 categories less used in the \
             vault were not counted; name them in categories to count them."
        );
    }
}
