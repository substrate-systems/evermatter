//! The blocks that a caller gets once and then holds: the later-turns move (`read_next_action.attach_later_turns`), the
//! capture policy with the domains that save differently (`capture_carrier.py`), and the hook's cadence
//! (`hook_cadence_carrier.py`).
//!
//! None of them reads the vault's pages, so the worker sends each one whole. The engine decides whether it has room.

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::Value;

use super::super::asked::Asked;
use super::super::parts::{rules, Draft, Part};
use super::super::Recall;
use crate::json::J;
use crate::protocol::Reason;

/// The move that asks for a recall on a later turn, and the largest share of the packet that it holds back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LaterTurns {
    text: Option<String>,
    share: f64,
}

pub fn later_turns(_asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<LaterTurns>(sent)?))
}

impl Part for LaterTurns {
    fn reserve(&self, _recall: &Recall, draft: &mut Draft) -> Result<i64, Reason> {
        let size = self.text.as_deref().map_or(0, chars);
        Ok(if size as f64 <= draft.limit as f64 * self.share { size } else { 0 })
    }

    fn attach(&self, _recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let Some(text) = &self.text else { return Ok(()) };
        if draft.used + chars(text) > draft.limit {
            draft.diagnose("later_turns_unavailable");
            return Ok(());
        }
        draft.used += chars(text);
        draft.put("later_turns", J::str(text.as_str()))
    }
}

fn chars(text: &str) -> i64 {
    text.chars().count() as i64
}

/// The digests of the carried blocks that the caller holds once it has this packet, by their keys, for the packet's
/// continuity token (`capture_carrier.stamp`).
#[derive(Clone, Default)]
pub struct Holds(pub BTreeMap<&'static str, String>);

/// What the caller is owed of one block (`capture_carrier.Policy`), decided as if the packet had room for all.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Owed {
    /// The block as compact JSON.
    block: String,
    digest: String,
    /// The caller's token names this digest.
    held: bool,
    /// The characters that the packet counts for the block.
    size: i64,
    /// The smallest packet that a caller may ask for: the block leaves at least that much to the map.
    least: i64,
}

struct Carried {
    key: &'static str,
    owed: Option<Owed>,
    block: J,
}

fn carried(key: &'static str, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    let owed: Option<Owed> = rules(sent)?;
    let block = match &owed {
        Some(owed) => J::from_compact(&owed.block).ok_or(Reason::BadFrame)?,
        None => J::Null,
    };
    Ok(Box::new(Carried { key, owed, block }))
}

pub fn capture_policy(_asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    carried("capture_policy", sent)
}

pub fn capture_scopes(_asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    carried("capture_scopes", sent)
}

pub fn hook_cadence(_asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    carried("hook_cadence", sent)
}

/// The characters that one of these blocks held back, by its key.
#[derive(Clone, Default)]
struct Reserved(BTreeMap<&'static str, i64>);

impl Part for Carried {
    fn reserve(&self, recall: &Recall, draft: &mut Draft) -> Result<i64, Reason> {
        let Some(owed) = self.owed.as_ref().filter(|owed| !owed.held) else { return Ok(0) };
        if recall.room(draft) - owed.size < owed.least {
            return Ok(0);
        }
        let mut reserved = draft.held::<Reserved>().cloned().unwrap_or_default();
        reserved.0.insert(self.key, owed.size);
        draft.hold(reserved);
        Ok(owed.size)
    }

    fn attach(&self, _recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let Some(owed) = &self.owed else { return Ok(()) };
        let reserved = draft.held::<Reserved>().is_ok_and(|reserved| reserved.0.contains_key(self.key));
        let served = reserved && draft.used + owed.size <= draft.limit;
        if served {
            draft.used += owed.size;
            draft.put(self.key, self.block.clone())?;
        }
        if served || owed.held {
            let mut holds = draft.held::<Holds>().cloned().unwrap_or_default();
            holds.0.insert(self.key, owed.digest.clone());
            draft.hold(holds);
        }
        Ok(())
    }
}
