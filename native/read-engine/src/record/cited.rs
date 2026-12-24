//! The pages of Sources and Evidence that the rows of one call cite (`records._resolve_bulk_source`).
//!
//! Python reads such a page from the store under a guard, and takes from it the reference that the versions of the rows
//! are bound to. A page whose custody Python keeps is Python's to cite: it writes that custody in commits of its own
//! before the rows and after them (`source_custody.reserve_dependencies`). So is every reference that is not the path of
//! a stored page as the store has it.

use std::io::ErrorKind::NotFound;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

use rusqlite::{Connection, OptionalExtension};

use super::links;
use crate::derive::page::identity;
use crate::derive::parse::{line_feeds, split, strict_fields};
use crate::derive::unicode::strip;
use crate::edge::text::fields::CUSTODY;
use crate::fold::Unicode;
use crate::model::PageRef;
use crate::note::{back, require};
use crate::protocol::Reason::PageUnported;
use crate::save::plan::Base;
use crate::save::Refusal;

/// The most bytes of a reference (`records._resolve_preserved_source_once`).
const MAX_REFERENCE_BYTES: usize = 1024;
/// The ending of a page. Python takes one in capitals too, and cuts only this one off for a link.
const PAGE: &str = ".md";

/// What a stored page is cited by.
#[derive(Clone, PartialEq)]
pub struct Source {
    pub page: PageRef,
    /// The reference of the page, as a store keeps it, for a page that has an id.
    pub reference: Option<String>,
    revision: i64,
    sha256: String,
}

impl Source {
    /// What the page must still be when the save is stored.
    pub fn base(&self) -> (PageRef, Base) {
        (self.page.clone(), Base { revision: self.revision, sha256: self.sha256.clone() })
    }
}

/// The pages that the rows of a call cite, each one read once.
pub struct Sources {
    vault: PathBuf,
    unicode: Unicode,
    /// The folders whose pages a row may cite, each with its last slash.
    lanes: Vec<String>,
    /// The folder of the custody of each source.
    custody: String,
    pub found: Vec<Source>,
}

impl Sources {
    pub fn new(vault: PathBuf, unicode: Unicode, lanes: Vec<String>, custody: String) -> Sources {
        Sources { vault, unicode, lanes, custody, found: Vec::new() }
    }

    /// The place in `found` of the page that `reference` names.
    pub fn cite(&mut self, store: &Connection, reference: &str) -> Result<usize, Refusal> {
        if let Some(at) = self.found.iter().position(|source| source.page.as_str() == reference) {
            return Ok(at);
        }
        self.found.push(self.look(store, reference)?);
        Ok(self.found.len() - 1)
    }

    fn look(&self, store: &Connection, reference: &str) -> Result<Source, Refusal> {
        let is_plain = reference.len() <= MAX_REFERENCE_BYTES
            && reference.ends_with(PAGE)
            && self.lanes.iter().any(|lane| reference.starts_with(lane.as_str()))
            && !reference.chars().any(char::is_control)
            && reference.split('/').all(|part| strip(part) == part)
            && self.unicode.nfc(reference).is_some_and(|composed| composed == reference);
        require(is_plain, PageUnported)?;
        let page = PageRef::new(reference).ok_or_else(|| back(PageUnported))?;
        let held = "SELECT revision,sha256,body FROM store_pages WHERE path=?";
        let held = store.query_row(held, [reference], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?))).optional()?;
        let (revision, sha256, body): (i64, String, Vec<u8>) = held.ok_or_else(|| back(PageUnported))?;
        // The page of a collection is shown to a caller by the rules of its rows.
        let shown = "SELECT 1 FROM projection_state WHERE path=?1 \
                     UNION ALL SELECT 1 FROM collections WHERE manifest_path=?1";
        require(!store.prepare_cached(shown)?.exists([reference])?, PageUnported)?;
        require(self.is_alone(&page), PageUnported)?;
        let id = id(&body)?;
        if let Some(id) = &id {
            require(!self.has_custody(store, id)?, PageUnported)?;
        }
        Ok(Source { page, reference: id.map(|id| links::of_page(&id)), revision, sha256 })
    }

    /// Whether Python keeps the custody of the page with this id.
    fn has_custody(&self, store: &Connection, id: &str) -> Result<bool, Refusal> {
        let manifest = format!("{}/{id}.json", self.custody);
        let held = "SELECT 1 FROM store_pages WHERE path=?";
        let is_stored = store.prepare_cached(held)?.exists([&manifest])?;
        let is_gone = matches!(self.vault.join(manifest).symlink_metadata(), Err(error) if error.kind() == NotFound);
        Ok(is_stored || !is_gone)
    }

    /// `has_custody` of a page by its reference, for one that an older version of a row cites.
    pub fn is_kept(&self, store: &Connection, reference: &str) -> Result<bool, Refusal> {
        let id = links::page(reference).ok_or_else(|| back(PageUnported))?;
        self.has_custody(store, id)
    }

    /// Whether the page's file is a plain one with no other name, in plain folders of the vault's own disk. Python follows
    /// a folder that is a link, and refuses one that leads out of the vault.
    fn is_alone(&self, page: &PageRef) -> bool {
        let Ok(vault) = self.vault.symlink_metadata() else { return false };
        let (mut at, mut parts) = (self.vault.clone(), page.as_str().split('/').peekable());
        while let Some(part) = parts.next() {
            at.push(part);
            let Ok(found) = Path::symlink_metadata(&at) else { return false };
            let is_plain = if parts.peek().is_some() { found.is_dir() } else { found.is_file() && found.nlink() == 1 };
            if !is_plain || found.dev() != vault.dev() {
                return false;
            }
        }
        true
    }

    /// Whether each page is still the one that the save was decided on.
    pub fn stand(&self, tx: &Connection) -> bool {
        self.found.iter().all(|source| self.look(tx, source.page.as_str()).is_ok_and(|now| now == *source))
    }
}

/// The id that the header of a page gives it, if any (`memory_refs.ref_from_markdown`). A header that two readers of
/// Python may read differently is refused, and so is an id that is none.
fn id(body: &[u8]) -> Result<Option<String>, Refusal> {
    let text = line_feeds(std::str::from_utf8(body).map_err(|_| back(PageUnported))?);
    if split(&text).header.is_none() {
        // A fence that this engine does not see may still be one to Python.
        require(!text.trim_start_matches('\u{feff}').trim_start().starts_with("---"), PageUnported)?;
        return Ok(None);
    }
    let unported = |_| back(PageUnported);
    let (fields, _) = strict_fields(&text).map_err(unported)?.ok_or_else(|| back(PageUnported))?;
    // The page of an original binds the bytes of that file too.
    require(!CUSTODY.iter().any(|key| fields.has(key)), PageUnported)?;
    let identity = identity(&fields).map_err(unported)?;
    require(identity.id.is_some() || !identity.present, PageUnported)?;
    Ok(identity.id)
}

#[cfg(test)]
mod tests {
    use super::*;

    const ID: &str = "0e4a3b56-1f0c-4a55-8c53-0a55d5d1a001";

    #[test]
    fn a_page_gives_its_id_only_where_every_reader_finds_the_same_one() {
        let read = |header: &str| id(format!("---\n{header}\n---\n# Quay\n").as_bytes()).ok();
        assert_eq!(read(&format!("type: source\nexomem_id: {ID}")), Some(Some(ID.to_owned())));
        assert_eq!(read(&format!("evermatter_id: {ID}\r")), Some(Some(ID.to_owned())));
        assert_eq!(read("type: source"), Some(None));
        assert_eq!(id(b"# Quay\n").ok(), Some(None));
        for odd in [
            format!("exomem_id: {ID}\nexomem_id: {ID}"), "exomem_id: quay".to_owned(), "exomem_id:".to_owned(),
            format!("a: &a {ID}\nexomem_id: *a"), format!("exomem_id: {ID}\ntype: [source"), "- source".to_owned(),
            format!("exomem_id: {ID}\nevidence_file: quay.pdf"),
        ] {
            assert_eq!(read(&odd), None, "{odd}");
        }
        assert_eq!(id(b" ---\ntype: source\n---\n").ok(), None);
        assert_eq!(id(b"---\ntype: source\n").ok(), None);
        assert_eq!(id(b"\xff").ok(), None);
    }

    #[test]
    fn a_page_behind_a_link_or_with_a_second_name_is_not_cited() {
        let vault = std::env::temp_dir().join(format!("cited-{}", std::process::id()));
        std::fs::create_dir_all(vault.join("Sources/Letters")).unwrap();
        std::fs::write(vault.join("Sources/Letters/Ice.md"), "Ice").unwrap();
        let unicode = Unicode::named("16.0.0").unwrap();
        let sources = Sources::new(vault.clone(), unicode, vec!["Sources/".to_owned()], "custody".to_owned());
        let is_alone = |page: &str| sources.is_alone(&PageRef::new(page).unwrap());
        assert!(is_alone("Sources/Letters/Ice.md"));
        assert!(!is_alone("Sources/Letters/Fog.md"));
        assert!(!is_alone("Sources/Letters"));
        std::os::unix::fs::symlink(vault.join("Sources/Letters"), vault.join("Sources/Linked")).unwrap();
        assert!(!is_alone("Sources/Linked/Ice.md"));
        std::fs::hard_link(vault.join("Sources/Letters/Ice.md"), vault.join("Sources/Letters/Second.md")).unwrap();
        assert!(!is_alone("Sources/Letters/Ice.md"));
        std::fs::remove_dir_all(vault).unwrap();
    }
}
