//! The provenance report (`provenance.scan_provenance`): the `<!-- key:value -->` tags in the pages' bodies.

use std::path::Path;
use std::sync::OnceLock;

use regex::Regex;

use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::shown;
use crate::store::{Window, STORE_FILE};

use super::markdown::{self, Code, Span};
use super::page::{self, Loader};
use super::request::{admit_vault, served, Args, State, DOORS};

const OPENER: &str = "<!--";
const CLOSER: &str = "-->";
/// `ORIGIN_MARK`, as `shown::origins` has it.
const ORIGIN: &str = "exomem-origin";
/// `response_marks` adds a field to each object that has a text under both of these keys, which a line's tags can be.
const MARKED: [&str; 2] = ["ref", "fingerprint"];

pub struct Admitted {
    read: read::State,
    review: State,
    path: Option<String>,
    filter: Filter,
}

pub fn admit(request: &Request, args: &Args) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &DOORS)?;
    let review = State::of(request)?;
    admit_vault(&read)?;
    args.only(&["tag", "key", "value", "path"])?;
    let path = args.text("path")?.map(str::to_owned);
    if path.as_deref() == Some("") {
        return Err(Reason::ArgsUnported);
    }
    let filter = Filter::of(args.text("tag")?, args.text("key")?, args.text("value")?)?;
    Ok(Admitted { read, review, path, filter })
}

/// `_resolve_filter`: the key and the value that a line's tags must have, in lower case.
#[derive(Debug, Default, PartialEq)]
struct Filter {
    key: Option<String>,
    value: Option<String>,
}

impl Filter {
    fn of(tag: Option<&str>, key: Option<&str>, value: Option<&str>) -> Result<Filter, Reason> {
        let (tag_key, tag_value) = match tag.unwrap_or_default().split_once(':') {
            Some((key, value)) => (key, Some(value)),
            None => (tag.unwrap_or_default(), None),
        };
        // An empty key gives way to the tag's, and an empty value does not.
        let key = key.filter(|key| !key.is_empty()).unwrap_or(tag_key);
        let lower = |text: &str| match text {
            "" => Ok(None),
            text => fold::lower(text).map(Some).ok_or(Reason::ArgsUnported),
        };
        Ok(Filter { key: lower(key)?, value: lower(value.or(tag_value).unwrap_or_default())? })
    }

    /// A value alone filters nothing.
    fn takes(&self, tags: &[(String, String)]) -> Result<bool, Reason> {
        let Some(wanted) = &self.key else { return Ok(true) };
        for (key, value) in tags {
            if fold::lower(key).ok_or(Reason::PageUnported)? == *wanted {
                return match &self.value {
                    None => Ok(true),
                    Some(wanted) => Ok(fold::lower(value).ok_or(Reason::PageUnported)? == *wanted),
                };
            }
        }
        Ok(false)
    }
}

/// The tags of a line, each key once and in its order.
type Tags = Vec<(String, String)>;

#[derive(Debug, PartialEq)]
struct Finding {
    line: usize,
    row: String,
    tags: Tags,
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let state = &admitted.read;
    let control = window.control();
    read::custody_known(window, state, &control)?;
    let conn = window.read(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state };
    let loader = Loader::new(&reader, &control)?;
    let pages = match &admitted.path {
        Some(path) => [(path.clone(), loader.named(path)?)].into(),
        None => loader.walk(&admitted.review.walk, OPENER)?,
    };
    let mut findings = Vec::new();
    let mut summary: Vec<(String, i64)> = Vec::new();
    let mut records = Vec::new();
    for (path, text) in &pages {
        control.stop_reason().map_or(Ok(()), Err)?;
        let found = scan(&text.body, &admitted.filter)?;
        // The page that the caller names decides the reply also when it has no finding.
        if !found.is_empty() || admitted.path.is_some() {
            records.push(page::record(path, text.revision));
        }
        for finding in found {
            if MARKED.iter().all(|marked| finding.tags.iter().any(|(key, _)| key == marked)) {
                return Err(Reason::PageUnported);
            }
            for (key, _) in &finding.tags {
                match summary.iter_mut().find(|(counted, _)| counted == key) {
                    Some((_, count)) => *count += 1,
                    None => summary.push((key.clone(), 1)),
                }
            }
            findings.push(J::obj([
                ("path", J::str(path.as_str())),
                ("line_number", J::Int(finding.line as i64)),
                ("row_text", J::Str(finding.row)),
                ("tags", J::Obj(finding.tags.into_iter().map(|(key, value)| (key, J::Str(value))).collect())),
            ]));
        }
    }
    control.stop_reason().map_or(Ok(()), Err)?;
    let summary = J::Obj(summary.into_iter().map(|(key, count)| (key, J::Int(count))).collect());
    let revision = window.commit_seq;
    // A rule that came while the pages were read can hide one of them.
    read::governance_inert(&state.vault)?;
    Ok(served(request, J::obj([("findings", J::Arr(findings)), ("summary", summary)]), records, revision))
}

/// `_scan_body`: each line with a whole comment that has tags, and that the filter takes.
fn scan(body: &str, filter: &Filter) -> Result<Vec<Finding>, Reason> {
    let body = without_carriers(body)?;
    let mut lines: Vec<(usize, usize, Tags)> = Vec::new();
    let (mut line, mut counted) = (0, 0);
    for (start, end) in markdown::comments(&body)? {
        line += body[counted..start].matches('\n').count();
        counted = start;
        let comment = &body[start..end];
        if comment.contains(['\n', '\r']) || !comment.ends_with(CLOSER) {
            continue;
        }
        // `<!-->` is an opener and an end that share their hyphens.
        let inner = comment.strip_prefix(OPENER).unwrap_or(comment);
        let found = tags(inner.strip_suffix(CLOSER).unwrap_or(inner))?;
        if lines.last().is_none_or(|last| last.0 != line) {
            lines.push((line, start, Vec::new()));
        }
        let held = &mut lines.last_mut().expect("a line was pushed").2;
        for (key, value) in found {
            match held.iter_mut().find(|(known, _)| *known == key) {
                Some((_, last)) => *last = value,
                None => held.push((key, value)),
            }
        }
    }
    let mut findings = Vec::new();
    for (line, at, tags) in lines {
        if tags.is_empty() || !filter.takes(&tags)? {
            continue;
        }
        let start = body[..at].rfind('\n').map_or(0, |at| at + 1);
        let end = body[at..].find('\n').map_or(body.len(), |end| at + end);
        findings.push(Finding { line: line + 1, row: body[start..end].to_owned(), tags });
    }
    Ok(findings)
}

/// `_TAG_RE`: a key that starts with a letter, a colon, and the text to the next white space.
fn tags(text: &str) -> Result<Tags, Reason> {
    static TAG: OnceLock<Regex> = OnceLock::new();
    // The Pythons do not agree on what is a letter among the newest characters.
    if !text.chars().all(fold::settled) {
        return Err(Reason::PageUnported);
    }
    // `\w` and `\s` as Python reads them.
    let space = r"[\s\x1c-\x1f]";
    let tag = TAG.get_or_init(|| {
        let tag = format!(r"([A-Za-z][\p{{L}}\p{{N}}_-]*){space}*:{space}*([^\s\x1c-\x1f]+)");
        Regex::new(&tag).expect("a fixed pattern compiles")
    });
    Ok(tag.captures_iter(text).map(|found| (found[1].to_owned(), found[2].to_owned())).collect())
}

/// `reserved_spans`: the marks of an origin. One that no comment end closes in its block ends with the code around it.
pub fn origins(body: &str) -> Result<Vec<Span>, Reason> {
    // Python looks for the word in plain letters before it reads any opener.
    if shown::origins(body).is_empty() || !body.to_ascii_lowercase().contains(ORIGIN) {
        return Ok(Vec::new());
    }
    let code = Code::of(body)?;
    let mut spans: Vec<Span> = Vec::new();
    for (start, _) in body.match_indices(OPENER).filter(|(at, _)| starts_origin(body, *at)) {
        let closer = body[start + OPENER.len()..].find(CLOSER).map(|at| start + OPENER.len() + at + CLOSER.len());
        let mut end = closer.unwrap_or(body.len());
        if let Some((_, code_end)) = code.around(start)? {
            if start < code_end && code_end < end && (closer.is_none() || blank_line(&body[code_end - 1..end])) {
                end = code_end;
            }
        }
        match spans.last_mut() {
            Some(last) if start < last.1 => last.1 = last.1.max(end),
            _ => spans.push((start, end)),
        }
    }
    Ok(spans)
}

fn starts_origin(body: &str, at: usize) -> bool {
    let next = body[at + OPENER.len()..].find(OPENER).map_or(body.len(), |next| at + OPENER.len() + next);
    shown::origins(&body[at..next]).first().is_some_and(|(start, _)| *start == 0)
}

/// `_BLANK_LINE_RE`.
fn blank_line(text: &str) -> bool {
    text.match_indices('\n').any(|(at, _)| text[at + 1..].trim_start_matches([' ', '\t']).starts_with('\n'))
}

/// `without_carriers`: the text without the marks of an origin, and each line at its number.
fn without_carriers(body: &str) -> Result<String, Reason> {
    let mut kept = String::with_capacity(body.len());
    let mut at = 0;
    for (start, end) in origins(body)? {
        kept.push_str(&body[at..start]);
        kept.extend(body[start..end].chars().filter(|c| matches!(c, '\r' | '\n')));
        at = end;
    }
    kept.push_str(&body[at..]);
    Ok(kept)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn found(body: &str, filter: &Filter) -> Vec<(usize, String)> {
        let shown = |tags: Vec<(String, String)>| tags.iter().map(|(key, value)| format!("{key}={value}")).collect::<Vec<_>>().join(" ");
        scan(body, filter).unwrap().into_iter().map(|finding| (finding.line, shown(finding.tags))).collect()
    }

    fn filter(tag: &str, key: &str, value: Option<&str>) -> Filter {
        Filter::of(Some(tag), Some(key), value).unwrap()
    }

    /// A tag lost here is an origin that nobody finds again.
    #[test]
    fn each_line_gives_its_tags_in_order_and_the_last_value_of_a_key() {
        let every = Filter::default();
        let body = "a <!-- tool:Saw shelf: B --> <!-- tool:plane 9:x é:y -->\n<!-- a\nb:c -->\n<!-- none -->\n<!-- d:e";
        assert_eq!(found(body, &every), [(1, "tool=plane shelf=B".to_owned())]);
        assert_eq!(found("```\n<!-- a:b -->\n```\n`<!-- c:d -->` <!-- e:f:g -->", &every), [(4, "e=f:g".to_owned())]);
        assert_eq!(found("<!-- exomem-origin a:b\nc -->\n\n<!-- d:e -->", &every), [(4, "d=e".to_owned())]);
    }

    #[test]
    fn a_filter_ignores_case_and_an_explicit_key_wins() {
        let body = "<!-- Tool:Saw -->\n<!-- tool:plane -->";
        assert_eq!(found(body, &filter("tool", "", None)).len(), 2);
        assert_eq!(found(body, &filter("TOOL:saw", "", None)).len(), 1);
        assert_eq!(found(body, &filter("shelf:x", "tool", Some("PLANE"))), [(2, "tool=plane".to_owned())]);
        assert_eq!(found(body, &filter("", "", Some("saw"))).len(), 2);
        assert_eq!(filter("a:b:c", "", None), Filter { key: Some("a".into()), value: Some("b:c".into()) });
        assert_eq!(filter("a:b", "", Some("")), Filter { key: Some("a".into()), value: None });
    }
}
