//! The claims of a page that others were merged into: the rows of `prior_paths` by which it answers for the names and
//! the ids of those pages (`memory_refs.merge_claim_rows`). Each row's `prior_stem` starts with a slash, which no file
//! stem holds, and lists the paths at which the merged pages stood, one on each line.

use rusqlite::Connection;

/// What a claim is keyed by, before the id or the name.
pub(crate) const MEMORY: &str = "memory:";
pub(crate) const STEM: &str = "stem:";
pub(crate) const TITLE: &str = "title:";
pub(crate) const BASE: &str = "base:";
/// The rows that a page's own former paths gave, and no claim.
pub(crate) const PATH_ROWS: &str = "substr(prior_stem, 1, 1) <> '/'";

/// A page that claims a name or an id, and the paths of the merged pages that gave the claim.
pub(crate) struct Claim {
    pub page: String,
    pub paths: Vec<String>,
}

/// Whether the store has the table of claims. One that an older build set up has none, and Python then finds no claim.
fn kept(conn: &Connection) -> rusqlite::Result<bool> {
    conn.prepare_cached("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'prior_paths'")?.exists([])
}

/// Whether another page was merged into the one at `path`. A fact's name can then mean another fact there than on the
/// merged page (`memory_refs.fact_through_merge`), which Python decides.
pub(crate) fn keeps(conn: &Connection, path: &str) -> rusqlite::Result<bool> {
    Ok(kept(conn)?
        && conn.prepare_cached("SELECT 1 FROM prior_paths WHERE path = ? AND substr(prior_stem, 1, 1) = '/'")?.exists([path])?)
}

/// The pages that claim `name` on one of the axes above (`prior_claims.PriorClaims.merged_named`).
pub(crate) fn claims(conn: &Connection, axis: &str, name: &str) -> rusqlite::Result<Vec<Claim>> {
    if !kept(conn)? {
        return Ok(Vec::new());
    }
    let mut statement = conn.prepare_cached(
        "SELECT path, prior_stem FROM prior_paths WHERE prior_path = ? AND substr(prior_stem, 1, 1) = '/' ORDER BY path",
    )?;
    let rows = statement.query_map([format!("{axis}{name}")], |row| {
        let listed: String = row.get(1)?;
        let paths = listed.split('\n').map(|line| line.trim_start_matches('/').to_owned()).collect();
        Ok(Claim { page: row.get(0)?, paths })
    })?;
    rows.collect()
}

/// The id of each page that was merged into the page with `id` and that leads there: no live page holds it, and no
/// other page claims it (`page_citations._match_keys`).
pub(crate) fn ids(conn: &Connection, id: &str) -> rusqlite::Result<Vec<String>> {
    if !kept(conn)? {
        return Ok(Vec::new());
    }
    let mut statement = conn.prepare_cached(
        "SELECT substr(p.prior_path, 8) FROM identities k JOIN prior_paths p ON p.path = k.path \
         WHERE k.status = 'valid' AND k.exomem_id = ? AND p.prior_path GLOB 'memory:*' AND substr(p.prior_stem, 1, 1) = '/' \
         AND NOT EXISTS (SELECT 1 FROM identities o WHERE o.status = 'valid' AND o.exomem_id = substr(p.prior_path, 8)) \
         AND NOT EXISTS (SELECT 1 FROM prior_paths q WHERE q.prior_path = p.prior_path AND q.path <> p.path) \
         ORDER BY p.prior_path",
    )?;
    let rows = statement.query_map([id], |row| row.get(0))?;
    rows.collect()
}

/// The one page into which the page that held `id` was merged. None when no page or more than one claims it.
pub(crate) fn owner(conn: &Connection, id: &str) -> rusqlite::Result<Option<String>> {
    let mut found = claims(conn, MEMORY, id)?;
    Ok(found.pop().filter(|_| found.is_empty()).map(|claim| claim.page))
}
