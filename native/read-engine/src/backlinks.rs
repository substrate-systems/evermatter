//! What links to a page and what the page links (`link_summary.link_summary`), for a page read with `options.links`.
//!
//! The store holds each link of a page under the name that the link writes, so the read follows the links to one page and
//! never the vault. The engine reads a page only where no policy exists and no folder is hidden, so every page counts.

use std::collections::{BTreeMap, HashSet};

use rusqlite::OptionalExtension;

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::{py_strip, Reader};
use crate::shown;
use crate::silence::Silence;

/// The links to the page at `path`, below `prefix`, and the targets that `body` links, with the pages that the links to
/// it stand in.
pub(crate) fn summary(
    reader: &Reader, path: &str, prefix: &str, body: &str, silence: &Silence,
) -> Result<(J, Vec<Record>), Reason> {
    reader.links_settled()?;
    let full = path.strip_suffix(".md").unwrap_or(path);
    let below = full.strip_prefix(prefix).ok_or(Reason::PageUnported)?;
    let name = full.rsplit('/').next().unwrap_or(full);
    let mut inbound = Vec::new();
    let mut sources = BTreeMap::new();
    for link in links_to(reader, [full, below, if only_one(reader, name)? { name } else { full }])? {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        // A page's links to itself lead nowhere else, and a Source that a correction replaced links nothing.
        let source = link.source.strip_suffix(".md").unwrap_or(&link.source);
        if source == full || source == below || silence.covers(&link.source) {
            continue;
        }
        inbound.push(J::obj([
            ("path", J::str(&link.source)),
            ("line_number", J::Int(link.line)),
            ("context", J::Str(link.context)),
            ("raw_target", J::Str(link.target)),
        ]));
        sources.insert(link.source, link.revision);
    }
    let records = sources
        .into_iter()
        .map(|(path, revision)| Record { unit: path.clone(), path, revision, fragment: String::new(), whole: false })
        .collect();
    let mut named = HashSet::new();
    let mut outbound = Vec::new();
    for (start, end) in shown::links_of(body)? {
        // `link_summary.outbound_link_targets`.
        let target = body[start + 2..end - 2].split(['|', '#']).next().map(py_strip).unwrap_or_default();
        if !target.is_empty() && named.insert(target) {
            outbound.push(J::str(target));
        }
    }
    Ok((J::obj([("inbound", J::Arr(inbound)), ("outbound", J::Arr(outbound))]), records))
}

/// One link, as the page that holds it writes it.
struct Link {
    source: String,
    line: i64,
    context: String,
    target: String,
    /// The revision of the page that holds the link: 0 for a file that is no page of the store.
    revision: i64,
}

/// The links under any of `names`, by page and then as each page holds them (`vault._select_inbound_wikilinks`).
fn links_to(reader: &Reader, names: [&str; 3]) -> Result<Vec<Link>, Reason> {
    let mut rows = reader
        .conn
        .prepare_cached(
            "SELECT link.source_path, link.line, link.context, link.raw_target, coalesce(page.revision, 0) \
             FROM inbound_links AS link LEFT JOIN store_pages AS page ON page.path = link.source_path \
             WHERE link.bucket_key IN (?, ?, ?) ORDER BY link.source_path, link.seq",
        )
        .map_err(reader.fail(Reason::StoreError))?;
    let link = |row: &rusqlite::Row| {
        Ok(Link {
            source: row.get(0)?,
            line: row.get(1)?,
            context: row.get(2)?,
            target: row.get(3)?,
            revision: row.get(4)?,
        })
    };
    let links = rows.query_map(names, link).and_then(Iterator::collect);
    links.map_err(reader.fail(Reason::StoreError))
}

/// Whether one page alone has this file name, so that a link by the name alone leads to it.
fn only_one(reader: &Reader, name: &str) -> Result<bool, Reason> {
    reader
        .conn
        .prepare_cached("SELECT count(*) = 1 FROM (SELECT 1 FROM inbound_sources WHERE stem = ? LIMIT 2)")
        .and_then(|mut statement| statement.query_row([name], |row| row.get(0)))
        .map_err(reader.fail(Reason::StoreError))
}

impl Reader<'_> {
    /// Every page's links are in the store's rows. Python reads the links of a waiting page from its text, and says that
    /// it does not know them where a store that an older build set up lacks some (`read.require_link_rows`).
    fn links_settled(&self) -> Result<(), Reason> {
        let store = &self.state.store;
        let owners: Option<String> = self
            .conn
            .query_row("SELECT value FROM store_meta WHERE key = ?", [&store.owner_schema_key], |row| row.get(0))
            .optional()
            .map_err(self.fail(Reason::StoreError))?;
        if owners.and_then(|owners| owners.parse::<i64>().ok()).is_none_or(|owners| owners < store.link_rows) {
            return Err(Reason::DerivationBehind);
        }
        let waiting: bool = self
            .conn
            .query_row("SELECT EXISTS(SELECT 1 FROM store_derivation_queue WHERE operation = 'derive')", [], |row| {
                row.get(0)
            })
            .map_err(self.fail(Reason::StoreError))?;
        if waiting { Err(Reason::DerivationBehind) } else { Ok(()) }
    }
}
