//! `resolve-entity`: the active entities that have a name, as their title or as an alias
//! (`entity_candidates.resolve_entity_candidate`). Python reads each page of the entities' folders from the store at
//! the request's snapshot, whether or not its rows are derived, so this one asks no derived row.

use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::path::Path;

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::loose::WRITTEN;
use crate::protocol::{Reason, Record};
use crate::read::{self, Identity, Reader};
use crate::yaml::Y;

use super::{bytes, front, identity_key, record, Front, Given, Noting};

/// The registry of the entity types, and what makes a page an active entity.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// The vault-relative folder of the entities.
    pub(crate) root: String,
    /// The most candidates of one reply.
    most: usize,
    /// The `type` keys that make a page an entity (`note_types.entity_hub_keys`).
    pub(crate) hubs: HashSet<String>,
    /// The one status of an entity that a name finds.
    active: String,
    /// The active types in the order of the registry.
    pub(crate) types: Vec<Type>,
    /// A type's id by its token and by those of its aliases.
    names: BTreeMap<String, String>,
    /// A type's id by its folded folder, and by that folder's token.
    folders: BTreeMap<String, String>,
    folder_tokens: BTreeMap<String, String>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Type {
    pub(crate) id: String,
    pub(crate) folder: String,
    family: String,
}

/// `entity_types.normalize_entity_token`.
pub(crate) fn token(value: &str) -> String {
    let lower = value.to_lowercase();
    let words = lower.split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit())).filter(|word| !word.is_empty());
    words.collect::<Vec<_>>().join("-")
}

impl Config {
    /// `EntityTypeRegistry.resolve`.
    pub(crate) fn resolve(&self, value: &str) -> Result<Option<&Type>, Reason> {
        let token = token(value);
        let id = match self.names.get(&token) {
            Some(id) => Some(id),
            None => {
                let folder = fold::casefold(read::py_strip(value)).ok_or(Reason::NameUnresolved)?;
                self.folders.get(&folder).or_else(|| self.folder_tokens.get(&token))
            }
        };
        Ok(id.and_then(|id| self.types.iter().find(|known| known.id == *id)))
    }
}

pub struct Asked {
    needle: String,
    entity_type: Option<String>,
    family: Option<String>,
    limit: usize,
}

pub fn asked(given: &Given) -> Result<Asked, Reason> {
    given.only(&["name", "entity_type", "entity_family", "limit"])?;
    let name = given.text("name")?.filter(|name| !name.is_empty()).ok_or(Reason::ArgsUnported)?;
    Ok(Asked {
        needle: identity_key(&name)?,
        entity_type: given.text("entity_type")?,
        family: given.text("entity_family")?,
        limit: given.limit()?,
    })
}

pub fn serve(reader: &Noting, config: &Config, asked: &Asked) -> Result<(J, Vec<Record>), Reason> {
    let mut found = Vec::new();
    let mut shown = |matches: &[J]| {
        let status = match matches.len() {
            0 => "no_match",
            1 => "match",
            _ => "ambiguous",
        };
        let kept = matches.len().min(asked.limit.min(config.most));
        found.extend_from_slice(&matches[..kept]);
        vec![
            ("status".to_owned(), J::str(status)),
            ("candidates".to_owned(), J::Arr(matches[..kept].to_vec())),
            ("omitted_candidate_count".to_owned(), J::Int((matches.len() - kept) as i64)),
        ]
    };
    if asked.needle.is_empty() {
        return Ok((J::Obj(shown(&[])), Vec::new()));
    }
    // Python names a type or a family that the registry lacks as an error.
    let wanted = asked.entity_type.as_deref().map(|kind| config.resolve(kind)?.ok_or(Reason::ArgsUnported)).transpose()?;
    let family = match &asked.family {
        None => None,
        Some(family) => {
            let family = &config.resolve(family)?.ok_or(Reason::ArgsUnported)?.family;
            Some(config.resolve(family)?.map_or_else(|| token(family), |known| known.family.clone()))
        }
    };

    let mut matches = Vec::new();
    for folder in config.types.iter().map(|known| format!("{}/{}", config.root, known.folder)) {
        for path in pages(reader, &folder)? {
            reader.control.stop_reason().map_or(Ok(()), Err)?;
            let Some(entity) = entity(reader, config, &path, &asked.needle)? else { continue };
            if wanted.is_none_or(|wanted| wanted.id == entity.kind.id)
                && family.as_ref().is_none_or(|family| *family == entity.kind.family)
            {
                reader.decides(&path);
                matches.push(entity.shown(reader, path));
            }
        }
    }
    let mut reply = shown(&matches);
    reply.push(("scope".to_owned(), J::str(&config.root)));
    let named = |shown: &J| match shown {
        J::Obj(fields) => match fields.first() {
            Some((_, J::Str(path))) => record(reader, path, shown),
            _ => Err(Reason::StoreError),
        },
        _ => Err(Reason::StoreError),
    };
    let records = found.iter().map(named).collect::<Result<Vec<_>, _>>()?;
    Ok((J::Obj(reply), records))
}

/// The pages directly in `folder`, by their folded names. Python lists the files and reads the store, so a page that
/// only one of the two has yet is on its way, and Python answers.
pub(crate) fn pages(reader: &Reader, folder: &str) -> Result<Vec<String>, Reason> {
    read::no_symlinks(reader.state, folder)?;
    let mut names = Vec::new();
    let listed = Path::new(&reader.state.vault.root).join(folder);
    if listed.is_dir() {
        for entry in fs::read_dir(listed).map_err(|_| Reason::NameUnresolved)? {
            let entry = entry.map_err(|_| Reason::NameUnresolved)?;
            let name = entry.file_name().into_string().map_err(|_| Reason::NameUnresolved)?;
            if !name.ends_with(".md") {
                continue;
            }
            if !entry.file_type().is_ok_and(|kind| kind.is_file()) || name.contains(|c: char| c == '\\' || c.is_control()) {
                return Err(Reason::NameUnresolved);
            }
            names.push((fold::casefold(&name).ok_or(Reason::NameUnresolved)?, name));
        }
    }
    let lost = reader.fail(Reason::StoreError);
    let mut rows = reader
        .conn
        .prepare_cached("SELECT path FROM store_pages WHERE path > ?1 || '/' AND path < ?1 || '0'")
        .map_err(&lost)?;
    let held: HashSet<String> = rows.query_map([folder], |row| row.get(0)).and_then(Iterator::collect).map_err(&lost)?;
    let direct = |path: &&String| path.ends_with(".md") && !path[folder.len() + 1..].contains('/');
    if held.iter().filter(direct).count() != names.len() {
        return Err(Reason::ProjectionBehind);
    }
    names.sort();
    // Two names that fold alike come in the order of the directory.
    if names.windows(2).any(|pair| pair[0].0 == pair[1].0) {
        return Err(Reason::NameUnresolved);
    }
    let mut paths = Vec::new();
    for (folded, name) in names {
        let path = format!("{folder}/{name}");
        if !held.contains(&path) {
            return Err(Reason::ProjectionBehind);
        }
        if folded != "index.md" {
            paths.push(path);
        }
    }
    Ok(paths)
}

/// A page that the name finds.
pub(crate) struct Entity<'a> {
    kind: &'a Type,
    title: String,
    by_title: bool,
    id: Option<String>,
}

impl Entity<'_> {
    pub(crate) fn shown(self, reader: &Reader, path: String) -> J {
        let mut fields = vec![
            ("path".to_owned(), J::Str(path)),
            ("title".to_owned(), J::Str(self.title)),
            ("entity_type".to_owned(), J::str(&self.kind.id)),
            ("entity_family".to_owned(), J::str(&self.kind.family)),
            ("matched_by".to_owned(), J::str(if self.by_title { "title" } else { "alias" })),
        ];
        fields.extend(self.id.map(|id| ("ref".to_owned(), J::Str(format!("{}{id}", reader.state.names.ref_prefix)))));
        J::Obj(fields)
    }
}

pub(crate) fn entity<'a>(reader: &Reader, config: &'a Config, path: &str, needle: &str) -> Result<Option<Entity<'a>>, Reason> {
    // Bytes that are no text are no page.
    let Some(text) = bytes(reader, path)?.and_then(|raw| String::from_utf8(raw).ok()) else { return Ok(None) };
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let header = match front(&text, reader.control)? {
        // Python passes over a header that is no YAML, and reads some that this port does not.
        Front::Unread if may_name(needle, path, &text) => return Err(Reason::PageUnported),
        Front::None | Front::Unread => return Ok(None),
        Front::Held(header) => header,
    };
    let hub = |key: String| config.hubs.contains(&key);
    if !matches!(header.get("type"), Some(Y::Str(kind)) if fold::casefold(read::py_strip(kind)).is_some_and(hub))
        || !matches!(header.get("status"), Some(Y::Str(status)) if fold::casefold(status).as_ref() == Some(&config.active))
    {
        return Ok(None);
    }
    let stem = || {
        let name = path.rsplit('/').next().unwrap_or(path);
        name.strip_suffix(".md").filter(|stem| !stem.is_empty()).unwrap_or(name).to_owned()
    };
    // The text that `str` gives. A value whose text this port does not write can only be passed over.
    let title = match header.get("title") {
        None | Some(Y::Null | Y::Bool(false) | Y::Int(0)) => Some(stem()),
        Some(Y::Str(title)) if title.is_empty() => Some(stem()),
        Some(Y::Str(title)) => Some(title.clone()),
        Some(Y::Int(title)) => Some(title.to_string()),
        Some(_) => None,
    };
    let title = title.map(|title| read::py_strip(&title).to_owned());
    let by_title = match &title {
        Some(title) => identity_key(title)? == needle,
        None => false,
    };
    let named = |alias: &Y| match alias {
        Y::Str(alias) => identity_key(alias).map(|key| key == needle),
        _ => Ok(false),
    };
    let by_alias = match header.get("aliases") {
        Some(Y::Seq(aliases)) => aliases.iter().map(named).collect::<Result<Vec<_>, _>>()?.contains(&true),
        Some(alias) => named(alias)?,
        None => false,
    };
    let title = match title {
        Some(title) => title,
        None if by_alias || may_name(needle, path, &text) => return Err(Reason::PageUnported),
        None => return Ok(None),
    };
    if !by_title && !by_alias {
        return Ok(None);
    }
    let kind = match header.get("entity_type") {
        None | Some(Y::Null) => None,
        Some(Y::Str(kind)) => config.resolve(kind)?,
        Some(_) => return Err(Reason::PageUnported),
    };
    let Some(kind) = kind else { return Ok(None) };
    let id = match read::identity(&header, &reader.state.names.identity_keys)? {
        Identity::Valid(id) => Some(id),
        Identity::Missing => None,
    };
    Ok(Some(Entity { kind, title, by_title, id }))
}

/// Whether a page whose header, or whose title, this port does not read may have the name.
///
/// YAML keeps each run of letters as written, unless an escape, a tag or a joined line writes it. So the name is ruled
/// out when one of its runs of letters is in neither the header nor the path. For a value that is no string, Python also
/// writes the words of `WRITTEN`, and in a list or a mapping an escape for a character that it does not print.
fn may_name(needle: &str, path: &str, text: &str) -> bool {
    let runs = || needle.split(|c: char| !c.is_alphabetic()).filter(|run| run.len() > 2 && !WRITTEN.contains(run));
    let written = |text: &str| fold::label_key(text).is_none_or(|text| runs().all(|run| text.contains(run)));
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let header = read::split_frontmatter(text).map_or(text, |(header, _)| header);
    needle.contains('\\') || header.contains(['\\', '!']) || written(header) || written(path)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a page that this port cannot read and that is passed over although it may hold the name.
    #[test]
    fn an_unread_page_is_ruled_out_only_by_letters_that_it_lacks() {
        let may = |needle, text| may_name(needle, "People/x.md", text);
        assert!(!may("mira vane", "---\ntitle: [a,\n---\n"));
        assert!(!may("mira vane", "---\ntitle: Mira [a,\n---\n"));
        assert!(may("mira vane", "---\ntitle: ＭＩＲＡ Vane [a,\n---\n"));
        assert!(may("mira vane", "---\ntitle: \"M\\x69ra\"\n---\n"));
        // The body names nobody.
        assert!(!may("mira vane", "---\ntitle: [a,\n---\n\nMira Vane \\ rang!\n"));
        // No run of letters is long enough to rule anything out.
        assert!(may("7 of 9", "---\ntitle: [a,\n---\n"));
        assert!(may("true", "---\ntitle: [a,\n---\n"));
        // What Python writes for a time with a zone, and for a tab, in a list.
        assert!(may(
            "[datetime.datetime(2024, 1, 1, 0, 0, tzinfo=datetime.timezone(datetime.timedelta(days=-1, seconds=68400)))]",
            "---\ntitle: [2024-01-01T00:00:00-05:00]\n---\n",
        ));
        assert!(may("['mira\\tvane']", "---\ntitle: [\"Mira\tVane\"]\n---\n"));
    }
}
