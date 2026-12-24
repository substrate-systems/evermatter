//! The way to a dataset's bytes: `vault.resolve_under_vault`, `originals.resolve_original_path` and
//! `media_store.read_original_bytes`, for a path that all of them take as it is written.

use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{ErrorKind, Read};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;

use serde::Deserialize;

use crate::fold;
use crate::mount;
use crate::protocol::Reason;
use crate::read::plain_segment;

/// The names that Python keeps for itself, lower-case.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Paths {
    /// `vault._RESERVED_DEVICE_NAMES`.
    device_names: Vec<String>,
    /// The exact paths and the trees of `reserved_paths.internal_state_registry`. Its patterns need a dot that no plain
    /// name has.
    reserved: Vec<String>,
    /// `ownership.layer_folders`.
    layers: Vec<String>,
}

/// `query_data.ALLOWED_SUFFIXES`: the kinds of file that this port parses.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Suffix {
    Csv,
    Tsv,
    Json,
}

/// Which parser reads the file at `path`, when the path names one file in the only spelling that Python has for it: plain
/// names, none of them reserved.
pub(super) fn admit(path: &str, managed_prefix: &str, paths: &Paths) -> Result<Suffix, Reason> {
    let (folders, name) = path.rsplit_once('/').map_or((None, path), |(folders, name)| (Some(folders), name));
    let (stem, suffix) = name.rsplit_once('.').ok_or(Reason::ArgsUnported)?;
    let suffix = match suffix.to_ascii_lowercase().as_str() {
        "csv" => Suffix::Csv,
        "tsv" => Suffix::Tsv,
        "json" => Suffix::Json,
        _ => return Err(Reason::ArgsUnported),
    };
    let mut segments = folders.into_iter().flat_map(|folders| folders.split('/')).chain([stem]);
    if !segments.all(plain_segment) || paths.device_names.contains(&stem.to_ascii_lowercase()) {
        return Err(Reason::NameUnresolved);
    }
    let folded = fold::name_key(path).ok_or(Reason::NameUnresolved)?;
    let under = |base: &String, path: &str| {
        path.strip_prefix(base.as_str()).is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
    };
    // A reserved name may be written with or without the folder that holds the vault's own files.
    let below = folded.split_once('/').map_or("", |(_, below)| below);
    let taken = |base: &String| under(base, &folded) || under(base, below);
    if paths.reserved.iter().chain(&paths.layers).any(taken) {
        return Err(Reason::NameUnresolved);
    }
    // Python spells the managed folder anew where only its letter case differs.
    let managed = fold::name_key(managed_prefix).ok_or(Reason::VaultLayout)?;
    if folded.starts_with(&managed) && !path.starts_with(managed_prefix) {
        return Err(Reason::NameUnresolved);
    }
    Ok(suffix)
}

/// What tells one state of a file from another.
fn version(file: &Metadata) -> (u64, u64, u64, i64, i64, i64, i64) {
    (file.dev(), file.ino(), file.size(), file.mtime(), file.mtime_nsec(), file.ctime(), file.ctime_nsec())
}

/// The bytes of the file, whole and of one state.
pub(super) fn read(root: &str, path: &str, most: usize) -> Result<Vec<u8>, Reason> {
    // What Python answers with an error, such as a file that is not there or one with a second link.
    let refused = |_| Reason::ArgsUnported;
    let root = Path::new(root);
    let target = root.join(path);
    in_place(root, path)?;
    let vault = File::open(root).map_err(|_| Reason::VaultLayout)?;
    let file: File = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(&target)
        .map_err(refused)?;
    let before = file.metadata().map_err(refused)?;
    if !before.is_file() || before.nlink() != 1 || before.size() > most as u64 {
        return Err(Reason::ArgsUnported);
    }
    // Python opens no file on another mount.
    let whole = vault.metadata().is_ok_and(|vault| vault.dev() == before.dev());
    if !whole || mount::of(&file).is_none_or(|own| mount::of(&vault) != Some(own)) {
        return Err(Reason::VaultLayout);
    }
    let mut bytes = Vec::with_capacity(before.size() as usize);
    (&file).take(most as u64 + 1).read_to_end(&mut bytes).map_err(refused)?;
    let moved = |_| Reason::IdentityMismatch;
    let after = file.metadata().map_err(moved)?;
    let named = fs::symlink_metadata(&target).map_err(moved)?;
    if version(&after) != version(&before) || version(&named) != version(&before) || bytes.len() as u64 != before.size() {
        return Err(Reason::IdentityMismatch);
    }
    in_place(root, path)?;
    Ok(bytes)
}

/// No part of the path is a link, and each is spelled as on the disk.
fn in_place(root: &Path, path: &str) -> Result<(), Reason> {
    let real = |path: &Path| match fs::canonicalize(path) {
        Err(error) if error.kind() == ErrorKind::NotFound => Err(Reason::ArgsUnported),
        other => other.map_err(|_| Reason::VaultLayout),
    };
    if real(&root.join(path))? == real(root)?.join(path) { Ok(()) } else { Err(Reason::VaultLayout) }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn admitted(path: &str) -> Result<Suffix, Reason> {
        let names = |names: &[&str]| names.iter().map(|name| name.to_string()).collect();
        let paths = Paths { device_names: names(&["con"]), reserved: names(&["vaults"]), layers: names(&["planning"]) };
        admit(path, "Knowledge Base/", &paths)
    }

    /// A path that Python resolves to another one would name another file, or a file that it withholds.
    #[test]
    fn only_a_plain_path_in_its_one_spelling_is_read() {
        assert_eq!(admitted("Knowledge Base/Evidence/Tide levels.csv"), Ok(Suffix::Csv));
        assert_eq!(admitted("Kai é.TSV"), Ok(Suffix::Tsv));
        for path in [
            "Knowledge Base//a.csv", "/a.csv", "./a.csv", "../a.csv", " a.csv", "a/b\\c.csv", "a/.b.csv", "a/b.c.csv",
            "_Schema/a.json", "con.csv", "vaults/a.csv", "Knowledge Base/Planning/a.csv", "knowledge base/a.csv", ".csv",
            "a/ﬁ.csv", "C:/example/a.csv",
        ] {
            assert_eq!(admitted(path), Err(Reason::NameUnresolved), "{path}");
        }
        for path in ["a.md", "a", "a.csv/"] {
            assert_eq!(admitted(path), Err(Reason::ArgsUnported), "{path}");
        }
    }

    #[test]
    fn a_link_a_second_name_and_a_large_file_are_left_to_python() {
        let root = std::env::temp_dir().join(format!("dataset-{}", std::process::id()));
        fs::create_dir_all(root.join("a")).unwrap();
        let path = |name: &str| root.join(name);
        let read = |name: &str, most| read(root.to_str().unwrap(), name, most);
        fs::write(path("a/b.csv"), "x\n1\n").unwrap();
        assert_eq!(read("a/b.csv", 4).unwrap(), b"x\n1\n");
        assert_eq!(read("a/b.csv", 3), Err(Reason::ArgsUnported));
        assert_eq!(read("a/c.csv", 9), Err(Reason::ArgsUnported));
        std::os::unix::fs::symlink(path("a"), path("l")).unwrap();
        assert_eq!(read("l/b.csv", 9), Err(Reason::VaultLayout));
        fs::hard_link(path("a/b.csv"), path("a/d.csv")).unwrap();
        assert_eq!(read("a/b.csv", 9), Err(Reason::ArgsUnported));
        fs::remove_dir_all(root).unwrap();
    }
}
