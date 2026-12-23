//! The registers: the vocabulary keys that are tied to the domains whose profiles the packet serves
//! (`domain_registers.compile_block`).

use std::collections::HashMap;

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::asked::Asked;
use crate::recall::handed::HeldRegisters;
use crate::recall::map::length;
use crate::recall::parts::{rules, Draft, Entry, Part};
use crate::recall::Recall;

use super::session::{collapsed, digest};

pub const PART: Entry = Entry::ported("domain_registers", &["domain_profiles"], admit);

/// `read_engine_recall_units._domain_registers`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Registers {
    /// The characters that they may take, less the hook's own framing.
    room: i64,
    /// The keys that are tied to each domain and to those above it. None when a registry could not be read.
    ties: Option<HashMap<String, Ties>>,
}

/// The tied keys that a register lists, each with its registry, and how many more there are.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Ties {
    keys: Vec<(String, String)>,
    omitted: i64,
}

fn admit(asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    // It names the registers that the caller already holds.
    asked.refuse(&["continuity"])?;
    Ok(Box::new(rules::<Registers>(sent)?))
}

impl Part for Registers {
    fn attach(&self, _: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        // Without the profiles, the registers are as unknown as they are.
        let served = draft.get("domain_profiles").map(served).transpose()?;
        let none = |state: &str, omitted: J| {
            J::obj([("state", J::str(state)), ("registers", J::Arr(Vec::new())), ("omitted", omitted)])
        };
        let mut held = Vec::new();
        let block = match (served, &self.ties) {
            (Some(served), _) if served.is_empty() => none("empty", J::Arr(Vec::new())),
            (Some(served), Some(ties)) => self.block(&served, ties, &mut held)?,
            _ => none("unavailable", J::Null),
        };
        draft.hold(HeldRegisters(held));
        draft.put("domain_registers", block)
    }
}

impl Registers {
    fn block(
        &self,
        served: &[(String, String)],
        ties: &HashMap<String, Ties>,
        held: &mut Vec<(String, String)>,
    ) -> Result<J, Reason> {
        let (mut registers, mut omitted) = (Vec::new(), Vec::new());
        let mut used = 0;
        let mut stopped = false;
        for (domain, label) in served {
            let (keys, more) = ties.get(domain).map_or((&[][..], 0), |ties| (&ties.keys[..], ties.omitted));
            let entry = |generation: String| {
                let keys = keys.iter().map(|(registry, key)| J::obj([("registry", J::str(registry)), ("key", J::str(key))]));
                J::obj([
                    ("domain", J::str(domain)),
                    ("label", J::str(label)),
                    ("generation", J::Str(generation)),
                    ("state", J::str("ready")),
                    ("keys", J::Arr(keys.collect())),
                    ("keys_omitted", J::Int(more)),
                ])
            };
            let generation = digest(&entry(String::new()))?;
            let cost = if keys.is_empty() { 0 } else { length(&written(label, keys, more)) + 1 };
            if cost > 0 && (stopped || used + cost > self.room) {
                stopped = true;
                omitted.push(J::obj([("domain", J::str(domain)), ("label", J::str(label))]));
                continue;
            }
            registers.push(entry(generation.clone()));
            held.push((domain.clone(), generation));
            used += cost;
        }
        Ok(J::obj([("state", J::str("ready")), ("registers", J::Arr(registers)), ("omitted", J::Arr(omitted))]))
    }
}

/// The domain and the label of each profile that the packet serves.
fn served(profiles: &J) -> Result<Vec<(String, String)>, Reason> {
    let Some(J::Arr(profiles)) = profiles.get("profiles") else { return Err(Reason::NotPorted) };
    profiles
        .iter()
        .map(|profile| match (profile.get("domain"), profile.get("label")) {
            (Some(J::Str(domain)), Some(J::Str(label))) => Ok((domain.clone(), label.clone())),
            _ => Err(Reason::NotPorted),
        })
        .collect()
}

/// `register_line`: the keys by their registries, each registry where its first key stands.
fn written(label: &str, keys: &[(String, String)], more: i64) -> String {
    let mut groups: Vec<(&str, Vec<&str>)> = Vec::new();
    for (registry, key) in keys {
        match groups.iter_mut().find(|(known, _)| known == registry) {
            Some((_, found)) => found.push(key),
            None => groups.push((registry, vec![key])),
        }
    }
    let body: Vec<String> = groups.iter().map(|(registry, keys)| format!("{registry}: {}", keys.join(", "))).collect();
    let more = if more > 0 { format!(" (+{more} more)") } else { String::new() };
    collapsed(&format!("- register {label}: {}{more}", body.join("; ")))
}
