//! The reads of domain packs (`domain_packs`) for the vault's owner, one operation with three questions:
//!
//! - `list`: the installed packs, one page of records at a time (`pack_list.page`);
//! - `held`: the parts of packs that wait for a decision (`held.review_page`);
//! - `check`: a pack that an install kept, read again from its archive (`source.read_kept_version`). Its text stays here.
//!
//! The records and the kept archives are files beside the store. The engine opens each one through `held::Root` and
//! refuses a call that reaches a link, a mount, a second name of a file, or a file that changes while it is read. A pack
//! or a cursor that Python answers with an error is Python's to answer, because its reply carries the words of the error.

mod archive;
mod checks;
// No command commits what these three decide yet (`disable`).
#[cfg_attr(not(test), allow(dead_code))]
mod disable;
pub(crate) mod export;
mod format;
mod held;
mod list;
#[cfg(test)]
mod proof;
mod record;
#[cfg_attr(not(test), allow(dead_code))]
mod switch;
mod symbols;
#[cfg_attr(not(test), allow(dead_code))]
mod written;
mod yaml_text;

pub(crate) use record::{key_of, path_of};

use std::collections::BTreeMap;
use std::io::Read;
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use serde::Deserialize;
use serde_json::Value;

use crate::address::admit_vault;
use crate::derive::unicode::strip;
use crate::held::Root;
use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read;
use crate::store::{Control, Window};
use crate::yaml::Y;

/// What the engine does not read as Python surely does: a file of another shape, a text that two readers may read
/// differently, or a pack that Python refuses.
const UNPORTED: Reason = Reason::PageUnported;

/// `state.packs` of the frame (`read_engine_packs_state.packs_frame_state`): each name and registry value that Python's
/// own reads go by.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    /// `operations.OPERATION`, the first field of the list's reply.
    operation: String,
    /// `record.directory()`: the folder of the records.
    records: String,
    /// The folder of the kept archives (`record.source_rel`).
    sources: String,
    /// The fields of `record.PackRecord`. A record with another one does not load.
    record_fields: Vec<String>,
    /// `held.CATEGORY`.
    category: String,
    /// The start of a review reference to a held part (`held.reference`).
    reference: String,
    format: format::Rules,
}

/// What the caller asks.
#[derive(Debug, PartialEq)]
enum Asked {
    List {
        cursor: String,
    },
    Held {
        limit: usize,
        continuation: Option<String>,
    },
    /// The kept archive of `pack`, at `version` or at the one that is installed.
    Check {
        pack: String,
        version: Option<String>,
    },
}

/// A read of packs the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    packs: State,
    asked: Asked,
}

/// The decisions that read no pack: who asks, what it asks, and the vault's configuration.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &["mcp", "rest"])?;
    let sent = request.state.get("packs").ok_or(Reason::BadFrame)?;
    let packs = State::deserialize(sent).map_err(|_| Reason::BadFrame)?;
    let asked = asked(&request.args).ok_or(Reason::ArgsUnported)?;
    admit_vault(&read)?;
    read::governance_inert(&read.vault)?;
    Ok(Admitted { read, packs, asked })
}

/// The question, or none for one that Python answers with an error or that this port does not know.
fn asked(args: &Value) -> Option<Asked> {
    let args = args.as_object()?;
    let only = |names: &[&str]| args.keys().all(|name| name == "what" || names.contains(&name.as_str()));
    let text = |name: &str| match args.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(value) => value.as_str().filter(|text| !text.is_empty()).map(Some),
    };
    match args.get("what")?.as_str()? {
        "list" if only(&["cursor"]) => {
            let cursor = text("cursor")?.unwrap_or_default();
            (cursor.is_empty() || record::is_key(cursor)).then(|| Asked::List { cursor: cursor.to_owned() })
        }
        "held" if only(&["limit", "continuation"]) => {
            let limit = args.get("limit").map_or(Some(0), Value::as_u64)?;
            let continuation = text("continuation")?;
            if let Some(continuation) = continuation {
                let (key, part) =
                    continuation.split_once('/').map_or((continuation, None), |(key, part)| (key, Some(part)));
                if !record::is_key(key) || !part.is_none_or(record::is_slug) {
                    return None;
                }
            }
            Some(Asked::Held { limit: usize::try_from(limit).ok()?, continuation: continuation.map(str::to_owned) })
        }
        "check" if only(&["pack", "version"]) => {
            let pack = text("pack")?.filter(|pack| record::is_slug(pack))?.to_owned();
            Some(Asked::Check { pack, version: text("version")?.map(str::to_owned) })
        }
        _ => None,
    }
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    let root = Root::open(Path::new(&admitted.read.vault.root)).map_err(|_| UNPORTED)?;
    let mut packs = Packs { root, control: &control, state: &admitted.packs, records: Vec::new() };
    let reply = match &admitted.asked {
        Asked::List { cursor } => list::page(&mut packs, cursor)?,
        Asked::Held { limit, continuation } => held::review_page(&mut packs, *limit, continuation.as_deref())?,
        Asked::Check { pack, version } => check(&mut packs, pack, version.as_deref())?,
    };
    // A policy or a tombstone that landed while the files were read would decide them anew.
    read::governance_inert(&admitted.read.vault)?;
    packs.go_on()?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records: packs.records,
        // The reads of packs write no log.
        intents: Vec::new(),
        revision: window.commit_seq,
        timings: Timings::default(),
    })
}

/// The pack files of one vault, during one call.
struct Packs<'a> {
    root: Root,
    control: &'a Control,
    state: &'a State,
    /// Each file and page that the reply rests on, for the door to decide again.
    records: Vec<Record>,
}

impl Packs<'_> {
    fn go_on(&self) -> Result<(), Reason> {
        self.control.stop_reason().map_or(Ok(()), Err)
    }

    /// Name a page or a file for the door, once.
    fn rests_on(&mut self, path: &str, unit: &str) {
        if !self.records.iter().any(|record| record.path == path && record.unit == unit) {
            self.records.push(Record {
                path: path.to_owned(),
                unit: unit.to_owned(),
                // The files of packs stand beside the store, which counts no revision of them.
                revision: 0,
                fragment: String::new(),
                whole: false,
            });
        }
    }

    /// The bytes of the file at `path`, of at most `limit` (`vault.read_bounded_guarded_bytes`).
    fn file(&self, path: &str, limit: u64) -> Result<Vec<u8>, Reason> {
        read_file(&self.root, path, limit, &mut || self.go_on())
    }
}

/// `record.read` and `source.read_kept_version`: what the archive that an install kept holds, once it is proven to be the
/// one that the owner confirmed. A pack that is not there, or is not that one, is Python's to answer.
fn check(packs: &mut Packs, id: &str, version: Option<&str>) -> Result<J, Reason> {
    let key = record::key_of(id);
    let place = packs.root.look(&record::path_of(&packs.state.records, &key));
    if place.is_err_and(|error| error.kind() == std::io::ErrorKind::NotFound) {
        return Err(Reason::NameUnresolved);
    }
    let entry = record::read_document(packs, &key)?.ok_or(UNPORTED)?;
    let parts = record::part_documents(&entry).ok_or(UNPORTED)?;
    if !record::known_fields(&entry, &packs.state.record_fields)
        || !parts.iter().all(|(_, part)| record::valid_part(part))
    {
        return Err(UNPORTED);
    }
    let version = version.or(record::text(&entry, "version")).ok_or(UNPORTED)?;
    let (_, pack) = confirmed(packs, id, &entry, version)?;
    Ok(J::obj([
        ("id", J::str(&pack.id)),
        ("version", J::str(&pack.version)),
        ("digest", J::str(&pack.digest)),
        ("parts", J::Arr(pack.parts.iter().map(format::Part::shown).collect())),
    ]))
}

/// `source.read_kept_version`: the files and the pack of a kept archive that is the one that the owner confirmed.
fn confirmed(
    packs: &mut Packs, id: &str, entry: &J, version: &str,
) -> Result<(BTreeMap<String, Vec<u8>>, format::Pack), Reason> {
    let installed = record::text(entry, "version").ok_or(UNPORTED)?;
    let kept = format!("{}/{}.zip", packs.state.sources, record::key_of(&format!("{id}\0{version}")));
    let digest = if version == installed {
        // An install names the archive as the engine does. Another place is a record that something else wrote.
        if record::text(entry, "source") != Some(kept.as_str()) {
            return Err(UNPORTED);
        }
        entry.get("plan").and_then(|plan| record::text(plan, "source_digest"))
    } else {
        entry.get("earlier_sources").and_then(|sources| record::text(sources, version))
    };
    let digest = digest.ok_or(UNPORTED)?;
    packs.rests_on(&kept, &format!("{id}@{version}"));
    let bytes = packs.file(&kept, archive::MAX_ZIP_BYTES as u64)?;
    let files = archive::read(&bytes, &|| packs.go_on())?;
    let pack = format::parse(&files, &packs.state.format, packs.control)?;
    if pack.digest != digest {
        return Err(UNPORTED);
    }
    Ok((files, pack))
}

/// What a switch reads of the pack that an install kept.
#[cfg_attr(not(test), allow(dead_code))]
struct Kept {
    title: String,
    pack: format::Pack,
}

impl Kept {
    fn has(&self, part: &str) -> bool {
        self.pack.parts.iter().any(|held| held.id == part)
    }

    /// Whether the pack's own file gives the part this field, also without a value.
    fn has_field(&self, part: &str, field: &str) -> bool {
        self.pack.parts.iter().any(|held| held.id == part && held.front.get(field).is_some())
    }
}

/// `switch.kept_pack`.
#[cfg_attr(not(test), allow(dead_code))]
fn kept(packs: &mut Packs, id: &str, entry: &J) -> Result<Kept, Reason> {
    let version = record::text(entry, "version").ok_or(UNPORTED)?;
    let (files, pack) = confirmed(packs, id, entry, version)?;
    let manifest = files.get(format::PACK_FILE).and_then(|bytes| std::str::from_utf8(bytes).ok()).ok_or(UNPORTED)?;
    let Some(Y::Str(title)) = yaml_text::load(manifest, packs.control)?.get("title").cloned() else { return Err(UNPORTED) };
    Ok(Kept { title: strip(&title).to_owned(), pack })
}

/// Read a plain file with one name that holds still. `step` runs before each part of it is read.
fn read_file(
    root: &Root,
    path: &str,
    limit: u64,
    step: &mut dyn FnMut() -> Result<(), Reason>,
) -> Result<Vec<u8>, Reason> {
    let stamp = |data: std::io::Result<std::fs::Metadata>| {
        let data = data.map_err(|_| UNPORTED)?;
        let plain = data.is_file() && data.nlink() == 1 && data.len() <= limit;
        let times = [data.mtime(), data.mtime_nsec(), data.ctime(), data.ctime_nsec()];
        plain.then_some((data.dev(), data.ino(), data.len(), times)).ok_or(UNPORTED)
    };
    // A pipe that took the place of the file must not hold the engine.
    let mut file = root.file(path, libc::O_NONBLOCK).map_err(|_| UNPORTED)?;
    let before = stamp(file.metadata())?;
    let mut bytes = Vec::new();
    let mut chunk = vec![0; 1 << 16];
    loop {
        step()?;
        match file.read(&mut chunk) {
            Ok(0) => break,
            Ok(count) => bytes.extend_from_slice(&chunk[..count]),
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => {}
            Err(_) => return Err(UNPORTED),
        }
        if bytes.len() as u64 > limit {
            return Err(UNPORTED);
        }
    }
    // The open file is unchanged, and the path still names it.
    let still = stamp(file.metadata())? == before && stamp(root.look(path))? == before;
    (still && bytes.len() as u64 == before.2).then_some(bytes).ok_or(UNPORTED)
}

/// Python's truth of a JSON value.
fn truthy(value: &J) -> bool {
    match value {
        J::Null => false,
        J::Bool(value) => *value,
        J::Int(value) => *value != 0,
        J::Big(_) => true,
        J::Float(value) => *value != 0.0,
        J::Str(value) => !value.is_empty(),
        J::Arr(items) => !items.is_empty(),
        J::Obj(entries) => !entries.is_empty(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn a_question_that_python_answers_with_an_error_is_left_to_it() {
        let key = "0a".repeat(32);
        assert_eq!(asked(&json!({"what": "list"})), Some(Asked::List { cursor: String::new() }));
        assert_eq!(asked(&json!({"what": "list", "cursor": key})), Some(Asked::List { cursor: key.clone() }));
        for at in [key.clone(), format!("{key}/my-part")] {
            let held = Some(Asked::Held { limit: 2, continuation: Some(at.clone()) });
            assert_eq!(asked(&json!({"what": "held", "limit": 2, "continuation": at})), held);
        }
        for bad in [
            json!({}),
            json!([]),
            json!({"what": "preview"}),
            json!({"what": "context"}),
            json!({"what": "check"}),
            json!({"what": "check", "pack": "Tool shelf"}),
            json!({"what": "check", "pack": "tool-shelf", "version": ""}),
            json!({"what": "check", "pack": "tool-shelf", "source": "a.zip"}),
            json!({"what": "list", "cursor": ""}),
            json!({"what": "list", "cursor": 1}),
            json!({"what": "list", "cursor": key.to_uppercase()}),
            json!({"what": "list", "cursor": format!("{key}\n")}),
            json!({"what": "list", "cursor": &key[1..]}),
            json!({"what": "list", "limit": 1}),
            json!({"what": "held", "limit": -1}),
            json!({"what": "held", "limit": 1.5}),
            json!({"what": "held", "select": "open"}),
            json!({"what": "held", "continuation": ""}),
            json!({"what": "held", "continuation": "/part"}),
            json!({"what": "held", "continuation": format!("{key}/")}),
            json!({"what": "held", "continuation": format!("{key}/A")}),
            json!({"what": "held", "continuation": format!("{key}/a/b")}),
        ] {
            assert_eq!(asked(&bad), None, "{bad}");
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn a_file_that_changes_while_it_is_read_is_refused() {
        use std::fs;

        let folder = std::env::temp_dir().join(format!("evermatter-packs-{}", std::process::id()));
        fs::create_dir_all(&folder).unwrap();
        let (path, other) = (folder.join("a.json"), folder.join("b.json"));
        let root = Root::open(&folder).unwrap();
        let mut still = || Ok(());
        fs::write(&path, "one").unwrap();
        assert_eq!(read_file(&root, "a.json", 3, &mut still), Ok(b"one".to_vec()), "a file at the bound");
        assert_eq!(read_file(&root, "a.json", 2, &mut still), Err(UNPORTED), "one byte above it");
        assert_eq!(read_file(&root, "a.json", 9, &mut || Err(Reason::Deadline)), Err(Reason::Deadline));
        let mut grown = || fs::write(&path, "three").map_err(|_| UNPORTED);
        assert_eq!(read_file(&root, "a.json", 9, &mut grown), Err(UNPORTED), "another text");
        let mut replaced = || fs::write(&other, "three").and_then(|()| fs::rename(&other, &path)).map_err(|_| UNPORTED);
        assert_eq!(read_file(&root, "a.json", 9, &mut replaced), Err(UNPORTED), "another file of the same text");
        fs::hard_link(&path, &other).unwrap();
        assert_eq!(read_file(&root, "a.json", 9, &mut still), Err(UNPORTED), "a second name");
        fs::remove_file(&other).unwrap();
        std::os::unix::fs::symlink("a.json", &other).unwrap();
        assert_eq!(read_file(&root, "b.json", 9, &mut still), Err(UNPORTED), "a link");
        assert_eq!(read_file(&root, ".", 9, &mut still), Err(UNPORTED), "a folder");
        fs::remove_dir_all(&folder).unwrap();
    }
}
