//! The way back to a kept version, as a save of its own (`contract.restore`).

use rusqlite::Connection;

use super::commit::{Saved, Saving};
use super::delta::{check, Entry, Overlay};
use super::{Asked, Held, Registry};
use crate::derive::inputs::Inputs;
use crate::derive::unicode::{require_assigned, strip};
use crate::edge::text::registry::{rendered, split, NO_OVERRIDE};
use crate::json::J;
use crate::note::page::stored;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};

pub fn restore(
    request: &Request, store: &Connection, inputs: Inputs, registry: &Registry, held: &Held, asked: &Asked,
) -> Result<Plan, Refusal> {
    let given = asked.version.as_deref().ok_or_else(|| back(ArgsUnported))?;
    let why = asked.reason()?;
    held.is_expected(asked)?;
    let version = strip(given);
    require(is_version(version), ArgsUnported)?;
    let page = format!("{}/{version}.yaml", registry.kept);
    if store.prepare("SELECT 1 FROM store_held WHERE path = ?1")?.exists([&page])? {
        return Err(Refusal::PathHeld); // Python reads the file, which someone changed outside
    }
    let kept = stored(store, &page)?.ok_or_else(|| back(ArgsUnported))?;
    let text = split(&kept.text);
    require_assigned(inputs.versions.unicode, text)?;
    let shipped: Vec<Entry> = held.overlay.entries.iter().filter(|entry| entry.is_shipped).cloned().collect();
    let after = Overlay::read(registry, &shipped, Some(text))?;
    // A text that no save rendered may read otherwise in Python.
    require(text == NO_OVERRIDE || rendered(&after.document())? == text, PageUnported)?;
    check(&registry.check, &held.overlay, &after)?;

    let saving = Saving { request, registry, held, operation: "restore", why, text: text.to_owned(), after: &after };
    saving.plan(store, inputs, |saved| Ok(answer(registry, held, &after, why, given, saved)))
}

/// `registry_history.VERSION_RE`: `20260310T090021250000Z-1a2b3c4d`.
pub fn is_version(version: &str) -> bool {
    let shape = "00000000T000000000000Z-ffffffff";
    let fits = |(byte, form): (u8, u8)| match form {
        b'0' => byte.is_ascii_digit(),
        b'f' => matches!(byte, b'0'..=b'9' | b'a'..=b'f'),
        form => byte == form,
    };
    version.len() == shape.len() && version.bytes().zip(shape.bytes()).all(fits)
}

pub fn answer(registry: &Registry, held: &Held, after: &Overlay, why: &str, version: &str, saved: Saved) -> J {
    let mut removed: Vec<&str> = held.overlay.entries.iter().map(|entry| entry.key.as_str()).collect();
    removed.retain(|key| after.entries.iter().all(|entry| entry.key != *key));
    removed.sort_unstable();
    let keys = || J::Arr(removed.iter().copied().map(J::str).collect());
    let gone = if removed.is_empty() { String::new() } else { format!("; removed {}", removed.join(", ")) };
    let line = format!(
        "{}: restored version {version}{gone}. Pages keep their bytes; a page using a removed key is now unregistered \
         debt. Undo: {}",
        registry.name, saved.route
    );
    J::obj([
        ("subject", J::str(&registry.name)),
        ("valid", J::Bool(true)),
        ("why", J::str(why)),
        ("restored", J::str(version)),
        ("removed_keys", keys()),
        ("removed_by_registry", if removed.is_empty() { J::Obj(Vec::new()) } else { J::obj([(registry.name.as_str(), keys())]) }),
        ("findings", J::Arr(Vec::new())),
        ("vocabulary_receipt", J::Arr(vec![J::Str(line)])),
        ("saved", saved.saved),
    ])
}

#[cfg(test)]
mod tests {
    use super::is_version;

    #[test]
    fn the_name_of_a_version() {
        assert!(is_version("20260310T090021250000Z-1a2b3c4d"));
        for other in ["", "20260310T090021250000Z-1a2b3c4", "20260310X090021250000Z-1a2b3c4d", "20260310T09002125000AZ-1a2b3c4d",
                      "20260310T090021250000Z-1A2b3c4d", "20260310T090021250000Z_1a2b3c4d"] {
            assert!(!is_version(other), "{other}");
        }
    }
}
