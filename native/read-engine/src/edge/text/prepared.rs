//! The prepared transition: the JSON file that says from which state to which a save took a page, so that Python can
//! recognise an exact replay of the save's transition token.
//!
//! It holds one digest over the save's other files. The log is one of them, and its bytes are known only in the turn,
//! so a command names the files and the transaction renders the record.

use serde_json::{json, Map, Value};

use super::Body;
use crate::model::PageRef;
use crate::sha256::hex_digest;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Prepared {
    pub(crate) fields: Map<String, Value>,
    covers: Vec<PageRef>,
}

impl Prepared {
    /// `fields` is the record without `auxiliary_hash`. `covers` are the files that the digest covers, in the order
    /// that Python joins them: the log, the back references of cited sources, then the history entry.
    pub fn new(fields: Map<String, Value>, covers: Vec<PageRef>) -> Prepared {
        Prepared { fields, covers }
    }

    /// The record once every other file of the save has its bytes. `sha256` gives the digest of the bytes that this
    /// save writes at a page, and None for a page that it does not write.
    pub fn render(&self, sha256: impl Fn(&PageRef) -> Option<String>) -> Option<Body> {
        let mut writes = Vec::new();
        for page in &self.covers {
            writes.push(json!({"path": page.as_str(), "content_hash": sha256(page)?}));
        }
        // serde_json sorts an object's keys, as Python's `sort_keys` does.
        let sealed = json!({"schema_version": 1, "writes": writes}).to_string();
        let mut record = self.fields.clone();
        record.insert("auxiliary_hash".into(), hex_digest(sealed.as_bytes()).into());
        let mut text = serde_json::to_string_pretty(&record).ok()?;
        text.push('\n');
        Some(Body(text.into_bytes()))
    }
}
