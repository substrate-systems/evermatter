//! `history`: the kept versions of a registry's overlay, the newest first (`vocabulary.contract.history` and
//! `registry_history.versions`). Python lists the files of one folder, also in a vault whose pages are in the store, so
//! this does too. A version starts with a header line that says which save replaced it.

use std::collections::HashSet;
use std::io::{self, Read};
use std::path::Path;

use serde::Deserialize;

use crate::held::Root;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::Reader;

use super::{record, Admitted};

/// The file name of a version ends with this.
const SUFFIX: &str = ".yaml";
/// From this length on, Python can fail over a header that is no JSON in another way than by leaving it out.
const LONG: usize = 4000;

/// Where the versions of the registry are.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Kept {
    /// `registry_history.history_dir`, relative to the vault.
    folder: String,
    /// `registry_history.HISTORY_KEEP`.
    keep: usize,
    /// `registry_history._HEADER_PREFIX`.
    header: String,
}

pub fn serve(reader: &Reader, admitted: &Admitted) -> Result<(J, Vec<Record>), Reason> {
    let registry = &admitted.registry;
    let kept = &registry.history;
    let root = Root::open(Path::new(&admitted.read.vault.root)).map_err(|_| Reason::VaultLayout)?;
    let (mut versions, mut paths) = (Vec::new(), Vec::new());
    for name in names(&root, &kept.folder)?.iter().take(kept.keep) {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        let path = format!("{}/{name}{SUFFIX}", kept.folder);
        // Python passes over a version that is no text.
        let Ok(text) = String::from_utf8(bytes(&root, &path)?) else { continue };
        versions.push(version(&header(&text, &kept.header)?, name, &path)?);
        paths.push(path);
    }
    let reply = J::obj([
        ("subject", J::str(&registry.subject)),
        ("content_hash", J::str(&registry.content_hash)),
        ("versions", J::Arr(versions.clone())),
    ]);
    let mut records: Vec<Record> = admitted.overlay_record(reader, &J::Null)?.into_iter().collect();
    for (path, shown) in paths.iter().zip(&versions) {
        records.push(record(reader, path, Some(shown))?);
    }
    Ok((reply, records))
}

/// The versions in the folder, the newest first (`registry_history._snapshot_names`). Python passes over a link and over a
/// file with a second name, and lists nothing when a child of the folder is on another mount: all of them refuse here.
fn names(root: &Root, folder: &str) -> Result<Vec<String>, Reason> {
    let held = match root.folder(folder) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
        held => held.map_err(|_| Reason::VaultLayout)?,
    };
    let mut names = Vec::new();
    for entry in held.list(".").map_err(|_| Reason::VaultLayout)? {
        let name = entry.map_err(|_| Reason::VaultLayout)?.file_name();
        let name = name.to_str().ok_or(Reason::VaultLayout)?;
        let found = held.look(name).map_err(|_| Reason::VaultLayout)?;
        let Some(version) = name.strip_suffix(SUFFIX) else { continue };
        // Python's pattern takes the digits of every script, and an end of a line after the name.
        if !version.is_ascii() || version.contains('\n') {
            return Err(Reason::VaultLayout);
        }
        if !is_version(version) {
            continue;
        }
        if !single(&found) {
            return Err(Reason::VaultLayout);
        }
        names.push(version.to_owned());
    }
    names.sort_unstable_by(|one, other| other.cmp(one));
    Ok(names)
}

/// A regular file with one name.
fn single(found: &std::fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;
    found.is_file() && found.nlink() == 1
}

/// `registry_history.VERSION_RE`: the moment in UTC to the microsecond, and eight hex digits.
fn is_version(name: &str) -> bool {
    const SHAPE: &[u8] = b"00000000T000000000000Z-xxxxxxxx";
    name.len() == SHAPE.len()
        && name.bytes().zip(SHAPE).all(|(byte, place)| match place {
            b'0' => byte.is_ascii_digit(),
            b'x' => matches!(byte, b'0'..=b'9' | b'a'..=b'f'),
            _ => byte == *place,
        })
}

fn bytes(root: &Root, path: &str) -> Result<Vec<u8>, Reason> {
    let mut file = root.file(path, libc::O_NONBLOCK).map_err(|_| Reason::VaultLayout)?;
    if !single(&file.metadata().map_err(|_| Reason::VaultLayout)?) {
        return Err(Reason::VaultLayout);
    }
    let mut held = Vec::new();
    file.read_to_end(&mut held).map_err(|_| Reason::VaultLayout)?;
    Ok(held)
}

/// What the first line says of the version (`registry_history._split`). A line that is no header, no JSON or no JSON
/// object says nothing. A header that Python did not write, but may read, refuses.
fn header(text: &str, prefix: &str) -> Result<J, Reason> {
    let nothing = J::Obj(Vec::new());
    let first = text.split('\n').next().unwrap_or_default();
    let Some(line) = first.strip_prefix(prefix) else { return Ok(nothing) };
    match J::from_compact(line) {
        Some(held @ J::Obj(_)) => return if exact(&held) { Ok(held) } else { Err(Reason::PageUnported) },
        Some(_) => return Ok(nothing),
        None => {}
    }
    let line = line.trim_matches([' ', '\t', '\r']);
    let object = line.starts_with('{') && line.ends_with('}');
    if object || line.len() > LONG { Err(Reason::PageUnported) } else { Ok(nothing) }
}

/// Whether a reply holds the value as Python does: each number as it is, and no name twice, of which Python takes the last.
fn exact(value: &J) -> bool {
    match value {
        J::Null | J::Bool(_) | J::Int(_) | J::Float(_) | J::Str(_) => true,
        J::Arr(items) => items.iter().all(exact),
        J::Obj(fields) => {
            let mut names = HashSet::new();
            fields.iter().all(|(name, held)| names.insert(name) && exact(held))
        }
        J::Big(_) => false,
    }
}

/// One version as the owner sees it.
fn version(header: &J, name: &str, path: &str) -> Result<J, Reason> {
    let said = |field: &str| header.get(field).cloned().unwrap_or(J::Null);
    let or = |field: &str, other: J| if truthy(&said(field)) { said(field) } else { other };
    let tag = name.rsplit('-').next().unwrap_or(name);
    Ok(J::obj([
        ("version", J::str(name)),
        ("at", said("at")),
        ("operation", said("operation")),
        ("why", or("why", J::Null)),
        ("before_hash", or("before", J::str(tag))),
        ("after_hash", said("after")),
        ("principal_kind", said("principal_kind")),
        ("principal", said("principal")),
        ("added", added(&said("added"))?),
        ("path", J::str(path)),
    ]))
}

/// `bool(value)` of Python.
fn truthy(value: &J) -> bool {
    match value {
        J::Null => false,
        J::Bool(held) => *held,
        J::Int(held) => *held != 0,
        J::Float(held) => *held != 0.0,
        J::Str(held) => !held.is_empty(),
        J::Arr(held) => !held.is_empty(),
        J::Obj(held) => !held.is_empty(),
        J::Big(_) => true,
    }
}

/// The keys that the save added, by registry (`registry_history._read_added`). Python writes any other value as its text.
fn added(value: &J) -> Result<J, Reason> {
    let J::Obj(fields) = value else { return Ok(J::Obj(Vec::new())) };
    let mut kept = Vec::new();
    for (name, keys) in fields {
        let J::Arr(keys) = keys else { continue };
        if !keys.iter().all(|key| matches!(key, J::Str(_))) {
            return Err(Reason::PageUnported);
        }
        kept.push((name.clone(), J::Arr(keys.clone())));
    }
    Ok(J::Obj(kept))
}

#[cfg(test)]
mod tests {
    use super::*;

    const PREFIX: &str = "# kept: ";

    fn told(line: &str) -> Result<String, Reason> {
        header(&format!("{PREFIX}{line}\nschema_version: 1\n"), PREFIX).map(|held| held.mcp_text())
    }

    #[test]
    fn a_name_is_a_version_only_in_the_form_of_a_save() {
        assert!(is_version("20260102T030405000006Z-0123abcd"));
        for other in ["20260102T030405000006Z-0123ABCD", "20260102T030405000006Z-0123abc", "20260102T030405000006Z-0123abcd (1)",
                      "2026-01-02T030405000006Z-0123abcd", ""] {
            assert!(!is_version(other), "{other}");
        }
    }

    #[test]
    fn a_broken_header_says_nothing_and_a_doubtful_one_is_pythons() {
        assert_eq!(told(r#"{"at":"x","why":1}"#).as_deref(), Ok(r#"{"at":"x","why":1}"#));
        for nothing in ["", "[1]", "not JSON", r#"{"at":"x""#, "7", "NaN", r#""{}""#] {
            assert_eq!(told(nothing).as_deref(), Ok("{}"), "{nothing}");
        }
        assert_eq!(header("schema_version: 1\n", PREFIX).map(|held| held.mcp_text()).as_deref(), Ok("{}"));
        for doubtful in [r#"{"at": "x"}"#, r#"{"at":NaN}"#, r#"{"at":1,"at":2}"#, "{\"at\":\"x\"}\r", "{at}",
                         r#"{"at":123456789012345678901234567890}"#] {
            assert_eq!(told(doubtful), Err(Reason::PageUnported), "{doubtful}");
        }
        assert_eq!(told(&"[".repeat(LONG + 1)), Err(Reason::PageUnported));
    }

    #[test]
    fn the_added_keys_are_lists_of_texts() {
        let held = |text: &str| added(&J::from_compact(text).unwrap()).map(|kept| kept.mcp_text());
        assert_eq!(held(r#"{"b":["z","a"],"a":"x","c":[]}"#).as_deref(), Ok(r#"{"b":["z","a"],"c":[]}"#));
        assert_eq!(held("7").as_deref(), Ok("{}"));
        assert_eq!(held(r#"{"b":[1]}"#), Err(Reason::PageUnported));
    }
}
