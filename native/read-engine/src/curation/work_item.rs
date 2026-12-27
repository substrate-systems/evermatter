//! The bounded text of the pages that a caller names (`curation._page_work_item`).

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Request};
use crate::read;
use crate::sha256;

use super::pages::Pages;
use super::State;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    most_pages: usize,
    most_chars: usize,
    /// What a reference to a page by its id starts with, in lower case.
    refs: Vec<String>,
    /// The fields of each step kind, as the reply shows them.
    step_schemas: String,
}

/// The names that the caller gives: the references, then the paths. Python words each refusal of a wrong list.
pub fn asked(request: &Request, rules: &Rules) -> Result<Vec<String>, Reason> {
    let mut names = Vec::new();
    for part in ["refs", "paths"] {
        match request.args.get(part) {
            None | Some(Value::Null) => {}
            Some(Value::Array(given)) => {
                let given = given.iter().map(|name| name.as_str().map(str::to_owned));
                names.extend(given.collect::<Option<Vec<_>>>().ok_or(Reason::ArgsUnported)?);
            }
            Some(_) => return Err(Reason::ArgsUnported),
        }
    }
    if names.is_empty() || names.len() > rules.most_pages { Err(Reason::ArgsUnported) } else { Ok(names) }
}

/// `memory_refs.resolve_identifier_read_only`, for a reference by id and for a path.
fn path_of(pages: &Pages, rules: &Rules, name: &str) -> Result<String, Reason> {
    let name = read::py_strip(name);
    let lead = |prefix: &&String| name.get(..prefix.len()).is_some_and(|lead| lead.eq_ignore_ascii_case(prefix));
    let Some(prefix) = rules.refs.iter().find(lead) else {
        // The other references are of an address that Python decodes.
        return if name.contains("://") { Err(Reason::NameUnresolved) } else { Ok(name.to_owned()) };
    };
    // Python also reads the id without its hyphens or in braces.
    let id = read::py_strip(&name[prefix.len()..]).to_ascii_lowercase();
    if !read::canonical_uuid(&id) {
        return Err(Reason::NameUnresolved);
    }
    pages.loader.reader.backlog_readable()?;
    let (mut owners, _) = pages.loader.reader.owners(&id)?;
    match owners.pop_first() {
        Some(owner) if owners.is_empty() => Ok(owner),
        _ => Err(Reason::NameUnresolved),
    }
}

pub fn reply(pages: &Pages, state: &State, names: &[String]) -> Result<J, Reason> {
    let rules = &state.work_item;
    let mut shown: Vec<(String, J)> = Vec::new();
    let mut truncated = Vec::new();
    for name in names {
        let path = state.targets.path(&path_of(pages, rules, name)?, false, pages.loader.reader.state)?;
        if shown.iter().any(|(held, _)| *held == path) {
            continue;
        }
        let bytes = pages.stored(&path)?.ok_or(Reason::NameUnresolved)?;
        let hash = sha256::hex_digest(&bytes);
        let text = String::from_utf8(bytes).map_err(|_| Reason::PageUnported)?;
        let chars = text.chars().count();
        let cut = chars > rules.most_chars;
        if cut {
            truncated.push(J::str(&path));
        }
        let content = J::Str(if cut { text.chars().take(rules.most_chars).collect() } else { text });
        let page = J::obj([
            ("path", J::str(&path)),
            ("content", content),
            ("content_hash", J::Str(hash)),
            ("chars", J::Int(chars as i64)),
            ("truncated", J::Bool(cut)),
        ]);
        shown.push((path, page));
    }
    let disclosed = J::Bool(!truncated.is_empty());
    Ok(J::obj([
        ("action", J::str("work-item")),
        ("mutated", J::Bool(false)),
        ("pages", J::Arr(shown.into_iter().map(|(_, page)| page).collect())),
        ("truncation", J::obj([("pages", J::Arr(truncated)), ("disclosed", disclosed)])),
        ("registry_ids", J::Obj(pages.registries(&state.registries)?)),
        ("step_schemas", J::from_compact(&rules.step_schemas).ok_or(Reason::BadFrame)?),
    ]))
}
