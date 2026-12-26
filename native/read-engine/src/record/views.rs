//! The queue of the pages that show a collection. Python renders and publishes them after the save; the save states only
//! which pages its rows made stale (`writer._pending_summary`, `_pending_basis`).

use std::fs::OpenOptions;
use std::io::Read;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

use rusqlite::{params, Connection, OptionalExtension};
use serde_json::Value;

use super::{header_value, Target};
use crate::note::{back, require};
use crate::protocol::Reason::CollectionShape;
use crate::save::Refusal;
use crate::sha256;
use crate::store::Control;
use crate::yaml::Y;

/// `summary.MAX_PAGES`.
const MAX_PAGES: usize = 16;
/// `vault.SLUG_MAX_LENGTH`.
const MAX_SLUG: usize = 100;
/// The largest page that is read to see whether it is the published one. Python's own bound is higher.
const MAX_PAGE_BYTES: u64 = 4 * 1024 * 1024;

/// `summary.page_paths`: the overview and a page for each saved view. The queue must hold exactly these pages: a view
/// that Python does not render, or whose page it still has to retire, is Python's.
pub fn pages(
    conn: &Connection, control: &Control, id: &str, source: &str, manifest: &str,
) -> Result<Vec<String>, Refusal> {
    let mut pages = vec![format!("{source}/_summary.md")];
    match header_value(manifest, "views", control)? {
        None | Some(Y::Null) => {}
        Some(Y::Map(views)) => {
            for (name, _) in &views {
                let page = format!("{source}/_view-{}.md", slug(name).ok_or_else(|| back(CollectionShape))?);
                require(!pages.contains(&page), CollectionShape)?;
                pages.push(page);
            }
        }
        Some(_) => return Err(back(CollectionShape)),
    }
    require(pages.len() <= MAX_PAGES, CollectionShape)?;
    let mut queued = conn.prepare(
        "SELECT path FROM projection_state WHERE path>=?1||'/' AND path<?1||'0' AND collection_id=?2 AND kind='summary'",
    )?;
    let queued = queued.query_map([source, id], |row| row.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
    require(queued.len() == pages.len() && queued.iter().all(|page| pages.contains(page)), CollectionShape)?;
    Ok(pages)
}

/// `vault.slugify_title` of a name whose letters need no transliteration.
fn slug(name: &str) -> Option<String> {
    let is_plain = |letter: char| letter.is_ascii_alphanumeric() || matches!(letter, ' ' | '-' | '_');
    let words = name.split(|letter: char| !letter.is_ascii_alphanumeric()).filter(|word| !word.is_empty());
    let slug = words.collect::<Vec<_>>().join("-").to_ascii_lowercase();
    (name.chars().all(is_plain) && (1..=MAX_SLUG).contains(&slug.len())).then_some(slug)
}

pub(super) fn history(manifest: &str) -> String {
    let folder = manifest.rsplit_once('/').expect("a manifest in a collection folder").0;
    format!("{folder}/_history.md")
}

/// Queue the pages of `target` for the state that its next generation holds, and its history.
pub fn queue(tx: &Connection, vault: &Path, target: &Target) -> Result<(), Refusal> {
    let id = &target.found.id;
    for page in &target.pages {
        pending(tx, vault, page, id, "summary", target.found.revision + 1)?;
    }
    pending(tx, vault, &history(&target.found.path), id, "history", 0)
}

fn pending(tx: &Connection, vault: &Path, page: &str, id: &str, kind: &str, version: i64) -> Result<(), Refusal> {
    let held = "SELECT pending_sha256,install_json FROM projection_state WHERE path=?";
    let held: Option<(Option<String>, Option<String>)> =
        tx.query_row(held, [page], |row| Ok((row.get(0)?, row.get(1)?))).optional()?;
    if let Some((Some(rendered), install)) = held {
        confirm(tx, vault, page, &rendered, install)?;
    }
    tx.execute(
        "INSERT INTO projection_state(path,collection_id,row_id,kind,pending_row_version,pending_sha256,state) \
         VALUES (?,?,NULL,?,?,NULL,'pending') ON CONFLICT(path) DO UPDATE SET \
         pending_row_version=excluded.pending_row_version,pending_sha256=NULL,state='pending'",
        params![page, id, kind, version],
    )?;
    Ok(())
}

/// Record that the page Python rendered is the one that is there, before its digest goes
/// (`writer._confirm_installed`). Otherwise the page would pass for one that somebody else wrote.
fn confirm(tx: &Connection, vault: &Path, page: &str, rendered: &str, install: Option<String>) -> Result<(), Refusal> {
    if let Some(install) = install.filter(|install| !install.is_empty()) {
        // An adoption that is not settled asks for more than the bytes (`views.confirm_target`).
        let install: Value = serde_json::from_str(&install).map_err(|_| back(CollectionShape))?;
        require(install.get("unresolved_target_provenance").is_none(), CollectionShape)?;
    }
    if read(vault, page).is_some_and(|bytes| sha256::hex_digest(&bytes) == rendered) {
        tx.execute(
            "UPDATE projection_state SET published_row_version=pending_row_version,published_sha256=pending_sha256 \
             WHERE path=?",
            [page],
        )?;
    }
    Ok(())
}

/// The bytes of a page, or none for one that is not a plain file in plain folders.
pub fn read(vault: &Path, page: &str) -> Option<Vec<u8>> {
    let mut at = vault.to_path_buf();
    let (folder, name) = page.rsplit_once('/')?;
    for part in folder.split('/') {
        at.push(part);
        if !at.symlink_metadata().ok()?.is_dir() {
            return None;
        }
    }
    let file = OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW).open(at.join(name)).ok()?;
    let size = file.metadata().ok().filter(|found| found.is_file() && found.len() <= MAX_PAGE_BYTES)?.len();
    let mut bytes = Vec::with_capacity(size as usize);
    file.take(MAX_PAGE_BYTES).read_to_end(&mut bytes).ok()?;
    Some(bytes)
}

#[cfg(test)]
mod tests {
    use super::slug;

    /// `vault.slugify_title` made the slugs. Another one would leave the page of a view stale.
    #[test]
    fn a_view_has_the_page_that_python_gives_it() {
        assert_eq!(slug("Due  this_Week -").as_deref(), Some("due-this-week"));
        assert_eq!(slug("Été"), None);
        assert_eq!(slug("--"), None);
    }
}
