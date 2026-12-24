//! `schema_memory` of a registry whose shipped entries are fixed, so that an overlay only adds (`FixedPackAdapter`):
//! what a proposal would register, a save of it, and the way back to a kept version.
//!
//! Python's own code is the reference (`vocabulary.registry`, `vocabulary.contract`, `registry_history`). It words every
//! refusal of a proposal, so a proposal with a fault goes back before anything is written. The state names the registry,
//! its keys and its attributes. This module knows only the generic fields of an entry.

mod commit;
mod delta;
mod grammar;
#[cfg(test)]
mod proof;
mod propose;
mod restore;
mod save;

use std::collections::BTreeMap;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{Map, Value};

use self::delta::{Entry, Overlay};
use self::grammar::Grammar;
use crate::derive::inputs::Inputs;
use crate::derive::unicode::require_assigned;
use crate::derive::value::V;
use crate::json::J;
use crate::note::page::stored;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, Governance, PageUnported};
use crate::save::plan::{Base, Plan, RegistryPage, Write};
use crate::save::{Decision, Refusal, Request};
use crate::sha256::hex_digest;

/// The operations of `manage_memory` and `inspect_memory` that this module answers.
pub fn schema_memory(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    let call: Call = serde_json::from_value(request.args.clone()).map_err(|_| back(ArgsUnported))?;
    require(call.other.values().all(Value::is_null), ArgsUnported)?;
    let inputs = request.inputs()?;
    let asked = call.arguments;
    match call.operation.as_str() {
        "schema.preview" => {
            let (registry, held) = opened(request, store, &inputs, &asked)?;
            require(asked.is_question(), ArgsUnported)?;
            propose::propose(&registry, &held, &asked.proposal).map(Decision::Answer)
        }
        "schema.save" => {
            let (registry, held) = opened(request, store, &inputs, &asked)?;
            require(asked.version.is_none(), ArgsUnported)?;
            held.overlay.grammar.stands(store)?;
            save::save(request, store, inputs, &registry, &held, &asked).and_then(|plan| committed(&held, plan))
        }
        "schema.restore" => {
            let (registry, held) = opened(request, store, &inputs, &asked)?;
            require(asked.proposal.is_null(), ArgsUnported)?;
            held.overlay.grammar.stands(store)?;
            restore::restore(request, store, inputs, &registry, &held, &asked).and_then(|plan| committed(&held, plan))
        }
        _ => Err(back(ArgsUnported)),
    }
}

/// The commit of the plan, once the grammar has judged its new overlay.
fn committed(held: &Held, mut plan: Plan) -> Result<Decision, Refusal> {
    for write in &mut plan.writes {
        if let Write::Registry(RegistryPage::Overlay { body, is_derived_from, .. }) = write {
            let text = std::str::from_utf8(body.bytes()).map_err(|_| back(PageUnported))?;
            if let Some(changes_rows) = held.overlay.changes_rows(text)? {
                *is_derived_from = changes_rows;
            }
        }
    }
    Ok(Decision::Commit(Box::new(plan)))
}

/// The public arguments of the grouped tool.
#[derive(Deserialize)]
struct Call {
    operation: String,
    arguments: Asked,
    /// How much of the answer the caller sees. The answer that is stored is the same.
    #[serde(default, rename = "detail")]
    _detail: Option<String>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// The arguments of the operation. Any other one, such as the scope of another instance, is Python's.
#[derive(Deserialize)]
struct Asked {
    subject: String,
    #[serde(default)]
    proposal: Value,
    expected_hash: Option<String>,
    version: Option<String>,
    why: Option<String>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

impl Asked {
    fn is_question(&self) -> bool {
        self.expected_hash.is_none() && self.version.is_none() && self.why.is_none()
    }

    /// The reason of a save. Python words the refusal of a save without one.
    fn reason(&self) -> Result<&str, Refusal> {
        let why = self.why.as_deref().map(crate::derive::unicode::strip).filter(|why| !why.is_empty());
        why.ok_or_else(|| back(ArgsUnported))
    }
}

/// What the door states with the call (`save_state_schema`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Stated {
    /// Whether no rule of access has to judge a page of the registry.
    is_open: bool,
    /// None for a registry that Python serves.
    registry: Option<Registry>,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Registry {
    name: String,
    /// The page of the overlay, the folder of its kept versions, and the log.
    overlay: String,
    kept: String,
    log: String,
    /// How the log names the overlay.
    title: String,
    /// The prefix of every Entity page.
    entities: String,
    fields: Vec<String>,
    attributes: Vec<String>,
    /// `parent`, `description` and `attributes.<name>` that an entry keeps.
    immutable: Vec<String>,
    cap: usize,
    max_bytes: usize,
    /// Whether the entries are labels, which no derived row reads by their key.
    holds_labels: bool,
    check: Check,
    /// How the overlay is written, and the closed values of that grammar.
    grammar: grammar::Word,
    grammar_state: Value,
    shipped: Vec<Value>,
    /// `contract.save_contract` as JSON without spaces, which keeps the order of its fields.
    contract: String,
    /// `registry_history._principal_fields`.
    principal: Map<String, Value>,
    /// The call that restores a version, cut where the version stands.
    route: Vec<String>,
    /// The next step after a new key, cut where the key stands.
    tie: Option<Vec<String>>,
    /// The hash of the overlay that Python read, what it read there, and whether it found no fault.
    sha256: Option<String>,
    digest: String,
    is_clean: bool,
    /// The attributes of the one new row, in the order of the call.
    attribute_order: Vec<String>,
}

impl Registry {
    fn shipped(&self) -> Result<Vec<Entry>, Refusal> {
        self.shipped.iter().map(|row| Entry::shipped(&value(row)?)).collect()
    }
}

/// The adapter's own check of an entry.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Check {
    /// The values that an attribute may have. None where only Python can judge an entry.
    values: Option<BTreeMap<String, Vec<String>>>,
    /// The attributes that hold a short relative path.
    paths: Vec<String>,
    /// The fields that Python's check reads beside the attributes.
    reads: Vec<String>,
}

/// The registry as the store holds it now.
struct Held {
    /// The overlay's text and version. None for a vault without one.
    text: Option<String>,
    base: Option<Base>,
    overlay: Overlay,
    /// `Snapshot.content_hash`.
    hash: String,
}

impl Held {
    /// Python says that a registry changed since the caller read it. The hash is the one of this very turn.
    fn is_expected(&self, asked: &Asked) -> Result<(), Refusal> {
        require(asked.expected_hash.as_ref() == Some(&self.hash), ArgsUnported)
    }
}

/// `registry.NO_OVERLAY_HASH`.
const NO_OVERLAY: &str = "none";

fn opened(request: &Request, store: &Connection, inputs: &Inputs, asked: &Asked) -> Result<(Registry, Held), Refusal> {
    require(asked.other.values().all(Value::is_null), ArgsUnported)?;
    let stated: Stated = request.stated("schema")?;
    require(stated.is_open, Governance)?;
    let registry = stated.registry.ok_or_else(|| back(ArgsUnported))?;
    require(asked.subject == registry.name, ArgsUnported)?;
    require(registry.is_clean, PageUnported)?;
    let page = stored(store, &registry.overlay)?;
    // The door read the overlay before another writer changed it.
    if page.as_ref().map(|page| &page.base.sha256) != registry.sha256.as_ref() {
        return Err(Refusal::Conflict);
    }
    let (text, base) = page.map_or((None, None), |page| (Some(page.text), Some(page.base)));
    if let Some(text) = &text {
        require(text.len() <= registry.max_bytes, PageUnported)?;
        require_assigned(inputs.versions.unicode, text)?;
    }
    let grammar = Grammar::stated(registry.grammar, &registry.grammar_state)?;
    if grammar.folds_names() {
        require_assigned(inputs.versions.unicode, &asked.proposal.to_string())?;
    }
    let overlay = Overlay::read(&registry, grammar, text.as_deref())?;
    // Python read the same text with another reader of YAML.
    require(digest(&registry.name, &overlay.entries)? == registry.digest, PageUnported)?;
    overlay.is_as_stated()?;
    let hash = text.as_deref().map_or_else(|| NO_OVERLAY.to_owned(), content_hash);
    Ok((registry, Held { text, base, overlay, hash }))
}

/// `registry.content_hash`: every line end counts as one line feed.
fn content_hash(text: &str) -> String {
    hex_digest(text.replace("\r\n", "\n").replace('\r', "\n").as_bytes())
}

/// `registry.effective_digest`.
fn digest(name: &str, entries: &[Entry]) -> Result<String, Refusal> {
    let mut entries: Vec<&Entry> = entries.iter().collect();
    entries.sort_by(|one, two| one.key.cmp(&two.key));
    let entries = entries.into_iter().map(|entry| Ok(J::Obj(entry.row()?))).collect::<Result<_, Refusal>>()?;
    let effective = J::Arr(vec![J::str(name), J::Arr(entries)]);
    let text = crate::derive::pyjson::dumps(&effective, crate::derive::pyjson::UNICODE_COMPACT_SORTED);
    Ok(content_hash(&text))
}

/// A value of the call as YAML has it. A number that Python would hold in another form goes back.
fn value(given: &Value) -> Result<V, Refusal> {
    Ok(match given {
        Value::Null => V::Null,
        Value::Bool(value) => V::Bool(*value),
        Value::Number(number) => match (number.as_i64(), number.as_f64()) {
            (Some(whole), _) => V::Int(whole),
            (None, Some(float)) if number.is_f64() => V::Float(float),
            _ => return Err(back(ArgsUnported)),
        },
        Value::String(text) => V::str(text),
        Value::Array(items) => V::Seq(items.iter().map(value).collect::<Result<_, _>>()?),
        Value::Object(entries) => {
            let entry = |(key, held): (&String, &Value)| Ok((V::str(key), value(held)?));
            V::Map(entries.iter().map(entry).collect::<Result<_, Refusal>>()?)
        }
    })
}

/// The text with `put` at each place where it was cut.
fn filled(parts: &[String], put: &str) -> String {
    parts.join(put)
}
