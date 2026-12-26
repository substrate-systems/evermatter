//! Whether a relation takes the pages that it joins, where one of them is an Entity (`relation_endpoints`).
//!
//! Python states for each relation the types that each end takes, with every narrower one, so no chain of types is
//! followed here. A type that does not fit is a fault that Python reports in its answer. Where it cannot decide it
//! reports nothing. Both give the call back, under two names.

use std::collections::{BTreeMap, BTreeSet};

use rusqlite::Connection;
use serde::Deserialize;

use super::page::{stored, Side};
use super::rules::{token, Endpoints, NoteType, Rules};
use super::{back, require};
use crate::derive::page::Page;
use crate::derive::value::V;
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, RegistrySkew};
use crate::save::Refusal;

/// The header field that names an Entity's type.
const TYPE: &str = "entity_type";

/// `evermatter.save_state_entities`.
#[derive(Deserialize)]
pub struct Ends {
    /// The role of an Entity page among the types of notes.
    role: String,
    /// Each registered name of a type, as `named` spells it, by the type it names.
    types: BTreeMap<String, String>,
    /// What each relation that declares its ends takes there.
    relations: BTreeMap<String, Takes>,
    /// The page of the vault's own types and its hash, or None for a vault without one.
    overlay: (String, Option<String>),
}

#[derive(Deserialize)]
struct Takes {
    subject: Types,
    object: Types,
}

/// The types that one end takes, and those of which the registry cannot say it.
#[derive(Deserialize)]
struct Types {
    fits: BTreeSet<String>,
    open: BTreeSet<String>,
}

/// `relation_endpoints.PageKind`: what a page is at the end of a relation, beside its role.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Kind {
    Note,
    /// An Entity, and its registered type where its page names one.
    Entity(Option<String>),
}

impl Kind {
    /// `relation_endpoints.page_kind`. A type that is no plain text counts as none, though Python may read one in it.
    pub fn of(page: &Page, meaning: &NoteType, rules: &Rules) -> Kind {
        match &rules.entity_ends {
            Some(ends) if meaning.role.as_ref() == Some(&ends.role) => Kind::Entity(ends.of(page.field(TYPE))),
            _ => Kind::Note,
        }
    }

    pub fn is_entity(&self) -> bool {
        matches!(self, Kind::Entity(_))
    }
}

/// How a page stands to one end of a relation, the worst answer first.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Fit {
    No,
    /// Python cannot decide it.
    Open,
    Yes,
}

impl Ends {
    /// `EntityTypeRegistry.resolve`. Python folds other letters than ASCII in two ways, so such a name has no type
    /// here.
    fn named(&self, written: &str) -> Option<String> {
        self.types.get(&token(&written.to_ascii_lowercase())).filter(|_| written.is_ascii()).cloned()
    }

    fn of(&self, written: Option<&V>) -> Option<String> {
        written.and_then(V::as_str).and_then(|name| self.named(name))
    }

    /// Refuses when the vault's own types are no longer the ones that Python read.
    fn stand(&self, store: &Connection) -> Result<(), Refusal> {
        let (page, sha256) = &self.overlay;
        require(stored(store, page)?.map(|held| held.base.sha256) == *sha256, RegistrySkew)
    }
}

/// `relation_endpoints.fits` for one page and one end.
fn fits(types: Option<&Types>, roles: &BTreeSet<String>, role: &str, kind: &Kind) -> Fit {
    match (kind, types) {
        (Kind::Note, _) if roles.contains(role) => Fit::Yes,
        (Kind::Note, _) => Fit::No,
        (Kind::Entity(Some(name)), Some(types)) if types.fits.contains(name) => Fit::Yes,
        (Kind::Entity(Some(name)), Some(types)) if !types.open.contains(name) => Fit::No,
        // Such an end takes no Entity, whatever its type.
        (Kind::Entity(None), Some(types)) if types.fits.is_empty() && types.open.is_empty() => Fit::No,
        _ => Fit::Open,
    }
}

/// How a relation takes both pages, by the types that it takes and by the roles (`sides_outside_endpoints`).
fn both(
    takes: Option<&Takes>,
    (roles, is_symmetric): (&Endpoints, bool),
    source: (&str, &Kind),
    target: (&str, &Kind),
) -> Fit {
    let ends = |from: (&str, &Kind), to: (&str, &Kind)| {
        let subject = fits(takes.map(|takes| &takes.subject), &roles.subject, from.0, from.1);
        subject.min(fits(takes.map(|takes| &takes.object), &roles.object, to.0, to.1))
    };
    let forward = ends(source, target);
    // Such a relation reads the same from both ends.
    if is_symmetric {
        forward.max(ends(target, source))
    } else {
        forward
    }
}

/// Refuses a relation whose declared ends do not take both pages for certain.
pub fn joins(
    store: &Connection,
    rules: &Rules,
    relation: &str,
    roles: (&Endpoints, bool),
    source: &Side,
    target: &Side,
) -> Result<(), Refusal> {
    let ends = rules.entity_ends.as_ref();
    if let (Some(ends), false) = (ends, source.kind == Kind::Note && target.kind == Kind::Note) {
        ends.stand(store)?;
    }
    let takes = ends.and_then(|ends| ends.relations.get(relation));
    match both(takes, roles, (&source.role, &source.kind), (&target.role, &target.kind)) {
        Fit::Yes => Ok(()),
        Fit::Open => Err(back(NameUnresolved)),
        Fit::No => Err(back(ArgsUnported)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    /// The file of questions that `native/test_note_entity_links.py` asks Python too. The answers go beside it.
    const ASKED: &str = "EVERMATTER_ENTITY_ENDS";

    fn read<T: serde::de::DeserializeOwned>(value: &Value) -> T {
        serde_json::from_value(value.clone()).expect("the state of the save")
    }

    fn ends() -> Ends {
        read(&json!({
            "role": "entity",
            "types": {"tide-hall": "tide-hall", "hall-of-tides": "tide-hall", "pilot": "pilot"},
            "relations": {"kept_by": {
                "subject": {"fits": ["tide-hall"], "open": ["raft"]}, "object": {"fits": ["pilot"], "open": []},
            }},
            "overlay": ["_Schema/invented.yaml", null],
        }))
    }

    fn entity(name: Option<&str>) -> Kind {
        Kind::Entity(name.map(str::to_owned))
    }

    /// The answer for the invented relation between two Entities.
    fn asked(is_symmetric: bool, source: Option<&str>, target: Option<&str>) -> Fit {
        let (ends, roles) = (ends(), Endpoints { subject: BTreeSet::new(), object: BTreeSet::new() });
        let [source, target] = [source, target].map(entity);
        both(ends.relations.get("kept_by"), (&roles, is_symmetric), ("entity", &source), ("entity", &target))
    }

    #[test]
    fn a_type_is_known_by_each_of_its_names_in_any_case() {
        let ends = ends();
        for written in ["tide-hall", "Hall of Tides", " TIDE_HALL "] {
            assert_eq!(ends.named(written).as_deref(), Some("tide-hall"), "{written}");
        }
        for written in ["", "bell hall", "tide-hall\u{212a}", "tide\u{2010}hall"] {
            assert_eq!(ends.named(written), None, "{written}");
        }
    }

    #[test]
    fn a_type_that_is_no_text_is_left_to_python() {
        let ends = ends();
        assert_eq!(ends.of(Some(&V::Str("Pilot".to_owned()))).as_deref(), Some("pilot"));
        let list = V::Seq(vec![V::Str("pilot".to_owned())]);
        for written in [V::Int(7), V::Bool(true), V::Null, list, V::Str("barnacle lore".to_owned())] {
            assert_eq!(ends.of(Some(&written)), None);
        }
        assert_eq!(ends.of(None), None);
    }

    #[test]
    fn a_type_that_nobody_can_place_is_no_misfit() {
        assert_eq!(asked(false, Some("tide-hall"), Some("pilot")), Fit::Yes);
        assert_eq!(asked(false, Some("pilot"), Some("pilot")), Fit::No);
        assert_eq!(asked(false, Some("raft"), Some("pilot")), Fit::Open);
        assert_eq!(asked(false, None, Some("pilot")), Fit::Open);
        assert_eq!(asked(false, None, Some("raft")), Fit::No, "Python reports the end that it can decide");
    }

    #[test]
    fn only_a_symmetric_relation_fits_from_its_other_end() {
        assert_eq!(asked(false, Some("pilot"), Some("tide-hall")), Fit::No);
        assert_eq!(asked(true, Some("pilot"), Some("tide-hall")), Fit::Yes);
        assert_eq!(asked(true, Some("pilot"), Some("raft")), Fit::Open);
        assert_eq!(asked(true, Some("pilot"), Some("pilot")), Fit::No);
    }

    #[test]
    fn types_that_another_writer_changed_are_not_used() {
        let store = Connection::open_in_memory().expect("a store");
        let made = "CREATE TABLE store_pages (path TEXT, body BLOB, revision INTEGER, sha256 TEXT)";
        store.execute_batch(made).expect("the table of the pages");
        let is_skewed = |ends: &Ends| match ends.stand(&store) {
            Ok(()) => false,
            Err(Refusal::Engine(reason)) => reason == RegistrySkew,
            Err(_) => panic!("another refusal"),
        };
        let (without, mut with) = (ends(), ends());
        with.overlay.1 = Some("first".to_owned());
        assert_eq!((is_skewed(&without), is_skewed(&with)), (false, true));
        let page = "INSERT INTO store_pages VALUES ('_Schema/invented.yaml', x'41', 1, 'first')";
        store.execute_batch(page).expect("the page of the types");
        assert_eq!((is_skewed(&without), is_skewed(&with)), (true, false));
        store.execute_batch("UPDATE store_pages SET sha256 = 'second'").expect("another version");
        assert!(is_skewed(&with));
    }

    #[test]
    fn a_relation_whose_types_nobody_stated_takes_no_entity_for_certain() {
        let roles = Endpoints { subject: BTreeSet::from(["note".to_owned()]), object: BTreeSet::new() };
        let pilot = entity(Some("pilot"));
        let answer = |role| both(None, (&roles, false), (role, &Kind::Note), ("entity", &pilot));
        assert_eq!((answer("note"), answer("raw")), (Fit::Open, Fit::No));
    }

    #[test]
    #[ignore = "native/test_note_entity_links.py runs it with the questions that Python answers too"]
    fn answer_the_questions() {
        let path = std::env::var(ASKED).expect("the file of the questions");
        let asked: Value =
            serde_json::from_slice(&std::fs::read(&path).expect("the questions")).expect("the questions");
        let ends: Ends = read(&asked["ends"]);
        // An end is the role of its page, and the type that the page names.
        let side = |end: &Value| {
            let role: String = read(&end[0]);
            let kind = if role == ends.role {
                Kind::Entity(end[1].as_str().and_then(|name| ends.named(name)))
            } else {
                Kind::Note
            };
            (role, kind)
        };
        let answers = asked["questions"].as_array().expect("a list").iter().map(|question| {
            let relation = question[0].as_str().expect("the key of a relation");
            let (declared, is_symmetric) =
                &asked["relations"][relation].as_array().map(|two| (&two[0], &two[1])).expect("two");
            let (source, target) = (side(&question[1]), side(&question[2]));
            let roles: Endpoints = read(declared);
            let takes = ends.relations.get(relation);
            match both(takes, (&roles, read(is_symmetric)), (&source.0, &source.1), (&target.0, &target.1)) {
                Fit::Yes => "fits",
                Fit::Open => "open",
                Fit::No => "misfit",
            }
        });
        let answers: Vec<&str> = answers.collect();
        std::fs::write(format!("{path}.answers"), serde_json::to_vec(&answers).expect("a list of words"))
            .expect("a file");
    }
}
