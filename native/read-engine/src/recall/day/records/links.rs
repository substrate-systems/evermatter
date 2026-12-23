//! The Records collections that the pages of a recall's leads link (`records_digest.linked_collections`).
//!
//! Python compares the leads' links with the names of every Records manifest on each recall. Here those names are held
//! until the activation index changes.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::{Arc, Mutex, PoisonError};

use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::fold;
use crate::protocol::Reason;
use crate::search::words;

use super::super::super::anchors::Anchors;
use super::super::super::parts::Draft;
use super::super::super::{tokens, Recall};
use super::reach::{folder, leads, text};

/// `read_engine_recall_day._records_links`.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// `provenance.ORIGIN_MARK`.
    origin: String,
    /// The first leads of the packet whose links count, and the most links that count for one page.
    leads: usize,
    links: usize,
}

/// The names and the paths of the Records manifests that the activation index knows.
struct Names {
    token: (i64, i64, i64),
    paths: Vec<String>,
    /// By the title and by the folder's name, normalized.
    by_name: HashMap<String, BTreeSet<usize>>,
    /// By each trailing part of the path, and whether that part is the whole path.
    by_path: HashMap<String, Vec<(usize, bool)>>,
}

fn names(anchors: &Anchors) -> Arc<Names> {
    static KNOWN: Mutex<Option<Arc<Names>>> = Mutex::new(None);
    let mut known = KNOWN.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some(held) = known.as_ref().filter(|held| held.token == anchors.token) {
        return held.clone();
    }
    let mut names =
        Names { token: anchors.token, paths: Vec::new(), by_name: HashMap::new(), by_path: HashMap::new() };
    for anchor in anchors.rows.iter().filter(|anchor| anchor.kind == "collection" && !anchor.path.is_empty()) {
        let at = names.paths.len();
        let folder = anchor.path.contains('/').then(|| folder(&anchor.path)).unwrap_or_default();
        // A title that this build may fold otherwise than Python equals no link text that it reads.
        for name in [anchor.title.as_str(), folder] {
            names.by_name.entry(tokens::name(name)).or_default().insert(at);
        }
        if let Some(key) = fold::name_key(without_suffix(&anchor.path)) {
            let mut rest = Some(key.as_str());
            while let Some(part) = rest {
                names.by_path.entry(part.to_owned()).or_default().push((at, part.len() == key.len()));
                rest = part.split_once('/').map(|(_, below)| below);
            }
        }
        names.paths.push(anchor.path.clone());
    }
    let names = Arc::new(names);
    *known = Some(names.clone());
    names
}

/// `obsidian_links.without_suffix`.
fn without_suffix(text: &str) -> &str {
    match text.len().checked_sub(3).and_then(|at| text.get(at..)) {
        Some(end) if end.eq_ignore_ascii_case(".md") => &text[..text.len() - 3],
        _ => text,
    }
}

/// `working_set_index.normalize` of a link text.
fn normalized(text: &str) -> Result<String, Reason> {
    let portable = words::portable(text) && words::portable(&words::folded(text));
    let name = tokens::name(text);
    (portable && !name.is_empty()).then_some(name).ok_or(Reason::NotPorted)
}

fn path_key(text: &str) -> Result<String, Reason> {
    fold::name_key(without_suffix(text)).ok_or(Reason::NotPorted)
}

/// Each linked manifest's path with the reference of the lead that links it, in the leads' order.
pub fn linked(recall: &Recall, draft: &Draft, rules: &Rules) -> Result<Vec<(String, String)>, Reason> {
    let names = names(&recall.anchors);
    if names.paths.is_empty() {
        return Ok(Vec::new());
    }
    let mentions = mentions(recall, draft, rules)?;
    let mut keys = HashMap::new();
    for (link, _) in &mentions {
        if !keys.contains_key(link.as_str()) {
            keys.insert(link.as_str(), (normalized(link)?, path_key(link)?));
        }
    }
    // Only a text that no page bears can name a collection, and only one that names a manifest is worth the look.
    let mut unresolved: HashMap<&str, BTreeSet<usize>> = HashMap::new();
    for (link, (name, path)) in &keys {
        let mut named = names.by_name.get(name).cloned().unwrap_or_default();
        named.extend(names.by_path.get(path).into_iter().flatten().map(|(at, _)| *at));
        if !named.is_empty() && !bears(recall, &normalized(without_suffix(link))?)? {
            unresolved.insert(link, named);
        }
    }
    let candidates: BTreeSet<usize> = unresolved.values().flatten().copied().collect();
    // Python tells no link as unique from a part of the candidates.
    if candidates.is_empty() || candidates.len() > rules.links {
        return Ok(Vec::new());
    }
    for at in &candidates {
        stored(recall, &names.paths[*at])?;
    }
    let mut resolved = HashMap::new();
    for link in unresolved.keys() {
        if let Some(at) = resolve(&names, &candidates, link, &keys[link].0)? {
            resolved.insert(*link, &names.paths[at]);
        }
    }
    let mut told = HashSet::new();
    let pairs = mentions.iter().filter_map(|(link, lead)| Some(((*resolved.get(link.as_str())?).clone(), lead.clone())));
    Ok(pairs.filter(|pair| told.insert(pair.clone())).collect())
}

/// The distinct link texts of each lead's page, with the lead's reference.
fn mentions(recall: &Recall, draft: &Draft, rules: &Rules) -> Result<Vec<(String, String)>, Reason> {
    let mut found = Vec::new();
    for lead in leads(draft).iter().take(rules.leads) {
        let Some(reference) = text(lead, "ref") else { continue };
        // A lead that shows no path is an anchor's profile.
        let anchored = || {
            let mut rows = recall.anchors.rows.iter().rev();
            rows.find(|row| row.reference.as_deref() == Some(reference)).map(|row| row.path.as_str())
        };
        let Some(path) = text(lead, "path").or_else(anchored).filter(|path| !path.is_empty()) else { continue };
        if unindexed(recall, path)? {
            continue;
        }
        let page = recall.pages.page(path)?;
        if page.links.is_empty() {
            continue;
        }
        carried(recall, path, &rules.origin)?;
        let mut links: Vec<&str> = Vec::new();
        for link in &page.links {
            let link = link.split('#').next().unwrap_or_default();
            if link.contains("<!--") {
                return Err(Reason::PageUnported);
            }
            if !link.trim().is_empty() && !links.contains(&link) {
                links.push(link);
            }
        }
        links.truncate(rules.links);
        found.extend(links.into_iter().map(|link| (link.to_owned(), reference.to_owned())));
    }
    Ok(found)
}

/// Whether this is the manifest of a stored collection that has no row in the catalogue and holds no link. The store
/// writes its file, and the row follows when the service next looks at the vault's files. Python reads the file.
fn unindexed(recall: &Recall, path: &str) -> Result<bool, Reason> {
    let found = recall
        .reader
        .conn
        .prepare_cached(
            "SELECT 1 FROM collections c JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
             WHERE c.manifest_path=?1 AND instr(m.manifest_text,'[[')=0 AND NOT EXISTS(SELECT 1 FROM pages WHERE path=?1)",
        )
        .and_then(|mut statement| statement.exists([path]));
    found.map_err(recall.reader.fail(Reason::StoreError))
}

/// Python reads the links of a page without the comments that say where a text came from
/// (`provenance.without_carriers`), and the stored links are those of the whole page. They are the same where no
/// comment holds a link or can begin or end one. Any other page is refused.
fn carried(recall: &Recall, path: &str, origin: &str) -> Result<(), Reason> {
    // The body of a page, or the text of a collection's manifest, when it holds a comment at all.
    let body: Option<Option<Vec<u8>>> = recall
        .reader
        .conn
        .prepare_cached(
            "WITH held(body) AS (SELECT CAST(body AS BLOB) FROM store_pages WHERE path=?1 UNION ALL \
             SELECT CAST(m.manifest_text AS BLOB) FROM collections c JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version WHERE c.manifest_path=?1) \
             SELECT CASE WHEN instr(body,CAST('<!--' AS BLOB))>0 THEN body END FROM held LIMIT 1",
        )
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(recall.reader.fail(Reason::StoreError))?;
    let Some(body) = body.ok_or(Reason::PageUnported)? else { return Ok(()) };
    let body = String::from_utf8(body).map_err(|_| Reason::PageUnported)?;
    if !body.to_lowercase().contains(origin) {
        return Ok(());
    }
    let mut rest = body.as_str();
    while let Some(at) = rest.find("<!--") {
        let opens = rest[..at].ends_with(['[', '`']);
        let comment = &rest[at + 4..];
        let end = comment.find("-->").unwrap_or(comment.len());
        if opens || comment[..end].contains(['`', '~']) || comment[..end].contains("[[") {
            return Err(Reason::PageUnported);
        }
        rest = &comment[end..];
    }
    Ok(())
}

/// Whether any page bears the name (`WorkingSetIndex.resolve_names`). Python drops a name that too many pages bear, and
/// the owner sees every page, so one is enough.
fn bears(recall: &Recall, name: &str) -> Result<bool, Reason> {
    let found = recall
        .activation
        .prepare_cached("SELECT 1 FROM page_names WHERE name=? LIMIT 1")
        .and_then(|mut statement| statement.exists([name]));
    found.map_err(|_| Reason::StoreError)
}

/// A collection outside the store is read from its files, and the port does not have that.
fn stored(recall: &Recall, path: &str) -> Result<(), Reason> {
    let found = recall
        .reader
        .conn
        .prepare_cached("SELECT 1 FROM collections WHERE manifest_path=?")
        .and_then(|mut statement| statement.exists([path]))
        .map_err(recall.reader.fail(Reason::StoreError))?;
    found.then_some(()).ok_or(Reason::CollectionShape)
}

/// `obsidian_links.IndexResolver.resolve` over the candidates, then the one candidate that bears the text as its name.
fn resolve(names: &Names, candidates: &BTreeSet<usize>, link: &str, name: &str) -> Result<Option<usize>, Reason> {
    let page = without_suffix(link.trim_matches(fold::is_space));
    let mut found = Vec::new();
    if !page.is_empty() {
        let key = fold::name_key(page).ok_or(Reason::NotPorted)?;
        // Obsidian lists no file below a folder whose name starts with a dot.
        let listed = |at: &usize| candidates.contains(at) && !names.paths[*at].split('/').any(|part| part.starts_with('.'));
        let tails = names.by_path.get(&key).into_iter().flatten().filter(|(at, _)| listed(at));
        let (whole, part): (Vec<_>, Vec<_>) = tails.partition(|(_, whole)| *whole);
        found = if whole.is_empty() { part } else { whole };
    }
    Ok(match found.as_slice() {
        [] => {
            let named = names.by_name.get(name).into_iter().flatten().filter(|at| candidates.contains(at));
            let named: Vec<&usize> = named.collect();
            if let [only] = named.as_slice() { Some(**only) } else { None }
        }
        [(only, _)] => Some(*only),
        _ => None,
    })
}
