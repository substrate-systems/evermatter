//! Text that several blocks of a packet cut and clean alike.

use crate::search::query::space;

/// `context_views._unlinked`: the text with every wikilink removed whole, and its space collapsed.
pub fn unlinked(text: &str) -> String {
    bare(text).split(space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")
}

/// `egress.without_wikilinks`: the text with every wikilink removed whole.
pub fn bare(text: &str) -> String {
    let mut text = text.to_owned();
    while let Some(next) = without_links(&text) {
        text = next;
    }
    text
}

/// One pass of `_WIKILINK_ANYWHERE.sub("", text)`, None when there is no link.
fn without_links(text: &str) -> Option<String> {
    let mut out = String::new();
    let mut rest = text;
    let mut found = false;
    while let Some(open) = rest.find("[[") {
        // The target holds no bracket, so of a run of brackets only the last two open a link.
        let inner = rest[open + 2..].find(['[', ']']).map(|at| open + 2 + at);
        match inner {
            Some(end) if end > open + 2 && rest[end..].starts_with("]]") => {
                out.push_str(&rest[..open]);
                rest = &rest[end + 2..];
                found = true;
            }
            _ => {
                out.push_str(&rest[..=open]);
                rest = &rest[open + 1..];
            }
        }
    }
    out.push_str(rest);
    found.then_some(out)
}

/// `working_set_state.bounded_statement`: at most `limit` characters, a shortened line says that it goes on, and it is
/// never a part of a link.
pub(crate) fn bounded_statement(text: &str, limit: usize) -> String {
    if text.chars().nth(limit).is_none() {
        return text.to_owned();
    }
    let chars: Vec<char> = text.chars().collect();
    let (room, floor) = (limit.saturating_sub(2), limit / 2);
    let end = (floor..room)
        .rev()
        .find(|&at| matches!(chars[at], '.' | '!' | '?') && crate::fold::is_space(chars[at + 1]))
        .map(|at| at + 1)
        .or_else(|| (floor..=room).rev().find(|&at| crate::fold::is_space(chars[at])))
        .unwrap_or(room);
    let cut: String = chars[..end].iter().collect();
    let kept = match cut.rfind("[[") {
        Some(opened) if !cut[opened..].contains("]]") => &cut[..opened],
        _ => cut.as_str(),
    };
    format!("{} …", kept.trim_end_matches(crate::fold::is_space))
}

#[cfg(test)]
mod tests {
    use super::super::moment::Moment;
    use super::super::reach::placed;
    use super::super::tokens;
    use super::*;
    use crate::letters::{answered, end_no_reader};

    #[test]
    fn a_link_goes_whole_and_an_outer_one_after_its_inner() {
        assert_eq!(unlinked("a [[b|c]] d"), "a d");
        assert_eq!(unlinked("[[a [[b]] c]] kept"), "kept");
        assert_eq!(unlinked("[[[b]] x"), "[ x");
        assert_eq!(unlinked("[[]] [[open"), "[[]] [[open");
    }

    /// A turn is read before anything else, so one letter would end the engine for each client.
    #[test]
    fn a_letter_of_several_bytes_ends_no_reader_of_a_turn() {
        end_no_reader(&[
            ("unlinked", &|text| answered(unlinked(text))),
            ("bare", &|text| answered(bare(text))),
            ("moment", &|text| answered(Moment::parse(text))),
            ("normalize", &|text| answered(tokens::normalize(text))),
            ("name", &|text| answered(tokens::name(text))),
            ("script", &|text| answered(tokens::script(text))),
            ("tokens_of", &|text| answered(tokens::tokens_of(text))),
            ("singular", &|text| answered(tokens::singular(text))),
            ("unpossessed", &|text| answered(tokens::unpossessed(text))),
            ("placed", &|text| answered(placed(text))),
        ]);
    }
}
