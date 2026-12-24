//! `review_memory` with the mode `held` (`held_operation.listing` over `vault_store.held.list_held`): each outside edit
//! or delete that waits for a choice, with the file and the stored page as they are now.

use std::io::{self, Read};

use rusqlite::OptionalExtension;
use serde::Deserialize;
use sha2::{Digest, Sha256};

use crate::browse::list::quoted;
use crate::browse::walk::{markdown, stat, Class, Kind, Stat, UNSEEN};
use crate::browse::{record, Vault};
use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::sha256;

/// The sentences, with the places that they name, and the limits.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Names {
    kind: String,
    default_limit: i64,
    max_limit: i64,
    nothing: String,
    one_waits: String,
    many_wait: String,
    one_blocked: String,
    many_blocked: String,
    part: String,
    resolve_with: String,
    choices: Vec<String>,
    store_only: Vec<String>,
    body_limit: i64,
    too_large: String,
    relations_mark: String,
}

impl Names {
    /// How many items to show. Python words an error for a number outside the range.
    pub fn shown(&self, limit: Option<i64>) -> Result<usize, Reason> {
        let limit = limit.unwrap_or(self.default_limit);
        if limit < 1 || limit > self.max_limit {
            return Err(Reason::ArgsUnported);
        }
        usize::try_from(limit).map_err(|_| Reason::ArgsUnported)
    }
}

/// A row of `store_held`.
struct Held {
    path: String,
    kind: String,
    revision: Option<i64>,
    sha256: Option<String>,
    detected_at: String,
}

/// The store's page or binary at the path, now.
struct Stored {
    revision: i64,
    sha256: String,
    page: bool,
}

/// The bytes of the person's file, now.
struct Found {
    sha256: String,
    size: i64,
}

fn rows(vault: &Vault) -> Result<Vec<Held>, Reason> {
    vault
        .conn
        .prepare_cached("SELECT path, kind, store_revision, sha256, detected_at FROM store_held ORDER BY detected_at, path")
        .and_then(|mut found| {
            found
                .query_map([], |row| {
                    Ok(Held {
                        path: row.get(0)?,
                        kind: row.get(1)?,
                        revision: row.get(2)?,
                        sha256: row.get(3)?,
                        detected_at: row.get(4)?,
                    })
                })?
                .collect()
        })
        .map_err(|error| vault.fail(error))
}

fn stored(vault: &Vault, path: &str) -> Result<Option<Stored>, Reason> {
    for (page, sql) in [
        (true, "SELECT revision, sha256 FROM store_pages WHERE path = ?"),
        (false, "SELECT revision, sha256 FROM store_binaries WHERE path = ?"),
    ] {
        let found = vault
            .conn
            .prepare_cached(sql)
            .and_then(|mut found| {
                found
                    .query_row([path], |row| Ok(Stored { revision: row.get(0)?, sha256: row.get(1)?, page }))
                    .optional()
            })
            .map_err(|error| vault.fail(error))?;
        if found.is_some() {
            return Ok(found);
        }
    }
    Ok(None)
}

/// What the disk has at the path, by the entry itself.
fn seen(vault: &Vault, path: &str) -> Result<Option<Stat>, Reason> {
    let (folder, name) = path.rsplit_once('/').unwrap_or(("", path));
    match vault.tree.folder(folder)? {
        Some(folder) => vault.tree.entry(&folder, name),
        None => Ok(None),
    }
}

/// `VaultStore.file_twins` and `held._shared_twin`: a page whose file is also that of another spelling is Python's.
fn alone(vault: &Vault, path: &str, own: &Stat) -> Result<(), Reason> {
    let keyed: bool = vault
        .conn
        .query_row("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'store_path_keys')", [], |row| {
            row.get(0)
        })
        .map_err(|error| vault.fail(error))?;
    if !keyed {
        return Ok(());
    }
    let key = fold::name_key(path).ok_or(UNSEEN)?;
    let twin: Option<String> = vault
        .conn
        .prepare_cached("SELECT path FROM store_path_keys WHERE path_key = ? AND path <> ? ORDER BY path LIMIT 1")
        .and_then(|mut found| found.query_row([key.as_str(), path], |row| row.get(0)).optional())
        .map_err(|error| vault.fail(error))?;
    let Some(twin) = twin else { return Ok(()) };
    match seen(vault, &twin)? {
        // A link may lead to the same file.
        Some(other) if other.kind != Some(Kind::File) || other == *own => Err(UNSEEN),
        _ => Ok(()),
    }
}

/// Whether the bytes, which come in parts, hold the mark. `tail` keeps the end of the part before.
fn marked(tail: &mut Vec<u8>, part: &[u8], mark: &[u8]) -> bool {
    tail.extend_from_slice(part);
    let found = tail.windows(mark.len()).any(|bytes| bytes == mark);
    tail.drain(..tail.len().saturating_sub(mark.len() - 1));
    found
}

/// `projector.observe`: the hash of the file as it is now, read once and in parts.
fn found(vault: &Vault, names: &Names, path: &str) -> Result<Option<Found>, Reason> {
    let (folder, name) = path.rsplit_once('/').unwrap_or(("", path));
    let Some(seen) = seen(vault, path)? else { return Ok(None) };
    if seen.kind != Some(Kind::File) || seen.links != 1 {
        return Err(UNSEEN);
    }
    alone(vault, path, &seen)?;
    let folder = vault.tree.folder(folder)?.ok_or(UNSEEN)?;
    // A pipe that took the place of the file must not hold the engine.
    let mut file = folder.held.file(name, libc::O_NONBLOCK).map_err(|_| UNSEEN)?;
    if stat(file.metadata())? != seen {
        return Err(UNSEEN);
    }
    let mark = names.relations_mark.as_bytes();
    // Python takes a block of relationships off a page that it reads whole, and hashes the rest.
    let blocks = markdown(path) && seen.size <= names.body_limit;
    let (mut hash, mut size, mut tail, mut part) = (Sha256::new(), 0, Vec::new(), vec![0; 1 << 16]);
    loop {
        vault.tree.check()?;
        let count = match file.read(&mut part) {
            Ok(0) => break,
            Ok(count) => count,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => return Err(UNSEEN),
        };
        hash.update(&part[..count]);
        size += count as i64;
        if blocks && marked(&mut tail, &part[..count], mark) {
            return Err(Reason::PageUnported);
        }
    }
    if stat(file.metadata())? != seen || size != seen.size {
        return Err(UNSEEN);
    }
    Ok(Some(Found { sha256: sha256::hex(&hash.finalize()), size }))
}

/// `json.dumps` of the facts that a resolution checks again (`held._item`), as a short hash.
fn version(item: &Held, file: Option<&Found>, store: Option<&Stored>) -> String {
    let null = || "null".to_owned();
    let number = |number: Option<i64>| number.map_or_else(null, |number| number.to_string());
    let text = |text: Option<&str>| text.map_or_else(null, quoted);
    let mut facts = vec![
        quoted(&item.path),
        quoted(&item.kind),
        number(item.revision),
        text(item.sha256.as_deref()),
        quoted(&item.detected_at),
        file.is_some().to_string(),
        text(file.map(|file| file.sha256.as_str())),
        number(file.map(|file| file.size)),
        // The error of a file that did not open. Here such a file refuses.
        null(),
    ];
    if let Some(store) = store {
        facts.extend([store.revision.to_string(), quoted(&store.sha256)]);
    }
    let mut hash = sha256::hex_digest(format!("[{}]", facts.join(", ")).as_bytes());
    hash.truncate(16);
    hash
}

fn row(names: &Names, item: &Held, file: Option<&Found>, store: Option<&Stored>, blocked: bool) -> J {
    let text = |text: Option<&str>| text.map_or(J::Null, J::str);
    let number = |number: Option<i64>| number.map_or(J::Null, J::Int);
    // Keep-mine commits only against the page of the time when the edit was held, or against none.
    let mine = !blocked && item.revision == store.map(|store| store.revision);
    let choices: &[String] = match (blocked, mine) {
        (true, _) => &[],
        (_, true) => &names.choices,
        (_, false) => &names.store_only,
    };
    let mut row = vec![
        ("path", J::str(item.path.as_str())),
        ("kind", J::str(item.kind.as_str())),
        ("detected_at", J::str(item.detected_at.as_str())),
        (
            "file",
            J::obj([
                ("exists", J::Bool(file.is_some())),
                ("sha256", text(file.map(|file| file.sha256.as_str()))),
                ("size", number(file.map(|file| file.size))),
            ]),
        ),
        (
            "store",
            store.map_or(J::Null, |store| {
                J::obj([("revision", J::Int(store.revision)), ("sha256", J::str(store.sha256.as_str()))])
            }),
        ),
        ("resolvable", J::Bool(!blocked)),
    ];
    if blocked {
        row.push(("not_resolvable_because", J::str(names.too_large.as_str())));
    }
    row.extend([
        ("keep_mine_possible", J::Bool(mine)),
        ("choices", J::Arr(choices.iter().map(|choice| J::str(choice.as_str())).collect())),
        ("item_version", J::Str(version(item, file, store))),
        (
            "diagnostics",
            J::obj([("held_store_revision", number(item.revision)), ("held_sha256", text(item.sha256.as_deref()))]),
        ),
    ]);
    J::obj(row)
}

/// The sentence that leads the reply. It counts every item, shown or not.
fn outcome(names: &Names, waiting: usize, blocked: usize, shown: usize) -> String {
    let total = waiting + blocked;
    if total == 0 {
        return names.nothing.clone();
    }
    let say = |count: usize, one: &str, many: &str| {
        (count > 0).then(|| (if count == 1 { one } else { many }).replace("{count}", &count.to_string()))
    };
    let part = (shown < total)
        .then(|| names.part.replace("{shown}", &shown.to_string()).replace("{total}", &total.to_string()));
    let parts = [
        say(waiting, &names.one_waits, &names.many_wait),
        // Python has a sentence for each reason. A file above the limit is the one that this list knows.
        say(blocked, &names.one_blocked, &names.many_blocked).map(|text| text.replace("{reason}", &names.too_large)),
        part,
    ];
    parts.into_iter().flatten().collect::<Vec<_>>().join(" ")
}

pub fn serve(vault: &Vault, names: &Names, most: usize) -> Result<(J, Vec<Record>), Reason> {
    let (mut items, mut records, mut blocked, mut total) = (Vec::new(), Vec::new(), 0, 0);
    for item in rows(vault)? {
        vault.tree.check()?;
        let look = vault.rules.look(&item.path)?;
        // Python has a reason of its own for a binary, and a relationship file resolves by rules of its own.
        if look.class != Class::Ordinary || !look.page {
            return Err(Reason::PageUnported);
        }
        // `json.dumps` has short escapes for some of these.
        let texts = [Some(&item.detected_at), item.sha256.as_ref()];
        if texts.into_iter().flatten().any(|text| text.contains(char::is_control)) {
            return Err(Reason::PageUnported);
        }
        let store = stored(vault, &item.path)?;
        let file = found(vault, names, &item.path)?;
        let too_large = file.as_ref().is_some_and(|file| file.size > names.body_limit);
        let row = row(names, &item, file.as_ref(), store.as_ref(), too_large);
        let revision = store.filter(|store| store.page).map(|store| store.revision);
        // The sentence counts an item that is not shown, so it has a record too.
        records.push(record(&item.path, revision, &row)?);
        blocked += usize::from(too_large);
        total += 1;
        if items.len() < most {
            items.push(row);
        }
    }
    let reply = J::obj([
        ("kind", J::str(names.kind.as_str())),
        ("outcome", J::Str(outcome(names, total - blocked, blocked, items.len()))),
        ("returned", J::Int(items.len() as i64)),
        ("total", J::Int(total as i64)),
        ("truncated", J::Bool(items.len() < total)),
        ("resolve_with", J::str(names.resolve_with.as_str())),
        ("items", J::Arr(items)),
    ]);
    Ok((reply, records))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_mark_is_found_across_the_edge_of_two_parts() {
        let mark = b"<!-- mark";
        for cut in 0..=12 {
            let (left, right) = b"a\n<!-- mark b".split_at(cut);
            let mut tail = Vec::new();
            assert!(marked(&mut tail, left, mark) | marked(&mut tail, right, mark), "{cut}");
        }
        let mut tail = Vec::new();
        assert!(!marked(&mut tail, b"<!-- mar", mark) && !marked(&mut tail, b" k", mark));
    }

    #[test]
    fn a_version_is_the_hash_of_pythons_json_text() {
        let item = Held {
            path: "Tools/Õ \u{1f33f}.md".into(),
            kind: "edit".into(),
            revision: Some(3),
            sha256: None,
            detected_at: "2026-01-02T03:04:05Z".into(),
        };
        let store = Stored { revision: 4, sha256: "cd".into(), page: true };
        let file = Found { sha256: "ab".into(), size: 5 };
        // hashlib.sha256(json.dumps([...]).encode()).hexdigest()[:16]
        assert_eq!(version(&item, Some(&file), Some(&store)), "f1ba4c6b18c8a3a8");
        assert_eq!(version(&item, None, None), "e9e9e046cf8beb6c");
    }
}
