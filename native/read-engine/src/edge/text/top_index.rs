//! The vault's index page, in which people write too (`indexes._TopIndex`).
//!
//! Python reads its headings and lists as Markdown does, and changes only rows that a save wrote.

use std::ops::Range;
use std::sync::LazyLock;

use regex::Regex;

use super::shared::{Cut, RECENT_CAP};
use crate::derive::markdown::{Kind, Token};
use crate::note::edited::{headings, parsed, Heading};
use crate::save::Refusal;

/// The section whose rows come first (`indexes.INDEX_COUNTS_HEADER`).
const COUNTS: &str = "## Counts";
/// How much of a dropped line the log names.
const TRIM_CHARS: usize = 120;

struct Page<'a> {
    text: &'a str,
    /// Where each line starts.
    starts: Vec<usize>,
    headings: Vec<Heading>,
    tokens: Vec<Token>,
}

/// An entry of a list that stands in no other list: its first line, and the line after its last.
struct Item(usize, usize);

impl<'a> Page<'a> {
    fn of(text: &'a str) -> Self {
        let starts = std::iter::once(0).chain(text.match_indices('\n').map(|(at, _)| at + 1)).collect();
        let tokens = parsed(text, true);
        Page { text, starts, headings: headings(&tokens), tokens }
    }

    fn offset(&self, line: usize) -> usize {
        self.starts.get(line).copied().unwrap_or(self.text.len())
    }

    fn line(&self, line: usize) -> &'a str {
        let whole = &self.text[self.offset(line)..self.offset(line + 1)];
        whole.strip_suffix('\n').unwrap_or(whole)
    }

    /// The lines below `header`, or below the heading nearest to it that a person made of it.
    fn section(&self, header: &str) -> Option<Range<usize>> {
        let title = header.strip_prefix("## ").unwrap_or(header);
        let remark = format!("{title} (");
        let named = self.headings.iter().filter(|held| held.level >= 2 && held.title.starts_with(title));
        let held = named.min_by_key(|held| (held.title != title, held.level != 2, !held.title.starts_with(&remark)))?;
        let next = self.headings.iter().find(|next| next.line > held.line && next.level <= held.level);
        Some(held.end..next.map_or(self.starts.len(), |next| next.line))
    }

    fn items(&self, section: &Range<usize>) -> Vec<Item> {
        let items = self.tokens.iter().filter(|token| token.kind == Kind::ItemOpen && token.level == 1);
        let placed = items.filter_map(|token| token.map.map(|(first, stop)| Item(first, stop)));
        placed.filter(|item| section.contains(&item.0)).collect()
    }

    /// What an entry says on its first line, without the mark of its list.
    fn said(&self, item: &Item) -> &'a str {
        let line = self.line(item.0).trim_start_matches(BLANKS);
        let marked = line.trim_start_matches(|c: char| c.is_ascii_digit());
        marked.get(1..).unwrap_or_default().trim_matches(BLANKS)
    }

    /// Whether a save wrote the entry and nobody added to it.
    fn is_untouched(&self, item: &Item) -> bool {
        is_written(self.line(item.0)) && is_blank(&self.text[self.offset(item.0 + 1)..self.offset(item.1)])
    }

    /// `insert_rows`: one more row above `first`, or right below the heading of the section.
    fn with_row(&self, section: &Range<usize>, first: Option<&Item>, row: &str) -> Cut {
        let is_deep = |line: &str| ["  ", "\t", " \t"].iter().any(|blank| line.starts_with(blank));
        if let Some(first) = first.filter(|first| !is_deep(self.line(first.0))) {
            return Cut { at: self.offset(first.0), out: 0, put: format!("{row}\n") };
        }
        let at = self.offset(section.start);
        let above = if self.text[..at].ends_with('\n') { "\n" } else { "\n\n" };
        // The new row would take in an indented block below it, and an empty comment keeps them apart.
        let mut below = (section.start..self.starts.len()).map(|line| self.line(line)).filter(|line| !is_blank(line));
        let apart = if below.next().is_some_and(is_deep) { "\n<!-- -->\n" } else { "" };
        let end = if matches!(self.text.as_bytes().get(at), None | Some(b'\n')) { "" } else { "\n" };
        Cut { at, out: 0, put: format!("{above}{row}\n{apart}{end}") }
    }

    fn instead(&self, item: &Item, row: String) -> Cut {
        Cut { at: self.offset(item.0), out: self.line(item.0).len(), put: row }
    }
}

const BLANKS: [char; 2] = [' ', '\t'];

fn is_blank(text: &str) -> bool {
    text.trim_matches([' ', '\t', '\n']).is_empty()
}

/// Whether a row is as a save wrote it, with nothing added after its end (`indexes._is_written_row`).
fn is_written(row: &str) -> bool {
    static FORMS: LazyLock<[Regex; 4]> = LazyLock::new(|| {
        let tag = r#"(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"#;
        [
            "^- [0-9]{4}-[0-9]{2}-[0-9]{2} — `".to_owned(),
            r#"^[^`]+ via (?:evermatter|exomem)\) — ""#.to_owned(),
            format!(r"; tags: \[{tag}(?:, {tag})*\]$"),
            [
                r"` \((?:evidence, [^`]+ via (?:evermatter|exomem)|Tier 2 create|adoption manifest)\)$",
                r"` \(adoption manifest\) — saved scan-first existing-vault report$",
                r"/` \(imported sources\) - copied [0-9]+ selected file\(s\) with original path/hash provenance$",
            ]
            .join("|"),
        ]
        .map(|form| Regex::new(&form).expect("a fixed pattern"))
    });
    let [start, title, tags, untitled] = &*FORMS;
    if !start.is_match(row) {
        return false;
    }
    let notes = row.match_indices("` (").map(|(at, mark)| &row[at + mark.len()..]);
    let mut titled = notes.filter(|note| !note.starts_with("evidence, "));
    match titled.find_map(|note| Some(&note[title.find(note)?.end()..])) {
        Some(rest) => tags.replace(rest, "").ends_with('"'),
        None => untitled.is_match(row),
    }
}

/// The new line on top of the recent ones, and the oldest ones past the cap out (`_recent_activity_edits`). A line that
/// a person wrote or added to is neither counted nor dropped.
pub(super) fn recent(old: &str, header: &str, row: &str, trim: &mut Option<String>) -> Result<Vec<Cut>, Refusal> {
    let new = row.strip_prefix("- ").filter(|_| !row.contains(['\n', '\r'])).ok_or(Refusal::EdgeCheck)?;
    let page = Page::of(old);
    let Some(section) = page.section(header) else { return Ok(Vec::new()) };
    let items = page.items(&section);
    if items.iter().any(|item| page.said(item) == new) {
        return Ok(Vec::new());
    }
    let mut cuts = vec![page.with_row(&section, items.first(), row)];
    let untouched: Vec<&Item> = items.iter().filter(|item| page.is_untouched(item)).collect();
    let dropped = untouched.get(RECENT_CAP - 1..).filter(|_| is_written(row)).unwrap_or_default();
    if let Some(first) = dropped.first() {
        let first: String = page.line(first.0).chars().take(TRIM_CHARS).collect();
        if first.contains("[[") {
            return Err(Refusal::EdgeCheck); // Python takes the link's marks out for the log
        }
        *trim = Some(format!(
            "(bottom entry drops off at cap-{RECENT_CAP}; trimmed {} this write — bottom was: {first}…)",
            dropped.len()
        ));
    }
    cuts.extend(dropped.iter().map(|item| {
        let at = page.offset(item.0);
        Cut { at, out: page.offset(item.0 + 1) - at, put: String::new() }
    }));
    Ok(cuts)
}

/// Another number, and what it is made of, in the row `- <row>: <number>` (`_count_edits`): the first one in the section
/// of the counts, or else anywhere. Python adds a row that is missing.
pub(super) fn counted(old: &str, row: &str, value: &str) -> Result<Cut, Refusal> {
    let total = format!(r"^- {}: [0-9]+(?: \(.*: [0-9]+\))?[ \t]*$", regex::escape(row));
    let total = Regex::new(&total).map_err(|_| Refusal::EdgeCheck)?;
    let page = Page::of(old);
    let section = page.section(COUNTS).unwrap_or_default();
    let items = page.items(&(0..page.starts.len()));
    let held = items.iter().filter(|item| total.is_match(page.line(item.0)));
    let held = held.min_by_key(|item| !section.contains(&item.0)).ok_or(Refusal::EdgeCheck)?;
    Ok(page.instead(held, format!("- {row}: {value}")))
}

/// One more in the row `- <row>: <number>`. Python counts all pages anew, so a page where that row is not the only one
/// goes back to it.
pub(super) fn count(old: &str, row: &str) -> Result<Cut, Refusal> {
    let label = format!("- {row}: ");
    let page = Page::of(old);
    let number = |item: &Item| -> Option<u64> {
        let digits = page.line(item.0).strip_prefix(&label)?.trim_end_matches(BLANKS);
        digits.bytes().all(|b| b.is_ascii_digit()).then(|| digits.parse().ok())?
    };
    let items = page.items(&(0..page.starts.len()));
    let mut held = items.iter().filter_map(|item| Some((item, number(item)?)));
    match (held.next(), held.next()) {
        (Some((item, number)), None) => Ok(page.instead(item, format!("{label}{}", number + 1))),
        _ => Err(Refusal::EdgeCheck),
    }
}

#[cfg(test)]
mod tests {
    use super::super::{shared, SharedEdit};
    use super::*;

    fn changed(old: &str, edit: SharedEdit) -> Result<String, Refusal> {
        shared::apply(&[edit], old.as_bytes(), &mut None).map(|body| String::from_utf8(body.bytes().to_vec()).unwrap())
    }

    fn recently(old: &str, line: &str) -> Result<String, Refusal> {
        changed(old, SharedEdit::Recent { section: "## Recent".into(), line: line.into() })
    }

    /// The line of the page `name` as a save of a note writes it.
    fn row(name: impl std::fmt::Display) -> String {
        format!("- 2026-03-01 — `Notes/{name}` (insight, mobile via evermatter) — \"{name}\"")
    }

    fn list(rows: impl Iterator<Item = String>) -> String {
        rows.map(|row| row + "\n").collect()
    }

    /// Only a line that a save wrote may go, and every other byte stays.
    #[test]
    fn a_recent_line_goes_on_top_and_only_the_oldest_falls_off() {
        let page = |rows: &str| format!("# I\n\n## Recent\n\n<!-- c -->\n{rows}\n\n## Counts\n- Notes: 6\n");
        let rows = |from: usize, to: usize| list((from..to).rev().map(row));
        assert_eq!(recently(&page(&rows(0, 3)), &row(3)).unwrap(), page(&rows(0, 4)));
        assert_eq!(recently(&page(&rows(0, RECENT_CAP)), &row(50)).unwrap(), page(&rows(1, RECENT_CAP + 1)));
        assert_eq!(recently(&page(&rows(0, 60)), &row(60)).unwrap(), page(&rows(11, 61)));
        assert_eq!(recently(&page(&rows(0, 3)), &row(1)).unwrap(), page(&rows(0, 3)), "it is listed already");
        assert_eq!(recently("# I\n", &row(2)).unwrap(), "# I\n", "a page without the section stays");
        assert_eq!(recently("## Recent\n", &row(2)).unwrap(), format!("## Recent\n\n{}\n", row(2)));
        assert_eq!(recently("## Recent", &row(2)).unwrap(), format!("## Recent\n\n{}\n", row(2)));
        assert_eq!(recently(&page(""), "- a\n- b"), Err(Refusal::EdgeCheck));
    }

    /// A line that a person wrote, or added words or a line to, is theirs. The cap once took it with the others.
    #[test]
    fn a_recent_line_with_words_of_a_person_outlives_the_cap() {
        let own = [
            format!("{} — ask the harbour master", row("extended")),
            format!("{}\n  - ask the harbour master", row("below")),
            "- 2026-02-01 — rang the harbour master".to_owned(),
            "Words between the lines.\n".to_owned(),
        ];
        let kept = [&own[0], &own[1], &own[2], &own[3]];
        let page = |rows: Vec<String>| format!("## Recent\n\n{}", list(rows.into_iter()));
        // Two of them stand in the middle, and the others are the oldest.
        let with = |newest: usize, oldest: usize| {
            let (above, below) = ((30..newest).rev().map(row), (oldest..30).rev().map(row));
            let middle = [kept[0].clone(), kept[1].clone()];
            page(
                above
                    .chain(middle)
                    .chain(below)
                    .chain([kept[2].clone(), kept[3].clone(), kept[0].replace("extended", "last")])
                    .collect(),
            )
        };
        assert_eq!(recently(&with(49, 0), &row(49)).unwrap(), with(50, 0), "fifty lines of saves, and the others");
        assert_eq!(recently(&with(50, 0), &row(50)).unwrap(), with(51, 1));
    }

    /// Which lines a save wrote. A wrong yes loses what a person added, and a wrong no lets the list grow.
    #[test]
    fn a_line_is_known_by_the_form_in_which_a_save_writes_it() {
        let day = "- 2026-03-01 — `Sources/a`";
        for written in [
            &format!("{day} (source, web, mobile capture via evermatter) — \"A (b) — `c`\""),
            &format!("{day} (source, web, mobile capture via exomem) — \"A\"; tags: ['b', \"c, 'd'\"]"),
            &format!("{day} (evidence, a/b, mobile via evermatter)"),
            &format!("{day} (Tier 2 create)"),
            &format!("{day} (adoption manifest) — saved scan-first existing-vault report"),
            "- 2026-03-01 — `Sources/a/` (imported sources) - copied 12 selected file(s) with original path/hash provenance",
        ] {
            assert!(is_written(written), "{written}");
            for added in [" and more", ".", "; tags: [b]", " "] {
                assert!(!is_written(&format!("{written}{added}")), "{written}{added}");
            }
            assert!(!is_written(&format!(" {written}")) && !is_written(&written.replace("- 2026", "* 2026")));
        }
        assert!(!is_written(&format!("{day} (evidence, a, mobile via evermatter) — \"A\"")));
        assert!(!is_written(&format!("{day} (Tier 2 create) — saved scan-first existing-vault report")));
    }

    /// The section is the one that a person would mean, and a new line takes no block of theirs into its list.
    #[test]
    fn a_recent_line_finds_its_section_and_leaves_the_block_below_it() {
        let new = row("n");
        for (old, expected) in [
            ("## Recent (all)\n\n- a\n", format!("## Recent (all)\n\n{new}\n- a\n")),
            ("### Recent\n- a\n\n## Recent\n- b\n", format!("### Recent\n- a\n\n## Recent\n{new}\n- b\n")),
            ("# Recent\n- a\n", "# Recent\n- a\n".to_owned()),
            ("Recent\n---\nwords\n", format!("Recent\n---\n\n{new}\n\nwords\n")),
            ("## Recent\n\n    code\n", format!("## Recent\n\n{new}\n\n<!-- -->\n\n    code\n")),
            ("## Recent\n\n  - a\n", format!("## Recent\n\n{new}\n\n<!-- -->\n\n  - a\n")),
            ("```\n## Recent\n- a\n```\n", "```\n## Recent\n- a\n```\n".to_owned()),
        ] {
            assert_eq!(recently(old, &new).unwrap(), expected, "{old}");
        }
    }

    #[test]
    fn a_count_gains_one_in_the_only_row_of_its_name() {
        let counted = |old: &str, row: &str| changed(old, SharedEdit::Count { row: row.into() });
        let page = "## Counts\n\n- Notes (insight): 9\n- Notes: 9\n- Sources: 4 (a: 4)\n- Entities: many\n";
        assert_eq!(counted(page, "Notes").unwrap(), page.replace("\n- Notes: 9\n", "\n- Notes: 10\n"));
        assert_eq!(counted(page, "Notes (insight)").unwrap(), page.replace("(insight): 9", "(insight): 10"));
        for (page, row) in [
            (page, "Sources"),
            (page, "Entities"),
            (page, "Notes (plan)"),
            ("- Notes: 1\n\n## B\n- Notes: 1\n", "Notes"),
            ("```\n- Notes: 1\n```\n", "Notes"),
        ] {
            assert_eq!(counted(page, row), Err(Refusal::EdgeCheck), "{row}");
        }
    }

    /// The row in the section of the counts is the one that saves keep, also where a person has one of that name above it.
    #[test]
    fn the_row_of_the_sources_is_the_one_in_the_section_of_the_counts() {
        let counted =
            |old: &str| changed(old, SharedEdit::Counted { row: "Sources".into(), value: "4 (ep: 4)".into() });
        assert_eq!(counted("- Sources: 0\n").unwrap(), "- Sources: 4 (ep: 4)\n");
        let page =
            |value: &str| format!("- Sources: 1\n\n## Counts\n- Sources: by hand\n- Sources: {value}\n- Sources: 2\n");
        assert_eq!(counted(&page("3 (ep: 2, web: 1)")).unwrap(), page("4 (ep: 4)"));
        for other in ["- Notes: 1\n", "words - Sources: 1\n", "- Sources: \n", "- Sources: many", "> - Sources: 1\n"] {
            assert_eq!(counted(other), Err(Refusal::EdgeCheck), "{other}");
        }
    }
}
