//! The links that the store keeps between a named unit of one page and another page (`unit_edges.page_links`), as the
//! field that a page read shows before the frontmatter. A read of one unit shows the links that start from it.
//!
//! The engine serves the owner alone, and only where no policy and no access rule hides a page (`read::admit_owner`). So
//! a page that the store holds is one that the caller may see, and no total, order, notice or time here can tell of a
//! page that was left out.
//!
//! The lookup has a time limit of its own. When that is over, the reply names the direction that was not read. A case
//! that this port cannot decide as Python does refuses the read by a reason of its own, and gives no shorter list.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::rc::Rc;
use std::time::Duration;

use rusqlite::{OptionalExtension, Row};
use serde::Deserialize;

use crate::calendar::{self, Day};
use crate::fold::is_space;
use crate::json::J;
use crate::links::{stored, SCHEMES};
use crate::note::links::repr;
use crate::protocol::{Reason, Record};
use crate::read::{self, corrections, Identity, Page, Reader};
use crate::silence::{marked, Silence};
use crate::units::{self, Named, Opens, Precision};
use crate::yaml::Y;

/// What the worker's registries and constants say about stored links (`read_engine_unit_state._links`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Rules {
    opens: Opens,
    /// Every relation that the vault defines, with the rank of a link that starts on the page and of one that ends there
    /// (`unit_edges.stored_link_tier`).
    relations: HashMap<String, [i64; 2]>,
    /// The rank of a link that has ended.
    ended: i64,
    /// What names the call for the links that a reply does not show.
    rest: Rests,
    precisions: HashMap<String, Precision>,
    /// The precision of a date that states none.
    precision: String,
    /// How many links each direction names (`unit_edges.PAGE_LINK_LIMIT`).
    listed: usize,
    /// The sentence of a page whose links could not be looked for (`unit_edges.PAGE_LINKS_UNCHECKED`).
    unchecked: String,
    /// How long the lookup may take (`derivation.READ_WAIT_SECONDS`).
    limit_ms: u64,
    /// The day by which a link's end is past.
    today: String,
}

/// The words of `unit_edges.rest_rules`, by what was read.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rests {
    outgoing: Rest,
    incoming: Rest,
    unit: Rest,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rest {
    /// Texts, and between them the names of the values that stand there.
    words: Vec<String>,
    /// How many links the named call returns at once.
    most: usize,
    /// What a reader with more links than that does next.
    further: String,
}

impl Rest {
    /// `unit_edges.rest_text`, or none where the reply shows every link.
    fn text(&self, page: &str, unit: &str, shown: usize, total: usize) -> Result<Option<J>, Reason> {
        if total <= shown {
            return Ok(None);
        }
        let quoted = |text: &str| repr(text).map_err(|_| Reason::LinkPage);
        let mut text = String::new();
        for word in &self.words {
            match word.as_str() {
                "{shown}" => text.push_str(&shown.to_string()),
                "{hidden}" => text.push_str(&(total - shown).to_string()),
                "{total}" => text.push_str(&total.to_string()),
                "'{page}'" => text.push_str(&quoted(page)?),
                "'{unit}'" => text.push_str(&quoted(unit)?),
                word => text.push_str(word),
            }
        }
        if total > self.most {
            text.push_str(&self.further);
        }
        Ok(Some(J::Str(text)))
    }
}

/// `commands._UNASKED_RELATIONSHIPS`: how many links a read of one unit names.
const UNIT_LISTED: usize = 10;

/// `commands.STORED_RELATIONSHIPS_UNCHECKED`: what a read of one unit says when its links could not be looked for.
const UNIT_UNCHECKED: &str = "stored links could not be checked, so this unit may have links that are not shown";

/// Whether the store keeps a unit by this name for this page (`relationships.identities_at`).
const UNIT_ROW: &str = "SELECT EXISTS(SELECT 1 FROM store_unit_ids \
     WHERE parent_path = ?1 AND anchor = ?2 AND COALESCE(parent_ref, '') = ?3)";

/// The rows of a link, whichever end it is found by. `s` is the unit that it starts from, `t` the unit that it ends on.
const COLUMNS: &str = "r.id, r.relation_type, s.id, s.parent_path, s.anchor, s.parent_ref, \
     r.target_unit_id, t.parent_path, t.anchor, t.parent_ref, r.target_page_path, r.target_page_ref";

/// One link at either indexed end of the pages (`relationships.touches`).
const TOUCHES: &str = "WITH paths AS (SELECT value AS path FROM json_each(?)) \
     SELECT 1 FROM paths AS p CROSS JOIN store_unit_ids AS u ON u.parent_path = p.path \
         CROSS JOIN store_relationships AS r ON r.source_unit_id = u.id WHERE r.retired_revision IS NULL \
     UNION ALL \
     SELECT 1 FROM paths AS p CROSS JOIN store_unit_ids AS u ON u.parent_path = p.path \
         CROSS JOIN store_relationships AS r ON r.target_unit_id = u.id WHERE r.retired_revision IS NULL \
     UNION ALL \
     SELECT 1 FROM paths AS p CROSS JOIN store_relationships AS r ON r.target_page_path = p.path \
         WHERE r.retired_revision IS NULL \
     LIMIT 1";

/// The links that start from the named units of a page (`relationships.identities_at`, `outgoing_unit_batch`).
fn outgoing_sql() -> String {
    format!(
        "SELECT {COLUMNS} FROM json_each(?) AS name \
         CROSS JOIN store_unit_ids AS s ON s.parent_path = ? AND s.anchor = name.value AND COALESCE(s.parent_ref, '') = ? \
         CROSS JOIN store_relationships AS r ON r.source_unit_id = s.id \
         LEFT JOIN store_unit_ids AS t ON t.id = r.target_unit_id \
         WHERE r.retired_revision IS NULL"
    )
}

/// The links that end on a unit of these pages, then those that end on the pages (`relationships.incoming_at`).
fn incoming_sql() -> String {
    format!(
        "WITH paths AS (SELECT value AS path FROM json_each(?1)) \
         SELECT {COLUMNS} FROM paths AS p CROSS JOIN store_unit_ids AS t ON t.parent_path = p.path \
             CROSS JOIN store_relationships AS r ON r.target_unit_id = t.id \
             CROSS JOIN store_unit_ids AS s ON s.id = r.source_unit_id \
             WHERE r.retired_revision IS NULL \
         UNION ALL \
         SELECT {} FROM paths AS p CROSS JOIN store_relationships AS r ON r.target_page_path = p.path \
             CROSS JOIN store_unit_ids AS s ON s.id = r.source_unit_id \
             WHERE r.retired_revision IS NULL",
        COLUMNS.replace("t.parent_path, t.anchor, t.parent_ref", "NULL, NULL, NULL"),
    )
}

/// The bytes and the reading of a page at an end of a link. The key of the graph's node is its page's path.
const END: &str = "SELECT p.sha256, json_extract(n.metadata, '$.structural') FROM store_pages AS p \
     LEFT JOIN graph_nodes AS n ON n.node_key = 'file:' || p.path WHERE p.path = ?";

/// How many corrections lead from a Source to the one that speaks now, at most (`source_corrections.MAX_HOPS`).
const HOPS: usize = 32;

/// Why a lookup ended before its answer.
#[derive(Debug, PartialEq, Eq)]
enum Stop {
    /// Python answers the read.
    Refuse(Reason),
    /// The links in this direction could not be read: their time is over, or a page at an end waits to be read.
    Unread,
}

impl From<Reason> for Stop {
    fn from(reason: Reason) -> Stop {
        Stop::Refuse(reason)
    }
}

/// A link as the store keeps it.
struct Edge {
    id: String,
    kind: String,
    source: String,
    path: String,
    anchor: String,
    reference: Option<String>,
    to: Option<String>,
    to_anchor: Option<String>,
    to_reference: Option<String>,
}

impl Edge {
    fn of(row: &Row) -> rusqlite::Result<Edge> {
        // The end is a unit or a page, and each keeps its own path and reference.
        let (path, reference) = if row.get::<_, Option<String>>(6)?.is_some() { (7, 9) } else { (10, 11) };
        Ok(Edge {
            id: row.get(0)?,
            kind: row.get(1)?,
            source: row.get(2)?,
            path: row.get(3)?,
            anchor: row.get(4)?,
            reference: row.get(5)?,
            to: row.get(path)?,
            to_anchor: row.get(8)?,
            to_reference: row.get(reference)?,
        })
    }
}

/// The page that a reply names as the end of a link (`unit_edges._ReadTarget`).
#[derive(Clone, Debug, PartialEq)]
struct Target {
    path: String,
    anchor: Option<String>,
    /// The replaced Source that the link itself names.
    version: Option<String>,
}

/// The links of one direction: how many, and the first of them.
#[derive(Debug, Default)]
struct Direction {
    total: usize,
    items: Vec<((i64, String, String, String), J)>,
}

/// What a page read shows of its stored links, and the other pages that it names.
pub(crate) type Shown = (Option<(String, J)>, Vec<Record>);

/// The stored links of `page`.
pub(crate) fn of(reader: &Reader, page: &Page) -> Result<Shown, Reason> {
    let limit = reader.state.stored_links.as_ref().map_or(Duration::MAX, |rules| Duration::from_millis(rules.limit_ms));
    reader.control.within(limit.min(Duration::from_secs(3600)), || within_time(reader, page))
}

fn within_time(reader: &Reader, page: &Page) -> Result<Shown, Reason> {
    let lookup = match timed(reader, Lookup::open(reader, page)) {
        Ok(None) => return Ok((None, Vec::new())),
        Ok(Some(lookup)) => Some(lookup),
        Err(Stop::Unread) => None,
        Err(Stop::Refuse(reason)) => return Err(reason),
    };
    let rules = reader.state.stored_links.as_ref().ok_or(Reason::LinkVocabulary)?;
    let unchecked = || (Some(("stored_links_unchecked".to_owned(), J::str(&rules.unchecked))), Vec::new());
    let Some(mut lookup) = lookup else { return Ok(unchecked()) };
    let mut directions = Vec::with_capacity(2);
    for outgoing in [true, false] {
        directions.push(match lookup.direction(outgoing) {
            Ok(found) => Some(found),
            Err(Stop::Unread) => None,
            Err(Stop::Refuse(reason)) => return Err(reason),
        });
    }
    let [outgoing, incoming] = <[_; 2]>::try_from(directions).expect("two directions");
    let any = |direction: &Option<Direction>| direction.as_ref().is_some_and(|found| found.total > 0);
    if !any(&outgoing) && !any(&incoming) {
        return Ok(if outgoing.is_some() && incoming.is_some() { (None, Vec::new()) } else { unchecked() });
    }
    let records = recorded(reader, lookup.named)?;
    let shown = J::obj([
        ("outcome", J::Str(outcome(&outgoing, &incoming))),
        ("outgoing", shown(outgoing, &rules.rest.outgoing, &page.path)?),
        ("incoming", shown(incoming, &rules.rest.incoming, &page.path)?),
    ]);
    Ok((Some(("stored_links".to_owned(), shown)), records))
}

/// The other pages that a reply names, each at the revision that the reply read.
fn recorded(reader: &Reader, paths: BTreeSet<String>) -> Result<Vec<Record>, Reason> {
    let mut records = Vec::new();
    for path in paths {
        let revision = reader
            .conn
            .query_row("SELECT revision FROM store_pages WHERE path = ?", [&path], |row| row.get(0))
            .map_err(reader.fail(Reason::StoreError))?;
        records.push(Record { unit: path.clone(), path, revision, fragment: String::new(), whole: false });
    }
    Ok(records)
}

/// The stored links that start from the unit that `anchor` names on the page at `path`, as a read of that unit shows
/// them (`commands._unasked_stored_relationships`, `unit_edges.relationship_page`). `asked` is the unit as the caller named it.
pub(crate) fn of_unit(reader: &Reader, path: &str, frontmatter: &Y, anchor: &str, asked: &str) -> Result<Shown, Reason> {
    // Python says of a store without the table that it could not look, which no store of this version lacks.
    if !reader.has_table("store_relationships")? {
        return Err(Reason::UnitLinks);
    }
    let limit = reader.state.stored_links.as_ref().map_or(Duration::MAX, |rules| Duration::from_millis(rules.limit_ms));
    reader.control.within(limit.min(Duration::from_secs(3600)), || {
        match unit_links(reader, path, frontmatter, anchor, asked) {
            Ok(shown) => Ok(shown),
            Err(Stop::Unread) => {
                Ok((Some(("stored_relationships_unchecked".to_owned(), J::str(UNIT_UNCHECKED))), Vec::new()))
            }
            Err(Stop::Refuse(reason)) => Err(reason),
        }
    })
}

fn unit_links(reader: &Reader, path: &str, frontmatter: &Y, anchor: &str, asked: &str) -> Result<Shown, Stop> {
    let none = || Ok((None, Vec::new()));
    // The store keys a unit by its page's stored reference.
    let reference = match read::identity(frontmatter, &reader.state.names.identity_keys)? {
        Identity::Valid(id) => Some(stored(&format!("{}{id}", reader.state.names.ref_prefix))),
        Identity::Missing => None,
    };
    let kept = reader
        .conn
        .query_row(UNIT_ROW, [path, anchor, reference.as_deref().unwrap_or("")], |row| row.get::<_, bool>(0))
        .map_err(|_| Reason::StoreError);
    if !timed(reader, kept)? {
        return none();
    }
    let silence = timed(reader, Silence::read(reader))?;
    if silence.covers(path) || read::skipped_path(path, reader.state) {
        return none();
    }
    let rules = reader.state.stored_links.as_ref().ok_or(Reason::LinkVocabulary)?;
    let mut lookup = Lookup::new(reader, rules, path, silence, BTreeSet::new())?;
    let Some(from) = lookup.end(path)? else { return none() };
    if from.reference != reference || !from.units.contains_key(anchor) {
        return none();
    }
    // Python finds the unit by its address (`resolve_fragment`), which reads these two otherwise.
    if from.shadowed.contains(anchor) || anchor.starts_with(['#', '^']) {
        return Err(Stop::Refuse(Reason::LinkPage));
    }
    let sql = format!("{} ORDER BY r.relation_type, r.id", outgoing_sql());
    let given = [listed([&anchor.to_owned()])?, path.to_owned(), reference.unwrap_or_default()];
    let mut statement = timed(reader, reader.conn.prepare_cached(&sql).map_err(|_| Reason::StoreError))?;
    let mut rows = timed(reader, statement.query(rusqlite::params_from_iter(given)).map_err(|_| Reason::StoreError))?;
    let (mut total, mut found) = (0, Vec::<(i64, Edge, Target, Vec<(String, J)>)>::new());
    // Whether the links shown are the first ones of the store's order. Only then does the last of them name a place in it.
    let mut in_store_order = true;
    loop {
        lookup.in_time()?;
        let Some(row) = timed(reader, rows.next().map_err(|_| Reason::StoreError))? else { break };
        let edge = timed(reader, Edge::of(row).map_err(|_| Reason::StoreError))?;
        let Some((target, dates)) = lookup.standing(&edge, true)? else { continue };
        total += 1;
        let rank = lookup.rank(&edge, true, &dates);
        let at = found.partition_point(|(other, ..)| *other <= rank);
        if at < UNIT_LISTED {
            in_store_order &= at == total - 1;
            found.insert(at, (rank, edge, target, dates));
            found.truncate(UNIT_LISTED);
        }
    }
    let Some((_, last, ..)) = found.last() else { return none() };
    let last = J::Arr(vec![J::str(&last.kind), J::str(&last.id)]);
    let mut shown = vec![("status", J::str("available")), ("total", J::Int(total as i64))];
    match rules.rest.unit.text(path, asked, found.len(), total)? {
        None => shown.push(("next_after", J::Null)),
        Some(rest) => {
            shown.extend(in_store_order.then_some(("next_after", last)));
            shown.push(("rest", rest));
        }
    }
    let mut items = Vec::with_capacity(found.len());
    for (_, edge, target, dates) in found {
        if target.path != path {
            lookup.named.insert(target.path.clone());
        }
        let text = |value: Option<String>| value.map_or(J::Null, J::Str);
        let mut fields = vec![
            ("id".to_owned(), J::Str(edge.id)),
            ("kind".to_owned(), J::Str(edge.kind)),
            ("target_path".to_owned(), J::Str(target.path)),
            ("target_anchor".to_owned(), text(target.anchor)),
        ];
        fields.extend(target.version.map(|version| ("linked_version".to_owned(), J::Str(version))));
        fields.extend(dates);
        items.push(J::Obj(fields));
    }
    shown.push(("items", J::Arr(items)));
    let shown = J::obj(shown);
    let records = recorded(reader, lookup.named)?;
    Ok((Some(("stored_relationships".to_owned(), shown)), records))
}

/// One sentence that says what the store keeps (`unit_edges.PageLinks.fields`).
fn outcome(outgoing: &Option<Direction>, incoming: &Option<Direction>) -> String {
    let told = |direction: &Option<Direction>, unread: &str, one: &str, more: &str| match direction {
        None => Some(format!("stored links {unread} this page could not be checked")),
        Some(Direction { total: 0, .. }) => None,
        Some(Direction { total: 1, .. }) => Some(format!("one stored link {one}")),
        Some(Direction { total, .. }) => Some(format!("{total} stored links {more}")),
    };
    let clauses = [
        told(outgoing, "from", "starts on this page", "start on this page"),
        told(incoming, "to", "from another page ends here", "end here from other pages"),
    ];
    let sentence = clauses.into_iter().flatten().collect::<Vec<_>>().join(" and ");
    let (first, rest) = sentence.split_at(1);
    format!("{}{rest}.", first.to_ascii_uppercase())
}

fn shown(direction: Option<Direction>, rest: &Rest, page: &str) -> Result<J, Reason> {
    Ok(match direction {
        None => J::obj([("status", J::str("unavailable"))]),
        Some(found) => {
            let mut fields = vec![("status", J::str("available")), ("total", J::Int(found.total as i64))];
            fields.extend(rest.text(page, "", found.items.len(), found.total)?.map(|rest| ("rest", rest)));
            fields.push(("items", J::Arr(found.items.into_iter().map(|(_, item)| item).collect())));
            J::obj(fields)
        }
    })
}

/// What a part of the lookup gave. A statement that the part's own limit ended is no fault of the store.
fn timed<T>(reader: &Reader, found: Result<T, Reason>) -> Result<T, Stop> {
    found.map_err(|reason| match reader.control.stop_reason() {
        Some(reason) => Stop::Refuse(reason),
        None if reader.control.part_over() => Stop::Unread,
        None => Stop::Refuse(reason),
    })
}

/// A page that this port does not read refuses by what was asked of it.
fn unread(reason: Reason, by: Reason) -> Reason {
    if matches!(reason, Reason::PageUnported | Reason::Replaced) { by } else { reason }
}

/// The pages whose names say that they are the companion of the file at `path` (`originals.companion_paths`).
fn companions(path: &str, reader: &Reader) -> Vec<String> {
    let state = reader.state;
    let whole = format!("{path}.md");
    if marked(path, &state.sources.protected_prefix) || !markdown(path) {
        return vec![whole];
    }
    let notes = format!("{}-notes.md", &path[..path.len() - 3]);
    if path.starts_with(&format!("{}Sources/", state.vault.managed_prefix)) { vec![notes, whole] } else { vec![notes] }
}

fn markdown(path: &str) -> bool {
    path.len() >= 3 && path.as_bytes()[path.len() - 3..].eq_ignore_ascii_case(b".md")
}

/// The kept file that a page describes (`originals.bound_path`).
fn bound(front: &Y) -> Result<Option<&str>, Reason> {
    let nested = front.get("governance_companion").and_then(|descriptor| descriptor.get("artifact_path"));
    let paths: Vec<&Y> = [front.get("evidence_file"), front.get("data_file"), nested].into_iter().flatten().collect();
    // Python takes a date for a text in one of the two places that it reads this from.
    if paths.iter().any(|path| matches!(path, Y::Time(_))) {
        return Err(Reason::LinkPage);
    }
    Ok(match paths.split_first() {
        Some((Y::Str(first), rest)) if rest.iter().all(|path| matches!(path, Y::Str(path) if path == first)) => Some(first),
        _ => None,
    })
}

/// The id of a page's reference in either scheme, spelled as Evermatter writes it (`memory_refs.canonical_id`).
fn canonical(reference: &str) -> Option<&str> {
    let id = SCHEMES.iter().find_map(|scheme| reference.strip_prefix(scheme))?.strip_prefix("memory/")?;
    read::canonical_uuid(id).then_some(id)
}

/// Whether a page is a captured Source. A type of the vault's own is in no pack.
fn source(front: &Y) -> Result<bool, Reason> {
    read::captured_source(front).map_err(|reason| unread(reason, Reason::LinkCorrection))
}

struct Lookup<'a> {
    reader: &'a Reader<'a>,
    rules: &'a Rules,
    page: &'a str,
    silence: Silence,
    /// The page, the page of its kept file, and the replaced Sources that it speaks for.
    counted: BTreeSet<String>,
    today: Day,
    stored: HashMap<String, bool>,
    ends: HashMap<String, Option<Rc<Named>>>,
    current: HashMap<String, Option<Target>>,
    /// The other pages that the reply names.
    named: BTreeSet<String>,
}

impl<'a> Lookup<'a> {
    /// What the lookup needs once a link touches the page, or none where no link does (`unit_edges._counted_paths`).
    fn open(reader: &'a Reader<'a>, page: &'a Page) -> Result<Option<Lookup<'a>>, Reason> {
        if !reader.has_table("store_relationships")? {
            return Ok(None);
        }
        let original = bound(&page.frontmatter)?;
        let beside = match original {
            Some(original) if !markdown(original) => Vec::new(),
            Some(original) => companions(original, reader),
            None => companions(&page.path, reader),
        };
        let supersedes = matches!(page.frontmatter.get("supersedes"), Some(Y::Str(text)) if !text.is_empty());
        let mut silence = None;
        let mut earlier = Vec::new();
        if supersedes && source(&page.frontmatter)? {
            let found = Silence::read(reader)?;
            if !found.is_empty() {
                earlier = corrected(reader, page)?;
            }
            silence = Some(found);
        }
        // No page outside these is counted, and most pages have no link at any of them.
        let mut near = BTreeSet::from([page.path.clone()]);
        match original {
            Some(original) => near.extend(beside.contains(&page.path).then(|| original.to_owned())),
            None => near.extend(beside.iter().cloned()),
        }
        near.extend(earlier.iter().cloned());
        if !touched(reader, &near)? {
            return Ok(None);
        }
        let served = |path: &String| read::served_path(path, reader.state);
        if !served(&page.path) || !beside.iter().all(served) {
            return Err(Reason::LinkPlace);
        }
        let silence = silence.map_or_else(|| Silence::read(reader), Ok)?;
        let mut counted = BTreeSet::from([page.path.clone()]);
        let names = original.unwrap_or(&page.path);
        for path in &beside {
            let Some(held) = reader.page(path).map_err(|reason| unread(reason, Reason::LinkPage))? else { continue };
            if bound(&held.frontmatter)? == Some(names) {
                // A second page that names the file does not speak for it.
                match original {
                    None => counted.insert(path.clone()),
                    Some(original) => *path == page.path && counted.insert(original.to_owned()),
                };
                break;
            }
        }
        counted.extend(earlier.into_iter().filter(|path| silence.covers(path)));
        if counted != near && !touched(reader, &counted)? {
            return Ok(None);
        }
        let rules = reader.state.stored_links.as_ref().ok_or(Reason::LinkVocabulary)?;
        Lookup::new(reader, rules, &page.path, silence, counted).map(Some)
    }

    fn new(
        reader: &'a Reader<'a>, rules: &'a Rules, page: &'a str, silence: Silence, counted: BTreeSet<String>,
    ) -> Result<Lookup<'a>, Reason> {
        Ok(Lookup {
            reader,
            rules,
            page,
            silence,
            counted,
            today: calendar::iso_date(&rules.today).ok_or(Reason::BadFrame)?,
            stored: HashMap::new(),
            ends: HashMap::new(),
            current: HashMap::new(),
            named: BTreeSet::new(),
        })
    }

    /// `unit_edges._page_direction`.
    fn direction(&mut self, outgoing: bool) -> Result<Direction, Stop> {
        let mut found = Direction::default();
        let (sql, given) = if !outgoing {
            (incoming_sql(), vec![listed(&self.counted)?])
        } else if self.silence.covers(self.page) {
            return Ok(found);
        } else {
            let Some(page) = self.end(self.page)? else { return Ok(found) };
            let names = page.units.keys().filter(|name| page.reference.is_none() || !page.shadowed.contains(*name));
            let reference = page.reference.clone().unwrap_or_default();
            (outgoing_sql(), vec![listed(names)?, self.page.to_owned(), reference])
        };
        let reader = self.reader;
        let mut statement = timed(reader, reader.conn.prepare_cached(&sql).map_err(|_| Reason::StoreError))?;
        let mut rows = timed(reader, statement.query(rusqlite::params_from_iter(given)).map_err(|_| Reason::StoreError))?;
        loop {
            self.in_time()?;
            let Some(row) = timed(reader, rows.next().map_err(|_| Reason::StoreError))? else { break };
            let edge = timed(reader, Edge::of(row).map_err(|_| Reason::StoreError))?;
            let Some((target, dates)) = self.standing(&edge, outgoing)? else { continue };
            found.total += 1;
            let first = if outgoing { edge.source.clone() } else { String::new() };
            let place = (self.rank(&edge, outgoing, &dates), first, edge.kind.clone(), edge.id.clone());
            let at = found.items.partition_point(|(other, _)| *other < place);
            if at < self.rules.listed {
                found.items.insert(at, (place, self.item(edge, target, dates)));
                found.items.truncate(self.rules.listed);
            }
        }
        for (_, item) in &found.items {
            for name in ["source_path", "target_path"] {
                if let Some(J::Str(path)) = item.get(name).filter(|path| **path != J::str(self.page)) {
                    self.named.insert(path.clone());
                }
            }
        }
        Ok(found)
    }

    fn in_time(&self) -> Result<(), Stop> {
        if let Some(reason) = self.reader.control.stop_reason() {
            return Err(Stop::Refuse(reason));
        }
        if self.reader.control.part_over() { Err(Stop::Unread) } else { Ok(()) }
    }

    /// The end that a reply names and the dates of the line that the link starts from, when both ends of the link stand
    /// (`unit_edges._released_relationships`, `_visible_relationships`). A page that waits to be read at either end
    /// leaves the direction without a total, so the order of these questions is the one of Python.
    fn standing(&mut self, edge: &Edge, outgoing: bool) -> Result<Option<(Target, Vec<(String, J)>)>, Stop> {
        // A link between two lines of the page counts where it starts.
        if !outgoing && (edge.path == self.page || self.silence.covers(&edge.path)) {
            return Ok(None);
        }
        let to = edge.to.as_deref().ok_or(Reason::LinkPlace)?;
        if !self.held(&edge.path)? || !self.held(to)? {
            return Ok(None);
        }
        let replaced = self.silence.covers(to);
        let target = if replaced {
            self.successor(to)?
        } else {
            Some(Target { path: to.to_owned(), anchor: edge.to_anchor.clone(), version: None })
        };
        let Some(target) = target else { return Ok(None) };
        if !outgoing && (!self.counted.contains(&target.path) || (replaced && target.path != self.page)) {
            return Ok(None);
        }
        let Some(from) = self.end(&edge.path)? else { return Ok(None) };
        let Some(rows) = unit(&from, &edge.reference, &edge.anchor) else { return Ok(None) };
        if !self.rules.relations.contains_key(&edge.kind) {
            return Ok(None);
        }
        let Some(end) = self.end(to)? else { return Ok(None) };
        let stands = match &edge.to_anchor {
            Some(anchor) => unit(&end, &edge.to_reference, anchor).is_some(),
            None => named_so(&end, &edge.to_reference),
        };
        if !stands {
            return Ok(None);
        }
        // Python finds the line by its address once more (`resolve_fragment`), which reads these two otherwise.
        if from.shadowed.contains(&edge.anchor) || edge.anchor.starts_with(['#', '^']) {
            return Err(Stop::Refuse(Reason::LinkPage));
        }
        Ok(Some((target, self.dates(rows))))
    }

    /// Whether the store holds the page at this path. A link to a page that left the store is no link of a reply.
    fn held(&mut self, path: &str) -> Result<bool, Stop> {
        if let Some(held) = self.stored.get(path) {
            return Ok(*held);
        }
        if !read::served_path(path, self.reader.state) && !read::skipped_path(path, self.reader.state) {
            return Err(Stop::Refuse(Reason::LinkPlace));
        }
        let held = timed(self.reader, self.reader.stored(path))?;
        self.stored.insert(path.to_owned(), held);
        Ok(held)
    }

    /// The units of a stored page at an end of a link (`unit_edges._current_parent`). None for a page in a folder that
    /// recall leaves out, whose units the store does not derive.
    fn end(&mut self, path: &str) -> Result<Option<Rc<Named>>, Stop> {
        if let Some(end) = self.ends.get(path) {
            return Ok(end.clone());
        }
        let end = if read::skipped_path(path, self.reader.state) { None } else { Some(Rc::new(self.units(path)?)) };
        self.ends.insert(path.to_owned(), end.clone());
        Ok(end)
    }

    fn units(&self, path: &str) -> Result<Named, Stop> {
        let reader = self.reader;
        let row: Result<(String, Option<String>), Reason> = reader
            .conn
            .prepare_cached(END)
            .and_then(|mut statement| statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))))
            .map_err(|_| Reason::StoreError);
        let (sha256, Some(summary)) = timed(reader, row)? else { return Err(Stop::Unread) };
        let named = units::named(reader, &self.rules.opens, path, &sha256, &summary);
        timed(reader, named.map_err(|reason| unread(reason, Reason::LinkPage)))?.ok_or(Stop::Unread)
    }

    /// The page that speaks now for a replaced Source, with the version that the link names, or none where nothing does
    /// (`source_corrections.resolve_current`). Python reads a chain that is not plain by a scan of all Sources.
    fn successor(&mut self, path: &str) -> Result<Option<Target>, Stop> {
        if let Some(target) = self.current.get(path) {
            return Ok(target.clone());
        }
        let found = succeeded(self.reader, path).map_err(|reason| unread(reason, Reason::LinkCorrection));
        let target = timed(self.reader, found)?;
        self.current.insert(path.to_owned(), target.clone());
        Ok(target)
    }

    /// How much a link says about relying on the page (`unit_edges.stored_link_tier`). `standing` passed its relation.
    fn rank(&self, edge: &Edge, outgoing: bool, dates: &[(String, J)]) -> i64 {
        if dates.iter().any(|(name, _)| name == "history") {
            return self.rules.ended;
        }
        self.rules.relations[&edge.kind][usize::from(!outgoing)]
    }

    fn item(&self, edge: Edge, target: Target, dates: Vec<(String, J)>) -> J {
        let text = |value: Option<String>| value.map_or(J::Null, J::Str);
        let mut fields = vec![
            ("id".to_owned(), J::Str(edge.id)),
            ("kind".to_owned(), J::Str(edge.kind)),
            ("source_path".to_owned(), J::Str(edge.path)),
            ("source_anchor".to_owned(), J::Str(edge.anchor)),
            ("target_path".to_owned(), J::Str(target.path)),
            ("target_anchor".to_owned(), text(target.anchor)),
        ];
        fields.extend(target.version.map(|version| ("linked_version".to_owned(), J::Str(version))));
        fields.extend(dates);
        J::Obj(fields)
    }

    /// What a unit says of its dates (`date_precision.record`).
    fn dates(&self, rows: &BTreeMap<String, String>) -> Vec<(String, J)> {
        let written = |name: &str| rows.get(name).map(|text| text.trim_matches(is_space));
        let mut fields = Vec::new();
        let mut ended = None;
        for row in ["as_of", "until"] {
            let precision_row = format!("{row}_precision");
            let Some(date) = written(row).and_then(units::day) else { continue };
            let precision = written(&precision_row)
                .filter(|key| self.rules.precisions.get(*key).is_some_and(|precision| precision.applies_to.contains(row)))
                .unwrap_or(&self.rules.precision);
            fields.extend([(row.to_owned(), J::str(date)), (precision_row, J::str(precision))]);
            ended = (row == "until").then_some((date, precision));
        }
        let past = ended.and_then(|(date, precision)| self.history_start(date, precision)).is_some_and(|day| day <= self.today);
        fields.extend(past.then(|| ("history".to_owned(), J::Bool(true))));
        fields
    }

    /// The first day on which the unit is history (`date_precision.history_start`).
    fn history_start(&self, until: &str, precision: &str) -> Option<Day> {
        let day = calendar::iso_date(until)?;
        let precision = self.rules.precisions.get(precision)?;
        match (precision.bound.as_str(), precision.grain.as_str()) {
            ("upper", _) => Some(day),
            (_, "year") => Day::new(day.year, 1, 1),
            (_, "month") => Day::new(day.year, day.month, 1),
            _ => Day::from_ordinal(day.ordinal() + 1),
        }
    }
}

/// Whether the page at an end is still the one that the link names.
fn named_so(end: &Named, reference: &Option<String>) -> bool {
    reference.is_none() || end.reference == *reference
}

/// The rows of the unit at an end, when its name still gives that unit.
fn unit<'a>(end: &'a Named, reference: &Option<String>, name: &str) -> Option<&'a BTreeMap<String, String>> {
    let lost = end.reference.is_some() && end.shadowed.contains(name);
    end.units.get(name).filter(|_| named_so(end, reference) && !lost)
}

fn listed<'a>(texts: impl IntoIterator<Item = &'a String>) -> Result<String, Reason> {
    serde_json::to_string(&texts.into_iter().collect::<Vec<_>>()).map_err(|_| Reason::StoreError)
}

fn touched(reader: &Reader, paths: &BTreeSet<String>) -> Result<bool, Reason> {
    reader
        .conn
        .prepare_cached(TOUCHES)
        .and_then(|mut statement| statement.query_row([listed(paths).unwrap_or_default()], |_| Ok(())).optional())
        .map(|found| found.is_some())
        .map_err(reader.fail(Reason::StoreError))
}

/// The pages that a Source corrects, nearest first (`source_coverage._corrected_paths`).
fn corrected(reader: &Reader, page: &Page) -> Result<Vec<String>, Reason> {
    let mut paths: Vec<String> = Vec::new();
    let mut next = page.frontmatter.get("supersedes").cloned();
    while let Some(Y::Str(reference)) = next.filter(|_| paths.len() < HOPS) {
        let Some(id) = canonical(&reference) else {
            // Any other text with no scheme names no page here, and Python folds the scheme's letters.
            if reference.contains(':') { return Err(Reason::LinkCorrection) } else { break }
        };
        let (owners, named) = reader.owners(id)?;
        let path = match (owners.into_iter().collect::<Vec<_>>().as_slice(), named) {
            ([path], _) => path.clone(),
            ([], false) => break,
            _ => return Err(Reason::LinkCorrection),
        };
        if path == page.path || paths.contains(&path) {
            break;
        }
        let held = reader.page(&path).map_err(|reason| unread(reason, Reason::LinkCorrection))?;
        paths.push(path);
        next = held.and_then(|held| held.frontmatter.get("supersedes").cloned());
    }
    Ok(paths)
}

fn succeeded(reader: &Reader, path: &str) -> Result<Option<Target>, Reason> {
    if !read::served_path(path, reader.state) {
        return Err(Reason::LinkCorrection);
    }
    let page = reader.page(path)?.ok_or(Reason::LinkCorrection)?;
    // A page that is no Source, or has no receipt, is the current one, so nothing speaks for it.
    let Identity::Valid(id) = read::identity(&page.frontmatter, &reader.state.names.identity_keys)? else { return Ok(None) };
    if !source(&page.frontmatter)? {
        return Ok(None);
    }
    let (now, Some(correction)) = corrections::follow(reader, page, &id)? else { return Ok(None) };
    let version = Some(correction.requested(reader.control)?.to_owned());
    Ok(Some(Target { path: now.path, anchor: None, version }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::store::Control;
    use rusqlite::Connection;
    use std::time::Instant;

    const HASH: &str = "now";

    /// A page with the named lines, as the graph keeps it.
    fn put(conn: &Connection, path: &str, names: &[&str]) {
        let lines: Vec<_> = names.iter().enumerate().map(|(at, name)| serde_json::json!({
            "key": name, "category_raw": "fact", "category_key": "fact", "anchor": name, "line": at + 1,
            "end_line": at + 1, "start_offset": at * 10, "end_offset": at * 10 + 9, "source_hash": "",
            "identity": {"signature": name, "fingerprints": ["f"]},
        })).collect();
        let summary = serde_json::json!({"structural": {
            "structure": {"format": 1, "rich": [], "compact": lines},
            "parent_source_hash": HASH, "parser_version": 17, "structural_complete": true,
        }});
        conn.execute("INSERT INTO store_pages VALUES(?1, '', ?2, 0, 1)", [path, HASH]).unwrap();
        conn.execute("INSERT INTO graph_nodes VALUES('file:' || ?1, ?2)", [path, &summary.to_string()]).unwrap();
        for name in names {
            conn.execute("INSERT INTO store_unit_ids VALUES(?1 || '#' || ?2, ?1, NULL, ?2)", [path, name]).unwrap();
        }
    }

    /// Three links from lines of Quay to Pier, and two back to Quay.
    fn store() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE store_pages(path TEXT PRIMARY KEY, body BLOB, sha256 TEXT, mtime_ns INTEGER, revision INTEGER);
             CREATE TABLE graph_nodes(node_key TEXT PRIMARY KEY, metadata TEXT);
             CREATE TABLE store_unit_ids(id TEXT PRIMARY KEY, parent_path TEXT, parent_ref TEXT, anchor TEXT);
             CREATE UNIQUE INDEX store_unit_ids_by_locator ON store_unit_ids(parent_path, anchor, COALESCE(parent_ref, ''));
             CREATE TABLE store_unit_aliases(old_ref TEXT PRIMARY KEY, unit_id TEXT);
             CREATE TABLE store_relationships(id TEXT PRIMARY KEY, source_unit_id TEXT, relation_type TEXT,
                 target_unit_id TEXT, target_page_path TEXT, target_page_ref TEXT, retired_revision INTEGER);
             CREATE INDEX store_relationships_by_source ON store_relationships(source_unit_id, relation_type, id)
                 WHERE retired_revision IS NULL;
             CREATE INDEX store_relationships_by_target_unit ON store_relationships(target_unit_id, relation_type, id)
                 WHERE retired_revision IS NULL;
             CREATE INDEX store_relationships_by_target_page ON store_relationships(target_page_path, relation_type, id)
                 WHERE retired_revision IS NULL;",
        )
        .unwrap();
        put(&conn, "Knowledge Base/Quay.md", &["one", "two"]);
        put(&conn, "Knowledge Base/Pier.md", &["lamp"]);
        for (id, source, unit, page) in [
            ("a", "Quay.md#one", Some("Pier.md#lamp"), None),
            ("b", "Quay.md#one", None, Some("Pier.md")),
            ("c", "Quay.md#two", None, Some("Pier.md")),
            ("d", "Pier.md#lamp", None, Some("Quay.md")),
            ("e", "Pier.md#lamp", Some("Quay.md#two"), None),
        ] {
            let below = |name: &str| format!("Knowledge Base/{name}");
            conn.execute(
                "INSERT INTO store_relationships VALUES(?, ?, 'supports', ?, ?, NULL, NULL)",
                (id, below(source), unit.map(below), page.map(below)),
            )
            .unwrap();
        }
        conn
    }

    fn state() -> read::State {
        let mut state = read::tests::state();
        state.vault.managed = std::env::temp_dir().to_str().unwrap().to_owned();
        let opens = serde_json::json!({
            "format": 1, "headings": {}, "scoped": [], "title_level": 1, "compact_kind": "observation"});
        let words = serde_json::json!({
            "words": ["{shown}", " of ", "{total}", ", not ", "{hidden}", ": ", "'{page}'", "."], "most": 3, "further": " On."});
        let rest = serde_json::json!({"outgoing": words, "incoming": words, "unit": words});
        state.stored_links = serde_json::from_value(serde_json::json!({
            "opens": opens, "relations": {"replaces": [0, -1], "supports": [2, 2]}, "ended": 4, "rest": rest, "precisions": {}, "precision": "day", "listed": 2,
            "unchecked": "Not checked.", "limit_ms": 1000, "today": "2026-12-28",
        }))
        .unwrap();
        state
    }

    /// The field of `path` after as many looks at the clock.
    fn field(conn: &Connection, path: &str, looks: i64) -> Result<Option<(String, J)>, Reason> {
        let (state, control) = (state(), Control::until(Instant::now() + Duration::from_secs(60)));
        let reader = Reader { conn, control: &control, state: &state };
        let page = Page::empty(path);
        control.within_looks(looks, || within_time(&reader, &page)).map(|(field, _)| field)
    }

    #[test]
    fn a_direction_whose_time_is_over_is_named_and_never_shortened() {
        let conn = store();
        let told = |looks| {
            let (name, field) = field(&conn, "Knowledge Base/Quay.md", looks).unwrap().unwrap();
            let total = |direction: &str| field.get(direction).and_then(|found| found.get("total")).cloned();
            (name, field.get("outcome").cloned(), total("outgoing"), total("incoming"))
        };
        let links = |outcome, incoming: Option<i64>| {
            ("stored_links".to_owned(), Some(J::str(outcome)), Some(J::Int(3)), incoming.map(J::Int))
        };
        // Three links and the end of the list, then two and the end.
        for looks in 0..4 {
            assert_eq!(told(looks), ("stored_links_unchecked".to_owned(), None, None, None), "{looks}");
        }
        for looks in 4..7 {
            let outcome = "3 stored links start on this page and stored links to this page could not be checked.";
            assert_eq!(told(looks), links(outcome, None), "{looks}");
        }
        let outcome = "3 stored links start on this page and 2 stored links end here from other pages.";
        assert_eq!(told(7), links(outcome, Some(2)));
    }

    #[test]
    fn the_replacing_link_comes_first_and_the_reply_names_the_way_to_the_rest() {
        let conn = store();
        let incoming = || {
            let (_, shown) = field(&conn, "Knowledge Base/Quay.md", 100).unwrap().unwrap();
            let incoming = shown.get("incoming").unwrap();
            let Some(J::Arr(items)) = incoming.get("items") else { panic!("{incoming:?}") };
            let ids: Vec<J> = items.iter().map(|item| item.get("id").unwrap().clone()).collect();
            (ids, incoming.get("rest").cloned())
        };
        let (ids, rest) = incoming();
        assert_eq!((ids, rest), (vec![J::str("d"), J::str("e")], None));
        for (id, kind) in [("x", "supports"), ("z", "replaces")] {
            conn.execute(
                "INSERT INTO store_relationships VALUES(?, 'Knowledge Base/Pier.md#lamp', ?, NULL, 'Knowledge Base/Quay.md', NULL, NULL)",
                (id, kind),
            )
            .unwrap();
        }
        let (ids, rest) = incoming();
        assert_eq!(ids, [J::str("z"), J::str("d")]);
        assert_eq!(rest, Some(J::str("2 of 4, not 2: 'Knowledge Base/Quay.md'. On.")));
    }

    #[test]
    fn a_request_that_is_over_is_refused_whole() {
        let conn = store();
        let (state, control) = (state(), Control::after(2));
        let reader = Reader { conn: &conn, control: &control, state: &state };
        let page = Page::empty("Knowledge Base/Quay.md");
        assert_eq!(of(&reader, &page).map(|(field, _)| field), Err(Reason::Deadline));
    }

    #[test]
    fn a_failed_statement_tells_whose_time_was_over() {
        let (conn, state) = (store(), state());
        let failed = |control: &Control| {
            timed(&Reader { conn: &conn, control, state: &state }, Err::<(), _>(Reason::StoreError)).unwrap_err()
        };
        assert_eq!(failed(&Control::after(0)), Stop::Refuse(Reason::Deadline));
        let control = Control::after(9);
        assert_eq!(control.within_looks(0, || failed(&control)), Stop::Unread);
        assert_eq!(failed(&control), Stop::Refuse(Reason::StoreError));
    }

    #[test]
    fn a_page_that_no_link_touches_shows_nothing() {
        let conn = store();
        put(&conn, "Knowledge Base/Bay.md", &["free"]);
        assert_eq!(field(&conn, "Knowledge Base/Bay.md", 0), Ok(None));
        // No reason to refuse arises for it either, such as the folder that it lies in.
        assert_eq!(field(&conn, "Knowledge Base/Records/Bay.md", 0), Ok(None));
        conn.execute("UPDATE store_relationships SET retired_revision = 2", []).unwrap();
        assert_eq!(field(&conn, "Knowledge Base/Quay.md", 0), Ok(None));
        conn.execute("DROP TABLE store_relationships", []).unwrap();
        assert_eq!(field(&conn, "Knowledge Base/Quay.md", 0), Ok(None));
    }

    #[test]
    fn no_query_reads_a_whole_table() {
        let conn = store();
        for (name, sql, indexes) in [
            ("touches", TOUCHES.to_owned(), vec![
                "store_unit_ids_by_locator", "store_relationships_by_source", "store_relationships_by_target_unit",
                "store_relationships_by_target_page"]),
            ("outgoing", outgoing_sql(), vec!["store_unit_ids_by_locator", "store_relationships_by_source"]),
            ("incoming", incoming_sql(), vec![
                "store_unit_ids_by_locator", "store_relationships_by_target_unit", "store_relationships_by_target_page"]),
            ("end", END.to_owned(), vec!["sqlite_autoindex_store_pages_1", "sqlite_autoindex_graph_nodes_1"]),
        ] {
            let mut statement = conn.prepare(&format!("EXPLAIN QUERY PLAN {sql}")).unwrap();
            let given = vec!["[]"; statement.parameter_count()];
            let plan: Vec<String> = statement
                .query_map(rusqlite::params_from_iter(given), |row| row.get(3))
                .unwrap()
                .collect::<Result<_, _>>()
                .unwrap();
            println!("{name}:\n  {}", plan.join("\n  "));
            for index in indexes {
                assert!(plan.iter().any(|line| line.starts_with("SEARCH ") && line.contains(index)), "{index}: {plan:?}");
            }
            // Only the list of the names or paths that the engine gives is read from end to end.
            assert!(plan.iter().filter(|line| line.starts_with("SCAN ")).all(|line| line.contains("VIRTUAL TABLE")), "{plan:?}");
            assert!(!plan.iter().any(|line| line.contains("TEMP B-TREE")), "{plan:?}");
        }
    }
}
