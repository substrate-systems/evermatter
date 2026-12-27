//! `inbound-links`: the links that other pages write to one page, by its present names and those that it has left, and
//! for an entity the pages whose prose names it (`commands.op_list_inbound_links`).

use std::collections::{BTreeMap, HashMap, HashSet};

use rusqlite::types::Value as Cell;
use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::{self, Identity, Reader};
use crate::search;
use crate::search::pages::Pages;
use crate::yaml::{self, Y};

use super::{bytes, front, identity_key, record, Admitted, Front, Given, Lookup, Noting};

/// What the port reads of the worker's constants.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// `entity_recurrence.entities_prefix`.
    entities: String,
    /// `relation_registry.NAME_MENTION_ORIGIN`.
    mention: String,
    /// Where a page's node keeps the names of an entity, as a JSON path.
    names: String,
    /// `epistemic_graph._NAME_MENTIONS_OUTCOMES`: what a list says that is not whole, by its status.
    outcomes: BTreeMap<String, String>,
    relayout: Relayout,
}

/// `relayout_record`: the file that says where a move of the whole vault put each page.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Relayout {
    path: String,
    schema: i64,
}

pub struct Asked {
    path: Option<String>,
    target: Option<String>,
    continuation: Option<String>,
    limit: usize,
}

pub fn asked(given: &Given) -> Result<Asked, Reason> {
    given.only(&["path", "target", "continuation", "limit"])?;
    // An empty text names nothing, as in Python.
    let named = |name| given.text(name).map(|text| text.filter(|text| !text.is_empty()));
    let (path, target) = (named("path")?, named("target")?);
    if path.is_none() && target.is_none() {
        return Err(Reason::ArgsUnported);
    }
    Ok(Asked { path, target, continuation: given.text("continuation")?, limit: given.limit()? })
}

/// One link, as the store keeps it.
#[derive(Clone)]
pub(super) struct Link {
    pub(super) path: String,
    seq: i64,
    line: i64,
    context: String,
    raw: String,
    key: String,
}

pub fn serve(reader: &Noting, admitted: &Admitted, asked: &Asked) -> Result<(J, Vec<Record>), Reason> {
    // Python tells of rows that wait beside the links (`commands._store_registry_lag`): such a reply is not ported.
    search::whole(reader, &admitted.search)?;
    let config = &admitted.state.links;
    let pages = admitted.search.pages(reader);
    let lookup = Lookup { reader, deadline: admitted.deadline };
    let path = asked.path.as_deref().map(|name| lookup.page(name)).transpose()?;
    let target = asked.target.as_deref().map(|name| lookup.page(name)).transpose()?;
    let target = target.or(path).ok_or(Reason::ArgsUnported)?;
    let page = page_of(&target);
    if reader.stored(&page)? {
        reader.decides(&page);
    }

    let mut records = Vec::new();
    let mut reply = vec![("target".to_owned(), J::str(&target))];
    if asked.continuation.is_none() {
        let mut inbound = Vec::new();
        for link in inbound_links(reader, config, &target)? {
            if !pages.speaks(&link.path)? {
                continue;
            }
            let shown = J::obj([
                ("path", J::str(&link.path)),
                ("line_number", J::Int(link.line)),
                ("context", J::str(link.context)),
                ("raw_target", J::str(link.raw)),
                ("origin", J::str("wikilink")),
            ]);
            records.push(record(reader, &link.path, &shown)?);
            inbound.push(shown);
        }
        let count = J::Int(inbound.len() as i64);
        reply.extend([("inbound".to_owned(), J::Arr(inbound)), ("count".to_owned(), count)]);
    }
    if let Some(entity) = entity(reader, config, &target)? {
        let after = asked.continuation.as_deref().unwrap_or_default();
        let mentions = mentions(reader, admitted, &pages, &entity, after, asked.limit, &mut records)?;
        reply.push(("derived_mentions".to_owned(), mentions));
    }
    Ok((J::Obj(reply), records))
}

/// The one page below the folder of the entities that the target names. Each page of a bare name says whether there is one.
fn entity(reader: &Noting, config: &Config, target: &str) -> Result<Option<String>, Reason> {
    let prefix = reader.state.vault.managed_prefix.as_str();
    let short = config.entities.strip_prefix(prefix).unwrap_or(&config.entities);
    let target = if target.starts_with(short) { format!("{prefix}{target}") } else { target.to_owned() };
    let named = if target.starts_with(&config.entities) {
        // `commands._link_target_pages`.
        let whole = target.to_ascii_lowercase().ends_with(".md");
        let spellings = if whole { vec![target] } else { vec![target.clone(), format!("{target}.md")] };
        let mut found = Vec::new();
        for spelling in spellings {
            if bytes(reader, &spelling)?.is_some() {
                found.push(spelling);
                break;
            }
        }
        found
    } else if !target.contains('/') {
        paths_of(reader, "SELECT path FROM inbound_sources WHERE stem = ?", target.strip_suffix(".md").unwrap_or(&target))?
    } else {
        Vec::new()
    };
    for page in &named {
        reader.decides(page);
    }
    Ok(match <[String; 1]>::try_from(named) {
        Ok([page]) if page.starts_with(&config.entities) => Some(page),
        _ => None,
    })
}

fn paths_of(reader: &Reader, sql: &str, key: &str) -> Result<Vec<String>, Reason> {
    let lost = reader.fail(Reason::LinksBehind);
    let mut rows = reader.conn.prepare_cached(sql).map_err(&lost)?;
    let paths = rows.query_map([key], |row| row.get(0)).and_then(Iterator::collect);
    paths.map_err(&lost)
}

/// `vault.find_inbound_wikilinks`: the links to the target, then those to each path that it has left.
pub(super) fn inbound_links(reader: &Noting, config: &Config, target: &str) -> Result<Vec<Link>, Reason> {
    let mut lookups = vec![links_to(reader, target)?];
    for prior in priors(reader, config, target)? {
        lookups.push(links_to(reader, &prior)?);
    }
    Ok(merged(lookups))
}

/// `vault._merge_inbound`: a link counts as often as the one lookup that lists it most.
fn merged(lookups: Vec<Vec<Link>>) -> Vec<Link> {
    let mut emitted: HashMap<(String, i64, String), usize> = HashMap::new();
    let mut merged = Vec::new();
    for links in lookups {
        let mut listed: HashMap<(String, i64, String), usize> = HashMap::new();
        for link in links {
            let key = (link.path.clone(), link.line, link.raw.clone());
            let count = listed.entry(key.clone()).or_default();
            *count += 1;
            if *count > emitted.get(&key).copied().unwrap_or(0) {
                emitted.insert(key, *count);
                merged.push(link);
            }
        }
    }
    merged
}

/// `vault.store_inbound_wikilinks` for one target, over rows that are whole.
fn links_to(reader: &Noting, target: &str) -> Result<Vec<Link>, Reason> {
    let prefix = reader.state.vault.managed_prefix.as_str();
    let page = target.replace('\\', "/");
    let page = page.strip_suffix(".md").unwrap_or(&page);
    let full = if page.starts_with(prefix) { page.to_owned() } else { format!("{prefix}{page}") };
    let stripped = full.strip_prefix(prefix).unwrap_or(&full);
    let basename = page.rsplit('/').next().unwrap_or(page);

    let mut rows: Vec<Link> = Vec::new();
    for key in [full.as_str(), stripped, basename].into_iter().collect::<HashSet<_>>() {
        let lost = reader.fail(Reason::LinksBehind);
        let mut statement = reader
            .conn
            .prepare_cached(
                "SELECT source_path, seq, line, context, raw_target, bucket_key FROM inbound_links WHERE bucket_key = ?",
            )
            .map_err(&lost)?;
        let held = statement.query_map([key], |row| {
            Ok(Link {
                path: row.get(0)?,
                seq: row.get(1)?,
                line: row.get(2)?,
                context: row.get(3)?,
                raw: row.get(4)?,
                key: row.get(5)?,
            })
        });
        rows.extend(held.and_then(Iterator::collect::<Result<Vec<_>, _>>).map_err(&lost)?);
    }
    rows.sort_by(|one, next| (&one.path, one.seq).cmp(&(&next.path, next.seq)));

    let spelled = |link: &Link| link.key == full || link.key == stripped;
    let own = |link: &Link| {
        let path = link.path.strip_suffix(".md").unwrap_or(&link.path);
        path == full || path == stripped
    };
    // A bare name means the page only while no other page has it.
    let named = paths_of(reader, "SELECT path FROM inbound_sources WHERE stem = ?", basename)?;
    let unique = named.len() == 1;
    if rows.iter().any(|link| !spelled(link) && !own(link)) {
        // Two pages are enough to say that the name is not one page's.
        named.iter().take(2).for_each(|path| reader.decides(path));
    }
    let mut found: Vec<Link> = rows.iter().filter(|link| (unique || spelled(link)) && !own(link)).cloned().collect();
    if !target.ends_with(".md") && basename != full && basename != stripped {
        // A name with its extension names a file, which no page shares.
        let seen: HashSet<(String, i64)> = found.iter().map(|link| (link.path.clone(), link.line)).collect();
        let named = |link: &&Link| {
            let raw = link.raw.split('#').next().unwrap_or_default().trim_end_matches(crate::fold::is_space);
            link.key == basename && raw == basename && !own(link) && !seen.contains(&(link.path.clone(), link.line))
        };
        found.extend(rows.iter().filter(named).cloned());
    }
    Ok(found)
}

/// The page that a target means, which can leave out the extension.
fn page_of(target: &str) -> String {
    if target.to_lowercase().ends_with(".md") { target.to_owned() } else { format!("{target}.md") }
}

/// `vault.lineage_link_targets`: the paths that the page has left, by its own header and by the record of a move of the
/// whole vault, without one where a page with an identity stands now.
fn priors(reader: &Noting, config: &Config, target: &str) -> Result<Vec<String>, Reason> {
    let page = page_of(target);
    let Some(raw) = bytes(reader, &page)? else { return Ok(Vec::new()) };
    let moves = Moves::read(reader, &config.relayout)?;
    let text = String::from_utf8(raw).unwrap_or_default();
    // `page_lineage.may_hold_lineage`: such a page has left no path of its own, whatever its header says.
    if moves.is_empty() && !["moved_from", "reclassified_from", "\\"].iter().any(|mark| text.contains(mark)) {
        return Ok(Vec::new());
    }
    let header = match front(&text.replace("\r\n", "\n").replace('\r', "\n"), reader.control)? {
        Front::None => Y::Map(Vec::new()),
        Front::Held(header) => header,
        Front::Unread => return Err(Reason::PageUnported),
    };
    let own = lineage(&header, &page)?;
    let mut claimed = own.clone();
    let id = match read::identity(&header, &reader.state.names.identity_keys)? {
        Identity::Valid(id) => Some(id),
        Identity::Missing => None,
    };
    for old in moves.claims(id.as_deref(), std::iter::once(&page).chain(&own)) {
        if *old != page && !claimed.contains(old) {
            claimed.push(old.clone());
        }
    }
    let mut kept = Vec::new();
    for prior in claimed {
        if stands(reader, &prior)? {
            reader.decides(&prior);
        } else {
            kept.push(prior);
        }
    }
    Ok(kept)
}

/// Whether a page with an identity is at `path`, which then owns the links to it.
fn stands(reader: &Reader, path: &str) -> Result<bool, Reason> {
    if path.split('/').any(|part| matches!(part, "" | "." | "..")) || path.contains('\0') {
        return Err(Reason::PageUnported);
    }
    let Some(raw) = bytes(reader, path)? else { return Ok(false) };
    let text = String::from_utf8(raw).map_err(|_| Reason::PageUnported)?;
    if text.contains('\r') {
        return Err(Reason::PageUnported);
    }
    match front(&text, reader.control)? {
        Front::None => Ok(false),
        Front::Unread => Err(Reason::PageUnported),
        Front::Held(header) => {
            Ok(matches!(read::identity(&header, &reader.state.names.identity_keys)?, Identity::Valid(_)))
        }
    }
}

/// `page_lineage._clean`: a path without the slashes before it.
fn clean(path: &str) -> Option<String> {
    let path = path.replace('\\', "/");
    let path = read::py_strip(&path).trim_start_matches('/');
    (!path.is_empty()).then(|| path.to_owned())
}

/// `page_lineage.prior_paths`: oldest first, each once.
fn lineage(header: &Y, page: &str) -> Result<Vec<String>, Reason> {
    let mut entries: Vec<Y> = match header.get("reclassified_from") {
        Some(Y::Str(path)) => vec![Y::Str(path.clone())],
        Some(Y::Seq(entries)) => entries.clone(),
        _ => Vec::new(),
    };
    if let Some(Y::Seq(moved)) = header.get("moved_from") {
        entries.extend(moved.iter().cloned());
    }
    let mut priors = Vec::new();
    for entry in entries {
        // The original of a capture moves with its note. Which one the note binds is not ported.
        if !matches!(entry.get("original_path"), None | Some(Y::Null)) {
            return Err(Reason::PageUnported);
        }
        let path = match (&entry, entry.get("path")) {
            (Y::Str(path), _) | (_, Some(Y::Str(path))) => clean(path),
            _ => None,
        };
        if let Some(path) = path.filter(|path| path != page && !priors.contains(path)) {
            priors.push(path);
        }
    }
    Ok(priors)
}

/// The rows of the relayout record that still claim (`relayout_record.Relayouts`).
#[derive(Default)]
struct Moves {
    by_id: HashMap<String, Vec<String>>,
    by_path: HashMap<String, Vec<String>>,
}

impl Moves {
    fn is_empty(&self) -> bool {
        self.by_id.is_empty() && self.by_path.is_empty()
    }

    fn read(reader: &Reader, record: &Relayout) -> Result<Moves, Reason> {
        // A record that is only a file is Python's to judge.
        let Some(raw) = bytes(reader, &record.path)? else { return Ok(Moves::default()) };
        let text = String::from_utf8(raw).map_err(|_| Reason::PageUnported)?;
        let live = || !reader.control.late();
        let held = yaml::parse_while(&text, &live).map_err(|error| {
            if error == yaml::STOPPED { Reason::Deadline } else { Reason::PageUnported }
        })?;
        Moves::of(&held, record.schema)
    }

    fn of(held: &Y, schema: i64) -> Result<Moves, Reason> {
        let mut moves = Moves::default();
        // Python takes `1.0` and `true` for 1.
        if matches!(held.get("schema_version"), Some(Y::Float(_) | Y::Bool(_))) {
            return Err(Reason::PageUnported);
        }
        let (Some(Y::Int(version)), Some(Y::Map(relayouts))) = (held.get("schema_version"), held.get("relayouts")) else {
            return Ok(moves);
        };
        if *version != schema {
            return Ok(moves);
        }
        for (_, relayout) in relayouts {
            let (Some(Y::Seq(rows)), false) = (relayout.get("rows"), relayout.get("reverted") == Some(&Y::Bool(true))) else {
                continue;
            };
            for row in rows {
                let path = |key| match row.get(key) {
                    Some(Y::Str(path)) => clean(path),
                    _ => None,
                };
                let (Some(old), Some(new)) = (path("old_path"), path("new_path")) else { continue };
                if old == new {
                    continue;
                }
                let claims = match row.get("exomem_id") {
                    None | Some(Y::Null) => moves.by_path.entry(new).or_default(),
                    Some(Y::Str(id)) if read::canonical_uuid(id) => moves.by_id.entry(id.clone()).or_default(),
                    Some(_) => return Err(Reason::PageUnported),
                };
                if !claims.contains(&old) {
                    claims.push(old);
                }
            }
        }
        Ok(moves)
    }

    /// The old paths of the page with this id, then of a page at one of these paths.
    fn claims<'a>(&'a self, id: Option<&str>, held: impl Iterator<Item = &'a String>) -> Vec<&'a String> {
        let by_path = held.filter_map(|path| self.by_path.get(path));
        id.and_then(|id| self.by_id.get(id)).into_iter().chain(by_path).flatten().collect()
    }
}

/// `EpistemicGraphIndex.inbound_name_mentions`: a page of the notes whose prose names the entity.
fn mentions(
    reader: &Noting,
    admitted: &Admitted,
    pages: &Pages,
    entity: &str,
    after: &str,
    limit: usize,
    records: &mut Vec<Record>,
) -> Result<J, Reason> {
    let config = &admitted.state.links;
    if !admitted.search.graph.enabled {
        return Err(Reason::GraphBehind);
    }
    let node = format!("file:{entity}");
    let (mut status, mut found) = ("available", Vec::new());
    if pages.recalled(entity)? {
        status = walks(reader, config, entity, &node)?.unwrap_or(status);
        let size = limit + 1;
        let mut seek = after.to_owned();
        while found.len() < size {
            let lost = reader.fail(Reason::GraphBehind);
            let mut statement = reader
                .conn
                .prepare_cached(
                    "SELECT source_path, json_extract(metadata, '$.line') FROM graph_edges \
                     WHERE dst_page_key = ? AND origin = ? AND source_path > ? ORDER BY source_path LIMIT ?",
                )
                .map_err(&lost)?;
            let rows: Vec<(String, Cell)> = statement
                .query_map((&node, &config.mention, &seek, size as i64), |row| Ok((row.get(0)?, row.get(1)?)))
                .and_then(Iterator::collect)
                .map_err(&lost)?;
            // One page has one such edge. Of two, SQLite would give either first.
            if rows.windows(2).any(|pair| pair[0].0 == pair[1].0) {
                return Err(Reason::PageUnported);
            }
            let whole = rows.len() < size;
            if let Some((last, _)) = rows.last() {
                seek.clone_from(last);
            }
            for (path, line) in rows {
                if found.len() < size && pages.recalled(&path)? {
                    let line = match line {
                        Cell::Null => J::Null,
                        Cell::Integer(line) => J::Int(line),
                        _ => return Err(Reason::PageUnported),
                    };
                    // The one past the limit says that there are more.
                    reader.decides(&path);
                    found.push((path, line));
                }
            }
            if whole {
                break;
            }
        }
    }
    let more = found.len() > limit;
    found.truncate(limit);
    let next = more.then(|| found.last().map(|(path, _)| path.clone())).flatten();
    let mut listed = Vec::new();
    for (path, line) in found {
        let shown = J::obj([("path", J::str(&path)), ("body_line", line), ("origin", J::str(&config.mention))]);
        records.push(record(reader, &path, &shown)?);
        listed.push(shown);
    }
    let mut page = vec![("status".to_owned(), J::str(status)), ("mentions".to_owned(), J::Arr(listed))];
    page.extend(config.outcomes.get(status).map(|outcome| ("outcome".to_owned(), J::str(outcome))));
    page.extend(next.map(|next| ("continuation".to_owned(), J::Str(next))));
    Ok(J::Obj(page))
}

/// What the walks that still look for the entity's names say of the list (`_entity_name_walks`), or none without one.
fn walks(reader: &Reader, config: &Config, entity: &str, node: &str) -> Result<Option<&'static str>, Reason> {
    let lost = reader.fail(Reason::GraphBehind);
    if !reader.has_table("graph_name_mention_pass")? {
        return Ok(None);
    }
    let names: Option<String> = reader
        .conn
        .prepare_cached("SELECT json_extract(metadata, ?) FROM graph_nodes WHERE node_key = ?")
        .and_then(|mut statement| statement.query_row([&config.names, node], |row| row.get(0)).optional())
        .map(Option::flatten)
        .map_err(&lost)?;
    let names: Vec<String> = match names {
        None => Vec::new(),
        Some(names) => serde_json::from_str(&names).map_err(|_| Reason::PageUnported)?,
    };
    let keys = names.iter().map(|name| identity_key(name)).collect::<Result<Vec<_>, _>>()?;
    let keys = serde_json::to_string(&keys).map_err(|_| Reason::StoreError)?;
    let attempts: Option<i64> = reader
        .conn
        .query_row(
            "SELECT max(attempts) FROM graph_name_mention_pass WHERE name_key IN \
             (SELECT name_key FROM graph_name_mention_pass_entities WHERE path = ?1) \
             OR (name_key <> '' AND name_key IN (SELECT value FROM json_each(?2)))",
            [entity, &keys],
            |row| row.get(0),
        )
        .map_err(&lost)?;
    Ok(attempts.map(|attempts| if attempts > 0 { "incomplete" } else { "pending" }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn link(line: i64, raw: &str) -> Link {
        Link { path: "a.md".into(), seq: line, line, context: String::new(), raw: raw.into(), key: raw.into() }
    }

    /// Catches a merge that drops the second link of a line, or that repeats what the old path's lookup finds too.
    #[test]
    fn a_link_counts_as_often_as_one_lookup_lists_it() {
        let lines = |lookups| merged(lookups).iter().map(|link| (link.line, link.raw.clone())).collect::<Vec<_>>();
        let twice = || vec![link(1, "x"), link(1, "x"), link(2, "x")];
        assert_eq!(lines(vec![twice()]).len(), 3);
        assert_eq!(lines(vec![twice(), vec![link(1, "x"), link(3, "y")]]).len(), 4);
        assert_eq!(lines(vec![vec![link(1, "x")], twice()]).len(), 3);
    }

    /// Catches a claim of a move that was taken back, and one of a row without an identity that is lost.
    #[test]
    fn a_reverted_move_claims_nothing() {
        let id = "aaaaaaaa-0000-4000-8000-000000000001";
        let rows = |reverted: bool| format!(
            "schema_version: 1\nrelayouts:\n  one:\n    reverted: {reverted}\n    rows:\n    - exomem_id: {id}\n      \
             old_path: Old/a.md\n      new_path: New/a.md\n    - exomem_id: null\n      old_path: Old/b.md\n      new_path: New/b.md\n");
        let read = |text: &str| Moves::of(&yaml::parse(text).unwrap(), 1).unwrap();
        let (new, moves) = ("New/b.md".to_owned(), read(&rows(false)));
        assert_eq!(moves.claims(Some(id), std::iter::once(&new)), ["Old/a.md", "Old/b.md"]);
        assert!(read(&rows(true)).is_empty());
    }
}
