//! The activity log of a page and its revision envelope (`part: history`), which do not follow from the page alone.

use std::sync::OnceLock;

use regex::{Captures, Regex};
use rusqlite::OptionalExtension;

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::{py_strip, Reader};
use crate::{sha256, units};

// The activity log is shared by every page. Bound its scan independently of vault size.
const LOG_BYTES: i64 = 128 * 1024;
// The summaries that Python serves in one part (`page_log.PAGE_CHARS`). It serves a longer history with a continuation.
const PAGE_CHARS: usize = 24_000;

pub struct History {
    pub entries: J,
    pub revisions: Option<J>,
    pub log: Option<Record>,
}

pub fn history(reader: &Reader, path: &str, reference: Option<&str>) -> Result<History, Reason> {
    let refused = reader.fail(Reason::HistoryUnported);
    let managed = &reader.state.vault.managed_prefix;
    let title = path.strip_prefix(managed).and_then(|path| path.strip_suffix(".md")).ok_or(Reason::HistoryUnported)?;
    let log_path = format!("{managed}log.md");
    let metadata: Option<(i64, i64)> = reader.conn.query_row(
        "SELECT size, revision FROM store_pages INDEXED BY store_pages_meta WHERE path = ?",
        [&log_path],
        |row| Ok((row.get(0)?, row.get(1)?)),
    ).optional().map_err(&refused)?;
    let (entries, log) = match metadata {
        None => (Vec::new(), None),
        Some((size, revision)) if (0..=LOG_BYTES).contains(&size) => {
            let bytes: Vec<u8> = reader.conn.query_row(
                "SELECT body FROM store_pages WHERE path = ? AND length(body) = size",
                [&log_path],
                |row| row.get(0),
            ).map_err(&refused)?;
            let text = String::from_utf8(bytes).map_err(|_| Reason::HistoryUnported)?;
            // Path.read_text and the store reader both use universal newlines here.
            let entries = read_log(&text.replace("\r\n", "\n").replace('\r', "\n"), title, path, || {
                reader.control.stop_reason().map_or(Ok(()), Err)
            })?;
            let log = (!entries.is_empty()).then(|| Record {
                unit: log_path.clone(),
                path: log_path,
                revision,
                fragment: String::new(),
                whole: false,
            });
            (entries, log)
        }
        Some(_) => return Err(Reason::HistoryUnported),
    };

    let parent = reference.map_or_else(|| units::vault_ref(path), str::to_owned);
    let (_, rest) = parent.split_once("://").ok_or(Reason::HistoryUnported)?;
    // compiled_history.history_dir hashes the stored spelling, which survives the scheme rename.
    let digest = sha256::hex_digest(format!("exomem://{rest}").as_bytes());
    let prefix = format!("{managed}_Compiled/history/{digest}/");
    let upper = format!("{prefix}\u{10ffff}");
    let kept: bool = reader.conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM store_pages WHERE path >= ? AND path < ?)",
        [&prefix, &upper],
        |row| row.get(0),
    ).map_err(&refused)?;
    if kept {
        // The current page's release cannot admit a prior snapshot or its dependencies.
        return Err(Reason::HistoryUnported);
    }
    // The terminal filter drops revision_history if the current bytes bind no stable ref.
    let revisions = reference.map(|_| {
        J::obj([
            ("parent_ref", J::Str(parent)),
            ("unit_ref", J::Null),
            ("status", J::str("unavailable")),
            ("coverage", J::str("unverified")),
            ("returned", J::Int(0)),
            ("truncated", J::Bool(false)),
            ("continuation", J::Null),
            ("revisions", J::Arr(Vec::new())),
        ])
    });
    Ok(History { entries: J::Arr(entries), revisions, log })
}

fn read_log(text: &str, title: &str, path: &str, check: impl Fn() -> Result<(), Reason>) -> Result<Vec<J>, Reason> {
    static HEADER: OnceLock<Regex> = OnceLock::new();
    let header = HEADER.get_or_init(|| Regex::new(
        r"^## \[(\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}Z)?)\] ([\S&&[^\x1c-\x1f]]+) \| (.+)$"
    ).expect("activity log header"));
    let mut entries = Vec::new();
    let mut chars = 0;
    let mut pending: Option<(Captures<'_>, usize)> = None;
    let mut start = 0;
    for line in text.split_inclusive('\n') {
        check()?;
        if let Some(found) = header.captures(line.strip_suffix('\n').unwrap_or(line)) {
            if let Some((previous, end)) = pending.take() {
                chars += py_strip(&text[end..start]).chars().count();
                entries.push(log_entry(previous, &text[end..start], path, &check)?);
            }
            if py_strip(found.get(3).expect("title capture").as_str()) == title {
                pending = Some((found, start + line.len()));
            }
        }
        start += line.len();
    }
    if let Some((previous, end)) = pending {
        chars += py_strip(&text[end..]).chars().count();
        entries.push(log_entry(previous, &text[end..], path, &check)?);
    }
    if entries.len() > 1 && chars > PAGE_CHARS {
        return Err(Reason::HistoryUnported);
    }
    Ok(entries)
}

fn log_entry(
    header: Captures<'_>,
    body: &str,
    path: &str,
    check: &impl Fn() -> Result<(), Reason>,
) -> Result<J, Reason> {
    let summary = py_strip(body);
    let op = &header[2];
    local_text(op)?;
    if let Some((prose, payload)) = summary.split_once("\n```exomem-operation-v1\n") {
        // The operation fence written by vault.plan_log_entries can name the page already
        // being released. Keep its exact spelling, but decide every string, even duplicate keys.
        let title = path.rsplit('/').next().and_then(|leaf| leaf.strip_suffix(".md")).ok_or(Reason::HistoryUnported)?;
        local_text(&prose.replace(&format!("\"{title}\""), ""))?;
        let payload = payload.strip_suffix("\n```").ok_or(Reason::HistoryUnported)?;
        let value = serde_json::from_str::<J>(payload).map_err(|_| Reason::HistoryUnported)?;
        if !matches!(value, J::Obj(_)) {
            return Err(Reason::HistoryUnported);
        }
        local_operation(&value, path, check)?;
    } else {
        local_text(summary)?;
    }
    Ok(J::obj([("date", J::str(&header[1])), ("op", J::str(op)), ("summary", J::str(summary))]))
}

fn local_text(text: &str) -> Result<(), Reason> {
    if text.contains("[[") || text.contains(['/', '\\', '`', '<', '"', '“', '”'])
        || text.to_ascii_lowercase().contains(".md")
    {
        return Err(Reason::HistoryUnported);
    }
    Ok(())
}

fn local_operation(value: &J, path: &str, check: &impl Fn() -> Result<(), Reason>) -> Result<(), Reason> {
    check()?;
    match value {
        J::Str(text) if text != path => local_text(text)?,
        J::Arr(items) => {
            for item in items {
                local_operation(item, path, check)?;
            }
        }
        J::Obj(entries) => {
            for (key, value) in entries {
                local_text(key)?;
                local_operation(value, path, check)?;
            }
        }
        _ => {}
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::store::Control;

    #[test]
    fn history_ends_at_the_next_header_even_when_it_names_another_page() {
        let log = concat!(
            "## [2026-03-04T11:12:13Z] edit | Dial\n\n  New.\n",
            "## [2026-03-04] save | Other\n\nOther text.\n",
            "## [２０２６-０３-０４] edit | Dial \t\n\nOld.\n",
        );
        let actual = read_log(log, "Dial", "Notes/Dial.md", || Ok(())).unwrap();
        assert_eq!(actual, [
            J::obj([("date", J::str("2026-03-04T11:12:13Z")), ("op", J::str("edit")), ("summary", J::str("New."))]),
            J::obj([("date", J::str("２０２６-０３-０４")), ("op", J::str("edit")), ("summary", J::str("Old."))]),
        ]);
    }

    #[test]
    fn history_checks_the_deadline_even_in_another_pages_entry() {
        let control = Control::after(3);
        let text = "## [2026-03-04] edit | Other\n\nTwo\nlines";
        assert_eq!(
            read_log(text, "Dial", "Notes/Dial.md", || control.stop_reason().map_or(Ok(()), Err)),
            Err(Reason::Deadline)
        );
    }

    #[test]
    fn history_with_a_link_in_a_matching_summary_needs_its_own_release_proof() {
        let log = "## [2026-03-04] edit | Dial\n\nSee [[Other]]";
        assert_eq!(read_log(log, "Dial", "Notes/Dial.md", || Ok(())), Err(Reason::HistoryUnported));
        assert_eq!(read_log(log, "Unrelated", "Notes/Unrelated.md", || Ok(())), Ok(Vec::new()));
    }

    #[test]
    fn history_provenance_can_name_only_the_page_it_reads() {
        let path = "Notes/Dial.md";
        let header = "## [2026-03-04] edit | Dial";
        let log = |payload: &str| format!(
            "{header}\n\n> Adjusted \"Dial\".\n\n```exomem-operation-v1\n{payload}\n```"
        );
        let local = log(r#"{"path":"Notes/Dial.md"}"#);
        let entries = read_log(&local, "Dial", path, || Ok(())).unwrap();
        assert_eq!(entries[0].get("summary"), Some(&J::str(&local[header.len() + 2..])));
        let foreign = log(r#"{"path":"Notes/Other.md","path":"Notes/Dial.md"}"#);
        assert_eq!(read_log(&foreign, "Dial", path, || Ok(())), Err(Reason::HistoryUnported));
    }
}
