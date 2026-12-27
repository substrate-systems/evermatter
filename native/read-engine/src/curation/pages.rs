//! The pages that a curation read shows or compares, and the identities of the registries.

use std::cell::RefCell;
use std::collections::btree_map::Entry;
use std::collections::{BTreeMap, BTreeSet};
use std::io::{ErrorKind, Read};
use std::os::unix::fs::MetadataExt;

use serde::Deserialize;
use serde_json::Value;

use crate::connect;
use crate::held::Root;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read;
use crate::review::page::{self, Loader};
use crate::sha256;

/// The registries whose identities a plan is bound to.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Registries {
    /// The overlays that the worker read, which the store must still hold.
    overlays: Value,
    /// Each registry in Python's order with its identity. The one without an identity is that of the schema files.
    ids: Option<Vec<(String, Option<String>)>>,
    /// The note types whose pages are compiled, from the same overlays.
    pub compiled: Vec<String>,
    /// The file of the language registry, and the folder of the contracts.
    registry: String,
    contracts: String,
}

/// `_digest`: the hash of a value's canonical text.
pub fn digest(value: &J) -> String {
    sha256::hex_digest(value.canonical().as_bytes())
}

/// The pages of one request. Each is read once, and each that decides a part of the reply is in its records.
pub struct Pages<'a> {
    pub loader: &'a Loader<'a>,
    root: &'a Root,
    /// The revision of each page that was read, and none for a path without a page.
    decided: RefCell<BTreeMap<String, i64>>,
}

impl<'a> Pages<'a> {
    pub fn new(loader: &'a Loader<'a>, root: &'a Root) -> Pages<'a> {
        Pages { loader, root, decided: RefCell::default() }
    }

    /// Note the pages that a reply names without a look at them. One that is not there has no revision.
    pub fn named(&self, paths: BTreeSet<String>) -> Result<(), Reason> {
        let mut decided = self.decided.borrow_mut();
        for path in paths {
            self.loader.control.stop_reason().map_or(Ok(()), Err)?;
            if let Entry::Vacant(free) = decided.entry(path) {
                let revision = self.loader.row(free.key())?.map_or(0, |(_, revision)| revision);
                free.insert(revision);
            }
        }
        Ok(())
    }

    /// The stored bytes of the page at `path`, or none where the store holds no such page (`vault.read_guarded_bytes`).
    /// The store owns each path that this port serves, so a file beside it is no page for Python either.
    pub fn stored(&self, path: &str) -> Result<Option<Vec<u8>>, Reason> {
        if !read::served_path(path, self.loader.reader.state) {
            return Err(Reason::NameUnresolved);
        }
        self.loader.control.stop_reason().map_or(Ok(()), Err)?;
        self.plain(path)?;
        let row = self.loader.row(path)?;
        self.decided.borrow_mut().insert(path.to_owned(), row.as_ref().map_or(0, |(_, revision)| *revision));
        Ok(row.map(|(body, _)| body))
    }

    /// No link, mount or second name is at the path or on the way to it. A page can wait for its file, so none need be.
    pub fn plain(&self, path: &str) -> Result<(), Reason> {
        match self.root.look(path) {
            Ok(found) if found.is_file() && found.nlink() == 1 => Ok(()),
            Err(error) if error.kind() == ErrorKind::NotFound => Ok(()),
            _ => Err(Reason::VaultLayout),
        }
    }

    /// The file on disk of a page that Python reads there in each mode of the vault. None where there is no such file.
    pub fn on_disk(&self, path: &str, most_bytes: u64) -> Result<Option<Vec<u8>>, Reason> {
        // The record names the stored page, and a file beside the store has none.
        let stored = self.stored(path)?;
        let file = match self.root.file(path, libc::O_NONBLOCK) {
            Ok(file) => file,
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
            Err(_) => return Err(Reason::VaultLayout),
        };
        stored.ok_or(Reason::PageUnported)?;
        let mut bytes = Vec::new();
        file.take(most_bytes + 1).read_to_end(&mut bytes).map_err(|_| Reason::PageUnported)?;
        if bytes.len() as u64 > most_bytes { Err(Reason::PageUnported) } else { Ok(Some(bytes)) }
    }

    /// One record for each page that was read.
    pub fn records(&self) -> Vec<Record> {
        self.decided.borrow().iter().map(|(path, revision)| page::record(path, *revision)).collect()
    }

    /// `registry_identities`.
    pub fn registries(&self, config: &Registries) -> Result<Vec<(String, J)>, Reason> {
        connect::overlays_held(self.loader.reader, &config.overlays)?;
        let ids = config.ids.as_ref().ok_or(Reason::RegistrySkew)?;
        ids.iter()
            .map(|(name, identity)| {
                let identity = identity.clone().map_or_else(|| self.schemas(config), Ok)?;
                Ok((name.clone(), J::Str(identity)))
            })
            .collect()
    }

    /// `_stored_schema_rows`, as one hash.
    fn schemas(&self, config: &Registries) -> Result<String, Reason> {
        let reader = self.loader.reader;
        let row = |row: &rusqlite::Row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?));
        // The language registry first, then each contract directly in its folder, by path.
        let found: Vec<(String, String)> = reader
            .conn
            .prepare_cached(
                "SELECT path, sha256 FROM store_pages WHERE path = ?1 \
                 OR (path >= ?2 AND path < ?2 || char(1114111)) ORDER BY path != ?1, path",
            )
            .and_then(|mut rows| rows.query_map([&config.registry, &config.contracts], row)?.collect())
            .map_err(reader.fail(Reason::StoreError))?;
        let contract = |path: &str| {
            path.strip_prefix(config.contracts.as_str()).is_some_and(|name| name.ends_with(".yaml") && !name.contains('/'))
        };
        let rows = found.into_iter().filter(|(path, _)| *path == config.registry || contract(path));
        Ok(digest(&J::Arr(rows.map(|(path, sha256)| J::obj([("path", J::Str(path)), ("sha256", J::Str(sha256))])).collect())))
    }
}
