//! `manage_memory_file` with the operation `trash-list` (`list_trash.list_trash`): one folder for each day, and a note
//! beside each entry that says where the entry lived.

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::{Map, Value};

use super::folder;
use crate::browse::list;
use crate::browse::walk::{join, markdown, Class, Kind, Stat, UNSEEN};
use crate::browse::{record, Vault};
use crate::json::J;
use crate::protocol::{Reason, Record};

/// A note is a few lines. The engine reads no larger one.
const MOST_NOTE_BYTES: i64 = 1 << 20;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Names {
    folder: String,
    note: String,
    beside_markdown: String,
    beside: String,
}

/// An entry of a day's folder. Python lists a page of the store without a file of its own.
struct Child {
    kind: Kind,
    disk: Option<Stat>,
}

/// What `reserved_paths.list_generic_tree` gives for one folder, by name. It opens each entry, and Python leaves a whole
/// day out when one does not open; here that refuses.
fn children(vault: &Vault, folder: &str) -> Result<BTreeMap<String, Child>, Reason> {
    let stored = list::stored(vault, folder, false)?;
    let mut found = BTreeMap::new();
    for candidate in list::on_disk(vault, &folder::whole(folder.to_owned(), false, true), &stored)?.unwrap_or_default() {
        let path = join(folder, &candidate.name);
        // Python tells of a name that its rules refuse in no list of the trash.
        if candidate.look.class != Class::Ordinary || !list::listed(vault, &path, &candidate)? {
            continue;
        }
        match (candidate.kind, &candidate.disk) {
            (Kind::File, Some(seen)) => {
                let held = vault.tree.folder(folder)?.ok_or(UNSEEN)?;
                vault.tree.file(&held, &candidate.name, seen, false)?;
            }
            (Kind::Folder, Some(seen)) if vault.tree.folder(&path)?.map(|now| now.stat) == Some(*seen) => {}
            _ => return Err(UNSEEN),
        }
        found.insert(candidate.name, Child { kind: candidate.kind, disk: candidate.disk });
    }
    let folders = stored.folders.into_iter().map(|name| (name, Kind::Folder));
    for (name, kind) in stored.pages.into_keys().map(|name| (name, Kind::File)).chain(folders) {
        found.entry(name).or_insert(Child { kind, disk: None });
    }
    Ok(found)
}

/// The bytes of a file as they are now.
fn read(vault: &Vault, day: &str, name: &str, seen: &Stat) -> Result<Vec<u8>, Reason> {
    vault.tree.file(&vault.tree.folder(day)?.ok_or(UNSEEN)?, name, seen, true)
}

/// Python shows the owner this entry, by the rules that `browse` lists a file by.
fn released(vault: &Vault, day: &str, name: &str, child: &Child) -> Result<(), Reason> {
    vault.tree.check()?;
    let path = join(day, name);
    if child.kind == Kind::Folder {
        return if vault.guarded(&path)? { Err(Reason::Governance) } else { Ok(()) };
    }
    let text = match &child.disk {
        _ if !markdown(&path) => None,
        Some(seen) => Some(read(vault, day, name, seen)?),
        None => Some(vault.body(&path)?),
    };
    vault.released(&path, text.as_deref())
}

/// What the note says. A value of a type that Python would spell in a way of its own refuses.
struct Note {
    original: String,
    trashed_at: String,
    files: J,
    inbound: i64,
    flags: [bool; 3],
}

impl Note {
    fn of(bytes: &[u8]) -> Result<Note, Reason> {
        let note: Map<String, Value> = serde_json::from_slice(bytes).map_err(|_| Reason::PageUnported)?;
        let text = |key: &str| match note.get(key) {
            None => Ok(String::new()),
            Some(Value::String(text)) => Ok(text.clone()),
            Some(_) => Err(Reason::PageUnported),
        };
        Ok(Note {
            original: text("original_path")?,
            trashed_at: text("trashed_at")?,
            files: match note.get("file_count_at_trash") {
                None | Some(Value::Null) => J::Null,
                Some(value) => J::Int(value.as_i64().ok_or(Reason::PageUnported)?),
            },
            inbound: count(note.get("inbound_link_count_at_trash"))?,
            flags: [
                truth(note.get("force_orphan_used"))?,
                truth(note.get("force_superseded_used"))?,
                truth(note.get("allow_curated_used"))?,
            ],
        })
    }
}

/// `int(value or 0)`, for a number and for a text of plain digits.
fn count(value: Option<&Value>) -> Result<i64, Reason> {
    match value {
        None | Some(Value::Null | Value::Bool(false)) => Ok(0),
        Some(Value::Number(number)) => match (number.as_i64(), number.as_f64()) {
            (Some(whole), _) => Ok(whole),
            // Python cuts the fraction off.
            (None, Some(part)) if part.abs() < 9e15 => Ok(part.trunc() as i64),
            _ => Err(Reason::PageUnported),
        },
        Some(Value::String(text)) if text.is_empty() => Ok(0),
        Some(Value::String(text)) if text.len() <= 18 && text.bytes().all(|byte| byte.is_ascii_digit()) => {
            text.parse().map_err(|_| Reason::PageUnported)
        }
        Some(_) => Err(Reason::PageUnported),
    }
}

/// `bool(value)`.
fn truth(value: Option<&Value>) -> Result<bool, Reason> {
    match value {
        None | Some(Value::Null) => Ok(false),
        Some(Value::Bool(value)) => Ok(*value),
        Some(Value::String(text)) => Ok(!text.is_empty()),
        Some(Value::Number(number)) => Ok(number.as_f64() != Some(0.0)),
        Some(_) => Err(Reason::PageUnported),
    }
}

struct Trash<'a> {
    vault: &'a Vault<'a>,
    names: &'a Names,
    /// Each entry under the key that Python sorts by.
    entries: Vec<((String, String), J)>,
    notes_alone: Vec<String>,
    files_alone: Vec<String>,
    records: Vec<Record>,
}

impl Trash<'_> {
    fn day(&mut self, day: &str) -> Result<(), Reason> {
        let children = children(self.vault, day)?;
        for (name, child) in &children {
            released(self.vault, day, name, child)?;
            let path = join(day, name);
            if child.kind == Kind::File {
                self.records.push(record(&path, None, &J::str(path.as_str()))?);
            }
            match name.strip_suffix(self.names.note.as_str()).filter(|_| child.kind == Kind::File) {
                Some(target) => self.note(day, name, child, target, children.get(target))?,
                None if children.get(&format!("{name}{}", self.names.note)).is_some_and(|note| note.kind == Kind::File) => {}
                None => self.files_alone.push(path),
            }
        }
        Ok(())
    }

    fn note(&mut self, day: &str, name: &str, child: &Child, target: &str, held: Option<&Child>) -> Result<(), Reason> {
        let (note, path) = (join(day, name), join(day, target));
        // Python opens both by their folded spelling, which may be another name on this disk.
        if self.vault.rules.opened(&note)? != note || self.vault.rules.opened(&path)? != path {
            return Err(UNSEEN);
        }
        // Python asks the store of originals for an entry whose file is gone.
        let held = held.ok_or(UNSEEN)?;
        if held.disk.is_none() {
            // The store's page has no file identity, so Python never finds the entry unchanged.
            self.notes_alone.push(note);
            return Ok(());
        }
        let seen = child.disk.as_ref().filter(|seen| seen.size <= MOST_NOTE_BYTES).ok_or(Reason::PageUnported)?;
        let meta = Note::of(&read(self.vault, day, name, seen)?)?;
        if self.vault.guarded(&meta.original)? {
            return Err(Reason::Governance);
        }
        if held.kind == Kind::File && self.vault.held(&self.beside(&path))?.is_some() {
            // The page may belong to this entry (`trash_metadata.reference_companion`).
            return Err(Reason::PageUnported);
        }
        let [orphan, superseded, curated] = meta.flags;
        let entry = J::obj([
            ("trash_path", J::str(path.as_str())),
            ("meta_path", J::Str(note)),
            ("original_path", J::str(meta.original.as_str())),
            ("trashed_at", J::str(meta.trashed_at.as_str())),
            ("kind", J::str(if held.kind == Kind::File { "file" } else { "directory" })),
            ("file_count", meta.files),
            ("inbound_link_count_at_trash", J::Int(meta.inbound)),
            ("force_orphan_used", J::Bool(orphan)),
            ("force_superseded_used", J::Bool(superseded)),
            ("allow_curated_used", J::Bool(curated)),
        ]);
        if held.kind == Kind::File && !meta.original.is_empty() {
            self.records.push(record(&meta.original, None, &entry)?);
        }
        self.entries.push(((meta.trashed_at, path), entry));
        Ok(())
    }

    /// `originals.sidecar_path` of a file that no RAW name marks.
    fn beside(&self, path: &str) -> String {
        if markdown(path) {
            format!("{}{}", &path[..path.len() - ".md".len()], self.names.beside_markdown)
        } else {
            format!("{path}{}", self.names.beside)
        }
    }
}

pub fn serve(vault: &Vault, names: &Names, date: Option<&str>) -> Result<(J, Vec<Record>), Reason> {
    let root = join(vault.state.layout.managed(), &names.folder);
    let mut trash = Trash {
        vault,
        names,
        entries: Vec::new(),
        notes_alone: Vec::new(),
        files_alone: Vec::new(),
        records: Vec::new(),
    };
    // Python looks for the folder on the disk alone.
    if vault.tree.folder(&root)?.is_some() {
        for (day, child) in children(vault, &root)? {
            if child.kind == Kind::Folder && date.is_none_or(|date| date.is_empty() || date == day) {
                trash.day(&join(&root, &day))?;
            }
        }
    }
    let Trash { mut entries, mut notes_alone, mut files_alone, records, .. } = trash;
    entries.sort_by(|left, right| right.0.cmp(&left.0));
    notes_alone.sort();
    files_alone.sort();
    let texts = |paths: Vec<String>| J::Arr(paths.into_iter().map(J::Str).collect());
    let count = J::Int(entries.len() as i64);
    let reply = J::obj([
        ("entries", J::Arr(entries.into_iter().map(|(_, entry)| entry).collect())),
        ("count", count),
        ("orphan_sidecars", texts(notes_alone)),
        ("orphan_files", texts(files_alone)),
    ]);
    Ok((reply, records))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn a_count_and_a_flag_are_pythons_or_refuse() {
        for (value, whole) in [
            (json!(null), 0), (json!(false), 0), (json!(""), 0), (json!(7), 7), (json!(-2), -2), (json!(3.9), 3),
            (json!(-3.9), -3), (json!("012"), 12),
        ] {
            assert_eq!(count(Some(&value)), Ok(whole), "{value}");
        }
        for value in [json!(true), json!(" 1"), json!("1_0"), json!("x"), json!([]), json!({}), json!(1e300), json!(u64::MAX)] {
            assert_eq!(count(Some(&value)), Err(Reason::PageUnported), "{value}");
        }
        for (value, truthy) in [(json!(""), false), (json!("no"), true), (json!(0.0), false), (json!(2), true), (json!(true), true)] {
            assert_eq!(truth(Some(&value)), Ok(truthy), "{value}");
        }
        assert_eq!(truth(Some(&json!([]))), Err(Reason::PageUnported));
        assert_eq!((count(None), truth(None)), (Ok(0), Ok(false)));
    }
}
