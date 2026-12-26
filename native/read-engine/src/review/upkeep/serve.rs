//! One proposal as the item that the caller reads (`upkeep.serve`).

use std::collections::{HashMap, HashSet};

use serde::Deserialize;

use crate::json::J;
use crate::links;
use crate::protocol::Reason;
use crate::read;

use super::decided::NORMAL;
use super::view::{self, truthy, Row};
use super::{Pages, State};

/// What the list knows of one kind of proposal.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Kind {
    label: String,
    needs: Needs,
    why: Why,
    /// The item's own call takes the place of the stored route where the tools are not grouped.
    accepts: bool,
}

/// What must be left of the evidence, without the subject's own page.
#[derive(Debug, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Needs {
    Nothing,
    /// A page beside the subject.
    Others,
    /// A page in this role.
    Role(String),
    /// Pages of this many origins.
    Origins(usize),
}

/// The reason's text, with a mark at each place that the row fills. A pair is the text for one and for more.
#[derive(Debug, Deserialize)]
#[serde(rename_all = "lowercase", deny_unknown_fields)]
enum Why {
    Method { texts: HashMap<String, String>, otherwise: String },
    Origins(String),
    Changes { new: [String; 2], stale: [String; 2], joint: String, bounded: String },
    Names { code: String, coded: [String; 2], otherwise: [String; 2] },
    Spellings(String),
    Labels { code: String, coded: String, otherwise: String },
    /// The text of a row with its values, what it adds where not all rows were compared, and the text without values.
    Facts { valued: String, bounded: String, otherwise: String },
}

/// The calls of an item as JSON, with a mark for the item's id and for the relation that the stored route asks for.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Calls {
    dispose: String,
    /// The accept call without a relation and with one. None where the stored route stands.
    accept: Option<[String; 2]>,
}

/// A row with its JSON columns read, as Python hands it on.
#[derive(Debug)]
pub struct Proposal {
    pub id: String,
    pub family: String,
    pub kind: String,
    pub subject_path: String,
    pub subject_ref: String,
    pub proposal_key: String,
    pub reference: String,
    pub fingerprint: String,
    pub reason_code: String,
    pub evidence: J,
    pub route: J,
    pub measures: J,
}

/// What the owner and the worker did with the item before.
pub struct Standing<'a> {
    pub state: &'static str,
    pub delivered: i64,
    pub disposition: &'a str,
}

struct Entry<'a> {
    path: &'a str,
    held: &'a J,
}

impl Proposal {
    pub fn of(row: &Row) -> Result<Proposal, Reason> {
        Ok(Proposal {
            id: row.id.clone(),
            family: row.family.clone(),
            kind: row.kind.clone(),
            subject_path: row.subject_path.clone(),
            subject_ref: row.subject_ref.clone(),
            proposal_key: row.proposal_key.clone(),
            reference: row.reference.clone(),
            fingerprint: row.fingerprint.clone(),
            reason_code: row.reason_code.clone(),
            evidence: view::json(&row.evidence)?,
            route: view::json(&row.route)?,
            measures: view::json(&row.measures)?,
        })
    }
}

pub fn item(state: &State, row: &Proposal, standing: &Standing, pages: &mut Pages) -> Result<Option<J>, Reason> {
    // Python has a text for a kind that no family makes.
    let kind = state.kinds.get(&row.kind).ok_or(Reason::NotPorted)?;
    if row.subject_path.is_empty() || !pages.visible(&row.subject_path)? {
        return Ok(None);
    }
    let evidence = match &row.evidence {
        J::Arr(entries) => entries.as_slice(),
        nothing if !truthy(nothing) => &[],
        _ => return Err(Reason::PageUnported),
    };
    let mut seen = Vec::new();
    for held in evidence {
        let J::Obj(_) = held else { return Err(Reason::PageUnported) };
        let path = text(held, "path")?;
        if !path.is_empty() && pages.visible(path)? {
            seen.push(Entry { path, held });
        }
    }
    let (own, others): (Vec<&Entry>, Vec<&Entry>) = seen.iter().partition(|entry| entry.path == row.subject_path);
    let mut origins = HashSet::new();
    for entry in &others {
        origins.insert(text(entry.held, "origin")?);
    }
    origins.remove("");
    let enough = match &kind.needs {
        Needs::Nothing => true,
        Needs::Others => !others.is_empty(),
        Needs::Role(role) => others.iter().any(|entry| matches!(entry.held.get("role"), Some(J::Str(held)) if held == role)),
        Needs::Origins(least) => origins.len() >= *least,
    };
    if !enough {
        return Ok(None);
    }
    let own = own.first().map(|entry| entry.held);
    let itself = format!("{}{}", state.prefix, row.id);
    let reference = if row.reference.is_empty() { &itself } else { &row.reference };
    let id = id(state, reference, &row.fingerprint);
    let mut route = route(&row.route, pages)?;
    if let (true, Some(accept)) = (kind.accepts, &state.calls.accept) {
        route = accepted(accept, route, &id)?;
    }
    let mut dispose = J::from_compact(&state.calls.dispose).ok_or(Reason::BadFrame)?;
    fill(&mut dispose, "{item}", &id);
    let subject = match (row.subject_ref.as_str(), own) {
        ("", Some(own)) => text(own, "ref")?,
        (subject, _) => subject,
    };
    let mut shown = Vec::new();
    for entry in others.iter().take(state.bounds.shown) {
        let mut piece = vec![("ref", J::str(text(entry.held, "ref")?)), ("title", title(Some(entry.held))?)];
        match text(entry.held, "spelling")? {
            "" => {}
            spelling => piece.push(("spelling", J::str(spelling))),
        }
        shown.push(J::obj(piece));
    }
    let mut disposition = vec![("state", J::str(standing.state)), ("delivered_before", J::Int(standing.delivered))];
    if standing.disposition != NORMAL {
        disposition.push(("family", J::str(standing.disposition)));
    }
    let context = J::obj([("tool", J::str("review_item_context")), ("args", J::obj([("ref", J::str(itself.as_str()))]))]);
    Ok(Some(J::obj([
        ("ref", J::str(reference.as_str())),
        ("id", J::Str(id)),
        ("family", J::str(row.family.as_str())),
        ("fingerprint", J::str(row.fingerprint.as_str())),
        ("kind", J::str(row.kind.as_str())),
        ("label", J::str(kind.label.as_str())),
        ("subject", J::obj([("ref", J::str(subject)), ("title", title(own)?)])),
        ("evidence", J::Arr(shown)),
        ("evidence_count", J::Int(others.len() as i64)),
        ("why", J::Str(why(&kind.why, row, origins.len())?)),
        ("disposition", J::obj(disposition)),
        ("route", route),
        ("context_route", context),
        ("dispose", dispose),
        ("permission", J::str(state.permission.as_str())),
    ])))
}

/// `str(held.get(key) or "")`. Another value than a text goes to Python, which spells it.
fn text<'a>(held: &'a J, key: &str) -> Result<&'a str, Reason> {
    match held.get(key) {
        Some(J::Str(text)) => Ok(text),
        Some(value) if truthy(value) => Err(Reason::PageUnported),
        _ => Ok(""),
    }
}

fn title(entry: Option<&J>) -> Result<J, Reason> {
    match entry.and_then(|entry| entry.get("title")) {
        None | Some(J::Null) => Ok(J::Null),
        Some(J::Str(title)) => Ok(J::str(title.as_str())),
        Some(_) => Err(Reason::PageUnported),
    }
}

/// `review_ids.item_id`.
fn id(state: &State, reference: &str, fingerprint: &str) -> String {
    let stored = links::stored(reference);
    let rest = stored.strip_prefix(links::SCHEMES[0]).unwrap_or_default();
    if rest.get(..state.held.len()).is_some_and(|head| head.eq_ignore_ascii_case(&state.held)) {
        return format!("{reference}#{fingerprint}");
    }
    read::part_id(&stored, fingerprint)
}

/// `_visible_route`.
fn route(held: &J, pages: &mut Pages) -> Result<J, Reason> {
    if truthy(held) && !matches!(held, J::Obj(_)) {
        return Err(Reason::PageUnported);
    }
    let tool = match held.get("tool") {
        None | Some(J::Null) => J::Null,
        Some(J::Str(tool)) => J::str(tool.as_str()),
        Some(_) => return Err(Reason::PageUnported),
    };
    let mut args = match held.get("args") {
        Some(J::Obj(args)) => args.clone(),
        Some(args) if truthy(args) => return Err(Reason::PageUnported),
        _ => Vec::new(),
    };
    for (name, value) in &mut args {
        match value {
            J::Arr(paths) if name == "paths" => {
                let mut kept = Vec::new();
                for path in std::mem::take(paths) {
                    let J::Str(named) = &path else { return Err(Reason::PageUnported) };
                    if pages.visible(named)? {
                        kept.push(path);
                    }
                }
                *paths = kept;
            }
            // The page that the call opens. Python asks nothing of it, and the door decides its release by the record.
            J::Str(path) if name == "path" => {
                pages.visible(path)?;
            }
            _ => {}
        }
    }
    let mut route = vec![("tool", tool), ("args", J::Obj(args))];
    if let Some(choose) = held.get("choose").filter(|choose| truthy(choose)) {
        route.push(("choose", choose.clone()));
    }
    let route = J::obj(route);
    // Python gives each object that names an item an id.
    if marked(&route) { Err(Reason::PageUnported) } else { Ok(route) }
}

/// Whether an object in `value` has a text both as its reference and as its fingerprint (`review_ids.mark_items`).
fn marked(value: &J) -> bool {
    let named = |key: &str| matches!(value.get(key), Some(J::Str(_)));
    match value {
        J::Obj(entries) => (named("ref") && named("fingerprint")) || entries.iter().any(|(_, value)| marked(value)),
        J::Arr(items) => items.iter().any(marked),
        _ => false,
    }
}

/// `_accept_route` where the tools are not grouped: the call names the item by its id.
fn accepted(calls: &[String; 2], route: J, id: &str) -> Result<J, Reason> {
    let wanted = match route.get("args").and_then(|args| args.get("requested_relation")) {
        None => None,
        Some(J::Str(wanted)) => Some(wanted.clone()),
        Some(_) => return Err(Reason::PageUnported),
    };
    let mut call = J::from_compact(&calls[usize::from(wanted.is_some())]).ok_or(Reason::BadFrame)?;
    fill(&mut call, "{item}", id);
    if let Some(wanted) = wanted {
        fill(&mut call, "{relation}", &wanted);
    }
    if let (J::Obj(call), Some(choose)) = (&mut call, route.get("choose")) {
        call.push(("choose".to_owned(), choose.clone()));
    }
    Ok(call)
}

/// Puts `text` in the place of each value that is `mark`.
fn fill(value: &mut J, mark: &str, text: &str) {
    match value {
        J::Str(held) if held == mark => text.clone_into(held),
        J::Arr(items) => items.iter_mut().for_each(|item| fill(item, mark, text)),
        J::Obj(entries) => entries.iter_mut().for_each(|(_, value)| fill(value, mark, text)),
        _ => {}
    }
}

/// `_why`.
fn why(why: &Why, row: &Proposal, origins: usize) -> Result<String, Reason> {
    let measures = &row.measures;
    if truthy(measures) && !matches!(measures, J::Obj(_)) {
        return Err(Reason::PageUnported);
    }
    let counted = |texts: &[String; 2], count: i64| worded(&texts[usize::from(count != 1)], &[("{count}", &count.to_string())]);
    Ok(match why {
        Why::Method { texts, otherwise } => texts.get(text(measures, "method")?).unwrap_or(otherwise).clone(),
        Why::Origins(text) => worded(text, &[("{count}", &origins.to_string())]),
        Why::Changes { new, stale, joint, bounded } => {
            let found = [(new, whole(measures, "new_units")?), (stale, whole(measures, "stale_lines")?)];
            let found = found.into_iter().filter(|(_, count)| *count != 0).map(|(texts, count)| counted(texts, count));
            let least = if measures.get("at_least").is_some_and(truthy) { bounded.as_str() } else { "" };
            format!("{least}{}", found.collect::<Vec<_>>().join(joint))
        }
        Why::Names { code, coded, otherwise } => {
            let texts = if row.reason_code == *code { coded } else { otherwise };
            let count = whole(measures, "referrers")?;
            let marks = [("{count}", count.to_string()), ("{spelling}", text(measures, "spelling")?.to_owned())];
            worded(&texts[usize::from(count != 1)], &marks.each_ref().map(|(mark, text)| (*mark, text.as_str())))
        }
        Why::Spellings(held) => worded(held, &[("{why}", text(measures, "why")?)]),
        Why::Labels { code, coded, otherwise } => {
            let held = if row.reason_code == *code { coded } else { otherwise };
            worded(held, &[("{label}", text(measures, "label")?), ("{target}", text(measures, "target")?)])
        }
        Why::Facts { valued, bounded, otherwise } => {
            let value = match measures.get("row_value") {
                None => return Ok(otherwise.clone()),
                Some(J::Str(value)) => value,
                Some(_) => return Err(Reason::PageUnported),
            };
            let mut marks = vec![("{row_value}", value.as_str())];
            for (mark, name) in [("{row_ref}", "row_ref"), ("{label}", "label"), ("{field}", "field"), ("{unit_ref}", "unit_ref"),
                                 ("{unit_text}", "unit_text"), ("{relation}", "relation")] {
                marks.push((mark, text(measures, name)?));
            }
            let mut why = worded(valued, &marks);
            if measures.get("rows_complete") == Some(&J::Bool(false)) {
                let Some(J::Int(compared)) = measures.get("rows_compared") else { return Err(Reason::PageUnported) };
                why.push_str(&worded(bounded, &[("{count}", &compared.to_string())]));
            }
            why
        }
    })
}

/// `int(measures.get(key) or 0)`. A text that Python reads as a number, or fails on, goes to Python.
fn whole(measures: &J, key: &str) -> Result<i64, Reason> {
    match measures.get(key) {
        Some(J::Int(count)) => Ok(*count),
        Some(J::Bool(count)) => Ok(i64::from(*count)),
        Some(J::Float(count)) if count.abs() < 9e15 => Ok(count.trunc() as i64),
        Some(value) if truthy(value) => Err(Reason::PageUnported),
        _ => Ok(0),
    }
}

/// `text` with each mark filled. A filled text that itself looks like a mark stays as it is.
pub fn worded(text: &str, marks: &[(&str, &str)]) -> String {
    let (mut out, mut rest) = (String::new(), text);
    let next = |rest: &str| {
        let found = marks.iter().filter_map(|(mark, fill)| Some((rest.find(mark)?, mark.len(), *fill)));
        found.min_by_key(|(at, ..)| *at)
    };
    while let Some((at, length, fill)) = next(rest) {
        out.push_str(&rest[..at]);
        out.push_str(fill);
        rest = &rest[at + length..];
    }
    out + rest
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A label that a page writes can be a mark itself.
    #[test]
    fn a_filled_text_is_not_filled_again() {
        assert_eq!(worded("\"{label}\" for \"{target}\"", &[("{label}", "{target}"), ("{target}", "oak")]), "\"{target}\" for \"oak\"");
        assert_eq!(worded("plain", &[("{label}", "x")]), "plain");
    }

    #[test]
    fn a_measure_counts_as_python_counts_it() {
        let read = |value: &str| whole(&J::from_compact(&format!("{{\"n\":{value}}}")).unwrap(), "n");
        assert_eq!(["3", "0", "true", "2.7", "-1.5", "null", "\"\"", "[]"].map(read), [3, 0, 1, 2, -1, 0, 0, 0].map(Ok));
        assert_eq!(["\"3\"", "[1]", "{\"a\":1}"].map(read), [Err(Reason::PageUnported); 3]);
        assert_eq!(whole(&J::Null, "n"), Ok(0));
    }

    #[test]
    fn an_object_with_a_reference_and_a_fingerprint_is_found_at_any_depth() {
        let read = |text: &str| marked(&J::from_compact(text).unwrap());
        assert!(read(r#"{"a":[{"ref":"x","fingerprint":"y"}]}"#));
        assert!(!read(r#"{"ref":"x","fingerprint":1,"a":{"ref":"x"}}"#));
    }
}
