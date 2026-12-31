//! A search without words: the newest pages that pass the filters, each with the start of its text. A page of a Source
//! stands in the list as that Source (`find._find_managed_browse`).

use rusqlite::{params_from_iter, Row};

use crate::protocol::Reason;
use crate::read::Reader;

use super::pages::Pages;
use super::query::Query;

/// One page of the list, and which of its pages show what is in it.
pub struct Listed {
    pub path: String,
    /// The newest of its pages, itself included, lends the hit its text.
    pub newest: String,
    /// The newest one that has a file is the picture that the hit shows.
    pub frame: Option<String>,
}

/// `INDEXED BY` in the two reads of a page's own pages: without statistics SQLite takes the index by day for them, which
/// spares it a sort and reads the whole vault.
const OF_PARENT: &str = "INDEXED BY pages_emitted_parent";

/// The first pages, at most as many as the reply shows, read from the index of the pages by day. The statement stops
/// there, so a list costs what it shows and not what the vault holds. A page without a day comes after every other.
pub fn newest(reader: &Reader, pages: &Pages, query: &Query) -> Result<Vec<Listed>, Reason> {
    let scope = query.scope();
    let (wanted, values) = query.filters.wanted()?;
    let sql = format!(
        "SELECT p.path, p.updated, p.{scope} = 1, \
         EXISTS(SELECT 1 FROM pages c {OF_PARENT} WHERE c.emitted_parent_path = p.path AND c.{scope} = 1), \
         (SELECT s.path FROM pages s WHERE s.path = p.emitted_parent_path AND s.eligibility_view_json IS NOT NULL) \
         FROM pages p WHERE p.in_vault = 1 AND p.eligibility_view_json IS NOT NULL{wanted} \
         ORDER BY p.updated DESC, p.path DESC"
    );
    type Found = (String, String, bool, bool, Option<String>);
    let found = |row: &Row| -> rusqlite::Result<Found> {
        Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?))
    };
    let mut statement = reader.conn.prepare(&sql).map_err(reader.fail(Reason::StoreError))?;
    let mut rows = statement.query_map(params_from_iter(values), found).map_err(reader.fail(Reason::StoreError))?;
    let mut listed = Vec::new();
    while listed.len() < query.shown {
        let Some(row) = rows.next() else { break };
        let (path, updated, own, holds, source) = row.map_err(reader.fail(Reason::StoreError))?;
        let recalled = pages.recalled_in(&path, true)?;
        if let Some(source) = source.filter(|_| recalled || holds) {
            // Python asks the vault's own rules about a Source that this search cannot reach, and one that is a page of
            // another Source itself is rare.
            if holds || !pages.recalled(&source)? {
                return Err(Reason::PageUnported);
            }
            continue;
        }
        let members = if holds { members(reader, pages, &path, scope)? } else { Vec::new() };
        if !members.is_empty() && !(recalled && own) {
            return Err(Reason::PageUnported);
        }
        let own = own && pages.admissible(&path)?;
        let newest = match members.first() {
            Some((day, member)) if !own || (day, member) > (&updated, &path) => member.clone(),
            _ if own => path.clone(),
            _ => continue,
        };
        let mut frame = None;
        for (_, member) in members {
            if pages.page(&member)?.media_file.as_ref().is_some_and(|file| !file.is_empty()) {
                frame = Some(member);
                break;
            }
        }
        listed.push(Listed { path, newest, frame });
    }
    Ok(listed)
}

fn members_of(scope: &str) -> String {
    format!(
        "SELECT updated, path FROM pages {OF_PARENT} WHERE emitted_parent_path = ? AND {scope} = 1 AND in_vault = 1 \
         AND eligibility_view_json IS NOT NULL ORDER BY updated DESC, path DESC"
    )
}

/// The day and the path of each page that the page at `path` stands for, the newest first.
fn members(reader: &Reader, pages: &Pages, path: &str, scope: &str) -> Result<Vec<(String, String)>, Reason> {
    let rows: Vec<(String, String)> = reader
        .conn
        .prepare(&members_of(scope))
        .and_then(|mut statement| statement.query_map([path], |row| Ok((row.get(0)?, row.get(1)?)))?.collect())
        .map_err(reader.fail(Reason::StoreError))?;
    let mut members = Vec::new();
    for (updated, member) in rows {
        if pages.admissible(&member)? {
            members.push((updated, member));
        }
    }
    Ok(members)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a list whose cost grows with the vault: the pages of one file are found by their file, not by day.
    #[test]
    fn the_pages_of_a_file_are_found_by_the_file() {
        let conn = rusqlite::Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE pages(path TEXT PRIMARY KEY, updated TEXT, emitted_parent_path TEXT, in_kb INT, in_vault INT,
             eligibility_view_json TEXT);
             CREATE INDEX pages_browse ON pages(in_vault, updated DESC, path DESC);
             CREATE INDEX pages_emitted_parent ON pages(emitted_parent_path, in_kb, in_vault);",
        )
        .unwrap();
        for scope in ["in_kb", "in_vault"] {
            let mut statement = conn.prepare(&format!("EXPLAIN QUERY PLAN {}", members_of(scope))).unwrap();
            let plan: Vec<String> = statement.query_map(["a.md"], |row| row.get(3)).unwrap().collect::<Result<_, _>>().unwrap();
            assert!(plan[0].contains("pages_emitted_parent (emitted_parent_path=?"), "{plan:?}");
        }
    }
}
