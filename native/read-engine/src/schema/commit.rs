//! The one commit of a changed overlay (`registry.commit`, `registry_history.commit`): the overlay, the version of it
//! that this save replaces, and a line in the log.

use std::sync::Arc;

use rusqlite::Connection;

use super::delta::{added, find, Entry, Overlay};
use super::{content_hash, digest, filled, Held, Registry};
use crate::derive::inputs::Inputs;
use crate::derive::temporal::DateTime;
use crate::derive::unicode::split_space;
use crate::edge::text::registry::{overlay, Kept, NO_OVERRIDE};
use crate::edge::text::SharedEdit;
use crate::json::J;
use crate::model::PageRef;
use crate::note::page::stored;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported, VaultLayout};
use crate::save::plan::{Plan, RegistryPage, Write};
use crate::save::terminal::committed;
use crate::save::{Refusal, Request};
use crate::sha256::hex_digest;

/// How the audit rows name the save.
const OPERATION: &str = "schema_memory";
/// How the log does.
const LOGGED: &str = "schema";
/// How much of a hash a header and a name show.
const SHORT: usize = 8;

/// One changed overlay.
pub struct Saving<'a> {
    pub request: &'a Request,
    pub registry: &'a Registry,
    pub held: &'a Held,
    pub operation: &'static str,
    pub why: &'a str,
    /// The new text, and what it says.
    pub text: String,
    pub after: &'a Overlay,
}

/// What the answer says of the commit.
pub struct Saved {
    /// The call that takes the save back.
    pub route: String,
    /// The keys that are in effect now and were not before.
    pub added: Vec<String>,
    /// The part `saved` of the answer.
    pub saved: J,
}

impl Saving<'_> {
    pub fn plan(
        self, store: &Connection, inputs: Inputs, leaf: impl FnOnce(Saved) -> Result<J, Refusal>,
    ) -> Result<Plan, Refusal> {
        let Saving { request, registry, held, text, after, .. } = &self;
        request.agrees(inputs.hold(store)?, "a page that the state was read from changed since")?;
        // The store keeps no second version of the same bytes.
        require(held.text.as_ref() != Some(text), ArgsUnported)?;
        require(text.len() <= registry.max_bytes, ArgsUnported)?;
        let now = DateTime::at(request.given.at_ns);
        let second = DateTime { micros: 0, ..now }.iso('T').replace("+00:00", "Z");
        let version = version(now, &held.hash);
        let (page, kept) = (named(&registry.overlay)?, named(&format!("{}/{version}.yaml", registry.kept))?);
        let log = named(&registry.log)?;
        let reason = split_space(self.why).collect::<Vec<_>>().join(" ");
        let hash = content_hash(text);
        let added = added(&held.overlay.entries, &after.entries);

        let previous = held.text.as_deref().unwrap_or(NO_OVERRIDE);
        let mut header = vec![
            ("operation", J::str(self.operation)),
            ("why", J::str(&reason)),
            ("before", J::str(short(&held.hash))),
            ("after", J::str(short(&hash))),
            ("before_source_hash", J::Str(hex_digest(previous.as_bytes()))),
            ("after_source_hash", J::Str(hex_digest(text.as_bytes()))),
            ("at", J::str(&second)),
        ];
        for (name, value) in &registry.principal {
            header.push((name, J::str(value.as_str().ok_or_else(|| back(ArgsUnported))?)));
        }
        let keys = || J::Arr(added.iter().map(J::str).collect());
        if !added.is_empty() {
            header.push(("added", J::obj([(registry.name.as_str(), keys())])));
        }
        let keeps = Kept::keep(kept.clone(), page.clone(), &J::obj(header), held.text.as_deref());
        let told = format!("schema_memory {}: {reason} ({} -> {})", self.operation, short(&held.hash), short(&hash));
        let line = logged(store, registry, &second, &told)?;

        let saved = J::obj([
            ("path", J::str(&registry.overlay)),
            ("content_hash", J::str(&hash)),
            ("previous_hash", J::str(&held.hash)),
            ("effective_digest", J::Str(digest(&registry.name, &after.entries)?)),
            ("history", J::obj([("version", J::str(&version)), ("snapshot", J::str(kept.as_str()))])),
        ]);
        // Python takes the versions past the newest twenty away and records the new keys after its own commit too.
        let follows = J::obj([
            ("name", J::str(&registry.name)),
            ("version", J::str(&version)),
            ("added", keys()),
            ("rendered", J::str(text)),
        ]);
        let written = RegistryPage::Overlay {
            page,
            base: held.base.clone(),
            body: overlay(text),
            is_derived_from: after.grammar.feeds_rows() && !only_new_labels(registry, &held.overlay, after),
        };
        let leaf = leaf(Saved { route: filled(&registry.route, &version), added, saved })?;
        let answer = committed(&request.given, ("paths", J::Arr(Vec::new())), 0, leaf, &[]);
        Ok(Plan {
            operation: OPERATION.to_owned(),
            writes: vec![
                Write::Registry(written),
                Write::Registry(RegistryPage::Kept(keeps)),
                Write::Shared { page: log, edits: vec![line] },
            ],
            reads: Vec::new(),
            relations: None,
            landings: Vec::new(),
            entities: registry.entities.clone(),
            meta: Vec::new(),
            records: None,
            derived: Some(Arc::new(inputs)),
            collection_free: false, // Python drops what it holds of the registries then
            intents: vec![J::obj([("registry_saved", follows)])],
            finish: Box::new(move |_| answer),
        })
    }
}

/// `registry_history.version_id`: the time to the microsecond, then the start of the hash that the save replaces.
fn version(now: DateTime, hash: &str) -> String {
    let digits = DateTime { micros: 0, ..now }.iso('T').replace("+00:00", "").replace(['-', ':'], "");
    let is_hash = short(hash).len() == SHORT && short(hash).bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'));
    let tag = if is_hash { hash.to_owned() } else { hex_digest(hash.as_bytes()) };
    format!("{digits}{:06}Z-{}", now.micros, short(&tag))
}

fn short(hash: &str) -> &str {
    hash.get(..SHORT).unwrap_or(hash)
}

fn named(path: &str) -> Result<PageRef, Refusal> {
    PageRef::new(path).ok_or_else(|| back(PageUnported))
}

/// The line of the log, as `vault.prepend_log_entry` writes the words of a caller.
fn logged(store: &Connection, registry: &Registry, second: &str, told: &str) -> Result<SharedEdit, Refusal> {
    let log = stored(store, &registry.log)?.ok_or_else(|| back(VaultLayout))?; // Python then says so in the answer
    require(!told.contains("[["), ArgsUnported)?; // Python takes the marks of a link out
    let (heading, text) = (format!("## [{second}] {LOGGED} | {}", registry.title), format!("> {told}"));
    if log.text.contains(&format!("{heading}\n\n{text}\n")) {
        return Err(Refusal::Conflict); // Python writes no second line for the same change in one second
    }
    Ok(SharedEdit::Log { heading, text, names_trim: false })
}

/// `rederive._registers_labels_only`: whether the save only adds keys to a registry of labels, so that no page derives
/// again.
fn only_new_labels(registry: &Registry, before: &Overlay, after: &Overlay) -> bool {
    // Each registry that the overlay holds must keep what it had, and one of them must gain an entry.
    let pairs = || before.sharing.iter().zip(&after.sharing).map(|((_, before), (_, after))| (before, after));
    let keeps = |(before, after): (&Vec<Entry>, &Vec<Entry>)| {
        before.iter().all(|entry| find(after, &entry.key).is_some_and(|new| new.equals(entry)))
    };
    registry.holds_labels && pairs().all(keeps) && pairs().any(|(before, after)| after.len() > before.len())
}
