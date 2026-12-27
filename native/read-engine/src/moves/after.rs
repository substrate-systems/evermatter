//! The store as a move leaves it, for the readers that judge its pages before anything is written.
//!
//! The readers name the tables themselves, and SQLite takes a table of the connection's own before the store's. So the
//! same readers see the pages after the move through views over the store's rows, which only this connection has, and
//! which are gone before the decision ends. The store's rows stay what they are.
//!
//! The rows that are found by a page's units and relations have no view. Who reads them asks for the page under its old
//! path, and names the ends anew.

use std::cell::Cell;

use rusqlite::{params, Connection};

use super::links::{bare, last};
use crate::save::Refusal;

/// One page that the move writes: where it stood, where it stands, its new text and the hash of it.
pub struct Written<'a> {
    pub before: &'a str,
    pub after: &'a str,
    pub text: &'a str,
    pub sha256: &'a str,
}

/// Every name that `lay` makes, the views before the tables that they read.
const DROP: &str = "\
    DROP VIEW IF EXISTS temp.store_pages; DROP VIEW IF EXISTS temp.pages; DROP VIEW IF EXISTS temp.prior_paths; \
    DROP VIEW IF EXISTS temp.identities; DROP VIEW IF EXISTS temp.catalogue_changes; \
    DROP TABLE IF EXISTS temp.move_after; DROP TABLE IF EXISTS temp.move_before; DROP TABLE IF EXISTS temp.move_ends";

const LAY: &str = "\
    CREATE TEMP TABLE move_after(path TEXT PRIMARY KEY, body BLOB, sha256 TEXT); \
    CREATE TEMP TABLE move_before(path TEXT PRIMARY KEY); \
    CREATE TEMP TABLE move_ends(old TEXT PRIMARY KEY, new TEXT, stem TEXT); \
    CREATE TEMP VIEW store_pages AS \
      SELECT path, body, sha256, revision FROM main.store_pages WHERE path NOT IN (SELECT path FROM temp.move_before) \
      UNION ALL SELECT path, body, sha256, 0 FROM temp.move_after; \
    CREATE TEMP VIEW pages AS SELECT * FROM main.pages WHERE path NOT IN (SELECT old FROM temp.move_ends); \
    CREATE TEMP VIEW prior_paths AS \
      SELECT prior_path, path, prior_stem FROM main.prior_paths WHERE path NOT IN (SELECT old FROM temp.move_ends) \
      UNION ALL SELECT p.prior_path, e.new, p.prior_stem FROM temp.move_ends e JOIN main.prior_paths p ON p.path = e.old \
      WHERE p.prior_path NOT IN (e.old, e.new) \
      UNION ALL SELECT old, new, stem FROM temp.move_ends; \
    CREATE TEMP VIEW identities AS \
      SELECT path, exomem_id, status FROM main.identities WHERE path NOT IN (SELECT old FROM temp.move_ends) \
      UNION ALL SELECT e.new, i.exomem_id, i.status FROM temp.move_ends e JOIN main.identities i ON i.path = e.old; \
    CREATE TEMP VIEW catalogue_changes AS SELECT 0 AS seq, x'' AS stamp, '' AS path WHERE 0";

/// What `read` finds in the store after a move from `ends.0` to `ends.1` that writes these pages.
pub fn after<T>(
    store: &Connection,
    ends: (&str, &str),
    written: &[Written],
    read: impl FnOnce() -> Result<T, Refusal>,
) -> Result<T, Refusal> {
    let laid = Laid::over(store)?;
    store.execute("INSERT INTO temp.move_ends VALUES (?1, ?2, ?3)", params![ends.0, ends.1, last(bare(ends.0))])?;
    for page in written {
        store.execute("INSERT INTO temp.move_before VALUES (?1)", [page.before])?;
        let row = params![page.after, page.text.as_bytes(), page.sha256];
        store.execute("INSERT INTO temp.move_after VALUES (?1, ?2, ?3)", row)?;
    }
    laid.close()?;
    let found = read();
    laid.lift()?;
    found
}

/// The views of one connection. A reader's connection takes no write but these.
struct Laid<'c> {
    store: &'c Connection,
    was_closed: bool,
    is_laid: Cell<bool>,
}

impl<'c> Laid<'c> {
    fn over(store: &'c Connection) -> Result<Laid<'c>, Refusal> {
        let was_closed = store.pragma_query_value(None, "query_only", |row| row.get(0))?;
        let laid = Laid { store, was_closed, is_laid: Cell::new(true) };
        laid.open(true)?;
        store.execute_batch(DROP)?;
        store.execute_batch(LAY)?;
        Ok(laid)
    }

    fn open(&self, is_open: bool) -> rusqlite::Result<()> {
        if self.was_closed { self.store.pragma_update(None, "query_only", !is_open) } else { Ok(()) }
    }

    fn close(&self) -> Result<(), Refusal> {
        Ok(self.open(false)?)
    }

    fn lift(&self) -> Result<(), Refusal> {
        self.is_laid.set(false);
        self.open(true)?;
        let dropped = self.store.execute_batch(DROP);
        self.open(false)?;
        Ok(dropped?)
    }
}

impl Drop for Laid<'_> {
    /// After an error or a panic in between, no later question may meet the views.
    fn drop(&mut self) {
        if self.is_laid.get() {
            let _ = self.lift();
        }
    }
}
