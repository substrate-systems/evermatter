//! `inspect_name_drift` for the vault's owner: the pages whose file name is not the one that a rename by title gives
//! them now, answered from one snapshot of the store.
//!
//! Python is the oracle: `name_drift.listing`. The worker computes the frame's `state.drift`
//! (`read_engine_drift_state.drift_frame_state`): vocabulary, rules and remembered refusals, never a verdict. The rename
//! itself is Python's.

pub(crate) mod listing;
mod names;
pub(crate) mod scan;

use std::path::{Path, PathBuf};

use serde::Deserialize;
use serde_json::Value;

use self::listing::{Asked, Refs};
use self::scan::{Corpus, Remembered, Scan};
use crate::protocol::Reason::{self, ArgsUnported, BadFrame, DerivationBehind, PageUnported, StoreError, VaultLayout};
use crate::protocol::{Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::search;
use crate::store::{Window, STORE_FILE};

/// The `drift` part of a request's `state`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct State {
    /// How the vault names a page. None where Python cannot read the vault's own choice, and then refuses each page.
    pub(crate) rules: Option<names::Rules>,
    pub(crate) corpus: Corpus,
    /// The refusals that are remembered for this caller, by page.
    pub(crate) remembered: Remembered,
    refs: Refs,
    pub(crate) item: Item,
    limits: Limits,
}

/// The review item that stands for all the pages (`name_drift.item_ref`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Item {
    /// The page that holds it.
    pub(crate) anchor: String,
    /// The item's reference, and the call that renames its next pages. None while the vault has no such page.
    pub(crate) reference: Option<String>,
    pub(crate) call: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    default: i64,
    most: i64,
}

/// A listing that the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    search: search::State,
    rules: names::Rules,
    state: Rest,
    asked: Asked,
}

/// What `State` holds beside the rules.
struct Rest {
    corpus: Corpus,
    remembered: Remembered,
    refs: Refs,
    item: Item,
}

/// The decisions that read no store. The state of a search goes with the request, for its checks of the vocabularies and
/// of the derived rows are the same.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let (read, search) = search::open(request, &["mcp"])?;
    let stated = request.state.get("drift").and_then(|sent| State::deserialize(sent).ok()).ok_or(BadFrame)?;
    let State { rules, mut corpus, remembered, refs, item, limits } = stated;
    if item.reference.is_some() != item.call.is_some() {
        return Err(BadFrame);
    }
    let asked = asked(&request.args, &limits)?;
    let rules = rules.ok_or(PageUnported)?;
    corpus.managed.clone_from(&read.vault.managed_prefix);
    corpus.layers.clone_from(&read.vault.layer_roots);
    Ok(Admitted { read, search, rules, state: Rest { corpus, remembered, refs, item }, asked })
}

/// `op_inspect_name_drift`'s arguments. Python clamps a limit, and never refuses one.
fn asked(args: &Value, limits: &Limits) -> Result<Asked, Reason> {
    let args = args.as_object().ok_or(ArgsUnported)?;
    if args.keys().any(|key| !matches!(key.as_str(), "cursor" | "limit")) {
        return Err(ArgsUnported);
    }
    let cursor = match args.get("cursor") {
        None | Some(Value::Null) => None,
        Some(Value::String(cursor)) => Some(cursor.clone()),
        Some(_) => return Err(ArgsUnported),
    };
    let limit = args.get("limit").map_or(Some(limits.default), Value::as_i64).ok_or(ArgsUnported)?;
    let limit = usize::try_from(limit.min(limits.most).max(1)).map_err(|_| BadFrame)?;
    Ok(Asked { cursor, limit })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { read: state, search, rules, state: rest, asked } = admitted;
    let control = window.control();
    // A write that waits may give a page another id than its row has.
    if window.granted(Path::new(&state.store.deferred_index)) {
        read::recall_settled(window, state, &control)?;
    } else {
        // Nothing has waited yet. The worker's own mark says if something had, and its file is gone.
        read::custody_known(window, state, &control)?;
    }
    let revision = window.commit_seq;
    let store = window.read(Path::new(STORE_FILE))?;
    let reader = Reader { conn: store, control: &control, state };
    search::current(&reader, search)?;
    reader.titles_whole()?;
    // A page whose rows failed has old ones, which a search may leave out and a count may not.
    let is_behind: bool = store
        .query_row("SELECT EXISTS(SELECT 1 FROM store_derivation_queue)", [], |row| row.get(0))
        .map_err(reader.fail(DerivationBehind))?;
    if is_behind {
        return Err(DerivationBehind);
    }
    if reader.stored(&rest.item.anchor)? != rest.item.reference.is_some() {
        return Err(VaultLayout);
    }
    let scan = Scan {
        root: PathBuf::from(&state.vault.root),
        corpus: &rest.corpus,
        rules,
        remembered: &rest.remembered,
        control: &control,
    };
    let stopped = |reason| if reason == StoreError { control.refusal(reason) } else { reason };
    let found = scan.pages(store).map_err(stopped)?;
    let call = rest.item.call.as_deref();
    let reply = listing::reply(store, &found, asked, call, &rest.refs, &state.names.ref_prefix).map_err(stopped)?;
    // A policy that came while the pages were read may withhold one of them.
    read::governance_inert(&state.vault)?;
    window.check()?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records: listing::records(&found),
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    })
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn a_limit_is_clamped_and_never_refused() {
        let limits = Limits { default: 50, most: 200 };
        let limit = |args: Value| asked(&args, &limits).map(|asked| asked.limit);
        for (args, expected) in [
            (json!({}), Ok(50)), (json!({"limit": 0}), Ok(1)), (json!({"limit": -7}), Ok(1)),
            (json!({"limit": 201}), Ok(200)), (json!({"limit": 3, "cursor": null}), Ok(3)),
            (json!({"limit": null}), Err(ArgsUnported)), (json!({"limit": 1.5}), Err(ArgsUnported)),
            (json!({"limit": true}), Err(ArgsUnported)), (json!({"cursor": 3}), Err(ArgsUnported)),
            (json!({"project": "x"}), Err(ArgsUnported)),
        ] {
            assert_eq!(limit(args.clone()), expected, "{args}");
        }
    }
}
