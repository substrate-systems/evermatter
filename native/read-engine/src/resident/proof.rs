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
            return Err(Reason::DerivationBehind);
        };
        let (last, restarted): (i64, bool) = store
            .prepare_cached(
                "SELECT (SELECT coalesce(max(seq), 0) FROM store_audit), \
                 EXISTS(SELECT 1 FROM store_audit WHERE seq > ? AND path IS NULL)",
            )
            .and_then(|mut statement| statement.query_row([seen], |row| Ok((row.get(0)?, row.get(1)?))))
            .map_err(fail)?;
        if terms != self.terms.1 || seen > last || restarted {
            return Err(Reason::DerivationBehind);
        }
        let changed = strings(
            store,
            "SELECT DISTINCT path FROM store_audit WHERE seq > ?1 AND path IS NOT NULL LIMIT ?2",
            rusqlite::params![seen, FOLLOWED as i64 + 1],
        )
        .map_err(fail)?;
        if changed.len() > FOLLOWED {
            return Err(Reason::DerivationBehind);
        }
        let mut withheld: HashSet<String> =
            strings(sidecar, "SELECT file_path FROM store_page_vectors WHERE owed = 1", []).map_err(fail)?.into_iter().collect();
        for path in changed {
            let stamp: Option<String> = sidecar
                .prepare_cached("SELECT sha256 FROM store_page_vectors WHERE file_path = ? AND owed = 0")
                .and_then(|mut statement| statement.query_row([&path], |row| row.get(0)).optional())
                .map_err(fail)?;
            let page: Option<(String, Option<String>)> = store
                .prepare_cached("SELECT sha256, frontmatter_json FROM store_pages WHERE path = ?")
                .and_then(|mut statement| {
                    statement.query_row([&path], |row| Ok((row.get(0)?, row.get(1)?))).optional()
                })
                .map_err(fail)?;
            let basis = page.map(|(digest, frontmatter)| {
                if self.pictured(frontmatter.as_deref()) { digest + &self.picture_basis } else { digest }
            });
            if stamp.is_none() || stamp != basis {
                withheld.insert(path);
            }
        }
        Ok(withheld)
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
                 CREATE TABLE store_page_vectors(file_path TEXT, sha256 TEXT, owed INTEGER);
                 INSERT INTO meta VALUES ('rev',9),('seq',1),('terms',1),('m','model'),('f','print'),('d',8);
                 INSERT INTO store_page_vectors VALUES ('old.md','a',0),('same.md','b',0),('new.md','c1',0),
                     ('photo.md','d',0),('gone.md','e',0),('owed.md','x',1);",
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
        assert_eq!(named().withheld(&store, &sidecar, &control), Err(Reason::DerivationBehind));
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
