//! `audit._check_recurring_outcomes`: rows that tell of the same failure again (`recurrence.py`), grouped by the page
//! that they link. The manifest of the rows says which field links it and what settles a row.

use std::cell::{OnceCell, RefCell};
use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde::Deserialize;

use crate::calendar;
use crate::fold;
use crate::json::J;
use crate::links;
use crate::note::words::Words;
use crate::protocol::Reason;
use crate::read::{self, py_strip, Identity};
use crate::records::{Collection, Kind};
use crate::yaml::Y;

use super::super::corpus::{self, Entry};
use super::super::fields::projects;
use super::super::finding::{Finding, Outcome};
use super::super::header;
use super::super::links::resolver::Resolver;
use super::{quoted, referenced, row_ref, signal, text, Facet, Listed, Shelf, State, RECORDS};

pub const CATEGORY: &str = "recurring_outcomes";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The two values of `settle`: each row that is not settled is open, or each row after the last settled one.
    each: String,
    since: String,
    /// `recurrence.DEFAULT_THRESHOLD`, for a binding that names none.
    threshold: i64,
}

pub type Sets = BTreeMap<String, BTreeSet<String>>;

/// `recurrence.Binding`.
struct Binding<'a> {
    records: &'a Listed,
    collection: Collection,
    field: String,
    target: Sets,
    occurred: String,
    outcome: String,
    settled: BTreeSet<String>,
    settle: String,
    threshold: i64,
    /// The binding as a finding shows it.
    shown: J,
}

/// `recurrence.RowFacts`.
struct Facts {
    path: String,
    key: String,
    occurred: Option<String>,
    settled: bool,
    groups: BTreeSet<String>,
}

impl Facts {
    /// `recurrence.order_key`.
    fn order(&self) -> (&str, bool, &str) {
        (self.occurred.as_deref().unwrap_or_default(), self.settled, &self.key)
    }
}

/// What Python says of a page that forms a group.
struct Group {
    title: String,
    reference: Option<String>,
}

/// A page that a row links: its path, and what it forms where the target of the binding takes it.
struct Page {
    group: Group,
    facets: Sets,
}

/// `str(value)` of a scalar of a header.
fn scalar(value: &Y) -> Option<String> {
    match value {
        Y::Str(_) | Y::Int(_) | Y::Float(_) | Y::Bool(_) => header::text_of(value).ok(),
        _ => None,
    }
}

/// A value of the manifest as the reply repeats it. A list or an object is one that Python froze.
fn repeated(value: Option<&Y>) -> Result<J, Reason> {
    Ok(match value {
        None | Some(Y::Null) => J::Null,
        Some(Y::Str(text)) => J::str(text.as_str()),
        Some(Y::Int(number)) => J::Int(*number),
        Some(Y::Bool(value)) => J::Bool(*value),
        _ => return Err(Reason::CollectionShape),
    })
}

/// A declared predicate, for the binding that a finding shows.
fn predicate(value: &Y) -> Result<J, Reason> {
    match value {
        Y::Seq(items) => items.iter().map(|item| repeated(Some(item))).collect::<Result<_, _>>().map(J::Arr),
        value => repeated(Some(value)),
    }
}

/// `collection_claims.normalize_match` for one key. An item that is no scalar says nothing.
pub fn folded(words: &Words, value: &Y) -> Result<BTreeSet<String>, Reason> {
    let one = std::slice::from_ref(value);
    let items = match value {
        Y::Str(_) => one,
        Y::Seq(items) => items,
        // Python fails on another scalar, and reads the keys of an object.
        _ => return Err(Reason::PageUnported),
    };
    let mut found = BTreeSet::new();
    for item in items.iter().filter_map(scalar) {
        let item = words.value(&item).map_err(|_| Reason::NameUnresolved)?;
        if !item.is_empty() {
            found.insert(item);
        }
    }
    Ok(found)
}

/// `recurrence.page_facets`.
pub fn facets(words: &Words, facets: &[Facet], front: &Y) -> Result<Sets, Reason> {
    let mut found = Sets::new();
    for facet in facets {
        let values = if facet.nested {
            let mut names = BTreeSet::new();
            for field in &facet.fields {
                projects::names(front.get(field), &mut names)?;
            }
            folded(words, &Y::Seq(names.into_iter().map(Y::Str).collect()))?
        } else {
            match facet.fields.first().and_then(|field| front.get(field)) {
                None | Some(Y::Null) => continue,
                Some(value) => folded(words, value)?,
            }
        };
        if !values.is_empty() {
            found.insert(facet.key.clone(), values);
        }
    }
    Ok(found)
}

/// `recurrence.target_holds`.
pub fn holds(target: &Sets, facets: &Sets) -> bool {
    !target.is_empty() && target.iter().all(|(key, allowed)| facets.get(key).is_some_and(|held| !held.is_disjoint(allowed)))
}

/// `recurrence.parse_binding`: the binding, or what is said of a declaration that cannot be evaluated.
fn binding<'a>(shelf: &Shelf, records: &'a Listed, raw: &Y) -> Result<Result<Binding<'a>, J>, Reason> {
    let state = shelf.state;
    let row = |reason: &'static str, more: Vec<(&'static str, J)>| {
        let mut row = vec![("collection", J::str(records.path.as_str())), ("reason", J::str(reason))];
        row.extend(more);
        J::obj(row)
    };
    let said = |reason: &'static str, more: Vec<(&'static str, J)>| Ok(Err(row(reason, more)));
    if records.type_name != RECORDS {
        return said("unsupported_profile", Vec::new());
    }
    if !matches!(raw, Y::Map(_)) {
        return said("invalid_binding", vec![("value", repeated(Some(raw))?)]);
    }
    let group = raw.get("group");
    let Some(group @ Y::Map(_)) = group else {
        return said("invalid_group", vec![("value", repeated(group)?)]);
    };
    let collection = shelf.collection(records, RECORDS)?;
    // The name of a declared field, or what is said of one that is none.
    let declared = |named: Option<&Y>| -> Result<Result<String, J>, Reason> {
        match named {
            Some(Y::Str(name)) if collection.field(name).is_some() => Ok(Ok(name.clone())),
            named => Ok(Err(row("undeclared_field", vec![("field", repeated(named)?)]))),
        }
    };
    let wrong = |field: &str| said("wrong_field_type", vec![("field", J::str(field))]);
    let field = match declared(group.get("field"))? {
        Ok(field) => field,
        Err(row) => return Ok(Err(row)),
    };
    if !collection.field(&field).is_some_and(|spec| spec.is_link()) {
        return wrong(&field);
    }
    let target = group.get("target");
    let Some(Y::Map(declared_target)) = target.filter(|target| **target != Y::Map(Vec::new())) else {
        return said("invalid_target", vec![("value", repeated(target)?)]);
    };
    let known = |key: &str| state.facets.iter().any(|facet| facet.key == key);
    if let Some(unknown) = declared_target.iter().map(|(key, _)| key).filter(|key| !known(key)).min() {
        return said("invalid_target", vec![("field", J::str(unknown.as_str()))]);
    }
    for (key, value) in declared_target {
        let valid = match value {
            Y::Str(text) => !py_strip(text).is_empty(),
            Y::Seq(items) => !items.is_empty() && items.iter().all(|item| scalar(item).is_some()),
            _ => false,
        };
        if !valid {
            return said("invalid_target", vec![("field", J::str(key.as_str())), ("value", repeated(Some(value))?)]);
        }
    }
    let mut target = Sets::new();
    for (key, value) in declared_target {
        let values = folded(&state.words, value)?;
        if values.is_empty() {
            return Err(Reason::CollectionShape);
        }
        target.insert(key.clone(), values);
    }
    let kind = |field: &str| collection.field(field).map(|spec| spec.kind);
    let occurred = match declared(raw.get("occurred"))? {
        Ok(field) => field,
        Err(row) => return Ok(Err(row)),
    };
    if !matches!(kind(&occurred), Some(Kind::Date | Kind::Datetime)) {
        return wrong(&occurred);
    }
    let outcome = match declared(raw.get("outcome"))? {
        Ok(field) => field,
        Err(row) => return Ok(Err(row)),
    };
    if kind(&outcome) != Some(Kind::Enum) {
        return wrong(&outcome);
    }
    let Some(Y::Seq(settled)) = raw.get("settled") else {
        return said("invalid_settled", vec![("value", repeated(raw.get("settled"))?)]);
    };
    let settled: BTreeSet<String> = settled.iter().map(scalar).collect::<Option<_>>().ok_or(Reason::CollectionShape)?;
    let choices = collection.field(&outcome).and_then(|spec| spec.choices.as_ref()).ok_or(Reason::CollectionShape)?;
    let choices: BTreeSet<&str> = choices.iter().map(|choice| choice.as_str()).collect::<Option<_>>().ok_or(Reason::CollectionShape)?;
    if let Some(outside) = settled.iter().find(|value| !choices.contains(value.as_str())) {
        return said("undeclared_settled_value", vec![("value", J::str(outside.as_str()))]);
    }
    let rules = &state.recurring;
    let settle = match raw.get("settle") {
        Some(Y::Str(settle)) if [&rules.each, &rules.since].contains(&settle) => settle.clone(),
        settle => return said("unsupported_settle", vec![("value", repeated(settle)?)]),
    };
    let threshold = match raw.get("threshold") {
        None => rules.threshold,
        Some(Y::Int(threshold)) if *threshold >= 2 => *threshold,
        threshold => return said("invalid_threshold", vec![("value", repeated(threshold)?)]),
    };
    let predicates: Vec<(&str, J)> = declared_target
        .iter()
        .map(|(key, value)| Ok((key.as_str(), predicate(value)?)))
        .collect::<Result<_, Reason>>()?;
    let shown = J::obj([
        ("field", J::str(field.as_str())),
        ("target", J::obj(predicates)),
        ("occurred", J::str(occurred.as_str())),
        ("outcome", J::str(outcome.as_str())),
        ("settled", J::Arr(settled.iter().map(J::str).collect())),
        ("settle", J::str(settle.as_str())),
        ("threshold", J::Int(threshold)),
    ]);
    Ok(Ok(Binding { records, collection, field, target, occurred, outcome, settled, settle, threshold, shown }))
}

/// The pages that the links of the rows name (`audit._linked_page_reader`).
struct Pages<'s, 'a> {
    shelf: &'s Shelf<'a>,
    /// The titles of the vault, which only a link that is no path and no reference asks for.
    titles: OnceCell<Resolver<'a>>,
    named: RefCell<HashMap<String, Option<String>>>,
    read: RefCell<HashMap<String, Page>>,
}

impl<'s, 'a> Pages<'s, 'a> {
    /// `capture_method.locate`: the path of the page that a link names.
    fn locate(&self, link: &str) -> Result<Option<String>, Reason> {
        if let Some(found) = self.named.borrow().get(link) {
            return Ok(found.clone());
        }
        self.shelf.corpus.live()?;
        let found = self.found(link)?;
        self.named.borrow_mut().insert(link.to_owned(), found.clone());
        Ok(found)
    }

    fn found(&self, link: &str) -> Result<Option<String>, Reason> {
        let corpus = self.shelf.corpus;
        // `vault.split_wikilink_target`, which keeps the ending that the link writes.
        let link = py_strip(link);
        let link = link.strip_prefix("[[").and_then(|link| link.strip_suffix("]]")).map_or(link, py_strip);
        let raw = py_strip(link.split(['|', '#']).next().unwrap_or_default());
        if raw.is_empty() {
            return Ok(None);
        }
        if let Some(id) = referenced(raw)? {
            let Some(id) = id else { return Ok(None) };
            // A file beside the store can hold the id of no stored page, or the same one.
            let (owners, _) = corpus.reader.owners(id)?;
            let mut owners = owners.into_iter();
            return match (owners.next(), owners.next()) {
                (Some(owner), None) => Ok(Some(owner)),
                _ => Err(Reason::NameUnresolved),
            };
        }
        if raw.starts_with('/') || raw.contains(['\\', '\0']) || raw.split('/').any(|part| matches!(part, "" | "." | "..")) {
            return Err(Reason::NameUnresolved);
        }
        // `page_names._named_file`, and then the read that spells what it gave.
        let stem = raw.strip_suffix(".md").unwrap_or(raw);
        for base in ["", corpus.prefix()] {
            for place in [format!("{base}{raw}"), format!("{base}{stem}.md")] {
                if self.stands(&place)? {
                    return self.spelled(&format!("{base}{raw}"));
                }
            }
        }
        if read::is_short_id(raw) {
            return Err(Reason::NameUnresolved);
        }
        self.titled(raw)
    }

    /// `vault_store.read.holds_file` of a path that Python may open.
    fn stands(&self, path: &str) -> Result<bool, Reason> {
        let corpus = self.shelf.corpus;
        if !corpus.reader.stored(path)? && corpus.entry(path)? != Entry::File {
            return Ok(false);
        }
        if corpus.reserved(path)? { Err(Reason::PageUnported) } else { Ok(true) }
    }

    /// `get_page.spellings` of a path that names a file. A name with a point has its ending already.
    fn spelled(&self, path: &str) -> Result<Option<String>, Reason> {
        let leaf = path.rsplit('/').next().unwrap_or_default();
        let path = if leaf.contains('.') { path.to_owned() } else { format!("{path}.md") };
        if !path.ends_with(".md") {
            return Ok(None);
        }
        for path in [path.clone(), format!("{}{path}", self.shelf.corpus.prefix())] {
            if self.stands(&path)? {
                return Ok(Some(path));
            }
        }
        Ok(None)
    }

    /// The title step of `page_names.resolve_page`. It takes no page by the name of its file.
    fn titled(&self, raw: &str) -> Result<Option<String>, Reason> {
        let corpus = self.shelf.corpus;
        // A page that left this name, or one row of a collection, answers in some calls alone.
        corpus.derived()?;
        let key = raw.strip_suffix(".md").unwrap_or(raw);
        let left = if raw.contains('/') {
            corpus.retired(key)? || !corpus.left(key)?.is_empty()
        } else {
            !corpus.claims("prior_stem", key)?.is_empty()
        };
        if left {
            return Err(Reason::PageUnported);
        }
        if self.titles.get().is_none() {
            let _ = self.titles.set(Resolver::of_vault(corpus)?);
        }
        let titles = self.titles.get().ok_or(Reason::StoreError)?;
        let key = fold::title_key(raw).ok_or(Reason::NameUnresolved)?;
        if titles.unsure.iter().any(|(path, text)| corpus::may_hold(&key, path, text)) {
            return Err(Reason::PageUnported);
        }
        match titles.titles.get(&key).map(Vec::as_slice) {
            Some([path]) => Ok(Some((*path).to_owned())),
            // Python asks which of them still speaks.
            Some(_) => Err(Reason::PageUnported),
            // The first part of a short id, or a whole id without its scheme.
            None if read::is_short_id(&format!("{raw}.aaaa")) || raw.chars().filter(char::is_ascii_hexdigit).count() == 32 => {
                Err(Reason::NameUnresolved)
            }
            None => Ok(None),
        }
    }

    /// Read the header of the page (`audit._page_frontmatter`), which Python takes from the file.
    fn read(&self, path: &str) -> Result<(), Reason> {
        if self.read.borrow().contains_key(path) {
            return Ok(());
        }
        let shelf = self.shelf;
        shelf.rests_on(path);
        let text = shelf.corpus.loader.file(path)?.ok_or(Reason::PageUnported)?;
        let front = match &text.front {
            None => Y::Map(Vec::new()),
            Some(front) => header::read(front, &|| shelf.corpus.control.stop_reason().is_none())?.front,
        };
        let title = match front.get("title") {
            title if !header::holds(title) => String::new(),
            Some(title) => scalar(title).ok_or(Reason::PageUnported)?,
            None => String::new(),
        };
        let title = if title.is_empty() { corpus::split_suffix(corpus::leaf(path)).0.to_owned() } else { title };
        let reference = match read::identity(&front, &shelf.corpus.reader.state.names.identity_keys)? {
            Identity::Valid(id) => Some(links::emitted(&format!("{}{}{id}", links::SCHEMES[0], links::PAGE))),
            Identity::Missing => None,
        };
        let facets = facets(&shelf.state.words, &shelf.state.facets, &front)?;
        self.read.borrow_mut().insert(path.to_owned(), Page { group: Group { title, reference }, facets });
        Ok(())
    }

    /// `recurrence.row_facts`: the pages that form a group for one row.
    fn groups(&self, binding: &Binding, value: Option<&J>) -> Result<BTreeSet<String>, Reason> {
        let mut found = Vec::new();
        if let Some(value) = value {
            linked(value, &mut found);
        }
        let mut groups = BTreeSet::new();
        for link in found {
            let Some(path) = self.locate(link)? else { continue };
            self.read(&path)?;
            if holds(&binding.target, &self.read.borrow()[&path].facets) {
                groups.insert(path);
            }
        }
        Ok(groups)
    }
}

/// `LinkDeclaration.values`.
fn linked<'v>(value: &'v J, found: &mut Vec<&'v str>) {
    match value {
        J::Arr(items) => items.iter().for_each(|item| linked(item, found)),
        J::Str(text) if !text.is_empty() => found.push(text),
        _ => {}
    }
}

pub fn check(shelf: &Shelf, state: &State) -> Result<Outcome, Reason> {
    let pages = Pages { shelf, titles: OnceCell::new(), named: RefCell::default(), read: RefCell::default() };
    let (mut bindings, mut unevaluated, mut unlinked) = (Vec::new(), Vec::new(), Vec::new());
    for listed in &shelf.listed {
        shelf.corpus.live()?;
        match shelf.declared(listed, "recurrence")? {
            None | Some(Y::Null) => {}
            Some(raw) => {
                shelf.rests_on(&listed.path);
                match binding(shelf, listed, &raw)? {
                    Ok(binding) => bindings.push(binding),
                    Err(row) => unevaluated.push(row),
                }
            }
        }
    }
    let mut findings = Vec::new();
    for binding in &bindings {
        let mut rows = Vec::new();
        shelf.rows(&binding.collection, RECORDS, |row| {
            let groups = pages.groups(binding, row.values.get(&binding.field))?;
            let occurred = match row.values.get(&binding.occurred) {
                None | Some(J::Null) => None,
                Some(value) => Some(py_strip(&text(value)?).chars().take(10).collect::<String>()).filter(|day| !day.is_empty()),
            };
            let settled = match row.values.get(&binding.outcome) {
                None | Some(J::Null) => false,
                Some(value) => binding.settled.contains(&text(value)?),
            };
            shelf.rests_on(&row.path);
            rows.push(Facts { path: row.path, key: row.key, occurred, settled, groups });
            Ok(())
        })?;
        rows.sort_by(|left, right| left.order().cmp(&right.order()));
        let mut groups: BTreeMap<&str, Vec<&Facts>> = BTreeMap::new();
        for row in &rows {
            for path in &row.groups {
                groups.entry(path).or_default().push(row);
            }
        }
        let title = shelf.title(binding.records)?;
        for (path, rows) in &groups {
            findings.extend(finding(state, binding, &title, path, &pages.read.borrow()[*path].group, rows)?);
        }
        let ungrouped: Vec<&Facts> = rows.iter().filter(|row| row.groups.is_empty()).collect();
        if let Some(latest) = ungrouped.last() {
            unlinked.push(J::obj([
                ("collection", J::str(binding.records.path.as_str())),
                ("count", J::Int(ungrouped.len() as i64)),
                ("latest", row_ref(RECORDS, &binding.records.id, &latest.key)?),
            ]));
        }
    }
    findings.sort_by(|left: &Finding, right| left.path.cmp(&right.path));
    let mut outcome = Outcome::from(findings);
    let mut told = Vec::new();
    if !unevaluated.is_empty() {
        told.push(("unevaluated", J::Arr(unevaluated)));
        outcome.coverage.push((CATEGORY, J::str("unknown")));
    }
    if !unlinked.is_empty() {
        told.push(("unlinked", J::Arr(unlinked)));
    }
    if !told.is_empty() {
        outcome.metadata.push((CATEGORY, J::obj(told)));
    }
    Ok(outcome)
}

/// `recurrence._date_text`. Python names the months in English, whatever the machine speaks.
fn day(value: Option<&str>) -> Result<String, Reason> {
    const MONTHS: [&str; 12] = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    let Some(value) = value else { return Ok("no date".to_owned()) };
    let day = calendar::iso_date(value).ok_or(Reason::PageUnported)?;
    let mut parts = value.split('-').skip(1).map(|part| part.parse::<usize>().ok());
    // A date is stored in the one form that has a month.
    match (parts.next().flatten(), parts.next().flatten()) {
        (Some(month @ 1..=12), Some(number)) if day.iso() == value => Ok(format!("{number} {}", MONTHS[month - 1])),
        _ => Err(Reason::PageUnported),
    }
}

/// `recurrence.recurrence_component` of the rows of one group, which come in their order.
fn finding(
    state: &State, binding: &Binding, records_title: &str, path: &str, group: &Group, rows: &[&Facts],
) -> Result<Option<Finding>, Reason> {
    let last_settled = rows.iter().rposition(|row| row.settled);
    let streak = binding.settle == state.recurring.since;
    let open: Vec<&Facts> = match last_settled.filter(|_| streak) {
        Some(at) => rows[at + 1..].to_vec(),
        None => rows.iter().copied().filter(|row| !row.settled).collect(),
    };
    if (open.len() as i64) < binding.threshold {
        return Ok(None);
    }
    let settled = rows.iter().filter(|row| row.settled).count();
    let latest = last_settled.and_then(|at| rows[at].occurred.as_deref());
    let (first, last) = (open[0].occurred.as_deref(), open[open.len() - 1].occurred.as_deref());
    let span = if first == last { day(first)? } else { format!("{} to {}", day(first)?, day(last)?) };
    let settled_text = match settled {
        0 => "none settled".to_owned(),
        count => format!("{count} settled, last on {}", day(latest)?),
    };
    let keys: BTreeSet<&str> = open.iter().map(|row| row.key.as_str()).collect();
    if keys.len() != open.len() {
        return Err(Reason::StoreError);
    }
    let paths: BTreeSet<&str> = open.iter().map(|row| row.path.as_str()).collect();
    let refs = |rows: &[&Facts]| {
        rows.iter().map(|row| row_ref(RECORDS, &binding.records.id, &row.key)).collect::<Result<_, _>>().map(J::Arr)
    };
    let dated = |day: Option<&str>| day.map_or(J::Null, J::str);
    let mut meta = vec![
        ("signal_version", J::Str(signal(&J::Arr(vec![J::str(path), J::Arr(keys.into_iter().map(J::str).collect())])))),
        ("review_partition", J::Str(format!("{}:{path}", binding.records.path))),
        ("due_since", J::str(state.undated.as_str())),
        ("group", J::str(group.reference.as_deref().unwrap_or(path))),
        ("group_title", J::str(group.title.as_str())),
        ("group_path", J::str(path)),
        ("records_collection", J::str(binding.records.path.as_str())),
        ("open_count", J::Int(open.len() as i64)),
        ("first_open", dated(first)),
        ("last_open", dated(last)),
        ("open_rows", refs(&open[..open.len().min(state.listed)])?),
        ("latest_open_rows", refs(&open[open.len().saturating_sub(2)..])?),
        ("open_total", J::Int(open.len() as i64)),
        ("settled_count", J::Int(settled as i64)),
        ("latest_settled", dated(latest)),
    ];
    if streak && settled > 0 {
        meta.push(("regressed", J::Bool(true)));
    }
    meta.push(("binding", binding.shown.clone()));
    Ok(Some(Finding {
        category: CATEGORY,
        severity: "info",
        path: path.to_owned(),
        detail: format!(
            "{} open row(s) in {} link the page {} ({span}); {settled_text}.",
            open.len(), quoted(records_title)?, quoted(&group.title)?,
        ),
        proposed_fix: Some(
            "Surfaced for REVIEW only -- nothing is judged, written, or relinked. Read the open rows and, where one \
             settles, settle it through the collection's existing record writer; where a row names the wrong page, relink \
             the row yourself. Remove the manifest binding if these rows are not about this group."
                .to_owned(),
        ),
        paths: paths.into_iter().take(state.listed).map(str::to_owned).collect(),
        meta: Some(J::obj(meta)),
        decided_by: Vec::new(),
    }))
}
