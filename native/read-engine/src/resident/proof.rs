//! Which vector rows prove their page (`vault_store/vectors.py::withheld`). A row is written with the digest of
//! the page bytes that it was computed from, and serves only while the store holds those bytes.

use std::collections::HashSet;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use crate::protocol::Reason;
use crate::store::Control;

/// More changed pages than this are the drain's work, not a request's.
const FOLLOWED: usize = 512;

/// The vector sidecar as the worker names it: its file beside the store, its space and its bookkeeping.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Sidecar {
    pub file: String,
    /// `recall_space.SpaceIdentity` of the encoder that serves queries, by its key in the sidecar's `meta`.
    model: (String, String),
    fingerprint: (String, String),
    dim: String,
    /// The keys of the store revision and the audit row that the sidecar has caught up with.
    seen: (String, String),
    /// The key and the version of the terms that a picture's rows carry.
    terms: (String, i64),
    /// What a picture's stamp adds to the digest (`embedding_index.stamp_basis`).
    picture_basis: String,
    picture_kind: String,
    /// The names of the pages that never get a vector (`index_paths.SKIP_MARKDOWN_NAMES`).
    skipped: Vec<String>,
    /// After how many failed attempts on the same bytes a page no longer waits (`vector_coverage.FAILED_ATTEMPTS`).
    failed_attempts: i64,
}

impl Sidecar {
    /// The width of the vectors. Refuses a sidecar that another encoder wrote: its vectors do not compare with
    /// this query's.
    pub fn width(&self, conn: &Connection) -> Result<usize, Reason> {
        let text = |key: &str| value::<String>(conn, key);
        let same = text(&self.model.0)?.as_deref() == Some(&self.model.1)
            && text(&self.fingerprint.0)?.as_deref() == Some(&self.fingerprint.1);
        let width = value::<i64>(conn, &self.dim)?.and_then(|width| usize::try_from(width).ok());
        width.filter(|width| same && *width > 0).ok_or(Reason::VectorLane)
    }

    /// The fingerprint of the vectors that the encoder makes.
    pub fn fingerprint(&self) -> &str {
        &self.fingerprint.1
    }

    /// The pages whose rows the store does not vouch for now. Refuses where Python reads every page to find out.
    pub fn withheld(&self, store: &Connection, sidecar: &Connection, control: &Control) -> Result<HashSet<String>, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        let (Some(_), Some(seen), Some(terms)) = (
            value::<i64>(sidecar, &self.seen.0)?,
            value::<i64>(sidecar, &self.seen.1)?,
            value::<i64>(sidecar, &self.terms.0)?,
        ) else {
            return Err(Reason::VectorsBehind);
        };
        let (last, restarted): (i64, bool) = store
            .prepare_cached(
                "SELECT (SELECT coalesce(max(seq), 0) FROM store_audit), \
                 EXISTS(SELECT 1 FROM store_audit WHERE seq > ? AND path IS NULL)",
            )
            .and_then(|mut statement| statement.query_row([seen], |row| Ok((row.get(0)?, row.get(1)?))))
            .map_err(fail)?;
        if terms != self.terms.1 || seen > last || restarted {
            return Err(Reason::VectorsBehind);
        }
        let changed = strings(
            store,
            "SELECT DISTINCT path FROM store_audit WHERE seq > ?1 AND path IS NOT NULL LIMIT ?2",
            rusqlite::params![seen, FOLLOWED as i64 + 1],
        )
        .map_err(fail)?;
        if changed.len() > FOLLOWED {
            return Err(Reason::VectorsBehind);
        }
        let mut withheld: HashSet<String> =
            strings(sidecar, "SELECT file_path FROM store_page_vectors WHERE owed = 1", []).map_err(fail)?.into_iter().collect();
        for path in changed {
            let stamp: Option<String> = sidecar
                .prepare_cached("SELECT sha256 FROM store_page_vectors WHERE file_path = ? AND owed = 0")
                .and_then(|mut statement| statement.query_row([&path], |row| row.get(0)).optional())
                .map_err(fail)?;
            if stamp.is_none() || stamp != self.basis(store, &path).map_err(fail)? {
                withheld.insert(path);
            }
        }
        Ok(withheld)
    }

    /// The pages among `withheld` whose only row is their opening, made from the bytes that the store holds now
    /// (`Withheld.openings`). A sidecar has no table for them before the first one.
    pub fn openings(
        &self,
        withheld: &HashSet<String>,
        store: &Connection,
        sidecar: &Connection,
        control: &Control,
    ) -> Result<HashSet<String>, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        let mut openings = HashSet::new();
        let made: bool = sidecar
            .prepare_cached("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'store_page_openings')")
            .and_then(|mut statement| statement.query_row([], |row| row.get(0)))
            .map_err(fail)?;
        if !made {
            return Ok(openings);
        }
        for path in withheld {
            let basis: Option<String> = sidecar
                .prepare_cached("SELECT basis FROM store_page_openings WHERE path = ?")
                .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
                .map_err(fail)?;
            if basis.is_some() && basis == self.basis(store, path).map_err(fail)? {
                openings.insert(path.clone());
            }
        }
        Ok(openings)
    }

    /// The pages among `withheld` that will still get a vector (`vector_coverage.unready`): not a deleted page, one
    /// that never gets a vector, or one whose stored bytes failed too often.
    pub fn waiting(
        &self,
        withheld: &HashSet<String>,
        store: &Connection,
        sidecar: &Connection,
        control: &Control,
    ) -> Result<HashSet<String>, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        let mut waiting = HashSet::new();
        for path in withheld {
            let name = path.rsplit('/').next().unwrap_or(path).to_lowercase();
            if !name.ends_with(".md") || self.skipped.contains(&name) {
                continue;
            }
            let Some(basis) = self.basis(store, path).map_err(fail)? else { continue };
            let failed: bool = sidecar
                .prepare_cached(
                    "SELECT EXISTS(SELECT 1 FROM store_page_vectors \
                     WHERE file_path = ? AND owed = 1 AND attempts >= ? AND sha256 = ?)",
                )
                .and_then(|mut statement| {
                    statement.query_row(rusqlite::params![path, self.failed_attempts, basis], |row| row.get(0))
                })
                .map_err(fail)?;
            if !failed {
                waiting.insert(path.clone());
            }
        }
        Ok(waiting)
    }

    /// The digest that a current stamp of the stored page has, or None when the store holds no such page.
    fn basis(&self, store: &Connection, path: &str) -> rusqlite::Result<Option<String>> {
        let page: Option<(String, Option<String>)> = store
            .prepare_cached("SELECT sha256, frontmatter_json FROM store_pages WHERE path = ?")?
            .query_row([path], |row| Ok((row.get(0)?, row.get(1)?)))
            .optional()?;
        Ok(page.map(|(digest, frontmatter)| {
            if self.pictured(frontmatter.as_deref()) { digest + &self.picture_basis } else { digest }
        }))
    }

    /// `picture_terms.is_picture`.
    fn pictured(&self, frontmatter: Option<&str>) -> bool {
        frontmatter
            .and_then(|text| serde_json::from_str::<serde_json::Value>(text).ok())
            .and_then(|page| page.get("media_type")?.as_str().map(str::to_lowercase))
            .is_some_and(|kind| kind == self.picture_kind)
    }
}

fn value<T: rusqlite::types::FromSql>(conn: &Connection, key: &str) -> Result<Option<T>, Reason> {
    conn.prepare_cached("SELECT value FROM meta WHERE key = ?")
        .and_then(|mut statement| statement.query_row([key], |row| row.get(0)).optional())
        .map_err(|_| Reason::StoreError)
}

fn strings(conn: &Connection, query: &str, params: impl rusqlite::Params) -> rusqlite::Result<Vec<String>> {
    conn.prepare_cached(query)?.query_map(params, |row| row.get(0))?.collect()
}

#[cfg(test)]
mod tests {
    use std::time::{Duration, Instant};

    use super::*;

    fn databases() -> (Connection, Connection) {
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(
                "CREATE TABLE store_audit(seq INTEGER PRIMARY KEY, path TEXT);
                 CREATE TABLE store_pages(path TEXT, sha256 TEXT, frontmatter_json TEXT);
                 INSERT INTO store_audit VALUES (1,'old.md'),(2,'same.md'),(3,'new.md'),(4,'photo.md'),(5,'gone.md');
                 INSERT INTO store_pages VALUES ('old.md','a',NULL),('same.md','b','{}'),('new.md','c2',NULL),
                     ('photo.md','d','{\"media_type\":\"Image\"}');",
            )
            .unwrap();
        let sidecar = Connection::open_in_memory().unwrap();
        sidecar
            .execute_batch(
                "CREATE TABLE meta(key TEXT, value);
                 CREATE TABLE store_page_vectors(file_path TEXT, sha256 TEXT, owed INTEGER, attempts INTEGER);
                 INSERT INTO meta VALUES ('rev',9),('seq',1),('terms',1),('m','model'),('f','print'),('d',8);
                 INSERT INTO store_page_vectors VALUES ('old.md','a',0,0),('same.md','b',0,0),('new.md','c1',0,0),
                     ('photo.md','d',0,0),('gone.md','e',0,0),('owed.md','x',1,0);",
            )
            .unwrap();
        (store, sidecar)
    }

    fn named() -> Sidecar {
        let pair = |key: &str, value: &str| (key.to_owned(), value.to_owned());
        Sidecar {
            file: "v.sqlite".to_owned(),
            model: pair("m", "model"),
            fingerprint: pair("f", "print"),
            dim: "d".to_owned(),
            seen: pair("rev", "seq"),
            terms: ("terms".to_owned(), 1),
            picture_basis: "+terms-1".to_owned(),
            picture_kind: "image".to_owned(),
            skipped: vec!["index.md".to_owned()],
            failed_attempts: 3,
        }
    }

    /// Rows of an edited, deleted or failed page would rank it by text that it no longer has.
    #[test]
    fn rows_that_the_store_does_not_vouch_for_are_withheld() {
        let (store, sidecar) = databases();
        let control = Control::until(Instant::now() + Duration::from_secs(5));
        let mut found: Vec<_> = named().withheld(&store, &sidecar, &control).unwrap().into_iter().collect();
        found.sort();
        assert_eq!(found, ["gone.md", "new.md", "owed.md", "photo.md"]);
        sidecar.execute("UPDATE store_page_vectors SET sha256 = 'd+terms-1' WHERE file_path = 'photo.md'", []).unwrap();
        assert!(!named().withheld(&store, &sidecar, &control).unwrap().contains("photo.md"));
        // A migration leaves a row without a path: the trail no longer names what changed.
        store.execute("INSERT INTO store_audit VALUES (6, NULL)", []).unwrap();
        assert_eq!(named().withheld(&store, &sidecar, &control), Err(Reason::VectorsBehind));
    }

    /// An opening answers for the bytes that it was cut from. One of an edited page would rank it by words that it lost,
    /// and a sidecar from before the first opening must still be read.
    #[test]
    fn an_opening_is_served_while_the_store_holds_its_bytes() {
        let (store, sidecar) = databases();
        let control = Control::until(Instant::now() + Duration::from_secs(5));
        let openings = || {
            let withheld = named().withheld(&store, &sidecar, &control).unwrap();
            let mut found: Vec<_> =
                named().openings(&withheld, &store, &sidecar, &control).unwrap().into_iter().collect();
            found.sort();
            found
        };
        assert!(openings().is_empty());
        sidecar
            .execute_batch(
                "CREATE TABLE store_page_openings(path TEXT PRIMARY KEY, basis TEXT NOT NULL);
                 INSERT INTO store_page_openings VALUES ('new.md','c2'),('photo.md','d'),('gone.md','e'),('same.md','b');",
            )
            .unwrap();
        // The basis of a picture names the terms too, and a page with its full vectors needs no opening.
        assert_eq!(openings(), ["new.md"]);
        store.execute("UPDATE store_pages SET sha256 = 'c3' WHERE path = 'new.md'", []).unwrap();
        assert!(openings().is_empty());
    }

    /// A page that will get no vector would otherwise take a rank for one, and be reported as waiting for good.
    #[test]
    fn a_page_waits_only_when_its_stored_bytes_will_still_get_a_vector() {
        let (store, sidecar) = databases();
        store.execute("INSERT INTO store_pages VALUES ('failed.md','f',NULL),('a/Index.md','i',NULL)", []).unwrap();
        sidecar
            .execute("INSERT INTO store_page_vectors VALUES ('failed.md','f',1,3),('a/Index.md','',1,0)", [])
            .unwrap();
        let control = Control::until(Instant::now() + Duration::from_secs(5));
        let waiting = || {
            let withheld = named().withheld(&store, &sidecar, &control).unwrap();
            let mut found: Vec<_> =
                named().waiting(&withheld, &store, &sidecar, &control).unwrap().into_iter().collect();
            found.sort();
            found
        };
        // The store holds no page `owed.md` or `gone.md`.
        assert_eq!(waiting(), ["new.md", "photo.md"]);
        // New bytes get new attempts.
        store.execute("UPDATE store_pages SET sha256 = 'f2' WHERE path = 'failed.md'", []).unwrap();
        assert_eq!(waiting(), ["failed.md", "new.md", "photo.md"]);
    }

    /// Vectors of two encoders have the same width and compare without an error, but mean nothing together.
    #[test]
    fn a_sidecar_of_another_encoder_refuses() {
        let (_, sidecar) = databases();
        assert_eq!(named().width(&sidecar), Ok(8));
        sidecar.execute("UPDATE meta SET value = 'other' WHERE key = 'f'", []).unwrap();
        assert_eq!(named().width(&sidecar), Err(Reason::VectorLane));
    }
}
