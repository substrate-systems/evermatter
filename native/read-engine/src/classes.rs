//! The sensitivity classes that a save declares, and what its answer says of them (`evermatter.sensitivity_classes`).
//!
//! A mistake here shows a private page: a save that this module does not follow exactly goes back to Python.

use std::collections::BTreeSet;

use serde::Deserialize;

use crate::derive::lineage::token;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported, VaultLayout};
use crate::save::Refusal;

/// What the vault's registry says of the classes, as Python states it (`evermatter.save_state_classes`). Python states
/// none of it in a vault with a policy, where the answer about a class says more than its name.
#[derive(Deserialize)]
pub struct Rules {
    /// The header field that holds a page's classes.
    pub field: String,
    /// The classes that a new page may have, and all that a page may still have.
    active: BTreeSet<String>,
    held: BTreeSet<String>,
    /// How an answer says that the caller named the classes.
    declared: String,
    /// The answer about a page without a class, as JSON.
    unclassified: String,
}

impl Rules {
    /// `validated` for a new page: the classes in the registry's spelling and the caller's order, each once. A class
    /// that is not in force gives the call back, since Python words that refusal.
    pub fn new_page(&self, written: &[String]) -> Result<Vec<String>, Refusal> {
        among(&self.active, written)
    }

    /// The classes that the page of a recap has, and keeps with a later turn that declares the same or none
    /// (`episode_memory._write`). `stored` is None for a page whose field does not list classes as this engine writes them.
    pub fn kept(&self, stored: Option<Vec<String>>, declared: Option<&[String]>) -> Result<Vec<String>, Refusal> {
        let stored = stored.ok_or_else(|| back(PageUnported))?;
        require(!stored.is_empty() && stored.iter().all(|class| self.held.contains(class)), PageUnported)?;
        if let Some(declared) = declared {
            let declared: BTreeSet<String> = among(&self.held, declared)?.into_iter().collect();
            require(declared == stored.iter().cloned().collect(), ArgsUnported)?;
        }
        Ok(stored)
    }

    /// `report` of a page with these classes, which are not none.
    pub fn report(&self, classes: &[String]) -> Result<J, Refusal> {
        let Some(J::Obj(mut said)) = J::from_compact(&self.unclassified) else { return Err(back(VaultLayout)) };
        let own = [("classes", J::Arr(classes.iter().map(J::str).collect())), ("basis", J::str(&self.declared))];
        for (name, value) in own {
            let place = said.iter_mut().find(|(field, _)| field == name).ok_or_else(|| back(VaultLayout))?;
            place.1 = value;
        }
        Ok(J::Obj(said))
    }
}

pub(crate) fn among(known: &BTreeSet<String>, written: &[String]) -> Result<Vec<String>, Refusal> {
    let mut classes = Vec::new();
    for class in written.iter().map(|class| token(class)) {
        require(known.contains(&class), ArgsUnported)?;
        if !classes.contains(&class) {
            classes.push(class);
        }
    }
    Ok(classes)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rules() -> Rules {
        serde_json::from_value(serde_json::json!({
            "field": "sensitivity", "active": ["tide", "deck-log"], "held": ["tide", "deck-log", "old-berth"],
            "declared": "declared",
            "unclassified": r#"{"classes":[],"basis":"none","disclosure":{"governance":"off","statement":"Open."}}"#,
        }))
        .unwrap()
    }

    fn list(classes: &[&str]) -> Vec<String> {
        classes.iter().map(|class| (*class).to_owned()).collect()
    }

    /// A class that is lost here is a private page that everyone reads.
    #[test]
    fn a_new_page_gets_each_class_that_the_caller_names_or_none_is_saved() {
        let of = |classes: &[&str]| rules().new_page(&list(classes)).ok();
        assert_eq!(of(&["tide", "Deck Log", " TIDE\n"]), Some(list(&["tide", "deck-log"])));
        assert_eq!(of(&["deck_log", "tide"]), Some(list(&["deck-log", "tide"])));
        assert_eq!(of(&[]), Some(Vec::new()));
        for other in ["old-berth", "berth", "", " ", "?unknown", "tide, deck-log"] {
            assert_eq!(of(&["tide", other]), None, "{other}");
        }
    }

    #[test]
    fn a_later_turn_keeps_the_classes_of_its_page_or_goes_back() {
        let kept = |stored: Option<&[&str]>, declared: Option<&[&str]>| {
            let declared = declared.map(list);
            rules().kept(stored.map(list), declared.as_deref()).ok()
        };
        let both = Some(list(&["tide", "old-berth"]));
        assert_eq!(kept(Some(&["tide", "old-berth"]), None), both);
        assert_eq!(kept(Some(&["tide", "old-berth"]), Some(&["Old berth", "tide", "tide"])), both);
        for (stored, declared) in [
            (Some(["tide"].as_slice()), Some([].as_slice())),
            (Some(&["tide"]), Some(&["tide", "deck-log"])),
            (Some(&["tide", "deck-log"]), Some(&["tide"])),
            (Some(&["tide"]), Some(&["berth"])),
            (Some(&["Tide"]), None),
            (Some(&["berth"]), None),
            (Some(&[]), None),
            (None, None),
        ] {
            assert_eq!(kept(stored, declared), None, "{stored:?} {declared:?}");
        }
    }

    #[test]
    fn the_answer_names_the_classes_and_that_the_caller_gave_them() {
        let said = rules().report(&list(&["tide", "deck-log"])).unwrap();
        let disclosure = r#""disclosure":{"governance":"off","statement":"Open."}"#;
        let told = format!(r#"{{"classes":["tide","deck-log"],"basis":"declared",{disclosure}}}"#);
        assert_eq!(J::from_compact(&told), Some(said));
    }
}
