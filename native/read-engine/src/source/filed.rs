//! One uploaded file that is kept as a Source: the file, and the page beside it (`client_artifacts._commit_staged_sources`,
//! `add.add`).
//!
//! The door claimed the upload and states where its bytes wait (`evermatter.save_state_files`). Nothing of the call names a
//! place on the disk. What the door can only tell after the commit, such as the tables of the file, it adds to the answer
//! itself.

use std::collections::BTreeSet;
use std::path::PathBuf;
use std::sync::Arc;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{Map, Value};

use super::evidence::{beside, has_room, is_hidden, is_new, Tree};
use super::original::{guidance, named, read, Call, Stated, MAX_PATH, WAITING};
use super::rules::Rules;
use super::{activity, named_page, SOURCES};
use crate::derive::carriers;
use crate::derive::page::MEMORY;
use crate::derive::temporal::DateTime;
use crate::derive::text::is_line_end;
use crate::derive::unicode::{casefold, class, nfkc, strip, Class};
use crate::edge::text::filed::File;
use crate::edge::text::original::Original;
use crate::json::J;
use crate::note::naming;
use crate::note::page::stored;
use crate::note::tags::others;
use crate::note::words::Words;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, DerivationBehind, Governance, PageUnported, RegistrySkew, VaultLayout};
use crate::save::plan::{Bytes, Plan, Write};
use crate::save::rotation::rotate;
use crate::save::terminal::{committed, dashed};
use crate::save::{Refusal, Request};

/// How the audit rows name the save.
const COMMAND: &str = "capture_source";
const PAGE: &str = ".md";
/// The largest file that is copied inside the time of a save.
pub(super) const MAX_SIZE: u64 = 8 << 20;
/// The most letters of an ending. With them the longest name of a title still needs no cut (`vault.fit_filename`).
const ENDING: usize = 16;
/// How many names Python tries for the file and its page (`add.artifact_pair`).
const NAMES: usize = 50;

/// The upload that the door holds for this save, in the part `file` of the state.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Upload {
    path: PathBuf,
    size: u64,
    sha256: String,
    content_type: Option<String>,
    file_id: String,
    /// The name that it was uploaded under, which is also a clean one.
    name: String,
    /// The ending that its copy in the vault gets, and the media kind of a file with that ending.
    suffix: String,
    media: Option<String>,
    preview_requested_sha256: Option<String>,
    /// What the vault does with an original.
    tree: Tree,
}

/// A handle of the call (`public_tools.FileHandle`). What it says of the file is the door's to read.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Handle {
    #[serde(rename = "download_url")]
    _reference: String,
    file_id: String,
    #[serde(rename = "mime_type")]
    _mime_type: Option<String>,
    #[serde(rename = "file_name")]
    _file_name: Option<String>,
    diarize: Option<bool>,
    tracks: Option<Vec<serde_json::Map<String, Value>>>,
}

/// Whether the call hands over files that the door holds.
pub fn is_asked(request: &Request) -> bool {
    let files = request.args.get("files").and_then(Value::as_array);
    files.is_some_and(|files| !files.is_empty()) && request.state.contains_key("file")
}

/// Refuses `files` that are not the one upload that the door holds as `file_id`, or that say how to listen to it.
pub(super) fn is_held(files: Value, file_id: &str) -> Result<(), Refusal> {
    let [handle] = <[Handle; 1]>::deserialize(files).map_err(|_| back(ArgsUnported))?;
    require(handle.diarize.is_none() && handle.tracks.is_none() && handle.file_id == file_id, ArgsUnported)
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    // Another caller has a folder of its own.
    require(request.principal.unrestricted, Governance)?;
    let inputs = request.inputs()?;
    request.agrees(inputs.hold(store)?, "a page that the state was read from changed since")?;
    let mut rules: Rules = request.stated("source")?;
    let Stated { mut originals } = request.stated("source")?;
    let upload: Upload = request.stated("file")?;
    request.agrees(originals.is_sound, "the vault's registries or its file names are not as a save of a file needs them")?;
    request.agrees(upload.tree.is_sound, "the vault does more with an original than keep it")?;
    let sensitivity = originals.sensitivity.as_deref().ok_or_else(|| back(Governance))?;
    let sensitivity = J::from_compact(sensitivity).ok_or_else(|| back(RegistrySkew))?;
    require(stored(store, &rules.manifest)?.is_some(), VaultLayout)?;
    let given = &request.given;
    let fields = fields(&request.args, &upload)?;
    let call = read(&fields, &originals, &rules.secrets)?;
    originals.words.unicode = Some(inputs.versions.unicode);
    settled(store, &call, &rules.log, &originals.words)?;
    // Python asks for a page that keeps a file with these bytes. A page that keeps them as its text is no such page, and
    // a save next to it would be right too: the engine does not tell the two apart.
    is_new(store, &upload.tree, &upload.sha256)?;
    has_room(&upload.tree, upload.size)?;

    let kind = originals.kinds.get(&call.kind).ok_or_else(|| back(ArgsUnported))?;
    let kind_folder = format!("{}/{}", rules.sources, kind.folder);
    let (folder, resolution) = match &call.domain {
        None => (kind_folder, None),
        Some(domain) => {
            let named = kind.domain_folders.get(domain).map_or_else(|| originals.domains.get(domain), Option::as_ref);
            let named = named.ok_or_else(|| back(ArgsUnported))?;
            let snapshot = originals.snapshot.as_ref().ok_or_else(|| back(ArgsUnported))?;
            let (folder, destination) = match originals.is_flat {
                true => (kind_folder, format!("{SOURCES}/{}", kind.folder)),
                false => (format!("{kind_folder}/{named}"), named.clone()),
            };
            let resolution = J::obj([
                ("family", J::str("domain")),
                ("requested", J::str(domain)),
                ("canonical", J::str(domain)),
                ("destination", J::Str(destination)),
                ("match_kind", J::str("exact")),
                ("snapshot", J::str(snapshot)),
            ]);
            (folder, Some(resolution))
        }
    };
    let (words, warnings) = named(&call.title)?;
    let path = free(store, &upload, &inputs.loose_files, &folder, &format!("{}-{words}", given.day))?;
    let page = format!("{path}{PAGE}");
    require(page.len() <= MAX_PATH && !page.contains(['#', '|']), PageUnported)?;

    let title = strip(&call.title);
    let id = dashed(given.ids().take()?)?;
    let second = DateTime { micros: 0, ..DateTime::at(given.at_ns) }.iso('T').replace("+00:00", "Z");
    let file = File {
        name: &upload.name,
        path: &path,
        sha256: &upload.sha256,
        size: upload.size,
        content_type: upload.content_type.as_deref(),
        media: upload.media.as_deref(),
        preview_requested_sha256: upload.preview_requested_sha256.as_deref(),
    };
    let text = file.described();
    let original = Original {
        id: (&rules.id_field, &id),
        title,
        kind: &call.kind,
        domain: call.domain.as_deref(),
        projects: &call.projects,
        captured: &second,
        form: call.form.as_deref(),
        url: call.url.as_deref(),
        tags: &call.tags,
        why: call.why.as_deref(),
        text: &text,
    };
    let body = file.page(&original).ok_or_else(|| back(PageUnported))?;

    // The index pages say of this kind what they say of a recap's.
    rules.kind = call.kind.clone();
    rules.folder_name = kind.folder.clone();
    rules.folder_texts = originals.folder_texts;
    rules.folder_texts.entry(kind.folder.clone()).or_insert_with(|| kind.text.clone());
    // Python also asks about a page name without the file's ending. The worker refuses the file beside any such name
    // (`save_targets.allowed`).
    let mut writes = vec![Write::Create { page: named_page(&page)?, plain: None, body }];
    let mut shared = activity(store, &inputs, &rules, &page, title, (&given.day, &second), true)?;
    call.told(&mut shared)?;
    writes.extend(shared);
    rotate(store, &inputs, &mut writes, &rules.log, None)?;
    // Python's batch keeps its pages first.
    writes.push(Write::Original {
        page: named_page(&path)?,
        stage: upload.tree.stage.clone(),
        bytes: Bytes::Staged(upload.path.clone()),
        sha256: upload.sha256.clone(),
        size: upload.size,
    });

    let text = |text: &str| J::str(text);
    let warnings_count = warnings.len();
    let row = J::obj([
        ("file_id", text(&upload.file_id)),
        ("outcome", text("stored")),
        ("stored_path", text(&path)),
        ("path", text(&path)),
        ("page", text(&page)),
        ("ref", J::Str(format!("{MEMORY}{id}"))),
        ("size", J::Int(upload.size as i64)),
        ("hash", text(&upload.sha256)),
        ("hash_algorithm", text("sha256")),
        ("media_id", J::Null),
        ("content_type", upload.content_type.as_deref().map_or(J::Null, J::str)),
        ("warnings", J::Arr(warnings.into_iter().map(J::Str).collect())),
    ]);
    let leaf = [
        Some(("files", J::Arr(vec![row]))),
        Some(("summary", J::obj([("stored", J::Int(1)), ("failed", J::Int(0))]))),
        resolution.map(|resolution| ("vocabulary_resolution", resolution)),
        Some(("sensitivity", sensitivity)),
        Some(("semantic_compilation", guidance(&page))),
        Some(("cite_as", J::Arr(vec![text(&page)]))),
        Some(("next_action", text(&originals.next_action))),
    ];
    let answer = committed(given, ("path", text(&path)), warnings_count, J::obj(leaf.into_iter().flatten()), &[]);
    Ok(Plan {
        operation: COMMAND.to_owned(),
        writes,
        reads: Vec::new(),
        relations: None,
        landings: Vec::new(),
        entities: rules.entities.clone(),
        meta: Vec::new(),
        records: None,
        derived: Some(Arc::new(inputs)),
        collection_free: true,
        governed: Some(page),
        intents: Vec::new(),
        finish: Box::new(move |_| answer),
    })
}

/// The call as one of a text, which `original::read` judges, once its file is the one that the door holds and Python
/// would keep it as it stands.
fn fields(args: &Value, upload: &Upload) -> Result<Value, Refusal> {
    let mut fields = args.as_object().cloned().ok_or_else(|| back(ArgsUnported))?;
    is_held(fields.remove("files").unwrap_or_default(), &upload.file_id)?;
    require(upload.preview_requested_sha256.as_deref().is_none_or(|digest| digest == upload.sha256.as_str()), ArgsUnported)?;
    require(fields.get("content").is_none_or(Value::is_null), ArgsUnported)?;
    let mut options = match fields.remove("options") {
        None | Some(Value::Null) => Map::new(),
        Some(Value::Object(options)) => options,
        Some(_) => return Err(back(ArgsUnported)),
    };
    // Python says what is wrong with another hash.
    let expected = options.remove("expected_sha256").unwrap_or_default();
    require(options.is_empty() && (expected.is_null() || expected == upload.sha256.as_str()), ArgsUnported)?;

    let ending = upload.suffix.strip_prefix('.').unwrap_or_default();
    let is_ending = |part: &str| (1..=ENDING).contains(&part.len()) && part.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'.');
    let is_page = upload.suffix.to_ascii_lowercase().ends_with(PAGE);
    require(is_ending(ending) && !is_page && upload.size <= MAX_SIZE, ArgsUnported)?;
    let is_said = |c: char| {
        !c.is_control() && !is_line_end(c) && (c.is_ascii() || class(c) != Class::Unassigned && !is_hidden(c))
    };
    let is_name = !upload.name.is_empty() && strip(&upload.name) == upload.name && upload.name.chars().all(is_said);
    require(is_name && !upload.name.contains("[[") && !carriers::may_carry(&upload.name), ArgsUnported)?;
    // The page describes the file, and `read` wants a text that says nothing.
    fields.insert("content".to_owned(), Value::from("."));
    Ok(Value::Object(fields))
}

/// `original::unknown` without the text and the address: Python keeps a file next to a page that has its address.
fn settled(store: &Connection, call: &Call, log: &str, words: &Words) -> Result<(), Refusal> {
    require(!store.query_row(WAITING, [log], |row| row.get::<_, bool>(0))?, DerivationBehind)?;
    if call.tags.is_empty() {
        return Ok(());
    }
    let keyed = call.tags.iter().map(|tag| Ok((tag, words.key(tag)?))).collect::<Result<Vec<_>, Refusal>>()?;
    require(others(store, &keyed, words)?.0.is_empty(), ArgsUnported)
}

/// `add.artifact_pair`: the first path in `folder` that is free for the file, and with `PAGE` behind it for its page.
fn free(store: &Connection, upload: &Upload, loose: &BTreeSet<String>, folder: &str, first: &str) -> Result<String, Refusal> {
    let key = |name: &str| casefold(&nfkc(name));
    // A page is only where the store has it. A file may be on the disk alone.
    let pages = naming::beside(store, folder)?;
    let mut files: BTreeSet<String> = beside(store, &upload.tree.vault, folder)?.iter().map(|name| key(name)).collect();
    files.extend(pages.iter().cloned());
    for attempt in 1..=NAMES {
        let seed = if attempt == 1 { first.to_owned() } else { format!("{first}-{attempt}") };
        let mut name = format!("{seed}{}", upload.suffix);
        for number in 2.. {
            if !files.contains(&key(&name)) {
                break;
            }
            name = format!("{seed}-{number}{}", upload.suffix);
        }
        let page = format!("{name}{PAGE}");
        if !pages.contains(&key(&page)) {
            // A page that the store does not know of is Python's to judge.
            require(!files.contains(&key(&page)) && !loose.contains(&format!("{folder}/{page}")), PageUnported)?;
            return Ok(format!("{folder}/{name}"));
        }
    }
    Err(back(PageUnported))
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn upload(fields: Value) -> Upload {
        let tree = json!({
            "is_sound": true, "vault": "/none", "stage": "/none", "floor": null, "credits": "/none/credits", "tree": "Kept",
            "tree_name": "Kept", "label": "Kept", "tag": "kept", "kind": "other", "title_mark": ["a", "b"], "endings": {},
            "domains": [], "plain_kinds": [], "devices": [], "basis": "none", "disclosure": [],
        });
        let mut stated = json!({
            "path": "/none/a", "size": 3, "sha256": "00ff", "content_type": "text/csv", "file_id": "held-1",
            "name": "buoys.csv", "suffix": ".csv", "media": null, "tree": tree,
        });
        stated.as_object_mut().unwrap().extend(fields.as_object().unwrap().clone());
        Upload::deserialize(stated).unwrap()
    }

    fn asked(call: Value, held: Value) -> Result<Value, Refusal> {
        let mut args = json!({"title": "Buoy count", "source_kind": "leaflet", "files": [handle()]});
        args.as_object_mut().unwrap().extend(call.as_object().unwrap().clone());
        fields(&args, &upload(held))
    }

    fn handle() -> Value {
        json!({"download_url": "evermatter-held:a", "file_id": "held-1", "mime_type": "text/csv", "file_name": "buoys.csv"})
    }

    /// Python stores several files, words an answer or refuses for each of these.
    #[test]
    fn a_file_that_python_keeps_in_another_way_goes_back() {
        for call in [
            json!({"files": [handle(), handle()]}),
            json!({"files": ["buoys.csv"]}),
            json!({"files": [{"download_url": "evermatter-held:a", "file_id": "held-2"}]}),
            json!({"files": [{"download_url": "evermatter-held:a", "file_id": "held-1", "diarize": false}]}),
            json!({"files": [{"download_url": "evermatter-held:a", "file_id": "held-1", "tracks": []}]}),
            json!({"files": [{"download_url": "evermatter-held:a", "file_id": "held-1", "unheard": 1}]}),
            json!({"content": ""}),
            json!({"options": {"expected_sha256": "00fe"}}),
            json!({"options": {"expected_sha256": "00FF"}}),
            json!({"options": {"custody_only": true}}),
            json!({"options": {"expected_sha256": "00ff", "transcriptions": []}}),
        ] {
            assert_eq!(asked(call.clone(), json!({})), Err(back(ArgsUnported)), "{call}");
        }
        for held in [
            json!({"suffix": ""}),
            json!({"suffix": "."}),
            json!({"suffix": ".md"}),
            json!({"suffix": ".MD"}),
            json!({"suffix": ".c v"}),
            json!({"suffix": ".seventeen-letters"}),
            json!({"size": MAX_SIZE + 1}),
            json!({"name": " buoys.csv"}),
            json!({"name": "buoys\u{2028}.csv"}),
            json!({"name": "buoys\u{200b}.csv"}),
            json!({"name": "[[buoys]].csv"}),
        ] {
            assert_eq!(asked(json!({}), held.clone()), Err(back(ArgsUnported)), "{held}");
        }
    }

    #[test]
    fn a_plain_file_is_judged_as_a_text_that_says_nothing() {
        let same = json!({"title": "Buoy count", "source_kind": "leaflet", "content": "."});
        for call in [json!({}), json!({"content": null}), json!({"options": {}}), json!({"options": {"expected_sha256": "00ff"}})] {
            assert_eq!(asked(call.clone(), json!({"size": MAX_SIZE, "suffix": ".md.txt"})), Ok(same.clone()), "{call}");
        }
    }

    /// The folder holds these names, the first two as rows and the third as a file that no row names yet.
    fn named(rows: &[&str], on_disk: &[&str], suffix: &str) -> Result<String, Refusal> {
        static NUMBER: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let number = NUMBER.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let vault = std::env::temp_dir().join(format!("filed-names-{}-{number}", std::process::id()));
        std::fs::create_dir_all(vault.join("Kept")).unwrap();
        for name in on_disk {
            std::fs::write(vault.join("Kept").join(name), "").unwrap();
        }
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(
                "CREATE TABLE store_pages(path TEXT); CREATE TABLE store_binaries(path TEXT);
                 CREATE TABLE store_path_keys(path TEXT, path_key TEXT); CREATE TABLE prior_paths(prior_path TEXT);",
            )
            .unwrap();
        for name in rows {
            let table = if name.ends_with(PAGE) { "store_pages" } else { "store_binaries" };
            let path = format!("Kept/{name}");
            store.execute(&format!("INSERT INTO {table} VALUES (?1)"), [&path]).unwrap();
            store.execute("INSERT INTO store_path_keys VALUES (?1, ?2)", [&path, &casefold(&path)]).unwrap();
        }
        let mut held = upload(json!({"suffix": suffix}));
        held.tree.vault = vault.clone();
        let found = free(&store, &held, &BTreeSet::new(), "Kept", "day-buoys");
        std::fs::remove_dir_all(&vault).unwrap();
        found
    }

    /// `add.artifact_pair` names these alike. A name that is taken for one of the two is taken for both.
    #[test]
    fn the_file_and_its_page_take_a_name_that_both_can_have() {
        let is = |name: &str| Ok(format!("Kept/{name}"));
        assert_eq!(named(&[], &[], ".csv"), is("day-buoys.csv"));
        assert_eq!(named(&["Day-Buoys.CSV"], &[], ".csv"), is("day-buoys-2.csv"));
        assert_eq!(named(&[], &["day-buoys.csv", "day-buoys-2.csv"], ".csv"), is("day-buoys-3.csv"));
        assert_eq!(named(&["day-buoys.csv.md"], &[], ".csv"), is("day-buoys-2.csv"));
        assert_eq!(named(&["day-buoys.csv.md", "day-buoys-2.csv"], &[], ".csv"), is("day-buoys-2-2.csv"));
        assert_eq!(named(&["day-buoys.md"], &[], ".md.txt"), is("day-buoys.md.txt"));
        assert_eq!(named(&[], &["day-buoys.csv.md"], ".csv"), Err(back(PageUnported)), "a page that the store lacks");
    }
}
