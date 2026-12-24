//! The preview of an observation: what the save of the same call would do and answer, without the save
//! (`observe_memory` with the operation `validate`, `semantic_writes.ExistingPreflight.as_dict`).
//!
//! The save's own plan is made as always and then dropped, so the two can never read or word a page in two ways. Its
//! token is what a later save shows as `review`, whoever makes that save.

use std::collections::{BTreeSet, HashSet};

use rusqlite::Connection;
use serde_json::Value;

use super::claim::Act;
use super::page::{is_reviewed, stored};
use super::rules::{Class, Rules};
use super::terminal::{object, texts};
use super::{back, require, unit, Asked};
use crate::derive::inputs::is_markdown;
use crate::derive::page::Page;
use crate::derive::unicode::strip;
use crate::derive::value::{self, Loaded, V};
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, PageUnported, VaultLayout};
use crate::read::canonical_uuid;
use crate::save::{Decision, Refusal, Request};
use crate::sha256::hex_digest;

/// The argument that asks for a preview, and the one that shows an earlier one.
const PREVIEW: &str = "preview";
const REVIEW: &str = "review";
/// A page's own record of the paths that it left (`page_lineage.FIELDS`).
const LINEAGE: [&str; 2] = ["moved_from", "reclassified_from"];
/// How an entry of the activation manifest names its page: by its id, or by its path and its text.
const BY_ID: &str = "exomem_id";
const BY_PATH: &str = "path_source_hash";
/// The version of the manifest and of its contract that this reads.
const VERSION: i64 = 1;
/// Where the manifest stands below the managed folder.
const MANIFEST: &str = "_Schema/semantic-activation.yaml";
/// The class of a status whose page is current (`lifecycle_statuses`).
const LIVE: &str = "live";

pub fn is_asked(args: &Value) -> bool {
    args.get(PREVIEW).and_then(Value::as_bool) == Some(true)
}

/// The answer to a preview of a new unit, or of other words for one that stands. Python previews the other changes of a
/// unit under other operations, and refuses the preview of a removal.
pub fn answer(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    require(matches!(Act::of(&request.args), None | Some(Act::Update)), ArgsUnported)?;
    let mut args = request.args.clone();
    let fields = args.as_object_mut().ok_or_else(|| back(ArgsUnported))?;
    fields.remove(PREVIEW);
    require(fields.get(REVIEW).is_none_or(Value::is_null), ArgsUnported)?;
    unit(request, &args, store, Asked::Preview)
}

/// What a preview shows of the plan of the save.
pub struct Shown {
    /// Whether Python asks for a relation of the note.
    pub is_full: bool,
    pub operation: &'static str,
    pub token: String,
    pub contract: J,
}

impl Shown {
    /// `ExistingPreflight.as_dict`. `is_ignored` tells of a reason that the save would not keep.
    pub fn semantic(self, path: &str, hashes: [&str; 2], is_grandfathered: bool, is_ignored: bool) -> J {
        let hash = hex_digest(self.token.as_bytes());
        let mut semantic = vec![
            ("applicability", J::str(if self.is_full { "full" } else { "structural" })),
            ("operation", J::str(self.operation)),
            ("path", J::str(path)),
            ("grandfathered", J::Bool(is_grandfathered)),
            ("transition_token", J::str(&self.token)),
            ("transition_hash", J::str(&hash)),
            ("relation_review_hash", J::str(&hash)),
            ("before_hash", J::str(hashes[0])),
            ("after_hash", J::str(hashes[1])),
            ("mutated", J::Bool(false)),
            ("contract_result", self.contract),
        ];
        if is_ignored {
            semantic.push(("relation_review_fields", object(vec![("ignored", texts(&["unlinked_reason".to_owned()]))])));
        }
        object(semantic)
    }
}

/// One page of the activation manifest.
struct Entry {
    is_by_id: bool,
    identity: String,
    path: String,
    /// The status that the page had, where the manifest names one.
    status: Option<String>,
}

/// The pages that the vault had when it took on its contract (`activation_manifest._validate_manifest`). Refuses a
/// manifest that Python could find a fault in: it then previews no note at all.
fn manifest(store: &Connection, rules: &Rules) -> Result<Vec<Entry>, Refusal> {
    let unsure = || back(VaultLayout);
    let text = stored(store, &rules.manifest)?.ok_or_else(unsure)?.text;
    let Loaded::Value { value: V::Map(root), unique: true } = value::load(&text)? else { return Err(unsure()) };
    let root = Fields(&root);
    let is_known = |key| matches!(root.get(key), Some(V::Int(VERSION)));
    require(root.0.len() == 3 && is_known("schema_version") && is_known("contract_version"), VaultLayout)?;
    let Some(V::Seq(pages)) = root.get("pages") else { return Err(unsure()) };
    let mut entries: Vec<Entry> = Vec::with_capacity(pages.len());
    let (mut named, mut heads) = (HashSet::new(), BTreeSet::new());
    let folder = rules.manifest.strip_suffix(MANIFEST).ok_or_else(unsure)?;
    for page in pages {
        let V::Map(page) = page else { return Err(unsure()) };
        let page = Fields(page);
        let text = |key| page.text(key).ok_or_else(unsure);
        let (kind, identity, path, hash) = (text("identity_kind")?, text("identity")?, text("path_at_activation")?, text("source_hash")?);
        let status = page.text("status");
        // Python records only a page that was current. A class it stands for has another name in no manifest of its own.
        let was_live = page.get("class_at_activation").is_none_or(|class| status.is_some() && class.as_str() == Some(LIVE));
        let more = usize::from(status.is_some()) + usize::from(page.get("class_at_activation").is_some());
        require(page.0.len() == 4 + more && was_live && !status.is_some_and(|status| strip(status).is_empty()), VaultLayout)?;
        let is_by_id = kind == BY_ID;
        require(if is_by_id { canonical_uuid(identity) } else { kind == BY_PATH && identity == path }, VaultLayout)?;
        require(hash.len() == 64 && hash.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')), VaultLayout)?;
        require(path.starts_with(folder) && is_plain_path(path), VaultLayout)?;
        require(entries.last().is_none_or(|last| last.path.as_str() < path), VaultLayout)?;
        require(!is_by_id || named.insert(identity.to_owned()), VaultLayout)?;
        heads.insert(path.split('/').next().unwrap_or(path).to_owned());
        entries.push(Entry { is_by_id, identity: identity.to_owned(), path: path.to_owned(), status: status.map(str::to_owned) });
    }
    // Which folders at the top are the vault's own is a setting that no state names, but the store holds no other page.
    let mut held = store.prepare("SELECT 1 FROM store_pages WHERE path = ?1 OR path > ?1 || '/' AND path < ?1 || '0' LIMIT 1")?;
    for head in heads {
        require(held.exists([head])?, VaultLayout)?;
    }
    Ok(entries)
}

/// The fields of a mapping whose keys are all different.
struct Fields<'a>(&'a [(V, V)]);

impl<'a> Fields<'a> {
    fn get(&self, key: &str) -> Option<&'a V> {
        self.0.iter().find(|(name, _)| name.as_str() == Some(key)).map(|(_, value)| value)
    }

    fn text(&self, key: &str) -> Option<&'a str> {
        self.get(key)?.as_str()
    }
}

/// Whether the text is a path of a Markdown page with nothing in it that a path library would write in another way.
fn is_plain_path(path: &str) -> bool {
    let name = path.rsplit('/').next().unwrap_or(path);
    is_markdown(name) && !path.contains('\\') && path.split('/').all(|part| !part.is_empty() && !part.starts_with('.'))
}

/// Whether the note was there when the vault took on its contract (`semantic_writes._grandfathered`). Refuses a page
/// that only its older path, or its text of that day, could still tell.
pub fn is_grandfathered(store: &Connection, rules: &Rules, note: &Page, id: &str) -> Result<bool, Refusal> {
    let entries = manifest(store, rules)?;
    if !is_reviewed(note, rules)? {
        return Ok(false);
    }
    let Some(own) = entries.iter().find(|entry| entry.is_by_id && entry.identity == id) else {
        let has_moved = LINEAGE.iter().any(|key| note.field(key).is_some_and(V::truthy));
        let is_at_path = entries.iter().any(|entry| !entry.is_by_id && entry.path == note.path);
        require(!is_at_path && !has_moved, PageUnported)?;
        return Ok(false);
    };
    require(rules.class(own.status.as_deref()) == Some(Class::Live), PageUnported)?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a manifest that Python refuses for one of its paths, and that would pass here.
    #[test]
    fn only_the_path_of_a_page_as_a_path_library_writes_it_is_plain() {
        for path in ["Notes/Oar.md", "Oar.MD", "Notes/Old oars/A shed.v2.md"] {
            assert!(is_plain_path(path), "{path}");
        }
        for path in ["", "/Notes/Oar.md", "Notes//Oar.md", "Notes/../Oar.md", "./Oar.md", "Notes\\Oar.md", "Oar.txt", ".md", "Notes/", ".bin/Oar.md"] {
            assert!(!is_plain_path(path), "{path}");
        }
    }
}
