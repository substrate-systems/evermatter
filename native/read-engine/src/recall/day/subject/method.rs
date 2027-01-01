//! The page that holds how to capture in a collection, by its title and reference (`capture_method.resolve`).

use std::path::Path;

use serde_json::Value;

use rusqlite::OptionalExtension;

use super::super::super::text::unlinked;
use super::super::super::Recall;
use super::super::records::reach::identity;
use super::entry::Most;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::{present, py_strip};
use crate::skill;
use crate::yaml::Y;

/// `vault_skills.DISABLE_MODEL_INVOCATION`.
const DISABLE_MODEL: &str = "disable-model-invocation";

/// `vault_skills.USER_INVOCABLE`.
const USER_INVOCABLE: &str = "user-invocable";

/// The method as an entry shows it, and none for a page without a title. A name that is neither a memory reference nor
/// the path of a stored page is one that Python looks up among every title and every earlier path: it is refused.
pub fn shown(recall: &Recall, most: &Most, named: &str) -> Result<Option<(J, Record)>, Reason> {
    let named = py_strip(named);
    let inner = named.strip_prefix("[[").and_then(|inner| inner.strip_suffix("]]")).unwrap_or(named);
    let page = py_strip(inner.split(['|', '#']).next().unwrap_or_default());
    if page.is_empty() {
        return Ok(None);
    }
    let path = match identity(page)? {
        Some(id) => {
            // The store is the identity census in this lane. An ambiguous ref may still have one visible owner.
            let (mut owners, named) = recall.reader.owners(&id)?;
            match (owners.len(), named) {
                (0, false) => return Ok(None),
                (1, _) => owners.pop_first().ok_or(Reason::NotPorted)?,
                _ => return Err(Reason::NotPorted),
            }
        }
        None => stored(recall, page)?.ok_or(Reason::NotPorted)?,
    };
    if !path.ends_with(".md") || !recall.pages.speaks(&path)? {
        return Err(Reason::NotPorted);
    }
    if switched_off(recall, &path)? {
        return Ok(None);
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

/// `skill_block.identify` omits a recognised skill if its invocation keys or lifecycle switch it off.
fn switched_off(recall: &Recall, path: &str) -> Result<bool, Reason> {
    if !skill::is_file(path) || !recall.reader.state.loose_rule().authored(path) {
        return Ok(false);
    }
    recall.pages.lacks_refused_keys(path)?;
    if recall.reader.superseded(path)? {
        return Err(Reason::PageUnported);
    }
    let page = recall.reader.page(path)?.ok_or(Reason::PageUnported)?;
    let front = &page.frontmatter;
    if skill::name(front)?.is_none() {
        return Ok(false);
    }
    if matches!(front.get(DISABLE_MODEL), Some(Y::Bool(true))) && matches!(front.get(USER_INVOCABLE), Some(Y::Bool(false))) {
        return Ok(true);
    }
    let status = match front.get("status") {
        Some(Y::Str(status)) => Some(Value::String(status.clone())),
        _ => None,
    };
    Ok(!recall.states().live(status.as_ref())?)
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
    if paths.is_empty() {
        return crate::merged::owner(recall.reader.conn, id).map_err(&fail);
    }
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
