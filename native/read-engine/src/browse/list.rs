//! `browse_memory` in the mode `list`: one folder, or a folder with all below it, in pages
//! (`commands._list_directory_payload`, `list_directory.py` and `reserved_paths._list_stored_tree`).

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;
use serde_json::Value;

use super::walk::{join, markdown, stored_seconds, Class, Kind, Look, Stat, UNSEEN};
use super::{header, past, plain_header, prefix, record, State, Vault};
use crate::fold;
use crate::json::{self, J};
use crate::protocol::{Reason, Record};
use crate::read::py_strip;
use crate::yaml::{self, Y};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Limits {
    default_limit: i64,
    max_limit: i64,
    cursor_chars: usize,
}

/// `list_directory.entry_sort_key`: folders first, then the path without regard to case, then the path.
type Key = (u8, String, String);

fn sort_key(kind: Kind, path: &str) -> Result<Key, Reason> {
    Ok((u8::from(kind == Kind::File), fold::lower(path).ok_or(UNSEEN)?, path.to_owned()))
}

pub struct Args {
    pub(crate) folder: String,
    pub(crate) recursive: bool,
    pub(crate) hidden: bool,
    /// The entries of a page. None gives the whole listing, and no word about a next page.
    pub(crate) limit: Option<usize>,
    pub(crate) after: Option<Key>,
}

impl Args {
    pub(super) fn of(args: &super::Args, state: &State) -> Result<Args, Reason> {
        let limits = &state.list;
        let path = args.path.as_deref().unwrap_or_default();
        // The path as the listing names it. A path that a slash ends keeps it in Python's reply.
        let folder = py_strip(path).replace('\\', "/").trim_start_matches('/').to_owned();
        if folder.ends_with('/') || (folder.is_empty() && !py_strip(path).is_empty()) {
            return Err(UNSEEN);
        }
        let limit = args.limit.unwrap_or(limits.default_limit).max(1).min(limits.max_limit);
        let after = match &args.cursor {
            Some(token) => {
                Some(resumed(token, &folder, args.recursive, limits.cursor_chars).ok_or(Reason::ArgsUnported)?)
            }
            None => None,
        };
        Ok(Args {
            folder,
            recursive: args.recursive,
            hidden: args.include_hidden,
            limit: Some(usize::try_from(limit).map_err(|_| Reason::BadFrame)?),
            after,
        })
    }

    /// `list_directory._listable`, for one name of a path below the listed folder.
    fn hides(&self, name: &str, state: &State) -> bool {
        !self.hidden && (name.starts_with('.') || name == state.names.attachments)
    }
}

const DIGITS: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

fn base64(bytes: &[u8]) -> String {
    let mut text = String::with_capacity(bytes.len() * 4 / 3 + 3);
    for chunk in bytes.chunks(3) {
        let group = chunk.iter().fold(0u32, |group, byte| group << 8 | u32::from(*byte)) << (8 * (3 - chunk.len()));
        for place in 0..=chunk.len() {
            text.push(char::from(DIGITS[(group >> (18 - 6 * place) & 63) as usize]));
        }
    }
    text
}

fn unbase64(text: &str) -> Option<Vec<u8>> {
    let mut bytes = Vec::with_capacity(text.len() * 3 / 4);
    for chunk in text.as_bytes().chunks(4) {
        let mut group = 0u32;
        for byte in chunk {
            group = group << 6 | DIGITS.iter().position(|digit| digit == byte)? as u32;
        }
        group <<= 6 * (4 - chunk.len());
        if chunk.len() == 1 {
            return None;
        }
        bytes.extend_from_slice(&group.to_be_bytes()[1..chunk.len()]);
    }
    Some(bytes)
}

/// `json.dumps` of a text, with every character past ASCII as an escape.
pub(crate) fn quoted(text: &str) -> String {
    let mut out = String::from("\"");
    for unit in text.encode_utf16() {
        match u8::try_from(unit) {
            Ok(mark @ (b'"' | b'\\')) => out.extend(['\\', char::from(mark)]),
            Ok(plain @ b' '..=b'~') => out.push(char::from(plain)),
            _ => out.push_str(&format!("\\u{unit:04x}")),
        }
    }
    out.push('"');
    out
}

/// `list_directory.encode_cursor`.
fn cursor(folder: &str, recursive: bool, last: &Key) -> String {
    let text = format!(
        "{{\"v\":1,\"path\":{},\"recursive\":{recursive},\"after\":[{},{},{}]}}",
        quoted(folder), last.0, quoted(&last.1), quoted(&last.2),
    );
    base64(text.as_bytes())
}

/// `list_directory.decode_cursor`, for a cursor in the form that Python writes. None for any other, which Python judges.
fn resumed(token: &str, folder: &str, recursive: bool, most: usize) -> Option<Key> {
    if token.len() > most {
        return None;
    }
    let read: Value = serde_json::from_slice(&unbase64(token)?).ok()?;
    let after = read.get("after")?.as_array()?;
    let [kind, lower, path] = after.as_slice() else { return None };
    let key = (u8::try_from(kind.as_u64()?).ok()?, lower.as_str()?.to_owned(), path.as_str()?.to_owned());
    // The same bytes again: the version, the folder and the mode are this listing's own.
    (key.0 <= 1 && cursor(folder, recursive, &key) == token).then_some(key)
}

/// An entry that the listing may show.
pub(crate) struct Candidate {
    /// The path below the listed folder.
    pub(crate) name: String,
    pub(crate) kind: Kind,
    pub(crate) look: Look,
    /// What the disk holds. None for an entry of the store alone.
    pub(crate) disk: Option<Stat>,
    /// The store holds a page below this folder.
    stored_below: bool,
}

/// What the store lists below the folder (`read.listing`).
#[derive(Default)]
pub(crate) struct Stored {
    pub(crate) pages: BTreeMap<String, Look>,
    pub(crate) folders: BTreeSet<String>,
}

pub(crate) fn stored(vault: &Vault, folder: &str, recursive: bool) -> Result<Stored, Reason> {
    let mut found = Stored::default();
    let base = prefix(folder);
    if recursive {
        for (at, row) in vault.rows(folder)?.into_iter().enumerate() {
            if at % 256 == 0 {
                vault.tree.check()?;
            }
            let look = vault.rules.look(&row.path)?;
            if look.class != Class::Ordinary {
                continue;
            }
            let name = &row.path[base.len()..];
            found.folders.extend(name.match_indices('/').map(|(end, _)| name[..end].to_owned()));
            found.pages.insert(name.to_owned(), look);
        }
    } else {
        // Each step seeks past all that the last child holds.
        let mut next = vault
            .conn
            .prepare_cached("SELECT path FROM store_pages WHERE path >= ? AND path < ? ORDER BY path LIMIT 1")
            .map_err(|error| vault.fail(error))?;
        let (mut from, end) = (base.clone(), past(&base));
        loop {
            vault.tree.check()?;
            let mut rows = next.query([&from, &end]).map_err(|error| vault.fail(error))?;
            let Some(row) = rows.next().map_err(|error| vault.fail(error))? else { break };
            let path: String = row.get(0).map_err(|error| vault.fail(error))?;
            let (name, below) = match path[base.len()..].split_once('/') {
                Some((name, _)) => (name, true),
                None => (&path[base.len()..], false),
            };
            // "0" is the character after "/", so every path below the child sorts before it.
            from = format!("{base}{name}{}", if below { '0' } else { '\0' });
            let look = vault.rules.look(&format!("{base}{name}"))?;
            if look.class == Class::Ordinary {
                if below {
                    found.folders.insert(name.to_owned());
                } else {
                    found.pages.insert(name.to_owned(), look);
                }
            }
        }
    }
    if found.folders.iter().any(|folder| found.pages.contains_key(folder)) {
        return Err(UNSEEN);
    }
    Ok(found)
}

/// The entries of the disk that the walk offers (`reserved_paths._list_candidate_records`), or None when the disk has no
/// such folder.
pub(crate) fn on_disk(vault: &Vault, args: &Args, stored: &Stored) -> Result<Option<Vec<Candidate>>, Reason> {
    let mut found = Vec::new();
    let mut folders = vec![String::new()];
    while let Some(within) = folders.pop() {
        let Some(folder) = vault.tree.folder(&join(&args.folder, &within))? else {
            // The listed folder may be the store's alone. One that is gone since it was listed is a change.
            return if within.is_empty() { Ok(None) } else { Err(UNSEEN) };
        };
        let page = |name: &str| stored.pages.contains_key(&join(&within, name));
        for (name, stat) in vault.tree.children(&folder, page)? {
            let hidden = args.hides(&name, vault.state);
            let name = join(&within, &name);
            let Some(kind) = stat.kind else { continue };
            if kind == Kind::File && stat.links != 1 {
                continue;
            }
            // A hidden entry takes no place and is named nowhere, nor is anything below it.
            if hidden {
                continue;
            }
            let look = vault.rules.look(&join(&args.folder, &name))?;
            match look.class {
                Class::Reserved { .. } | Class::Silent => continue,
                Class::Ordinary if args.recursive && kind == Kind::Folder => folders.push(name.clone()),
                _ => {}
            }
            let stored_below = stored.folders.contains(&name);
            if stored_below && kind != Kind::Folder {
                return Err(UNSEEN);
            }
            found.push(Candidate { name, kind, look, disk: Some(stat), stored_below });
        }
    }
    Ok(Some(found))
}

/// `reserved_paths._holds_only_page_files`: the folder holds something, and all of it is files at the paths of pages.
fn only_pages(vault: &Vault, folder: &str) -> Result<bool, Reason> {
    let held = vault.tree.folder(folder)?.ok_or(UNSEEN)?;
    let mut some = false;
    for (name, stat) in vault.tree.children(&held, |_| false)? {
        let path = join(folder, &name);
        let Some(kind) = stat.kind else { continue };
        if kind == Kind::File && stat.links != 1 {
            continue;
        }
        let look = vault.rules.look(&path)?;
        if look.class != Class::Ordinary {
            continue;
        }
        some = true;
        if !(if kind == Kind::Folder { only_pages(vault, &path)? } else { look.page }) {
            return Ok(false);
        }
    }
    Ok(some)
}

/// `_disk_entry_listed`: the store decides which pages exist, so a file at a page's path is no entry of its own.
pub(crate) fn listed(vault: &Vault, path: &str, candidate: &Candidate) -> Result<bool, Reason> {
    if candidate.disk.is_none() || candidate.look.class != Class::Ordinary {
        return Ok(true);
    }
    match candidate.kind {
        Kind::File => Ok(!candidate.look.page),
        Kind::Folder => Ok(candidate.stored_below || !only_pages(vault, path)?),
    }
}

/// `str(value)` of the header's `type`, when it holds one.
fn header_type(bytes: &[u8]) -> Result<Option<String>, Reason> {
    let Ok(text) = std::str::from_utf8(bytes) else { return Ok(None) };
    let Some(header) = header(text) else { return Ok(None) };
    // Without the word, or an escape that may spell it, no reading of the header gives one, and an error gives none.
    if !header.contains("type") && !header.contains('\\') {
        return Ok(None);
    }
    let read = yaml::parse(&plain_header(header)?).map_err(|_| Reason::PageUnported)?;
    Ok(match read.get("type") {
        None | Some(Y::Null | Y::Bool(false) | Y::Int(0)) => None,
        Some(Y::Bool(true)) => Some("True".to_owned()),
        Some(Y::Int(value)) => Some(value.to_string()),
        Some(Y::Float(value)) if *value == 0.0 => None,
        Some(Y::Float(value)) if value.is_finite() => Some(json::float_repr(*value)),
        Some(Y::Str(value)) => (!value.is_empty()).then(|| value.clone()),
        Some(Y::Seq(items)) if items.is_empty() => None,
        Some(Y::Map(entries)) if entries.is_empty() => None,
        // A date reads the same in both. A time, and a collection, have a form of Python's own.
        Some(Y::Time(value)) if value.len() == "2026-01-02".len() => Some(value.clone()),
        Some(_) => return Err(Reason::PageUnported),
    })
}

/// What an entry shows, from its row or from its file.
struct Shown {
    size: Option<i64>,
    updated: Option<String>,
    header_type: Option<String>,
    revision: Option<i64>,
}

/// Open the entry as Python does, and check that Python releases it.
fn shown(vault: &Vault, path: &str, candidate: &Candidate) -> Result<Shown, Reason> {
    let text = markdown(path);
    let (size, time, revision, bytes) = match (&candidate.disk, candidate.kind) {
        (None, Kind::Folder) => (None, None, None, None),
        (Some(seen), Kind::Folder) => {
            let now = vault.tree.folder(path)?.ok_or(UNSEEN)?.stat;
            if now != *seen {
                return Err(UNSEEN);
            }
            (None, Some(now.seconds()), None, None)
        }
        (None, Kind::File) => {
            let row = vault.row(path)?.ok_or(Reason::StoreError)?;
            let bytes = if text { Some(vault.body(path)?) } else { None };
            (Some(row.size), Some(stored_seconds(row.mtime_ns)), Some(row.revision), bytes)
        }
        (Some(seen), Kind::File) => {
            let (folder, name) = path.rsplit_once('/').unwrap_or(("", path));
            let folder = vault.tree.folder(folder)?.ok_or(UNSEEN)?;
            let bytes = vault.tree.file(&folder, name, seen, text)?;
            (Some(seen.size), Some(seen.seconds()), None, text.then_some(bytes))
        }
    };
    if candidate.kind == Kind::File {
        vault.released(path, bytes.as_deref())?;
    }
    Ok(Shown {
        size,
        updated: time.map(|time| vault.state.days.local(time)).transpose()?,
        header_type: bytes.as_deref().map(header_type).transpose()?.flatten(),
        revision,
    })
}

/// The sentences of `ListDirectoryResult.as_dict`, which name what the listing leaves out.
fn outcome(skipped: usize, refused: usize) -> Option<String> {
    let mut sentences = Vec::new();
    if skipped > 0 {
        let (entries, they) = if skipped == 1 { ("entry", "it is") } else { ("entries", "they are") };
        sentences.push(format!(
            "This listing is partial: {skipped} {entries} could not be opened, so {they} missing from it."
        ));
        sentences.push("Rename files with unsafe names on disk before opening them.".to_owned());
    }
    if refused > 0 {
        let (entries, names, them) =
            if refused == 1 { ("entry", "name breaks", "it") } else { ("entries", "names break", "them") };
        sentences.push(format!(
            "This listing leaves out {refused} {entries} whose {names} the vault's file-name rules, such as a colon \
             or a trailing dot or space. Rename {them} on disk to open {them}."
        ));
    }
    (!sentences.is_empty()).then(|| sentences.join(" "))
}

pub fn serve(vault: &Vault, args: &Args) -> Result<(J, Vec<Record>), Reason> {
    vault.target(&args.folder)?;
    let stored = stored(vault, &args.folder, args.recursive)?;
    let mut candidates = match on_disk(vault, args, &stored)? {
        Some(found) => found,
        // Python finds nothing where the store lists nothing either.
        None if stored.pages.is_empty() && stored.folders.is_empty() => return Err(UNSEEN),
        None => Vec::new(),
    };
    let held: BTreeSet<&str> = candidates.iter().map(|candidate| candidate.name.as_str()).collect();
    let alone = Look { class: Class::Ordinary, page: false };
    let folders = stored.folders.iter().filter(|name| !held.contains(name.as_str())).map(|name| (name, Kind::Folder, alone));
    let pages = stored.pages.iter().map(|(name, look)| (name, Kind::File, *look));
    let only: Vec<Candidate> = folders
        .chain(pages)
        .filter(|(name, ..)| !name.split('/').any(|part| args.hides(part, vault.state)))
        .map(|(name, kind, look)| Candidate { name: name.clone(), kind, look, disk: None, stored_below: false })
        .collect();
    candidates.extend(only);

    let mut order: Vec<(Key, Candidate)> = Vec::with_capacity(candidates.len());
    for candidate in candidates {
        let path = join(&args.folder, &candidate.name);
        let key = sort_key(candidate.kind, &path)?;
        if args.after.as_ref().is_some_and(|after| key <= *after) || vault.rules.governance(&path)? {
            continue;
        }
        order.push((key, candidate));
    }
    order.sort_by(|left, right| left.0.cmp(&right.0));

    // One entry past the page says whether another page follows. Python opens and releases that one too.
    let mut chosen: Vec<(Key, Candidate, Shown)> = Vec::new();
    let mut refused: Vec<Key> = Vec::new();
    for (key, candidate) in order {
        vault.tree.check()?;
        if !listed(vault, &key.2, &candidate)? {
            continue;
        }
        let nothing = Shown { size: None, updated: None, header_type: None, revision: None };
        let shown = match candidate.look.class {
            Class::Refused => {
                vault.reported(&key.2)?;
                refused.push(key);
                continue;
            }
            Class::Unsafe => {
                vault.reported(&key.2)?;
                nothing
            }
            _ => shown(vault, &key.2, &candidate)?,
        };
        chosen.push((key, candidate, shown));
        if args.limit.is_some_and(|limit| chosen.len() > limit) {
            break;
        }
    }
    let truncated = args.limit.is_some_and(|limit| chosen.len() > limit);
    chosen.truncate(args.limit.unwrap_or(usize::MAX));
    let last = chosen.last().filter(|_| truncated).map(|(key, ..)| key.clone());
    if let Some(last) = &last {
        refused.retain(|key| key <= last);
    }

    let mut entries = Vec::new();
    let mut skipped = BTreeMap::new();
    let mut records = Vec::new();
    for ((_, _, path), candidate, shown) in chosen {
        let name = J::str(path.rsplit('/').next().unwrap_or_default());
        if candidate.look.class == Class::Unsafe {
            skipped.insert(path.clone(), J::obj([("name", name), ("path", J::Str(path)), ("code", J::str("UNSAFE_NAME"))]));
            continue;
        }
        let file = candidate.kind == Kind::File;
        let text = |text: Option<String>| text.map_or(J::Null, J::Str);
        let entry = J::obj([
            ("name", name),
            ("type", J::str(if file { "file" } else { "directory" })),
            ("path", J::str(path.as_str())),
            ("size_bytes", shown.size.map_or(J::Null, J::Int)),
            ("updated", text(shown.updated)),
            ("frontmatter_type", text(shown.header_type)),
        ]);
        if file {
            records.push(record(&path, shown.revision, &entry)?);
        }
        entries.push(entry);
    }

    let mut reply = Vec::new();
    if let Some(outcome) = outcome(skipped.len(), refused.len()) {
        reply.push(("outcome".to_owned(), J::Str(outcome)));
    }
    reply.push(("path".to_owned(), J::str(args.folder.as_str())));
    reply.push(("entries".to_owned(), J::Arr(entries)));
    if !skipped.is_empty() {
        let skipped = J::Arr(skipped.into_values().collect());
        reply.push(("diagnostics".to_owned(), J::obj([("skipped_entries", skipped)])));
    }
    if args.limit.is_some() {
        reply.push(("truncated".to_owned(), J::Bool(truncated)));
        let next = last.map(|last| J::Str(cursor(&args.folder, args.recursive, &last)));
        reply.push(("next_cursor".to_owned(), next.unwrap_or(J::Null)));
    }
    Ok((J::Obj(reply), records))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_cursor_reads_back_and_continues_no_other_listing() {
        for path in ["a", "ab", "abc", "Õhtu/Ülo \u{1f600} \"x\\"] {
            let key = (1, path.to_lowercase(), path.to_owned());
            let token = cursor("Notes", true, &key);
            assert_eq!(resumed(&token, "Notes", true, 4096), Some(key));
            assert_eq!(resumed(&token, "Notes", false, 4096), None);
            assert_eq!(resumed(&token, "Other", true, 4096), None);
            assert_eq!(resumed(&token, "Notes", true, 10), None);
            assert_eq!(resumed(&token[1..], "Notes", true, 4096), None);
        }
        for token in ["", "A", "*", "bm8"] {
            assert_eq!(resumed(token, "", false, 4096), None, "{token}");
        }
    }

    #[test]
    fn a_type_is_the_text_that_python_makes_of_its_value() {
        let read = |value: &str| header_type(format!("---\ntype: {value}\n---\nBody\n").as_bytes());
        for (value, text) in [
            ("note", Some("note")), ("5", Some("5")), ("0", None), ("yes", Some("True")), ("no", None), ("1.50", Some("1.5")),
            ("2026-01-02", Some("2026-01-02")), ("''", None), ("~", None), ("[]", None),
        ] {
            assert_eq!(read(value), Ok(text.map(str::to_owned)), "{value}");
        }
        for value in ["[a]", "{a: 1}", "2026-01-02 10:00:00", "*a"] {
            assert_eq!(read(value), Err(Reason::PageUnported), "{value}");
        }
        for page in ["", "type: a", "---\n---\n", "---\ntitle: [a\n---\n", "\u{feff}\u{feff}---\ntype: a\n---\n"] {
            assert_eq!(header_type(page.as_bytes()), Ok(None), "{page}");
        }
        for page in ["\u{feff}---\ntype: a\n---", "---\r\ntype: a\r\n---\r\nx"] {
            assert_eq!(header_type(page.as_bytes()), Ok(Some("a".to_owned())), "{page}");
        }
        assert_eq!(header_type(b"---\ntype: a\n---\n\xff"), Ok(None));
    }
}
