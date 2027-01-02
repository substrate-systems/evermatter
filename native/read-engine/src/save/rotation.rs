//! A save whose line takes the log past its bound also moves the log's oldest entries to an archive page
//! (`vault.plan_log_content`).

use rusqlite::Connection;

use super::canonical::stored;
use super::plan::Write;
use super::Refusal;
use crate::derive::inputs::Inputs;
use crate::edge::text::rotated::{archive, Archive};
use crate::edge::text::{shared, SharedEdit};
use crate::model::PageRef;
use crate::protocol::Reason;

/// Add to `writes` the archive that the page `log` needs after its own edits among them, right before the log, and give
/// what Python tells of it. `token` names the archive. Without one the log's new text does.
pub fn rotate(
    store: &Connection,
    inputs: &Inputs,
    writes: &mut Vec<Write>,
    log: &str,
    token: Option<&str>,
) -> Result<Option<String>, Refusal> {
    let is_log = |write: &Write| matches!(write, Write::Shared { page, .. } if page.as_str() == log);
    let Some(at) = writes.iter().position(is_log) else { return Ok(None) };
    let (before, rest) = writes.split_at_mut(at);
    let held = |page: &PageRef| Ok::<_, Refusal>(stored(store, page)?.ok_or(Refusal::Conflict)?.body);
    // The log may name the lines that the index pages of this save dropped.
    let mut trim = None;
    for write in before {
        if let Write::Shared { page, edits } = write {
            shared::apply(edits, &held(page)?, &mut trim)?;
        }
    }
    let Some(Write::Shared { page, edits }) = rest.first_mut() else { return Ok(None) };
    let Some(Archive { page, older }) = archive(edits, &held(page)?, &mut trim, log, token)? else { return Ok(None) };
    let page = PageRef::new(page).ok_or(Reason::PageUnported)?;
    // Python takes a page there for the archive of this very save, from an attempt before this one.
    if stored(store, &page)?.is_some() || inputs.loose_files.contains(page.as_str()) {
        return Err(Refusal::LogRotation);
    }
    let Some((body, told)) = older else { return Ok(None) };
    edits.push(SharedEdit::Rotate { into: body.clone() });
    writes.insert(at, Write::Create { page, plain: None, body });
    Ok(Some(told))
}
