//! The edits of the pages that every save shares: `log.md` and the index pages.
//!
//! Each one gives the text that Python's editor gives (`indexes`). An edit is a list of cuts, and a page keeps every
//! byte outside them, so an edit can lose no other text. A page that Python's editor would tidy up on the way is
//! refused, because the two texts would then differ.

use std::ops::Range;

use super::{rotated, top_index, Body, Gain, SharedEdit};
use crate::save::Refusal;

/// `indexes.LOG_SEPARATOR`: new entries go right below it.
pub(super) const LOG_SEPARATOR: &str = "\n---\n";
/// `indexes.RECENT_ACTIVITY_CAP`.
pub const RECENT_CAP: usize = 50;

/// One change in a text: the `out` bytes at `at` go, and `put` comes in their place.
#[derive(Debug)]
pub(super) struct Cut {
    pub at: usize,
    pub out: usize,
    pub put: String,
}

/// `old` with `cuts` made. They stand in the order of the text and do not overlap.
pub(super) fn cut(old: &str, cuts: &[Cut]) -> Result<String, Refusal> {
    let mut new = String::with_capacity(old.len() + cuts.iter().map(|cut| cut.put.len()).sum::<usize>());
    let mut from = 0;
    for cut in cuts {
        new.push_str(old.get(from..cut.at).ok_or(Refusal::EdgeCheck)?);
        new.push_str(&cut.put);
        from = cut.at + cut.out;
    }
    new.push_str(old.get(from..).ok_or(Refusal::EdgeCheck)?);
    Ok(new)
}

/// The page after `edits`, one after the other, on the bytes `old`. `trim` goes from the pages of one save to the
/// next: what the log says of the lines that a capped list dropped. A log that would pass its bound is refused.
pub fn apply(edits: &[SharedEdit], old: &[u8], trim: &mut Option<String>) -> Result<Body, Refusal> {
    let text = edited(edits, old, trim)?;
    let is_logged = edits.iter().any(|edit| matches!(edit, SharedEdit::Log { .. }));
    if is_logged && rotated::older(&text).is_some() {
        return Err(Refusal::LogRotation);
    }
    Ok(Body(text.into_bytes()))
}

/// The text of `apply`, also where Python would move the oldest entries of the log.
pub(super) fn edited(edits: &[SharedEdit], old: &[u8], trim: &mut Option<String>) -> Result<String, Refusal> {
    let mut text = std::str::from_utf8(old).map_err(|_| Refusal::EdgeCheck)?.to_owned();
    if text.contains('\r') {
        return Err(Refusal::EdgeCheck); // Python edits with line feeds and puts the page's own endings back
    }
    for edit in edits {
        let cuts = match edit {
            SharedEdit::Log { heading, text: entry, names_trim } => {
                let trim = trim.as_deref().filter(|_| *names_trim).map(|trim| format!("\n\n{trim}"));
                log(&text, heading, &format!("{entry}{}", trim.unwrap_or_default()))?
            }
            SharedEdit::Recent { section, line } => top_index::recent(&text, section, line, trim)?,
            SharedEdit::Count { row } => vec![top_index::count(&text, row)?],
            SharedEdit::Heading { heading, row } => headed(&text, heading, row.as_deref()).ok_or(Refusal::EdgeCheck)?,
            SharedEdit::Capture { section, line, asked } => capture(&text, section, line, asked)?,
            SharedEdit::Folders { section, rows } => vec![folders(&text, section, rows)?],
            SharedEdit::Counted { row, value } => vec![top_index::counted(&text, row, value)?],
            SharedEdit::Rotate { into } => {
                let older = rotated::older(&text).filter(|(from, _)| rotated::holds(into, &text[*from..]));
                let (at, _) = older.ok_or(Refusal::BytesUnkept)?;
                vec![Cut { at, out: text.len() - at, put: String::new() }]
            }
        };
        text = cut(&text, &cuts)?;
    }
    Ok(text)
}

/// The page `old` with its new anchors, which stand in the order of the text.
pub fn anchored(gains: &[Gain], old: &[u8]) -> Result<Body, Refusal> {
    let text = std::str::from_utf8(old).map_err(|_| Refusal::EdgeCheck)?;
    let cuts: Vec<Cut> = gains.iter().map(|gain| Cut { at: gain.at, out: 0, put: gain.text.clone() }).collect();
    Ok(Body(cut(text, &cuts)?.into_bytes()))
}

fn log(old: &str, heading: &str, entry: &str) -> Result<Vec<Cut>, Refusal> {
    let at = old.find(LOG_SEPARATOR).ok_or(Refusal::EdgeCheck)? + LOG_SEPARATOR.len();
    Ok(vec![Cut { at, out: 0, put: format!("\n{heading}\n\n{entry}\n\n") }])
}

/// The bytes of the section below `header`, the header's own line included, up to the next section.
fn section<'a>(text: &'a str, header: &str) -> Option<(usize, &'a str)> {
    let from = text.find(header)?;
    let below = from + header.len();
    let to = text[below..].find("\n## ").map_or(text.len(), |at| below + at);
    Some((from, &text[from..to]))
}

/// Whether Python splits the text into lines at a line feed only. It joins them with line feeds.
fn has_plain_lines(text: &str) -> bool {
    !text.contains(['\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}', '\u{2029}'])
}

/// The new line on top of the section, and the oldest lines past the cap out (`_prepend_recent_capture`). Python looks
/// for the line before it writes the link as the page has it, so where the two differ it lists a page once more.
fn capture(old: &str, header: &str, line: &str, asked: &str) -> Result<Vec<Cut>, Refusal> {
    let (from, section) = section(old, header).ok_or(Refusal::EdgeCheck)?;
    let list = section.find("\n\n").ok_or(Refusal::EdgeCheck)? + 2;
    let rows: Vec<&str> = section[list..].split_inclusive('\n').collect();
    let bullets = rows.iter().take_while(|row| row.starts_with("- ")).count();
    let is_whole = rows.last().is_none_or(|row| row.ends_with('\n'));
    // Python would move a line of the list that stands below another line.
    if !is_whole || !has_plain_lines(section) || rows[bullets..].iter().any(|row| row.starts_with("- ")) {
        return Err(Refusal::EdgeCheck);
    }
    if rows.iter().any(|row| row.strip_suffix('\n') == Some(asked)) {
        return Ok(Vec::new());
    }
    let end = |count: usize| from + list + rows[..count].iter().map(|row| row.len()).sum::<usize>();
    let kept = bullets.min(RECENT_CAP - 1);
    let past = Cut { at: end(kept), out: end(bullets) - end(kept), put: String::new() };
    Ok(vec![Cut { at: from + list, out: 0, put: format!("{line}\n") }, past])
}

/// The section with these rows (`_replace_by_type_section`). Python writes the whole section from its counts, so any
/// other line in it is refused.
fn folders(old: &str, header: &str, rows: &[String]) -> Result<Cut, Refusal> {
    fn is_row(line: &str) -> bool {
        let row = line.strip_prefix("- ").and_then(|line| line.split_once(" — "));
        let pages = row.and_then(|(_, rest)| rest.strip_suffix(')')?.rsplit_once(" ("));
        pages.is_some_and(|(_, pages)| pages.parse::<u64>().is_ok())
    }
    let (at, section) = section(old, header).ok_or(Refusal::EdgeCheck)?;
    if !section[header.len()..].split('\n').all(|line| line.is_empty() || is_row(line)) {
        return Err(Refusal::EdgeCheck);
    }
    let below = &old[at + section.len()..];
    let blank = below.len() - below.trim_start_matches('\n').len();
    Ok(Cut { at, out: section.len() + blank, put: format!("{header}\n\n{}\n\n", rows.join("\n")) })
}

/// Where the first row `- <row>: <value>` of the text has its value. None for a text without one.
pub fn value_of(text: &str, row: &str) -> Option<Range<usize>> {
    let label = format!("- {row}: ");
    let mut from = 0;
    for line in text.split('\n') {
        if line.len() > label.len() && line.starts_with(&label) {
            return Some(from + label.len()..from + line.len());
        }
        from += line.len() + 1;
    }
    None
}

/// One more in the count of the heading and in the one of the row below it (`_refresh_notes_subindex_text`). None for a
/// page without the heading, or with an unreadable number.
fn headed(old: &str, heading: &str, row: Option<&str>) -> Option<Vec<Cut>> {
    fn more(line: &str, at: usize, label: &str) -> Option<Cut> {
        let digits = line.strip_prefix(label)?.strip_prefix(" (")?.split(')').next()?;
        let pages: u64 = digits.parse().ok()?;
        Some(Cut { at: at + label.len() + " (".len(), out: digits.len(), put: (pages + 1).to_string() })
    }
    let row = row.map(|row| format!("- {row}"));
    let (mut at, mut cuts) = (0, Vec::new());
    for line in old.split('\n') {
        if cuts.is_empty() {
            cuts.extend(more(line, at, heading));
        } else if line.starts_with('#') || cuts.len() > 1 {
            break;
        } else {
            cuts.extend(row.as_deref().and_then(|row| more(line, at, row)));
        }
        at += line.len() + 1;
    }
    (!cuts.is_empty()).then_some(cuts)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn changed(old: &str, edit: SharedEdit) -> Result<String, Refusal> {
        apply(&[edit], old.as_bytes(), &mut None).map(|body| String::from_utf8(body.bytes().to_vec()).unwrap())
    }

    /// An entry below older ones, or one that touches them, breaks the log's order or loses a line of it.
    #[test]
    fn a_log_entry_goes_on_top_and_the_old_log_stays_whole() {
        let old = "# Log\n\n---\n\n## [d1] note | A\n\nfirst\n\n---\n";
        let edit = || SharedEdit::Log { heading: "## [d2] note | B".into(), text: "second".into(), names_trim: true };
        let new = changed(old, edit()).unwrap();
        assert_eq!(new, "# Log\n\n---\n\n## [d2] note | B\n\nsecond\n\n\n## [d1] note | A\n\nfirst\n\n---\n");
        assert_eq!(new.replacen("\n## [d2] note | B\n\nsecond\n\n", "", 1), old);
        assert_eq!(changed("# Log\n", edit()), Err(Refusal::EdgeCheck), "no place for the entry");
        assert_eq!(changed("# Log\r\n\r\n---\r\n", edit()), Err(Refusal::EdgeCheck));
        let full = format!("# Log\n\n---\n{}", "x".repeat(rotated::ROTATE_BYTES));
        assert_eq!(changed(&full, edit()), Err(Refusal::LogRotation));
    }

    #[test]
    fn a_log_is_refused_only_when_the_next_entry_overflows() {
        let edit = || SharedEdit::Log { heading: "## [d] note | B".into(), text: "short".into(), names_trim: false };
        let one = "# Log\n---\n## [d] note | A\n\n";
        let added = changed(one, edit()).unwrap().len() - one.len();
        let log = format!("{one}{}", "x".repeat(rotated::ROTATE_BYTES - added - one.len()));
        let full = changed(&log, edit()).unwrap();
        assert_eq!(full.len(), rotated::ROTATE_BYTES);
        assert_eq!(changed(&full, edit()), Err(Refusal::LogRotation));
    }

    /// The hub names a project below each type. A count that goes up below another type, or not at all, is wrong for good.
    #[test]
    fn a_count_goes_up_in_its_heading_and_in_the_row_below_it() {
        let page = "# N\n\n### A \u{2014} x (y) (9)\n- P (0) \u{2014} d\n- P 2 (4)\n### B (1)\n- P (0) \u{2014} d\n- Q (3)\n";
        let counted = |heading: &str, row: Option<&str>| {
            changed(page, SharedEdit::Heading { heading: heading.into(), row: row.map(str::to_owned) })
        };
        let more = page.replacen("(9)", "(10)", 1).replacen("- P (0)", "- P (1)", 1);
        assert_eq!(counted("### A \u{2014} x (y)", Some("P")).unwrap(), more);
        assert_eq!(counted("### A \u{2014} x (y)", Some("Q")).unwrap(), page.replacen("(9)", "(10)", 1));
        assert_eq!(counted("### B", None).unwrap(), page.replacen("### B (1)", "### B (2)", 1));
        assert_eq!(counted("### C", None), Err(Refusal::EdgeCheck));
    }

    /// The line that falls off the index stays readable in the log. An entry without it loses that line for good.
    #[test]
    fn the_log_names_the_line_that_an_index_drops_in_the_same_save() {
        let row = |name: &str| format!("- 2026-03-01 — `{name}` (insight, mobile via evermatter) — \"{name}\"");
        let list = |last: &str| format!("## Recent\n{}{}\n", (row("x") + "\n").repeat(RECENT_CAP - 1), row(last));
        let entry = |names_trim| SharedEdit::Log { heading: "## [d] add | A".into(), text: "why".into(), names_trim };
        let logged = |last: &str, names_trim| {
            let mut trim = None;
            let line = SharedEdit::Recent { section: "## Recent".into(), line: row("new") };
            apply(&[line], list(last).as_bytes(), &mut trim)?;
            apply(&[entry(names_trim)], b"\n---\n", &mut trim)
        };
        let named = "(bottom entry drops off at cap-50; trimmed 1 this write — bottom was: - 2026-03-01 — `\u{f6}ld` \
                     (insight, mobile via evermatter) — \"\u{f6}ld\"…)";
        let whole = format!("\n---\n\n## [d] add | A\n\nwhy\n\n{named}\n\n");
        assert_eq!(logged("\u{f6}ld", true).unwrap().bytes(), whole.as_bytes());
        assert_eq!(logged("old", false).unwrap().bytes(), b"\n---\n\n## [d] add | A\n\nwhy\n\n");
        assert_eq!(logged("[[old]]", true), Err(Refusal::EdgeCheck));
    }

    /// Python writes the two generated parts of the index of sources. A line that it would move or drop is refused.
    #[test]
    fn a_new_source_is_listed_and_counted_in_its_folder() {
        let capture = |old: &str, asked: &str| {
            changed(old, SharedEdit::Capture { section: "## R".into(), line: "- c".into(), asked: asked.into() })
        };
        let captured = |old: &str| capture(old, "- folder/c");
        assert_eq!(captured("## R\n\n<!-- m -->\n").unwrap(), "## R\n\n- c\n<!-- m -->\n");
        assert_eq!(captured("## R\n\n- b\n<!-- m -->\n\n## S\n").unwrap(), "## R\n\n- c\n- b\n<!-- m -->\n\n## S\n");
        assert_eq!(captured("## R\n\n- c\n").unwrap(), "## R\n\n- c\n- c\n");
        assert_eq!(capture("## R\n\n- b\n- c\n", "- c").unwrap(), "## R\n\n- b\n- c\n");
        assert_eq!(captured("## R\n\n<!-- m -->\n- b\n"), Err(Refusal::EdgeCheck));
        let full = |tail: &str| format!("## R\n\n{}{tail}<!-- m -->\n", "- b\n".repeat(RECENT_CAP - 1));
        assert_eq!(captured(&full("- a\n")).unwrap(), full("").replacen("- b", "- c\n- b", 1));

        let rows = ["- Books — notes (2)", "- Ep — recaps (1)", "- Web — a (b) c (1)"].map(str::to_owned).to_vec();
        let foldered = |old: &str| changed(old, SharedEdit::Folders { section: "## T".into(), rows: rows.clone() });
        let whole = format!("## T\n\n{}\n\n", rows.join("\n"));
        assert_eq!(foldered("## T\n\n- Web — a (b) c (9)\n- Art — x (0)\n").unwrap(), whole);
        let below = format!("# I\n\n{whole}## S\n");
        assert_eq!(foldered(&below.replace("(2)", "(7)")).unwrap(), below);
        assert_eq!(foldered("## T\n\nwords\n"), Err(Refusal::EdgeCheck));
    }

    /// Two edits of one place, or a place outside the text, would lose text without a word.
    #[test]
    fn cuts_that_overlap_or_leave_the_text_are_refused() {
        let at = |at, out| Cut { at, out, put: "x".into() };
        assert_eq!(cut("abcd", &[at(1, 1), at(3, 0)]).unwrap(), "axcxd");
        for cuts in [vec![at(1, 2), at(2, 1)], vec![at(3, 0), at(1, 0)], vec![at(4, 1)], vec![at(9, 0)]] {
            assert_eq!(cut("abcd", &cuts), Err(Refusal::EdgeCheck), "{cuts:?}");
        }
        assert_eq!(cut("é", &[at(1, 0)]), Err(Refusal::EdgeCheck), "inside a character");
    }
}
