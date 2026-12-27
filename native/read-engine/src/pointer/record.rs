//! The record beside the store that takes a pointer write back (`pointer_write.recording`, `load_record`).
//!
//! It lies in the folder that the worker's grant names, for the owner only. It gets a pending name before the commit and
//! its final one after it, so a stop between the two leaves a pending record, which Python publishes once it finds that
//! the page holds what the record says. A write that never committed leaves none.

use std::ffi::CString;
use std::fs::File;
use std::io::{self, Read, Write as _};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::ffi::OsStrExt;
use std::path::Path;

use serde::Deserialize;

use super::{without, Span, FIELD};
use crate::derive::pyjson::{dumps, DEFAULT};
use crate::derive::temporal::DateTime;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::ArgsUnported;
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// `pointer_write._SCHEMA_VERSION`.
const SCHEMA: i64 = 1;
/// More than any record holds: a span is one field of a header.
const MAX_BYTES: u64 = 4 << 20;

/// What one pointer write did to its page.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Record {
    pub id: String,
    pub page: String,
    pub reason: String,
    pub before_sha256: String,
    pub after_sha256: String,
    pub spans: Vec<Span>,
}

#[derive(Deserialize)]
struct Stored {
    schema_version: i64,
    page: String,
    reason: String,
    before_hash: String,
    after_hash: String,
    spans: Vec<StoredSpan>,
}

#[derive(Deserialize)]
struct StoredSpan {
    kind: String,
    key: String,
    before_at: i64,
    after_at: i64,
    before: String,
    after: String,
}

/// Whether `id` names a record (`_is_id`), in the one form that both writers give it. No other text of a request gets
/// into a file's name.
fn is_id(id: &str) -> bool {
    id.len() == 32 && id.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

/// The bytes of `text` at which the piece at character `at` stands, or None where the text has another one there.
fn place(text: &str, at: i64, piece: &str) -> Option<std::ops::Range<usize>> {
    let at = usize::try_from(at).ok()?;
    let start = text.char_indices().map(|(byte, _)| byte).chain([text.len()]).nth(at)?;
    text[start..].starts_with(piece).then(|| start..start + piece.len())
}

impl Record {
    /// Whether `after` is `before` with nothing changed but these spans, each of which holds the text that went. The
    /// record then keeps all that the write replaces.
    pub fn keeps(&self, before: &str, after: &str) -> bool {
        let rest = |text: &str, side: fn(&Span) -> (i64, &str)| {
            let cuts = self.spans.iter().map(side).filter(|(at, piece)| *at >= 0 || !piece.is_empty());
            let cuts = cuts.map(|(at, piece)| place(text, at, piece)).collect::<Option<Vec<_>>>()?;
            Some(without(text, cuts))
        };
        let rest = [rest(before, |span| (span.before_at, &span.before)), rest(after, |span| (span.after_at, &span.after))];
        let is_of = hex_digest(before.as_bytes()) == self.before_sha256 && hex_digest(after.as_bytes()) == self.after_sha256;
        is_of && rest[0].is_some() && rest[0] == rest[1]
    }

    /// The page before the write, from `current`, which must be the page as the write left it (`reverted_text`).
    /// Refuses a write that took a field away: its record holds no place to put it back.
    pub fn reverted(&self, current: &str) -> Result<String, Refusal> {
        require(hex_digest(current.as_bytes()) == self.after_sha256, ArgsUnported)?;
        let mut spans: Vec<&Span> = self.spans.iter().collect();
        spans.sort_by_key(|span| std::cmp::Reverse(span.after_at));
        let mut text = current.to_owned();
        for span in spans {
            let own = place(&text, span.after_at, &span.after).ok_or_else(|| back(ArgsUnported))?;
            text.replace_range(own, &span.before);
        }
        require(hex_digest(text.as_bytes()) == self.before_sha256, ArgsUnported)?;
        Ok(text)
    }

    /// `pointer_write.record_document`, at the moment `at_ns`.
    fn document(&self, at_ns: i64) -> String {
        let spans = self.spans.iter().map(Span::told).collect();
        let document = J::obj([
            ("schema_version", J::Int(SCHEMA)),
            ("id", J::str(&self.id)),
            ("page", J::str(&self.page)),
            ("reason", J::str(&self.reason)),
            ("at", J::Str(DateTime::at(at_ns).iso('T'))),
            ("before_hash", J::str(&self.before_sha256)),
            ("after_hash", J::str(&self.after_sha256)),
            ("spans", J::Arr(spans)),
        ]);
        dumps(&document, DEFAULT)
    }
}

impl Span {
    /// `Span.as_dict`.
    pub fn told(&self) -> J {
        J::obj([
            ("kind", J::str(self.kind)),
            ("key", J::str(&self.key)),
            ("before_at", J::Int(self.before_at)),
            ("after_at", J::Int(self.after_at)),
            ("before", J::str(&self.before)),
            ("after", J::str(&self.after)),
        ])
    }

    /// The span of the write that takes this one back.
    pub fn inverted(&self) -> Span {
        Span {
            before_at: self.after_at,
            after_at: self.before_at,
            before: self.after.clone(),
            after: self.before.clone(),
            ..self.clone()
        }
    }
}

/// The open folder of the records. Every name is looked up in it and no link is followed, so a file lands nowhere else.
pub struct Folder(File);

fn name(text: &str) -> io::Result<CString> {
    CString::new(text).map_err(|_| io::ErrorKind::InvalidInput.into())
}

fn done(code: libc::c_int) -> io::Result<()> {
    if code == 0 { Ok(()) } else { Err(io::Error::last_os_error()) }
}

impl Folder {
    /// Refuses a folder that is a link, or that anybody but this user may read (`private_state.store`).
    pub fn open(path: &Path) -> io::Result<Folder> {
        use std::os::unix::fs::MetadataExt;

        let path = CString::new(path.as_os_str().as_bytes())?;
        let how = libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC;
        // SAFETY: `path` is a string that ends with a NUL, and the descriptor that comes back is this process's own.
        let folder = unsafe { File::from_raw_fd(opened(libc::open(path.as_ptr(), how))?) };
        let held = folder.metadata()?;
        // SAFETY: the call takes nothing and cannot fail.
        let is_own = held.uid() == unsafe { libc::geteuid() } && held.mode() & 0o077 == 0;
        if is_own { Ok(Folder(folder)) } else { Err(io::ErrorKind::PermissionDenied.into()) }
    }

    fn file(&self, own: &str, how: libc::c_int) -> io::Result<File> {
        let own = name(own)?;
        let how = how | libc::O_NOFOLLOW | libc::O_CLOEXEC | libc::O_NONBLOCK;
        // SAFETY: the folder's descriptor is open, `own` ends with a NUL, and the new descriptor is this process's own.
        Ok(unsafe { File::from_raw_fd(opened(libc::openat(self.0.as_raw_fd(), own.as_ptr(), how, 0o600))?) })
    }

    fn remove(&self, own: &str) -> io::Result<()> {
        let own = name(own)?;
        // SAFETY: the folder's descriptor is open, and `own` ends with a NUL.
        done(unsafe { libc::unlinkat(self.0.as_raw_fd(), own.as_ptr(), 0) })
    }

    /// The record `id`, whose page may have changed since. Python finds what a stop left pending, and words each error.
    pub fn read(&self, id: &str) -> Result<Record, Refusal> {
        require(is_id(id), ArgsUnported)?;
        let mut bytes = Vec::new();
        let read = self.file(&format!("{id}.json"), libc::O_RDONLY).and_then(|file| {
            if !file.metadata()?.is_file() {
                return Err(io::ErrorKind::InvalidData.into());
            }
            file.take(MAX_BYTES + 1).read_to_end(&mut bytes)
        });
        require(read.is_ok() && bytes.len() as u64 <= MAX_BYTES, ArgsUnported)?;
        let stored: Stored = serde_json::from_slice(&bytes).map_err(|_| back(ArgsUnported))?;
        require(stored.schema_version == SCHEMA && stored.spans.iter().all(|span| span.kind == FIELD), ArgsUnported)?;
        let spans = stored.spans.into_iter().map(|span| Span {
            kind: FIELD,
            key: span.key,
            before_at: span.before_at,
            after_at: span.after_at,
            before: span.before,
            after: span.after,
        });
        Ok(Record {
            id: id.to_owned(),
            page: stored.page,
            reason: stored.reason,
            before_sha256: stored.before_hash,
            after_sha256: stored.after_hash,
            spans: spans.collect(),
        })
    }

    /// Store `record` under its pending name, on the disk when this returns. Nothing is left of one that fails.
    pub fn begin(self, record: &Record, at_ns: i64) -> io::Result<Pending> {
        if !is_id(&record.id) {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let mut file = self.file(&format!("{}.pending.json", record.id), libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL)?;
        let pending = Pending { folder: self, id: record.id.clone() };
        let written = file.write_all(record.document(at_ns).as_bytes()).and_then(|()| file.sync_all());
        match written.and_then(|()| pending.folder.0.sync_all()) {
            Ok(()) => Ok(pending),
            Err(error) => {
                pending.withdraw();
                Err(error)
            }
        }
    }
}

fn opened(descriptor: libc::c_int) -> io::Result<libc::c_int> {
    if descriptor < 0 { Err(io::Error::last_os_error()) } else { Ok(descriptor) }
}

/// A record whose write is still to commit.
pub struct Pending {
    folder: Folder,
    id: String,
}

impl Pending {
    fn own(&self) -> String {
        format!("{}.pending.json", self.id)
    }

    /// Give the record its final name, now that its write stands. Where that fails the pending one stays, and Python
    /// publishes it when somebody asks for it.
    pub fn publish(self) {
        let (Ok(own), Ok(last)) = (name(&self.own()), name(&format!("{}.json", self.id))) else { return };
        let folder = self.folder.0.as_raw_fd();
        // SAFETY: the folder's descriptor is open, and both names end with a NUL.
        let linked = done(unsafe { libc::linkat(folder, own.as_ptr(), folder, last.as_ptr(), 0) });
        // Python may have published it in the meantime.
        if linked.is_ok() || linked.is_err_and(|error| error.kind() == io::ErrorKind::AlreadyExists) {
            let _ = self.folder.remove(&self.own());
        }
        let _ = self.folder.0.sync_all();
    }

    /// Remove the record of a write that did not commit, and give the folder back for that of another plan.
    pub fn withdraw(self) -> Folder {
        let _ = self.folder.remove(&self.own());
        let _ = self.folder.0.sync_all();
        self.folder
    }
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::os::unix::fs::{symlink, PermissionsExt};
    use std::path::PathBuf;

    use super::*;

    const BEFORE: &str = "---\ntitle: Größe 🛶\n---\nQuay\n";
    const AFTER: &str = "---\ntitle: Größe 🛶\nberth: [a]\n---\nQuay\n";
    const ID: &str = "0123456789abcdef0123456789abcdef";

    fn record() -> Record {
        let after = "berth: [a]\n".to_owned();
        let span = Span { kind: FIELD, key: "berth".into(), before_at: -1, after_at: 19, before: String::new(), after };
        Record {
            id: ID.into(),
            page: "Quay.md".into(),
            reason: "So — \"it\"".into(),
            before_sha256: hex_digest(BEFORE.as_bytes()),
            after_sha256: hex_digest(AFTER.as_bytes()),
            spans: vec![span],
        }
    }

    fn folder(name: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!("evermatter-records-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o700)).unwrap();
        path
    }

    fn names(path: &Path) -> Vec<String> {
        let mut names: Vec<_> =
            fs::read_dir(path).unwrap().map(|entry| entry.unwrap().file_name().into_string().unwrap()).collect();
        names.sort();
        names
    }

    /// Catches a write that loses text which its record does not hold, and a record that gives back another page.
    #[test]
    fn a_record_holds_all_that_its_write_replaced_and_gives_it_back() {
        let record = record();
        assert!(record.keeps(BEFORE, AFTER));
        assert_eq!(record.reverted(AFTER).as_deref(), Ok(BEFORE));
        let mut other = record.clone();
        let changed = AFTER.replace("Quay\n", "Oar\n");
        other.after_sha256 = hex_digest(changed.as_bytes());
        assert!(!other.keeps(BEFORE, &changed), "the body changed too");
        assert!(record.reverted(&changed).is_err(), "the page changed since");
        let mut moved = record.clone();
        moved.spans[0].after_at = 18;
        assert!(!moved.keeps(BEFORE, AFTER) && moved.reverted(AFTER).is_err());
        // Taken back, the field is gone, and the record of that says no place for it.
        let taken = Record {
            before_sha256: record.after_sha256.clone(),
            after_sha256: record.before_sha256.clone(),
            spans: vec![record.spans[0].inverted()],
            ..record
        };
        assert!(taken.keeps(AFTER, BEFORE) && taken.reverted(BEFORE).is_err());
    }

    #[test]
    fn a_record_is_pending_until_its_write_stands() {
        let path = folder("names");
        let pending = Folder::open(&path).unwrap().begin(&record(), 1_773_133_221_250_000_000).unwrap();
        assert_eq!(names(&path), [format!("{ID}.pending.json")]);
        let file = path.join(format!("{ID}.pending.json"));
        assert_eq!(fs::metadata(&file).unwrap().permissions().mode() & 0o777, 0o600);
        let text = fs::read_to_string(&file).unwrap();
        assert!(text.starts_with(&format!(r#"{{"schema_version": 1, "id": "{ID}", "page": "Quay.md", "reason": "So \u2014 \"it\"", "at": "2026-03-10T09:00:21.250000+00:00", "#)), "{text}");
        assert!(Folder::open(&path).unwrap().begin(&record(), 0).is_err(), "nothing is written over");
        assert_eq!(fs::read_to_string(&file).unwrap(), text);
        assert!(Folder::open(&path).unwrap().read(ID).is_err(), "a pending record is Python's to publish");
        pending.publish();
        assert_eq!(names(&path), [format!("{ID}.json")]);
        assert_eq!(Folder::open(&path).unwrap().read(ID), Ok(record()));
        let folder = Folder::open(&path).unwrap().begin(&record(), 0).unwrap().withdraw();
        assert_eq!(names(&path), [format!("{ID}.json")]);
        for id in ["", "../0123456789abcdef0123456789abcd", "0123456789ABCDEF0123456789ABCDEF", "0123"] {
            assert!(folder.read(id).is_err(), "{id}");
        }
        fs::remove_dir_all(&path).unwrap();
    }

    /// Catches a record that lands where a link leads, or that somebody else can read.
    #[test]
    fn a_link_and_an_open_folder_are_refused() {
        let (path, away) = (folder("links"), folder("away"));
        symlink(away.join("x"), path.join(format!("{ID}.pending.json"))).unwrap();
        assert!(Folder::open(&path).unwrap().begin(&record(), 0).is_err());
        fs::write(away.join("y"), "{}").unwrap();
        symlink(away.join("y"), path.join(format!("{ID}.json"))).unwrap();
        assert!(Folder::open(&path).unwrap().read(ID).is_err());
        assert_eq!(names(&away), ["y"]);
        symlink(&away, path.join("folder")).unwrap();
        assert!(Folder::open(&path.join("folder")).is_err());
        fs::set_permissions(&away, fs::Permissions::from_mode(0o750)).unwrap();
        assert!(Folder::open(&away).is_err());
        fs::remove_dir_all(&path).unwrap();
        fs::remove_dir_all(&away).unwrap();
    }
}
