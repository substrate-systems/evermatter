//! The way back to a kept version, as a save of its own (`contract.restore`).

use rusqlite::Connection;

use super::commit::{Saved, Saving};
use super::delta::{check, find, Entry, Overlay};
use super::{Asked, Held, Registry};
use crate::derive::inputs::Inputs;
use crate::derive::unicode::{require_assigned, strip};
use crate::edge::text::registry::{split, NO_OVERRIDE};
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
    let after = Overlay::read(registry, held.overlay.grammar.clone(), Some(text))?;
    // A text that no save rendered may read otherwise in Python, unless the grammar reads every text as Python does.
    require(text == NO_OVERRIDE || after.grammar.reads_any_text() || after.render()? == text, PageUnported)?;
    check(&registry.check, &held.overlay, &after)?;
    held.overlay.keeps_owner_values(&after)?;
    after.admits_restored(&held.overlay)?;

    let saving = Saving { request, registry, held, operation: "restore", why, text: text.to_owned(), after: &after };
    saving.plan(store, inputs, |saved| Ok(answer(registry, held, &after, why, given, saved)))
}

/// `registry_history.VERSION_RE`: `20260310T090021250000Z-1a2b3c4d`.
fn is_version(version: &str) -> bool {
    let shape = "00000000T000000000000Z-ffffffff";
    let fits = |(byte, form): (u8, u8)| match form {
        b'0' => byte.is_ascii_digit(),
        b'f' => matches!(byte, b'0'..=b'9' | b'a'..=b'f'),
        form => byte == form,
    };
    version.len() == shape.len() && version.bytes().zip(shape.bytes()).all(fits)
}

fn answer(registry: &Registry, held: &Held, after: &Overlay, why: &str, version: &str, saved: Saved) -> J {
    let removed = gone(&held.overlay.entries, &after.entries);
    let keys = |keys: &[&str]| J::Arr(keys.iter().copied().map(J::str).collect());
    // An exact restore can take keys from each registry that the overlay holds.
    let missing = held.overlay.sharing.iter().zip(&after.sharing).map(|((name, held), (_, after))| (name.as_str(), gone(held, after)));
    let missing: Vec<(&str, Vec<&str>)> = missing.filter(|(_, keys)| !keys.is_empty()).collect();
    let line = format!(
        "{}: restored version {version}{}. Pages keep their bytes; a page using a removed key is now unregistered \
         debt. Undo: {}",
        registry.name, clause(&missing), saved.route
    );
    J::obj([
        ("subject", J::str(&registry.name)),
        ("valid", J::Bool(true)),
        ("why", J::str(why)),
        ("restored", J::str(version)),
        ("removed_keys", keys(&removed)),
        ("removed_by_registry", J::obj(missing.iter().map(|(name, gone)| (*name, keys(gone))))),
        ("findings", J::Arr(Vec::new())),
        ("vocabulary_receipt", J::Arr(vec![J::Str(line)])),
        ("saved", saved.saved),
    ])
}

/// The keys that only the first of the two has, sorted.
fn gone<'a>(before: &'a [Entry], after: &[Entry]) -> Vec<&'a str> {
    let mut gone: Vec<&str> = before.iter().map(|entry| entry.key.as_str()).collect();
    gone.retain(|key| find(after, key).is_none());
    gone.sort_unstable();
    gone
}

/// `contract._removed_clause`: each registry is named only where several lost keys.
fn clause(missing: &[(&str, Vec<&str>)]) -> String {
    match missing {
        [] => String::new(),
        [(_, keys)] => format!("; removed {}", keys.join(", ")),
        several => {
            let mut named: Vec<String> = several.iter().map(|(name, keys)| format!("{name} {}", keys.join(", "))).collect();
            named.sort();
            format!("; removed {}", named.join("; "))
        }
    }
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
