//! The grammar of the overlay that adds statuses of a page (`lifecycle_statuses._Adapter`): every status has a lifecycle
//! class, and the keys, labels and aliases of all of them share one space of names. The text is the one of `fixed`.

use std::collections::{BTreeMap, HashMap};

use serde::Deserialize;
use serde_json::Value;

use super::{fixed, Document, Said};
use crate::derive::value::V;
use crate::note::{back, require};
use crate::protocol::Reason::{PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::{is_key, token, Entry};
use crate::schema::Registry;

/// The attribute that holds the lifecycle class.
const CLASS: &str = "class";

/// The closed values that `lifecycle_statuses` holds (`save_state_schema._statuses`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Statuses {
    /// Each lifecycle class, with the shipped status that Python's `remove` puts in the place of a status of that class.
    /// The engine makes no such removal, so it reads only the classes.
    classes: BTreeMap<String, String>,
    /// Whether every deprecated status names another one.
    pub replacement_required: bool,
}

impl Statuses {
    pub fn stated(state: &Value) -> Result<Statuses, Refusal> {
        Statuses::deserialize(state).map_err(|_| back(RegistrySkew))
    }

    /// `_Adapter.parse_document`. The chains of replacements are checked for every registry alike.
    pub fn read(&self, registry: &Registry, document: &Document) -> Result<Said, Refusal> {
        let entries = fixed::entries(registry, document, is_key)?;
        // Of a shipped status Python takes only the key here.
        let (shipped, own): (Vec<&Entry>, Vec<&Entry>) = entries.iter().partition(|entry| entry.is_shipped);
        let mut owners: HashMap<String, &str> = shipped.iter().map(|entry| (token(&entry.key), entry.key.as_str())).collect();
        for entry in own {
            let class = entry.attribute(CLASS).and_then(V::as_str);
            require(class.is_some_and(|class| self.classes.contains_key(class)), PageUnported)?;
            let names = [&entry.key, &entry.label].into_iter().chain(&entry.aliases);
            for name in names.filter(|name| !name.is_empty()) {
                let name = token(name);
                // Each name has to be one that a key could have.
                require(is_key(&name) && *owners.entry(name).or_insert(&entry.key) == entry.key, PageUnported)?;
            }
            let has_next = entry.replaced_by.is_some();
            require(if entry.is_active() { !has_next } else { has_next || !self.replacement_required }, PageUnported)?;
        }
        Ok(Said { sharing: vec![(registry.name.clone(), entries.clone())], entries })
    }
}
