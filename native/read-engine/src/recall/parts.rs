//! The parts of a recall's packet, and how each one is added.
//!
//! A part follows one block of Python's packet. The module that makes it declares an `Entry` in the `PARTS` of its
//! folder: its name, the parts that it reads, and how it is admitted. `ORDER` says when it runs, and `PLACES` where
//! each key stands in the packet.

use std::any::{Any, TypeId};
use std::collections::HashMap;

use serde::de::DeserializeOwned;
use serde_json::Value;

use crate::json::J;
use crate::links::emitted;
use crate::protocol::{Reason, Record};

use super::asked::Asked;
use super::map::length;
use super::{day, map, slice, units, work, Recall};

/// The parts in the order in which they run. Each one runs after those that it needs.
const ORDER: &[&str] = &[
    "map",
    "stance",
    "turn_slice",
    "standing_rules",
    "task_context",
    "positions",
    "domain_profiles",
    "recurrence",
    "skills",
    "fitting_lines",
    "domain_registers",
    "continuity",
    "episode_due",
    "records_links",
    "next_action",
    "later_turns",
    "agenda",
    "capture_policy",
    "capture_scopes",
    "hook_cadence",
    "subject_records",
    "upkeep",
    "sensed_model",
    "records",
    "next_action_settled",
    "citations",
    "relevant_due_refs",
    "owner_page",
    "vocabulary_delta",
    "registry_notice",
    "continuity_stamp",
    "initiator",
    "user_summary",
    "packet",
    "log",
];

/// The packet's keys in Python's order, which is the order in which its own steps add them. The door's filter then
/// puts some of them first.
const PLACES: &[&str] = &[
    "missing",
    "budget",
    "generation",
    "abstained",
    "map",
    "stance",
    "task_context",
    "turn_slice",
    "positions",
    "standing_rules",
    "domain_profiles",
    "recurrence",
    "skills",
    "fitting_lines",
    "domain_registers",
    "continuity",
    "episode_due",
    "next_action",
    "later_turns",
    "agenda",
    "capture_policy",
    "capture_scopes",
    "hook_cadence",
    "subject_records",
    "upkeep",
    "records",
    "relevant_due_refs",
    "owner_page",
    "vocabulary_delta",
    "notice",
    "lag",
    "trigger",
    "intent_resolution",
    "initiator",
    "user_summary",
    "limits",
];

/// One admitted part. It holds what its rules and the request's arguments decide before any store work.
pub trait Part {
    /// Ask for what the part reads from the engine's memory. Every part asks before the first one runs, so that one
    /// refusal starts every load.
    fn warm(&self, _recall: &Recall) -> Result<(), Reason> {
        Ok(())
    }

    /// The characters that this part holds back before the packet is made, so that the map cannot take them. The parts
    /// hold back in their order, and `Draft::reserved` has what those before this one took.
    fn reserve(&self, _recall: &Recall, _draft: &mut Draft) -> Result<i64, Reason> {
        Ok(0)
    }

    /// Start what can go on beside the parts that run before this one. It is called as soon as the parts that this one
    /// needs have run.
    fn begin(&self, _recall: &Recall, _draft: &mut Draft) -> Result<(), Reason> {
        Ok(())
    }

    /// Add the part to the packet.
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason>;
}

/// Reads the part's rules in the frame (`state.recall.parts.<name>`) and refuses what it does not follow.
type Admit = fn(&Asked, Option<&Value>) -> Result<Box<dyn Part>, Reason>;

/// How a part is known.
pub struct Entry {
    name: &'static str,
    /// The parts whose key or handed value it reads. The unit test holds `ORDER` to them.
    needs: &'static [&'static str],
    admit: Admit,
}

impl Entry {
    pub const fn ported(name: &'static str, needs: &'static [&'static str], admit: Admit) -> Entry {
        Entry { name, needs, admit }
    }
}

fn entries() -> impl Iterator<Item = &'static Entry> {
    [&map::PART, &slice::PART].into_iter().chain(units::PARTS).chain(work::PARTS).chain(day::PARTS)
}

fn entry(name: &str) -> Option<&'static Entry> {
    entries().find(|entry| entry.name == name)
}

/// How many parts of the order have run once all that this one needs have.
fn ready_at(name: &str) -> usize {
    let needs = entry(name).map(|entry| entry.needs).unwrap_or_default();
    ORDER.iter().rposition(|known| needs.contains(known)).map_or(0, |last| last + 1)
}

/// The admitted parts of one request, with their names, in the order in which they run.
pub type Parts = Vec<(&'static str, Box<dyn Part>)>;

pub fn admit(asked: &Asked, rules: &HashMap<String, Value>) -> Result<Parts, Reason> {
    let admitted = |name: &&'static str| {
        let entry = entry(name).ok_or(Reason::NotPorted)?;
        Ok((*name, (entry.admit)(asked, rules.get(*name))?))
    };
    ORDER.iter().map(admitted).collect()
}

/// Let every part hold back its characters, then add each one to the packet.
pub fn run(parts: &Parts, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
    for (_, part) in parts {
        let held = part.reserve(recall, draft)?;
        draft.reserved += held;
    }
    let ready: Vec<usize> = parts.iter().map(|(name, _)| ready_at(name)).collect();
    for (ran, (_, part)) in parts.iter().enumerate() {
        for (_, (_, one)) in ready.iter().zip(parts).filter(|(at, _)| **at == ran) {
            one.begin(recall, draft)?;
        }
        part.attach(recall, draft)?;
    }
    Ok(())
}

/// A part's rules in the frame.
pub fn rules<T: DeserializeOwned>(sent: Option<&Value>) -> Result<T, Reason> {
    sent.and_then(|sent| T::deserialize(sent).ok()).ok_or(Reason::BadFrame)
}

/// The packet while its parts are added.
pub struct Draft {
    packet: Vec<(usize, &'static str, J)>,
    held: HashMap<TypeId, Box<dyn Any>>,
    /// The characters that the packet may take, and those of them that are held back so far.
    pub limit: i64,
    pub reserved: i64,
    /// The characters that the parts report as taken (`budget.used_chars`).
    pub used: i64,
    /// Those of the map, the slice and the task's pages, which the continuity token counts anew (`context_views.packet_chars`).
    pub prose: i64,
    pub records: Vec<Record>,
    pub intents: Vec<J>,
}

impl Draft {
    pub fn new(limit: i64) -> Draft {
        Draft {
            packet: Vec::new(),
            held: HashMap::new(),
            limit,
            reserved: 0,
            used: 0,
            prose: 0,
            records: Vec::new(),
            intents: Vec::new(),
        }
    }

    /// Set a key of the packet, in its place.
    pub fn put(&mut self, key: &'static str, value: J) -> Result<(), Reason> {
        self.put_at(key, key, value)
    }

    /// Set a key of the packet. When the packet lacks it, it goes behind the key whose place this is: a step that runs
    /// late adds its key there in Python.
    pub fn put_at(&mut self, key: &'static str, place: &str, value: J) -> Result<(), Reason> {
        // A key without a place would leave the packet in an order of its own.
        let place = PLACES.iter().position(|known| *known == place).ok_or(Reason::NotPorted)?;
        if let Some(held) = self.get_mut(key) {
            *held = value;
        } else {
            let at = self.packet.partition_point(|(at, ..)| *at <= place);
            self.packet.insert(at, (place, key, value));
        }
        Ok(())
    }

    /// Set a key of the packet, behind every key that it has so far when it lacks this one: a step that runs late adds
    /// its key there in Python.
    pub fn put_late(&mut self, key: &'static str, value: J) {
        if let Some(held) = self.get_mut(key) {
            *held = value;
        } else {
            let place = self.packet.last().map_or(0, |(place, ..)| *place);
            self.packet.push((place, key, value));
        }
    }

    /// What an earlier part put in the packet.
    pub fn get(&self, key: &str) -> Option<&J> {
        self.packet.iter().find(|(_, known, _)| *known == key).map(|(.., value)| value)
    }

    /// The same, for a part that adds to it.
    pub fn get_mut(&mut self, key: &str) -> Option<&mut J> {
        self.packet.iter_mut().find(|(_, known, _)| *known == key).map(|(.., value)| value)
    }

    /// What the parts put in the packet so far, in its order.
    pub fn values(&self) -> impl Iterator<Item = &J> {
        self.entries().map(|(_, value)| value)
    }

    /// The same, each with its key.
    pub fn entries(&self) -> impl Iterator<Item = (&'static str, &J)> {
        self.packet.iter().map(|(_, key, value)| (*key, value))
    }

    /// Write every reference in the scheme that a reply uses (`context_refs.emitted_values`): a sidecar keeps the one that
    /// its page was indexed under.
    pub fn emit_references(&mut self) {
        fn each(value: &mut J) {
            match value {
                J::Str(text) => *text = emitted(text),
                J::Arr(items) => items.iter_mut().for_each(each),
                J::Obj(entries) => entries.iter_mut().for_each(|(_, item)| each(item)),
                _ => {}
            }
        }
        self.packet.iter_mut().for_each(|(.., value)| each(value));
        self.records.iter_mut().for_each(|record| record.unit = emitted(&record.unit));
    }

    /// The length of the packet's compact JSON (`context_views.serialized_chars`).
    pub fn chars(&self) -> i64 {
        let mut text = String::new();
        for (_, key, value) in &self.packet {
            text.push_str(key);
            value.write_compact(&mut text, false);
        }
        // Two quotes, a colon and a comma for each key, and the two braces less the last comma.
        length(&text) + 4 * self.packet.len() as i64 + 1
    }

    /// Say that an optional part had no room. Python goes on without it. Several parts can say so, and the list stands
    /// where the first one ran.
    pub fn diagnose(&mut self, code: &str) {
        match self.get_mut("diagnostics") {
            Some(J::Arr(said)) => said.push(J::str(code)),
            _ => self.put_late("diagnostics", J::Arr(vec![J::str(code)])),
        }
    }

    /// Keep what the packet does not show for a later part (`handed.rs`).
    pub fn hold<T: 'static>(&mut self, value: T) {
        self.held.insert(TypeId::of::<T>(), Box::new(value));
    }

    pub fn held<T: 'static>(&self) -> Result<&T, Reason> {
        self.held.get(&TypeId::of::<T>()).and_then(|value| value.downcast_ref()).ok_or(Reason::NotPorted)
    }

    pub fn packet(self) -> (J, Vec<Record>, Vec<J>) {
        let packet = self.packet.into_iter().map(|(_, key, value)| (key.to_owned(), value)).collect();
        (J::Obj(packet), self.records, self.intents)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a part that no recall runs, one that is declared twice, and one that runs before what it reads.
    #[test]
    fn every_part_runs_once_and_after_what_it_needs() {
        let declared: Vec<&str> = entries().map(|entry| entry.name).collect();
        assert_eq!(declared.len(), ORDER.len(), "{declared:?}");
        for (at, name) in ORDER.iter().enumerate() {
            let entry = entry(name).unwrap_or_else(|| panic!("{name} is not declared"));
            for need in entry.needs {
                assert!(ORDER[..at].contains(need), "{name} needs {need}");
            }
        }
    }

    /// Catches a packet whose keys stand in the order in which the parts ran.
    #[test]
    fn a_key_stands_in_its_place() {
        let mut draft = Draft::new(500);
        for (key, value) in [("turn_slice", 1), ("map", 2), ("map", 4)] {
            draft.put(key, J::Int(value)).unwrap();
        }
        draft.diagnose("a");
        draft.put("agenda", J::Int(3)).unwrap();
        draft.diagnose("b");
        assert_eq!(draft.put("maps", J::Null), Err(Reason::NotPorted));
        draft.put_late("map", J::Int(5));
        draft.put_late("next_action", J::Int(6));
        draft.put("limits", J::Int(7)).unwrap();
        draft.put("budget", J::Int(8)).unwrap();
        let (packet, ..) = draft.packet();
        assert_eq!(serde_json::to_string(&packet).unwrap(), r#"{"budget":8,"map":5,"turn_slice":1,"diagnostics":["a","b"],"agenda":3,"next_action":6,"limits":7}"#);
    }
}
