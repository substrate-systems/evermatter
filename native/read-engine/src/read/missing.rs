//! The refusal of a read whose page names nothing (`get_page.prepare_page_read`, worded by `cli_ops.error_dict`).
//!
//! `page_names.resolve_page` takes a name as a path, a short id, the name that a page left, a title, a file name and a
//! bare id. The refusal says that no page exists, so it is served only when each of these finds nothing in the state
//! that Python would read. Every doubt hands the read back, and what costs little is asked first.

use std::collections::BTreeSet;
use std::fs;
use std::io;
use std::path::Path;

use unicode_normalization::UnicodeNormalization;

use crate::fold;
use crate::json::J;
use crate::listing;
use crate::loose::Files;
use crate::protocol::{Reason, Reply, Request, Status, Timings};

use super::{Admitted, HEAD_CHARS, Reader, State};

/// The longest file or folder name that this port looks up, in bytes: a file system can refuse a longer one, and Python
/// then takes the name for something else.
const LONGEST_NAME: usize = 200;
/// The hexadecimal digits of an UUID.
const UUID_DIGITS: usize = 32;
/// How many names of a folder are read between two looks at the deadline.
const STRIDE: usize = 256;

/// Whether no path can be at the name: it is empty, or it climbs with `..`. Python refuses it as an identifier once no
/// title answers (`page_names.resolve_reference`).
pub(super) fn no_path(page: &str) -> bool {
    page.is_empty() || (page.contains('/') && page.split('/').any(|segment| segment == ".."))
}

/// The refusal of the read, proven in this window.
pub(super) fn refusal(
    request: &Request, reader: &Reader, admitted: &Admitted, revision: Option<i64>,
) -> Result<Reply, Reason> {
    let (state, page) = (reader.state, admitted.page.as_str());
    let reason = if no_path(page) {
        if !page.is_empty() {
            plain(page, state)?;
            unnamed(reader, admitted)?;
        }
        "Memory identifier is unavailable.".to_owned()
    } else {
        plain(page, state)?;
        nowhere(reader, page)?;
        unnamed(reader, admitted)?;
        // `get_page.missing_path_for`: the caller's own spelling, with the extension.
        format!("File does not exist: {}.md.", page.strip_suffix(".md").unwrap_or(page))
    };
    let message = format!("{reason} {} Nothing was read or changed.", state.names.not_found);
    let block = J::obj([("code", J::str("NOT_FOUND")), ("message", J::Str(message))]);
    Ok(refused(request, J::obj([("error", block)]), revision))
}

/// The reply that says why Python reads no page.
pub(super) fn refused(request: &Request, reply: J, revision: Option<i64>) -> Reply {
    Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records: Vec::new(),
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    }
}

/// Python takes the name for nothing but a name, and says it again as it is. It collapses the spaces of a refusal's
/// text, and a dotted file needs an explicit `.md` to keep the ordinary Markdown lookup.
fn plain(page: &str, state: &State) -> Result<(), Reason> {
    let named = page.strip_suffix(".md").unwrap_or(page);
    let plain = |segment: &str| segment == ".." || super::plain_segment(segment);
    let mut segments = named.rsplit('/');
    let leaf = segments.next().unwrap_or_default();
    let dotted = page.ends_with(".md") && !no_path(page) && !leaf.starts_with('_') && super::plain_file(leaf, state);
    if named.contains("  ")
        || leaf.len() > LONGEST_NAME
        || !(plain(leaf) || dotted)
        || !segments.all(|segment| plain(segment) && segment.len() <= LONGEST_NAME)
    {
        return Err(Reason::NameUnresolved);
    }
    Ok(())
}

/// No page has the name as its title, its file name, a name that it left or its id.
fn unnamed(reader: &Reader, admitted: &Admitted) -> Result<(), Reason> {
    let (state, page) = (reader.state, admitted.page.as_str());
    let found = Err(Reason::NameUnresolved);
    let named = page.strip_suffix(".md").unwrap_or(page);
    // Python answers that the rows lag, and not that no page exists, while they do (`commands._page_read_error`).
    let waits = "SELECT EXISTS(SELECT 1 FROM store_derivation_queue)";
    if reader.conn.query_row(waits, [], |row| row.get(0)).map_err(reader.fail(Reason::StoreError))? {
        return Err(Reason::DerivationBehind);
    }
    reader.titles_whole()?;
    let title = fold::title_key(page).ok_or(Reason::NameUnresolved)?;
    let stem = named.rsplit('/').next().unwrap_or_default();
    let bare = !named.contains('/');
    if !reader.paths("SELECT path FROM wikilink_keys WHERE title_key = ?", &title)?.is_empty()
        || (bare && !reader.paths("SELECT path FROM wikilink_keys WHERE stem_key = ?", stem)?.is_empty())
        || left(reader, named)?
        || (bare && identifies(reader, named)?)
    {
        return found;
    }
    let live = || !reader.control.late();
    let listed;
    let files = match &admitted.loose {
        Some(files) => files,
        // A refusal is not worth a walk of the whole vault: it can take longer than the read may.
        None if !listing::KEPT.is_kept() => return found,
        None => {
            listed = Files::list(&state.loose_rule(), admitted.deadline)?;
            &listed
        }
    };
    if files.titled(&title, &live)? || (bare && files.filed(stem)) { found } else { Ok(()) }
}

/// Whether a page left a path with this name or this file name (`vault.prior_path_pages`, `vault.prior_stem_pages`).
/// Only a bare name asks the prior-stem index. A candidate's liveness and visibility are still Python's to judge.
fn left(reader: &Reader, named: &str) -> Result<bool, Reason> {
    // A store that an older build set up has no such table yet, and Python then finds no claim.
    if !reader.has_table("prior_paths")? {
        return Ok(false);
    }
    let claim = |row: &rusqlite::Row<'_>| row.get(0);
    let found = if named.contains('/') {
        let sql = "SELECT EXISTS(SELECT 1 FROM prior_paths \
                   WHERE prior_path IN (?1, ?1 || '.md', ?2 || ?1, ?2 || ?1 || '.md'))";
        reader.conn.query_row(sql, [named, &reader.state.vault.managed_prefix], claim)
    } else {
        let sql = "SELECT EXISTS(SELECT 1 FROM prior_paths WHERE prior_stem = ?)";
        reader.conn.query_row(sql, [named], claim)
    };
    found.map_err(reader.fail(Reason::StoreError))
}

/// Whether the bare name may be an id (`page_names._page_of_stored_id`): a head that some page's id has, or the text of
/// an UUID as Python's `uuid.UUID` takes it, with any of its marks left out.
fn identifies(reader: &Reader, named: &str) -> Result<bool, Reason> {
    let digits: Vec<char> = named.chars().filter(|c| *c != '-').collect();
    let digit = |c: &char| c.is_ascii_hexdigit() || matches!(c, '_' | '+' | ' ' | 'x' | 'X') || !c.is_ascii();
    if digits.len() == UUID_DIGITS && digits.iter().all(digit) {
        if digits.iter().any(|c| !c.is_ascii_hexdigit()) {
            return Ok(true);
        }
        // The UUID parser discards hyphens and emits lower-case hex in the same form as the identity index.
        let mut id = String::with_capacity(UUID_DIGITS + 4);
        for (at, digit) in digits.into_iter().enumerate() {
            if matches!(at, 8 | 12 | 16 | 20) {
                id.push('-');
            }
            id.push(digit.to_ascii_lowercase());
        }
        return reader.owners(&id).map(|(_owners, named)| named);
    }
    if named.len() != HEAD_CHARS || !named.chars().all(|c| c.is_ascii_lowercase() || ('2'..='7').contains(&c)) {
        return Ok(false);
    }
    let (leading, end) = super::head_range(named);
    let ids: BTreeSet<String> = reader.ids_in(&leading, &end)?;
    Ok(ids.iter().any(|id| super::id_head(Some(id), "") == named))
}

/// Nothing is at a path that the name spells, and no rule of the vault takes the path for something else.
fn nowhere(reader: &Reader, page: &str) -> Result<(), Reason> {
    let state = reader.state;
    let root = Path::new(&state.vault.root);
    let skipped = |segment: &str| {
        state.scan_skip.names.iter().any(|name| name == segment)
            || state.scan_skip.prefixes.iter().any(|prefix| segment.starts_with(prefix.as_str()))
    };
    if page.split('/').any(|segment| super::device_name(segment, state) || skipped(segment)) {
        return Err(Reason::NameUnresolved);
    }
    let file = format!("{}.md", page.strip_suffix(".md").unwrap_or(page));
    for path in super::spellings(page, state) {
        let below = path.strip_prefix(&state.vault.managed_prefix).unwrap_or(&path);
        // A path in a collection layer can name a row, or a collection that was moved.
        if super::layered(&path, state) != Some(false) || super::reserved(&path, below, state) || reader.stored(&path)? {
            return Err(Reason::NameUnresolved);
        }
        super::no_symlinks(state, &path)?;
        match fs::symlink_metadata(root.join(&path)) {
            // The name resolver only selects files. A directory at the unsuffixed spelling cannot replace the
            // Markdown spelling that the direct read opens.
            Ok(meta) if meta.is_dir() && !path.ends_with(".md") => {}
            Ok(_) => return Err(Reason::NameUnresolved),
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(_) => return Err(Reason::VaultLayout),
        }
    }
    unspelled_otherwise(reader, state, &file)
}

/// No file in the folder has the same name in another Unicode form (`reserved_paths.resolve_physical_relative`), which
/// Python would open.
fn unspelled_otherwise(reader: &Reader, state: &State, file: &str) -> Result<(), Reason> {
    let (folder, leaf) = file.rsplit_once('/').unwrap_or(("", file));
    let listed = match fs::read_dir(Path::new(&state.vault.root).join(folder)) {
        Ok(listed) => listed,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(_) => return Err(Reason::VaultLayout),
    };
    for (at, entry) in listed.enumerate() {
        if at % STRIDE == 0 {
            reader.control.stop_reason().map_or(Ok(()), Err)?;
        }
        let name = entry.map_err(|_| Reason::VaultLayout)?.file_name();
        match name.to_str() {
            Some(name) if name.is_ascii() || !name.nfkc().eq(leaf.chars()) => {}
            _ => return Err(Reason::NameUnresolved),
        }
    }
    Ok(())
}
