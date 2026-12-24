//! The grammar of the fields of a page that have a role (`page_fields._Adapter`): an overlay only takes a shipped field
//! out of service, and a row holds nothing but its status.
//!
//! `page_fields._check` judges the pack alone, before Python states it.

use serde::Deserialize;
use serde_json::Value;

use super::narrowed::Narrowed;
use super::{Document, Said};
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::{find, Entry};
use crate::schema::Registry;

/// The state of the grammar (`save_state_schema._page_fields`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PageFields {
    pub narrowed: Narrowed,
}

impl PageFields {
    pub fn stated(state: &Value) -> Result<PageFields, Refusal> {
        PageFields::deserialize(state).map_err(|_| back(RegistrySkew))
    }

    /// `_Adapter.parse_document`. A field of the vault's own is a fault of the whole overlay.
    pub fn read(&self, registry: &Registry, document: &Document) -> Result<Said, Refusal> {
        self.narrowed.read(registry, document, |_, base, _| require(base.is_some(), PageUnported))
    }

    /// `_Adapter.put`. What else a row said is dropped.
    pub fn put(&self, document: &mut Document, entry: &Entry) -> Result<(), Refusal> {
        require(find(&self.narrowed.shipped, &entry.key).is_some(), ArgsUnported)?;
        self.narrowed.put(document, entry, |_, _, _| Vec::new())
    }
}
