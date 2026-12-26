//! `commands.op_suggest_links`: the pages that an existing page, or a draft that is not saved yet, should link.

use std::collections::{BTreeSet, HashSet};
use std::path::Path;

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read;
use crate::search::links::{self, Links};
use crate::search::query::space;
use crate::search::{words, Snapshot};
use crate::shown;

use super::related::{self, canon, Draft};
use super::State;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// The operation's name, and the limit and the scope that it takes when the caller names none.
    operation: String,
    limit: i64,
    scope: String,
}

pub struct Asked {
    seed: Seed,
    limit: i64,
    vault: bool,
}

enum Seed {
    Page(String),
    Draft { title: String, body: String },
}

impl Asked {
    pub fn read(args: &Map<String, Value>, config: &Config) -> Result<Asked, Reason> {
        super::only(args, &["operation", "path", "draft_title", "draft_body", "limit", "scope"])?;
        if super::text(args, "operation")?.as_ref() != Some(&config.operation) {
            return Err(Reason::ArgsUnported);
        }
        let named = |name| Ok(super::text(args, name)?.unwrap_or_default());
        let (path, title, body) = (named("path")?, named("draft_title")?, named("draft_body")?);
        let seed = if !path.is_empty() {
            Seed::Page(path)
        } else if title.is_empty() && body.is_empty() {
            return Err(Reason::ArgsUnported);
        } else {
            Seed::Draft { title, body }
        };
        // A limit below one cuts from the end in Python.
        let limit = match args.get("limit") {
            None | Some(Value::Null) => config.limit,
            Some(limit) => limit.as_i64().filter(|limit| *limit > 0).ok_or(Reason::ArgsUnported)?,
        };
        let vault = match super::text(args, "scope")?.as_ref().unwrap_or(&config.scope).as_str() {
            "kb" => false,
            "vault" => true,
            _ => return Err(Reason::ArgsUnported),
        };
        Ok(Asked { seed, limit, vault })
    }
}

pub fn suggest(from: &Snapshot, state: &State, asked: &Asked) -> Result<(J, Vec<Record>), Reason> {
    let Asked { seed, limit, vault } = asked;
    let (limit, vault) = (*limit, *vault);
    let mut records = Vec::new();
    let found = match seed {
        Seed::Draft { title, body } => {
            let draft = Draft { title, prose: body, path: None, limit, vault };
            related::suggest(from, &state.related, &draft, |_| written(body, &from.reader.state.vault.managed_prefix))?
        }
        Seed::Page(name) => {
            let path = stored_page(from, name)?;
            let page = from.pages.page(&path)?;
            let stored = from.pages.stored(&path, &page)?;
            if stored.attributed {
                return Err(Reason::PageUnported);
            }
            records.push(super::record(&path, stored.revision, &J::str(&page.title))?);
            let draft = Draft { title: &page.title, prose: &stored.body, path: Some(&path), limit, vault };
            related::suggest(from, &state.related, &draft, |hits| outbound(from, &page.links, hits))?
        }
    };
    let mut items = Vec::new();
    for related::Related { page, why } in found {
        let item = J::obj([
            ("path", J::str(&page.path)),
            ("title", J::Str(page.title)),
            ("type", page.page_type.map_or(J::Null, J::Str)),
            ("why", J::Str(why)),
            ("excerpt", J::Str(page.excerpt)),
        ]);
        records.push(super::record(&page.path, page.revision, &item)?);
        items.push(item);
    }
    Ok((J::Arr(items), records))
}

/// The keys of the links that a draft writes (`link_summary.outbound_link_targets`), which are looked up nowhere.
fn written(body: &str, prefix: &str) -> Result<HashSet<String>, Reason> {
    let mut keys = HashSet::new();
    for (start, end) in shown::links_outside_code(body) {
        let link = &body[start + 2..end - 2];
        // Python blanks the code inside a link before it reads the target.
        if link.contains('`') || !words::portable(link) {
            return Err(Reason::ArgsUnported);
        }
        let target = link.split(['|', '#']).next().unwrap_or_default().trim_matches(space);
        if !target.is_empty() {
            keys.insert(canon(target, prefix));
        }
    }
    Ok(keys)
}

/// The keys of the pages that a stored page links (`find._outbound_wikilink_paths`). A link that Python may read in
/// another way refuses only when it can name one of the `hits`.
fn outbound(from: &Snapshot, targets: &[String], hits: &HashSet<String>) -> Result<HashSet<String>, Reason> {
    let links = Links::new(from.reader, from.pages.silence()?, from.pages.behind()?, from.pages.passages).with_files();
    let prefix = from.reader.state.vault.managed_prefix.as_str();
    let mut keys = HashSet::new();
    for target in targets {
        if target.is_empty() || target.ends_with('/') {
            continue;
        }
        // Python counts the page beside one with a doubled ending as the linked one.
        let single = |path: &str| related::doubled(path) && hits.contains(&canon(&path[..path.len() - 3], prefix));
        let matters = |path: &str| Ok(hits.contains(&canon(path, prefix)) || single(path));
        if let Some(path) = links.target(links::page_part(target), matters)? {
            if related::doubled(&path) {
                if matters(&path)? {
                    return Err(Reason::NameUnresolved);
                }
                continue;
            }
            let key = canon(&path, prefix);
            if hits.contains(&key) && from.pages.recalled(&path)? {
                keys.insert(key);
            }
        }
    }
    Ok(keys)
}

/// The stored page that `name` names by its id or its path, with or without the managed folder and the extension.
fn stored_page(from: &Snapshot, name: &str) -> Result<String, Reason> {
    let reader = from.reader;
    let state = reader.state;
    let path = match name.strip_prefix(&state.names.ref_prefix) {
        Some(id) if read::canonical_uuid(id) => {
            let mut owners = reader.holding(&BTreeSet::from([id.to_owned()]))?.into_iter();
            owners.next().filter(|_| owners.next().is_none()).ok_or(Reason::NameUnresolved)?
        }
        Some(_) => return Err(Reason::NameUnresolved),
        None => {
            let bare = name.strip_suffix(".md").unwrap_or(name);
            if !bare.split('/').all(read::plain_segment) || bare.split('/').any(str::is_empty) {
                return Err(Reason::NameUnresolved);
            }
            let (written, below) = (format!("{bare}.md"), format!("{}{bare}.md", state.vault.managed_prefix));
            if reader.stored(&written)? {
                written
            } else if read::present(&Path::new(&state.vault.root).join(&written))? || !reader.stored(&below)? {
                return Err(Reason::NameUnresolved);
            } else {
                below
            }
        }
    };
    if related::doubled(&path) || !related::plain(from, &path)? {
        return Err(Reason::NameUnresolved);
    }
    if from.pages.silence()?.covers(&path) {
        return Err(Reason::Replaced);
    }
    if from.pages.recalled(&path)? { Ok(path) } else { Err(Reason::PageUnported) }
}
