//! The kinds and domains of a source, and the folder that they give it (`source_taxonomy`,
//! `vocabulary_resolution.resolve_source_domain`). The worker states both axes, and the engine names none of them.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;

use rusqlite::{params, OptionalExtension};
use serde::Deserialize;

use crate::fold;
use crate::protocol::Reason::{self, PageUnported, RegistrySkew, StoreError, VaultLayout};
use crate::read::{self, Reader};
use crate::source::slug;

/// The pattern of a canonical key that `key_of` applies.
const KEY_PATTERN: &str = "^[a-z][a-z0-9-]{0,40}$";
/// The longest text that Python resolves as a domain of a source.
const MOST_CHARS: usize = 256;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Registry {
    overlays: Vec<Overlay>,
    /// None where the worker cannot state one vocabulary for a reader and a writer.
    taxonomy: Option<Taxonomy>,
}

/// A file of the vault's own registry, with the digest of the bytes that the worker read. None where the vault has none.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Overlay {
    path: String,
    sha256: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Taxonomy {
    /// Whether the registry is whole enough for a write. A damaged one gives no place to a domain of the caller.
    strict: bool,
    pub kinds: Axis,
    pub domains: Axis,
    /// The kind of a page that states none.
    pub unclassified: String,
    /// The kinds that say that nobody chose one.
    pub unchosen: Vec<String>,
    /// The kinds that only the server files.
    pub reserved: Vec<String>,
    /// The folder of all sources, below the managed root.
    pub sources: String,
    key: Rule,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Axis {
    /// Each key and alias that the registry knows.
    spellings: BTreeMap<String, Resolved>,
    folders: BTreeMap<String, Folder>,
}

/// The key that a spelling names for a reader, and for a writer, who takes the replacement of an old one.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Resolved {
    pub read: String,
    pub write: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Folder {
    name: String,
    fold: String,
    aliases: Vec<String>,
}

/// What makes a text a canonical key (`source_taxonomy.normalize`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rule {
    pattern: String,
    most: usize,
    devices: Vec<String>,
}

/// What a text is on one axis.
#[derive(Debug)]
pub enum Spelling<'a> {
    Known(&'a Resolved),
    /// A safe key that the registry does not hold. Python takes it, or finds a near one.
    New,
    /// No key can be made of it.
    Unusable,
}

/// The page whose place is asked for.
pub struct Filed<'a> {
    pub kind: &'a str,
    pub domain: Option<&'a str>,
    /// Whether the caller gave the domain.
    pub supplied: bool,
    pub leaf: &'a str,
}

impl Registry {
    /// The vocabulary, when the snapshot holds the bytes that it was read from.
    pub fn current(&self, reader: &Reader) -> Result<&Taxonomy, Reason> {
        let taxonomy = self.taxonomy.as_ref().ok_or(RegistrySkew)?;
        for overlay in &self.overlays {
            let held: Option<String> = reader
                .conn
                .query_row("SELECT sha256 FROM store_pages WHERE path = ?", [&overlay.path], |row| row.get(0))
                .optional()
                .map_err(reader.fail(StoreError))?;
            if held != overlay.sha256 {
                return Err(RegistrySkew);
            }
            // Python would read a registry file that the store does not hold.
            if held.is_none() && read::present(&Path::new(&reader.state.vault.root).join(&overlay.path))? {
                return Err(RegistrySkew);
            }
        }
        if taxonomy.key.pattern != KEY_PATTERN {
            return Err(RegistrySkew);
        }
        Ok(taxonomy)
    }
}

impl Rule {
    /// `source_taxonomy.normalize`. None where Python refuses the text.
    fn key_of(&self, raw: &str) -> Result<Option<String>, Reason> {
        let folded = fold::nfkc(raw).ok_or(PageUnported)?;
        let key = slug::of(read::py_strip(&folded), usize::MAX).ok_or(PageUnported)?;
        let is_key = key.starts_with(|c: char| c.is_ascii_lowercase()) && key.len() <= self.most;
        Ok(Some(key).filter(|key| is_key && !self.devices.contains(key)))
    }
}

impl Taxonomy {
    pub fn kind(&self, raw: &str) -> Result<Spelling<'_>, Reason> {
        self.kinds.find(raw, &self.key)
    }

    pub fn domain(&self, raw: &str) -> Result<Spelling<'_>, Reason> {
        self.domains.find(raw, &self.key)
    }

    /// `reclassify_source._projection`: where a source of this kind and domain is filed. None where Python finds no
    /// place, which it does not call an error.
    pub fn destination(&self, reader: &Reader, filed: &Filed) -> Result<Option<String>, Reason> {
        let vault = &reader.state.vault;
        if filed.domain.is_some() && !self.strict && filed.supplied {
            return Ok(None);
        }
        let domain = filed.domain.map(|domain| self.domain(domain)).transpose()?;
        let (kind, domain) = match (self.kind(filed.kind)?, domain) {
            (Spelling::New, _) | (_, Some(Spelling::New)) => return Err(PageUnported),
            (Spelling::Unusable, _) | (_, Some(Spelling::Unusable)) => return Ok(None),
            (Spelling::Known(kind), Some(Spelling::Known(domain))) => (&kind.write, Some(&domain.write)),
            (Spelling::Known(kind), None) => (&kind.write, None),
        };
        let below = format!("{}{}/{}", vault.managed_prefix, self.sources, self.kinds.folder(kind)?.name);
        let Some(domain) = domain else { return Ok(Some(format!("{below}/{}", filed.leaf))) };
        let folder = self.domains.folder(domain)?;
        let name = if self.strict {
            match self.existing(reader, &below, domain, folder)?.as_slice() {
                [] => folder.name.clone(),
                [one] => one.clone(),
                // Python chooses the one that a write belongs in.
                _ => return Err(PageUnported),
            }
        } else {
            folder.name.clone()
        };
        // A vault without a managed folder files a source by its kind alone.
        let is_flat = vault.managed_prefix.is_empty();
        Ok(Some(if is_flat { format!("{below}/{}", filed.leaf) } else { format!("{below}/{name}/{}", filed.leaf) }))
    }

    /// `vocabulary_resolution._existing_projection_spelling`: the folders below `parent` that stand for the domain, both
    /// those that hold a stored file and those on the disk.
    fn existing(&self, reader: &Reader, parent: &str, domain: &str, folder: &Folder) -> Result<Vec<String>, Reason> {
        let stands = |name: &str| -> Result<bool, Reason> {
            let key = self.key.key_of(name)?;
            let is_named = key.is_some_and(|key| key == domain || folder.aliases.contains(&key));
            Ok(is_named || fold::label_key(name).ok_or(PageUnported)? == folder.fold)
        };
        let mut same = BTreeSet::new();
        for name in stored_folders(reader, parent)? {
            if stands(&name)? {
                same.insert(name);
            }
        }
        let parent = Path::new(&reader.state.vault.root).join(parent);
        let entries = match fs::symlink_metadata(&parent) {
            Err(error) if error.kind() == ErrorKind::NotFound => None,
            Ok(found) if found.is_dir() => Some(fs::read_dir(&parent).map_err(|_| VaultLayout)?),
            _ => return Err(VaultLayout),
        };
        for entry in entries.into_iter().flatten() {
            if reader.control.late() {
                return Err(Reason::Deadline);
            }
            let entry = entry.map_err(|_| VaultLayout)?;
            let kind = entry.file_type().map_err(|_| VaultLayout)?;
            if kind.is_symlink() {
                return Err(VaultLayout);
            }
            if !kind.is_dir() {
                continue;
            }
            let name = entry.file_name().into_string().map_err(|_| VaultLayout)?;
            if stands(&name)? {
                same.insert(name);
            }
        }
        Ok(same.into_iter().collect())
    }
}

/// The folders directly below `parent` that hold a stored file.
fn stored_folders(reader: &Reader, parent: &str) -> Result<BTreeSet<String>, Reason> {
    let fail = reader.fail(StoreError);
    let sql = "SELECT DISTINCT substr(path, ?3, instr(substr(path, ?3), '/') - 1) \
               FROM (SELECT path FROM store_pages UNION ALL SELECT path FROM store_binaries) \
               WHERE path >= ?1 AND path < ?2 AND instr(substr(path, ?3), '/') > 0";
    let mut statement = reader.conn.prepare_cached(sql).map_err(&fail)?;
    // A zero comes right after the slash.
    let (start, end, after) = (format!("{parent}/"), format!("{parent}0"), parent.chars().count() as i64 + 2);
    let names = statement.query_map(params![start, end, after], |row| row.get(0)).map_err(&fail)?;
    names.collect::<Result<_, _>>().map_err(&fail)
}

impl Axis {
    fn find(&self, raw: &str, rule: &Rule) -> Result<Spelling<'_>, Reason> {
        if raw.chars().count() > MOST_CHARS {
            return Err(PageUnported);
        }
        Ok(match rule.key_of(raw)? {
            None => Spelling::Unusable,
            Some(key) => self.spellings.get(&key).map_or(Spelling::New, Spelling::Known),
        })
    }

    fn folder(&self, key: &str) -> Result<&Folder, Reason> {
        self.folders.get(key).ok_or(RegistrySkew)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_key_is_made_as_python_makes_it() {
        let rule = Rule { pattern: KEY_PATTERN.to_owned(), most: 41, devices: vec!["nul".to_owned()] };
        let long = "plane ".repeat(12);
        for (raw, key) in [
            ("Hand Tools", Some("hand-tools")), (" hand-tools ", Some("hand-tools")), ("Ｔｏｏｌｓ", Some("tools")),
            ("Joiner's", Some("joiner-s")), ("Café", Some("cafe")), ("../Tools", Some("tools")),
            ("2024", None), ("NUL", None), ("", None), ("  ", None), ("?!", None), (long.as_str(), None),
        ] {
            assert_eq!(rule.key_of(raw).unwrap().as_deref(), key, "{raw:?}");
        }
        assert_eq!(rule.key_of("鉋").unwrap_err(), PageUnported);
    }
}
