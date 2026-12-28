//! What links to a page and what the page links (`link_summary.link_summary`), for a page read with `options.links`.
//!
//! The store holds each link of a page under the name that the link writes, so the read follows the links to one page and
//! never the vault. The engine reads a page only where no policy exists and no folder is hidden, so every page counts.

use std::collections::{BTreeSet, HashSet};

use rusqlite::{OptionalExtension, Row};

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::Reader;
use crate::shown;
use crate::silence::Silence;

/// The links to the page at `path`, below `prefix`, and the targets that `body` links, with the pages that the links to
/// it stand in. The door decides each of those, so there are at most `linking_pages` of them.
pub(crate) fn summary(
    reader: &Reader, path: &str, prefix: &str, body: &str, silence: &Silence,
) -> Result<(J, Vec<Record>), Reason> {
    reader.links_settled()?;
    let full = path.strip_suffix(".md").unwrap_or(path);
    let below = full.strip_prefix(prefix).ok_or(Reason::PageUnported)?;
    let name = full.rsplit('/').next().unwrap_or(full);
    let names = [full, below, if only_one(reader, name)? { name } else { full }];
    let failed = reader.fail(Reason::StoreError);
    let mut inbound = Vec::new();
    let mut sources = BTreeSet::new();
    // By page and then as each page holds them (`vault._select_inbound_wikilinks`).
    let mut rows = reader
        .conn
        .prepare_cached(
            "SELECT source_path, line, context, raw_target FROM inbound_links WHERE bucket_key IN (?, ?, ?) \
             ORDER BY source_path, seq",
        )
        .map_err(&failed)?;
    for link in rows.query_map(names, Link::read).map_err(&failed)? {
        let link = link.map_err(&failed)?;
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
        sources.insert(link.source);
        if sources.len() > reader.state.store.linking_pages {
            return Err(Reason::LinkingPages);
        }
    }
    // The rows of the links do not say which revision of a page they are of, and the door decides a page by its path.
    let record = |path: String| Record { unit: path.clone(), path, revision: 0, fragment: String::new(), whole: false };
    let records = sources.into_iter().map(record).collect();
    // `link_summary.outbound_link_targets`.
    let mut named = HashSet::new();
    let mut outbound = shown::targets(body)?;
    outbound.retain(|target| !target.is_empty() && named.insert(target.clone()));
    let outbound = outbound.into_iter().map(J::Str).collect();
    Ok((J::obj([("inbound", J::Arr(inbound)), ("outbound", J::Arr(outbound))]), records))
}

/// One link, as the page that holds it writes it.
struct Link {
    source: String,
    line: i64,
    context: String,
    target: String,
}

impl Link {
    fn read(row: &Row) -> rusqlite::Result<Link> {
        Ok(Link { source: row.get(0)?, line: row.get(1)?, context: row.get(2)?, target: row.get(3)? })
    }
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
        // None: no page waits. One whose derivation has failed can wait until somebody saves it again.
        let failed: Option<bool> = self
            .conn
            .query_row(
                "SELECT max(failed_code IS NOT NULL) FROM store_derivation_queue WHERE operation = 'derive'",
                [],
                |row| row.get(0),
            )
            .map_err(self.fail(Reason::StoreError))?;
        match failed {
            None => Ok(()),
            Some(false) => Err(Reason::DerivationBehind),
            Some(true) => Err(Reason::DerivationFailed),
        }
    }
}
