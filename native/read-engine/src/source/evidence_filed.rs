//! One uploaded file that is kept as an original with its page beside it (`client_artifacts.preserve_artifacts`).
//!
//! The door claimed the upload, looked into its bytes and states where they wait (`evermatter.save_state_files`). The file
//! keeps the name that it was uploaded under. What the door can only tell after the commit, such as the tables of the
//! file, it adds to the answer itself.

use std::path::PathBuf;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::Value;

use super::evidence::{ending, is_plain, keep, open, said, Original, Tree, Wire};
use super::filed::{is_held, MAX_SIZE};
use crate::derive::page::MEMORY;
use crate::edge::text::evidence::Inspected;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::ArgsUnported;
use crate::save::plan::{Bytes, Plan};
use crate::save::secrets::Secrets;
use crate::save::terminal::committed;
use crate::save::{Refusal, Request};

/// How the audit rows name the save.
const COMMAND: &str = "preserve_artifacts";
/// A file with this ending would be a page to every reader. Python gives the page beside it another name.
const PAGE: &str = ".md";
/// What ends or parts a link (`client_artifacts._WIKILINK_DELIMITERS`), and what the answer says of a path that has one.
const DELIMITERS: [char; 4] = ['#', '|', '[', ']'];
const NO_CITE: &str = "No cite: the file name holds a wikilink delimiter; cite its page by its ref.";

/// The upload that the door holds for this save, in the part `file` of the state.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Upload {
    path: PathBuf,
    size: u64,
    sha256: String,
    content_type: Option<String>,
    file_id: String,
    name: String,
    /// The media kind of a file with that name. A later worker reads the text of a file that has one.
    media: Option<String>,
    preview_requested_sha256: Option<String>,
    /// The kind of source that the file's page names, and what the door found in the bytes.
    kind: String,
    inspected: Option<Inspected>,
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = open(request, store)?;
    let upload: Upload = request.stated("file")?;
    let wire = read(&request.args, &upload, &vault.rules.secrets, &vault.tree)?;
    let file = Original {
        sha256: &upload.sha256,
        size: upload.size,
        media: upload.media.as_deref(),
        preview_requested_sha256: upload.preview_requested_sha256.as_deref(),
        kind: &upload.kind,
        inspected: upload.inspected.as_ref(),
        is_pending: upload.media.is_some(),
        bytes: Bytes::Staged(upload.path.clone()),
    };
    let kept = keep(request, store, &vault, &wire, file)?;

    let text = |text: &str| J::str(text);
    let is_cited = !kept.path.contains(DELIMITERS);
    let warnings: Vec<J> = (!is_cited).then(|| text(NO_CITE)).into_iter().collect();
    let warnings_count = warnings.len();
    let row = [
        Some(("file_id", text(&upload.file_id))),
        Some(("outcome", text("stored"))),
        Some(("state", text("stored"))),
        Some(("stored_path", text(&kept.path))),
        Some(("path", text(&kept.path))),
        Some(("sidecar_path", text(&kept.page))),
        Some(("ref", J::Str(format!("{MEMORY}{}", kept.id)))),
        Some(("size", J::Int(upload.size as i64))),
        Some(("hash", text(&upload.sha256))),
        Some(("hash_algorithm", text("sha256"))),
        Some(("media_id", J::Str(format!("sha256:{}", upload.sha256)))),
        Some(("content_type", upload.content_type.as_deref().map_or(J::Null, J::str))),
        Some(("warnings", J::Arr(warnings))),
        // Python says so of a caption that is blank, too.
        wire.description.as_ref().map(|_| ("caption", J::obj([("state", text("recorded")), ("page", text(&kept.page))]))),
        is_cited.then(|| ("cite", J::Str(format!("[[{}|{}]]", kept.path, wire.name)))),
    ];
    let leaf = J::obj([
        ("files", J::Arr(vec![J::obj(row.into_iter().flatten())])),
        ("summary", J::obj([("stored", J::Int(1)), ("already_stored", J::Int(0)), ("failed", J::Int(0))])),
        ("sensitivity", vault.tree.sensitivity()?),
    ]);
    let answer = committed(&request.given, ("path", text(&kept.path)), warnings_count, leaf, &[]);
    Ok(vault.plan(COMMAND, kept.writes, kept.page, answer))
}

/// The call as one of a text with the file's name, which `evidence::said` judges, once its file is the one that the door
/// holds and Python would keep it as it stands.
fn read(args: &Value, upload: &Upload, secrets: &Secrets, tree: &Tree) -> Result<Wire, Refusal> {
    let mut fields = args.as_object().cloned().ok_or_else(|| back(ArgsUnported))?;
    is_held(fields.remove("files").unwrap_or_default(), &upload.file_id)?;
    require(upload.preview_requested_sha256.as_deref().is_none_or(|digest| digest == upload.sha256.as_str()), ArgsUnported)?;
    let is_said = ["name", "text"].iter().any(|field| fields.get(*field).is_some_and(|value| !value.is_null()));
    let ending = ending(&upload.name);
    require(!is_said && !matches!(ending.as_str(), "" | PAGE) && upload.size <= MAX_SIZE, ArgsUnported)?;
    // The door looked at the file before it read the registries, so it says the kind and they say its class.
    require(tree.plain_kinds.contains(&upload.kind), ArgsUnported)?;
    // Python shows a part of the file on the page. Unlike the caption, it stands there with all that it says.
    let found = upload.inspected.as_ref().map(|inspected| inspected.body.as_str());
    let is_shown = |text: &str| is_plain(text) && !secrets.may_be_in(text);
    require(found.is_none_or(is_shown), ArgsUnported)?;
    fields.insert("name".to_owned(), Value::from(upload.name.as_str()));
    // The page describes the file, and `said` wants a text that says nothing.
    fields.insert("text".to_owned(), Value::from("."));
    said(&Value::Object(fields), secrets, tree)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn asked(call: Value, held: Value) -> Result<Wire, Refusal> {
        let tree: Tree = serde_json::from_value(json!({
            "is_sound": true, "vault": "/none", "stage": "/none", "floor": null, "credits": "/none/credits", "tree": "Kept",
            "tree_name": "Kept", "label": "Kept", "tag": "kept", "kind": "other", "title_mark": ["a", "b"], "endings": {},
            "domains": ["tides"], "plain_kinds": ["other"], "devices": ["con"], "basis": "none", "disclosure": [],
        }))
        .unwrap();
        let mut args = json!({"scope": "Harbor watch", "category": "Lamp logs", "files": [handle()]});
        args.as_object_mut().unwrap().extend(call.as_object().unwrap().clone());
        let mut stated = json!({
            "path": "/none/a", "size": 3, "sha256": "00ff", "content_type": "text/csv", "file_id": "held-1",
            "name": "buoys.csv", "media": null, "kind": "other", "inspected": null,
        });
        stated.as_object_mut().unwrap().extend(held.as_object().unwrap().clone());
        read(&args, &serde_json::from_value(stated).unwrap(), &Secrets::default(), &tree)
    }

    fn handle() -> Value {
        json!({"download_url": "evermatter-held:a", "file_id": "held-1", "mime_type": "text/csv", "file_name": "buoys.csv"})
    }

    fn shown(body: &str) -> Value {
        json!({"inspected": {"status": "passthrough", "format": null, "rows": null, "body": body}})
    }

    /// Python stores several files, stores one in another way, or refuses each of these.
    #[test]
    fn a_file_that_python_keeps_in_another_way_goes_back() {
        for call in [
            json!({"files": null}),
            json!({"files": []}),
            json!({"files": [handle(), handle()]}),
            json!({"files": ["buoys.csv"]}),
            json!({"files": [{"download_url": "evermatter-held:a", "file_id": "held-2"}]}),
            json!({"files": [{"download_url": "evermatter-held:a", "file_id": "held-1", "diarize": false}]}),
            json!({"files": [{"download_url": "evermatter-held:a", "file_id": "held-1", "tracks": []}]}),
            json!({"name": "buoys.csv"}),
            json!({"text": "Nine\n"}),
            json!({"upload": {}}),
            json!({"sensitivity": []}),
            json!({"options": {"archive": "members"}}),
            json!({"options": {"raw_protection": true}}),
            json!({"domain": "Tides"}),
            json!({"description": "see [[Tide log]]"}),
            json!({"description": "one\u{2029}two"}),
            json!({"title": "one\u{85}two"}),
            json!({"category": "a/b"}),
        ] {
            assert_eq!(asked(call.clone(), json!({})).err(), Some(back(ArgsUnported)), "{call}");
        }
        for held in [
            json!({"name": "buoys"}),
            json!({"name": ".csv"}),
            json!({"name": "buoys.md"}),
            json!({"name": "buoys.MD"}),
            json!({"name": " buoys.csv"}),
            json!({"name": "buoys?.csv"}),
            json!({"name": "con.csv"}),
            json!({"name": "[[buoys]].csv"}),
            json!({"name": "buoys\u{2028}.csv"}),
            json!({"size": MAX_SIZE + 1}),
            json!({"kind": "counted"}),
            shown("wick: 1\r\nbell: 2"),
            shown("[[wick]]\nn = 1"),
            shown("wick: a\u{2028}b"),
            shown("wick: a\u{85}b"),
        ] {
            assert_eq!(asked(json!({}), held.clone()).err(), Some(back(ArgsUnported)), "{held}");
        }
    }

    #[test]
    fn a_plain_file_goes_under_the_name_that_it_was_uploaded_as() {
        for (call, held) in [
            (json!({}), json!({"size": MAX_SIZE})),
            (json!({"name": null, "text": null, "upload": null, "sensitivity": null, "options": null}), json!({})),
            (json!({"description": "One\ntwo", "title": "Buoys", "domain": "tides"}), shown("wick: 1\nbell: 2")),
        ] {
            assert_eq!(asked(call.clone(), held).unwrap().name, "buoys.csv", "{call}");
        }
        assert_eq!(asked(json!({}), json!({"name": "Bojen \u{ff06}\u{ff07} #2.CSV"})).unwrap().name, "Bojen \u{ff06}\u{ff07} #2.CSV");
    }
}
