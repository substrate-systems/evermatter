//! The token that a caller sends with its next recall, so that nothing it holds already is served twice
//! (`working_set_runtime.encode_continuity`). It names what this packet served, and holds no text of it.

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::page;
use crate::protocol::Reason;
use crate::recall::asked::Asked;
use crate::recall::day::Holds;
use crate::recall::handed::{HeldProfiles, HeldRegisters, HeldStance};
use crate::recall::parts::{self, Draft, Part};
use crate::recall::Recall;

/// The layout of the token, and its longest text (`CONTINUITY_VERSION`, `CONTINUITY_MAX_CHARS`).
const VERSION: i64 = 1;
const LONGEST: usize = 8192;
/// The blocks that the packet carries once per change (`CARRIED_DIGESTS`).
const CARRIED: [&str; 2] = ["capture_policy", "capture_scopes"];

/// `read_engine_recall_work._continuity`: the digests of the registries that the packet was made under.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    roles_hash: String,
    conventions_hash: String,
}

struct Continuity(Rules);

/// The token's fields, for the digests that go in last.
struct Minted(Vec<(String, J)>);

pub fn admit(asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    // What a held token names is kept and compared by every block of the packet.
    asked.refuse(&["continuity"])?;
    Ok(Box::new(Continuity(parts::rules(sent)?)))
}

impl Part for Continuity {
    /// `context_task.continuity_token`, for a caller that holds no token and a packet that serves no method.
    fn attach(&self, _: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let Rules { roles_hash, conventions_hash } = &self.0;
        let map = draft.get("map").and_then(|map| map.get("generation")).cloned().ok_or(Reason::NotPorted)?;
        let methods = draft.get("task_context").and_then(|block| block.get("methods"));
        if methods.and_then(|methods| methods.get("items")) != Some(&J::Arr(Vec::new())) {
            return Err(Reason::NotPorted);
        }
        // A ready listing is held once it is served, and an empty one is owed again.
        let listed = draft.get("skills").filter(|block| block.get("state") == Some(&J::str("ready")));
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
        for (name, held) in [
            ("profile_generations", &draft.held::<HeldProfiles>()?.0),
            ("register_generations", &draft.held::<HeldRegisters>()?.0),
        ] {
            if !held.is_empty() {
                fields.push((name, J::Obj(held.iter().map(|(domain, held)| (domain.clone(), J::str(held))).collect())));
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

struct Stamp;

pub fn stamp(asked: &Asked, _: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    asked.refuse(&["continuity"])?;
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
