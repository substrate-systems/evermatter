//! The text of a page whose body an edit replaces.

use super::note::list;
use super::observation::updated;
use super::patched::others;
use super::Body;
use crate::derive::parse;
use crate::derive::unicode::is_space;

/// The body as an edit takes it (`edit._Editable.body`): with the empty line below the header, which a reader skips.
pub fn body(stored: &str) -> &str {
    let start = stored.len() - parse::split(stored).body.len();
    &stored[start - usize::from(stored[..start].ends_with("\n\n"))..]
}

/// The page `stored` with another body, with `at` in its `updated` line and with `tags` in place of its own
/// (`edit.render_editable`). None for a page whose line endings Python would change, or that has no header.
///
/// None also where another field would change with the tags: an old tag that stands below an empty line stays behind, and
/// the field above takes it.
pub fn edited(stored: &str, body: &str, at: &str, tags: Option<&[String]>) -> Option<Body> {
    rendered(stored, &format!("{}\n", body.trim_end_matches(is_space)), at, tags)
}

/// `edited` for a body that keeps its own end, as an edit of one section leaves it (`edit._render_raw_frontmatter`).
pub fn rendered(stored: &str, body: &str, at: &str, tags: Option<&[String]>) -> Option<Body> {
    if stored.contains('\r') || !stored.starts_with("---\n") {
        return None;
    }
    let mut header = updated(parse::split(stored).header?, at);
    if let Some(tags) = tags {
        header = format!("{}\n{}", without(&header, "tags:").trim_end_matches(is_space), list("tags", tags)?);
    }
    let page = format!("---\n{header}\n---\n{body}");
    // A header that no strict reader takes has no fields to compare, and no save changes such a page (`page::check`).
    if let (Some(_), Some((before, _))) = (tags, parse::strict_fields(stored).ok()?) {
        let (after, _) = parse::strict_fields(&page).ok()??;
        if others(&before, "tags") != others(&after, "tags") {
            return None;
        }
    }
    Some(Body(page.into_bytes()))
}

/// The header without the lines of the field that starts with `field` (`edit._remove_yaml_key`).
pub(crate) fn without(header: &str, field: &str) -> String {
    let mut is_inside = false;
    let kept = header.split('\n').filter(|line| {
        let is_item = ["  ", "\t"].iter().any(|blank| line.starts_with(blank))
            || line.trim_start_matches(is_space).starts_with("- ");
        if is_inside && is_item {
            return false;
        }
        let value = line.strip_prefix(field);
        is_inside = value.is_some_and(|value| value.trim_matches(is_space).is_empty());
        value.is_none()
    });
    kept.collect::<Vec<_>>().join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches an edit that takes the empty line below the header away, or adds one.
    #[test]
    fn an_edit_keeps_the_line_below_the_header() {
        for stored in ["---\nupdated: now\n---\n\nWords.\n", "---\nupdated: now\n---\nWords.\n"] {
            let page = edited(stored, body(stored), "now", None).unwrap();
            assert_eq!(std::str::from_utf8(page.bytes()).unwrap(), stored);
        }
    }

    /// Catches an edit of one section that takes the empty lines at the end of the page away, or its missing last line end.
    #[test]
    fn an_edit_of_a_section_keeps_the_end_of_the_page() {
        for (end, edited_end) in [("", "\n"), ("\n", "\n"), (" \n\n\n", "\n")] {
            let stored = format!("---\nupdated: now\n---\n\nWords.{end}");
            let page = rendered(&stored, body(&stored), "now", None).unwrap();
            assert_eq!(std::str::from_utf8(page.bytes()).unwrap(), stored);
            let page = edited(&stored, body(&stored), "now", None).unwrap();
            let ended = format!("---\nupdated: now\n---\n\nWords.{edited_end}");
            assert_eq!(std::str::from_utf8(page.bytes()).unwrap(), ended);
        }
    }

    /// Catches an edit of the tags that leaves an item of the old list behind, or that takes a neighbour of it.
    #[test]
    fn new_tags_replace_the_old_ones_in_each_form() {
        for old in ["tags: [a, b]\n", "tags:\n- a\n  - b\n", "tags:\n  - a\n\t- b\n", "tags: a\n", ""] {
            let stored = format!("---\ntype: x\n{old}tags_seen: 1\nupdated: then\n---\n\nWords.\n");
            let tags = ["quay".to_owned(), "2026-10-24".to_owned()];
            let page = edited(&stored, "Words.\n", "now", Some(&tags)).unwrap();
            let expected = "---\ntype: x\ntags_seen: 1\nupdated: now\ntags: [quay, \"2026-10-24\"]\n---\nWords.\n";
            assert_eq!(std::str::from_utf8(page.bytes()).unwrap(), expected);
        }
    }

    /// Catches an old tag that becomes an item of the field above, such as a source that nobody has.
    #[test]
    fn an_old_tag_does_not_move_into_another_field() {
        let set = |header: &str| {
            let stored = format!("---\ntype: x\n{header}updated: then\n---\n\nWords.\n");
            edited(&stored, "Words.\n", "now", Some(&["quay".to_owned()]))
        };
        assert!(set("sources:\ntags:\n- harbor\n\n- quay side\n").is_none());
        assert!(set("sources:\ntags:\n- harbor\n- quay side\n").is_some());
    }
}
