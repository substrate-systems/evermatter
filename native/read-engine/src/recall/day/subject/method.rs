//! The page that holds how to capture in a collection, by its title and reference (`capture_method.resolve`).

use std::path::Path;

use rusqlite::OptionalExtension;
use serde_json::Value;

use super::super::super::state::States;
use super::super::super::text::unlinked;
use super::super::super::Recall;
use super::super::records::reach::identity;
use super::entry::Most;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::present;

/// `vault_skills.SKILL_FILE`.
const SKILL: &str = "SKILL.md";

/// The method as an entry shows it, and none for a page without a title. A name that is neither a memory reference nor
/// the path of a stored page is one that Python looks up among every title and every earlier path: it is refused.
pub fn shown(recall: &Recall, most: &Most, named: &str) -> Result<Option<(J, Record)>, Reason> {
    let inner = named.strip_prefix("[[").and_then(|inner| inner.strip_suffix("]]")).unwrap_or(named);
    let page = inner.split(['|', '#']).next().unwrap_or_default().trim_matches(crate::fold::is_space);
    if page.is_empty() {
        return Ok(None);
    }
    let path = match identity(page)? {
        Some(id) => at(recall, &id)?.ok_or(Reason::NotPorted)?,
        None => stored(recall, page)?.ok_or(Reason::NotPorted)?,
    };
    if !path.ends_with(".md") || !recall.pages.speaks(&path)? {
        return Err(Reason::NotPorted);
    }
    if path.rsplit('/').next() == Some(SKILL) {
        let front = recall.reader.stored_frontmatter(&path)?.ok_or(Reason::PageUnported)?;
        let front: Value = serde_json::from_str(&front).map_err(|_| Reason::PageUnported)?;
        let states = States { reader: recall.reader, pages: recall.pages, rules: &recall.frame.states };
        // Python leaves out a skill that is switched off, and reads the vault's own statuses to say so.
        if !states.live(front.get("status"))? {
            return Err(Reason::NotPorted);
        }
    }
    let written = recall.pages.written_title(&path)?;
    let title = recall.pages.page(&path)?.title.clone();
    if written.is_some_and(|written| written.trim_matches(crate::fold::is_space) != title) {
        return Err(Reason::PageUnported);
    }
    let title = unlinked(&title);
    let reference = owner(recall, &path)?.map_or_else(|| path.clone(), |id| format!("evermatter://memory/{id}"));
    if title.is_empty() || reference.chars().count() > most.reference_chars {
        return Ok(None);
    }
    let record = Record {
        unit: reference.clone(),
        revision: recall.pages.revision(&path)?,
        fragment: title.clone(),
        path,
        whole: false,
    };
    let title = match title.char_indices().nth(most.title_chars) {
        None => title,
        Some(_) => {
            let kept: String = title.chars().take(most.title_chars - 1).collect();
            format!("{}\u{2026}", kept.trim_end_matches(crate::fold::is_space))
        }
    };
    Ok(Some((J::obj([("title", J::str(title)), ("read_ref", J::str(reference))]), record)))
}

/// The one page with this identity (`_LinkProjector.page_with_identity`).
pub fn at(recall: &Recall, id: &str) -> Result<Option<String>, Reason> {
    let fail = recall.reader.fail(Reason::StoreError);
    let mut statement = recall
        .reader
        .conn
        .prepare_cached("SELECT path FROM identities WHERE status='valid' AND exomem_id=? LIMIT 2")
        .map_err(&fail)?;
    let paths = statement.query_map([id], |row| row.get(0)).map_err(&fail)?;
    let mut paths: Vec<String> = paths.collect::<Result<_, _>>().map_err(&fail)?;
    Ok(paths.pop().filter(|_| paths.is_empty()))
}

fn owner(recall: &Recall, path: &str) -> Result<Option<String>, Reason> {
    recall
        .reader
        .conn
        .prepare_cached("SELECT exomem_id FROM identities WHERE status='valid' AND path=?")
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(recall.reader.fail(Reason::StoreError))
}

/// `get_page.spellings`: the path as written, and then the path below the managed folder.
fn stored(recall: &Recall, page: &str) -> Result<Option<String>, Reason> {
    if page.contains(['\\', '%', ':']) || page.starts_with('/') || page.split('/').any(|part| part.starts_with('.')) {
        return Err(Reason::NotPorted);
    }
    let file = page.rsplit('/').next().unwrap_or_default();
    let page = if file.contains('.') { page.to_owned() } else { format!("{page}.md") };
    let vault = &recall.reader.state.vault;
    let below = (!page.starts_with(&vault.managed_prefix)).then(|| format!("{}{page}", vault.managed_prefix));
    for path in [Some(page), below].into_iter().flatten() {
        let held = recall
            .reader
            .conn
            .prepare_cached("SELECT EXISTS(SELECT 1 FROM store_pages WHERE path=?)")
            .and_then(|mut statement| statement.query_row([&path], |row| row.get(0)))
            .map_err(recall.reader.fail(Reason::StoreError))?;
        if held {
            return Ok(Some(path));
        }
        // A file that the store does not hold is a page to Python.
        if present(&Path::new(&vault.root).join(&path))? {
            return Err(Reason::NotPorted);
        }
    }
    Ok(None)
}
