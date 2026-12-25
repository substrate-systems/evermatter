//! The token that a caller sends with its next recall, so that nothing it holds already is served twice
//! (`working_set_runtime.encode_continuity`). It names what this packet served, and holds no text of it.

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::page;
use crate::protocol::Reason;
use crate::recall::asked::{Asked, Token};
use crate::recall::day::Holds;
use crate::recall::handed::{HeldProfiles, HeldRegisters, HeldStance};
use crate::recall::parts::{self, Draft, Part};
use crate::recall::Recall;

/// `working_set_runtime.CONTINUITY_VERSION`: the layout of the token.
const VERSION: i64 = 1;
/// `working_set_runtime.CONTINUITY_MAX_CHARS`: its longest text.
const LONGEST: usize = 8192;
/// `working_set_runtime.CONTINUITY_MAX_PROFILES` and `working_set_runtime.CONTINUITY_MAX_REGISTERS`: the most domains
/// that it names of one block.
const MOST_DOMAINS: usize = 16;
/// `working_set_runtime.CONTINUITY_PROFILE_FIELD_MAX_CHARS`: the longest name of a domain or of its generation.
const LONGEST_FIELD: usize = 64;
/// `working_set_runtime.CARRIED_DIGESTS`: the blocks that the packet carries once per change.
const CARRIED: [&str; 2] = ["capture_policy", "capture_scopes"];

/// `read_engine_recall_work.registry_digests`: the digests of the registries that the packet was made under.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    roles_hash: String,
    conventions_hash: String,
}

struct Continuity(Rules);

/// The token's fields, for the digests that go in last.
struct Minted(Vec<(String, J)>);

pub fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Continuity(parts::rules(sent)?)))
}

impl Part for Continuity {
    /// `context_task.continuity_token`, for a caller that holds no method and a packet that serves none.
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let Rules { roles_hash, conventions_hash } = &self.0;
        let map = draft.get("map").and_then(|map| map.get("generation")).cloned().ok_or(Reason::NotPorted)?;
        let methods = draft.get("task_context").and_then(|block| block.get("methods"));
        if methods.and_then(|methods| methods.get("items")) != Some(&J::Arr(Vec::new())) {
            return Err(Reason::NotPorted);
        }
        // A listing is held once it was served, and an empty one is owed again.
        let served = [Some(J::str("ready")), Some(J::str("unchanged"))];
        let listed = draft.get("skills").filter(|block| served.contains(&block.get("state").cloned()));
        let skills = listed.and_then(|block| block.get("generation")).cloned();
        let mut fields = vec![
            ("v", J::Int(VERSION)),
            ("identity", map.clone()),
            ("roles_hash", J::str(roles_hash)),
            ("conventions_hash", J::str(conventions_hash)),
            ("generation", J::Int(0)),
            ("refs", J::Arr(Vec::new())),
            ("roles", J::Arr(Vec::new())),
            ("map_generation", map),
        ];
        fields.extend(skills.map(|generation| ("skills_generation", generation)));
        fields.extend(draft.held::<HeldStance>()?.0.as_ref().map(|held| ("stance_generation", J::str(held))));
        let token = &recall.asked.token;
        for (name, served, earlier) in [
            ("profile_generations", &draft.held::<HeldProfiles>()?.0, &token.profiles),
            ("register_generations", &draft.held::<HeldRegisters>()?.0, &token.registers),
        ] {
            let held = held(served, earlier);
            if !held.is_empty() {
                fields.push((name, J::Obj(held)));
            }
        }
        let fields: Vec<(String, J)> = fields.into_iter().map(|(name, value)| (name.to_owned(), value)).collect();
        let token = text(&fields);
        if token.len() > LONGEST {
            return Err(Reason::NotPorted);
        }
        draft.hold(Minted(fields));
        // This step counts the packet's prose anew, without what the blocks beside the leads took.
        draft.used = draft.prose;
        draft.put("continuity", J::str(token))
    }
}

/// `working_set_runtime._held_generations`: what this packet served, then what the caller held before.
fn held(served: &[(String, String)], earlier: &[(String, String)]) -> Vec<(String, J)> {
    let fits = |text: &String| (1..=LONGEST_FIELD).contains(&text.chars().count());
    let kept = earlier.iter().filter(|(domain, _)| Token::of(served, domain).is_none());
    served
        .iter()
        .chain(kept)
        .take(MOST_DOMAINS)
        .filter(|(domain, generation)| fits(domain) && fits(generation))
        .map(|(domain, generation)| (domain.clone(), J::str(generation)))
        .collect()
}

struct Stamp;

pub fn stamp(_: &Asked, _: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Stamp))
}

impl Part for Stamp {
    /// `capture_carrier.stamp`: a caller that was owed a block and did not get it is owed it again.
    fn attach(&self, _: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let mut fields = draft.held::<Minted>()?.0.clone();
        // A block that the packet had no room for left nothing here.
        let holds = draft.held::<Holds>().cloned().unwrap_or_default().0;
        for name in CARRIED {
            if let Some(digest) = holds.get(name) {
                fields.push((name.to_owned(), J::str(digest)));
                if text(&fields).len() > LONGEST {
                    fields.pop();
                }
            }
        }
        draft.put("continuity", J::str(text(&fields)))
    }
}

/// `working_set_runtime._pack`.
fn text(fields: &[(String, J)]) -> String {
    let mut out = String::new();
    J::Obj(fields.to_vec()).write_compact(&mut out, true);
    page::base64(out.as_bytes())
}
