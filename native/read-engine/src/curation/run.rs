//! The files of one run (`curation.CurationStore`). They are files on disk in each mode of the vault, and only in the
//! form that Python writes: canonical JSON. A file in another form goes back, and so does one that is no plain file.

use std::cell::RefCell;
use std::collections::BTreeMap;
use std::io::{self, ErrorKind, Read};
use std::os::unix::fs::MetadataExt;

use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;

/// The entries of a folder, each with whether it is a folder.
type Listing = Vec<(String, bool)>;

pub struct Files<'a> {
    root: &'a Root,
    folder: String,
    most_bytes: u64,
    /// What was read, and what was not there.
    read: RefCell<BTreeMap<String, Option<Vec<u8>>>>,
    listed: RefCell<BTreeMap<String, Option<Listing>>>,
}

/// `cur-<day>-<the first twelve digits of the plan's identity>`.
pub fn is_run_id(id: &str) -> bool {
    let digits = |text: &str, count: usize, hex: bool| {
        text.len() == count && text.bytes().all(|byte| byte.is_ascii_digit() || (hex && matches!(byte, b'a'..=b'f')))
    };
    id.strip_prefix("cur-").and_then(|rest| rest.split_once('-')).is_some_and(|(day, plan)| digits(day, 8, false) && digits(plan, 12, true))
}

/// None for what is not there. A link or a mount on the way is no way that Python takes either.
fn found<T>(opened: io::Result<T>) -> Result<Option<T>, Reason> {
    match opened {
        Ok(opened) => Ok(Some(opened)),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(_) => Err(Reason::VaultLayout),
    }
}

impl<'a> Files<'a> {
    pub fn new(root: &'a Root, runs: &str, id: &str, most_bytes: u64) -> Files<'a> {
        Files { root, folder: format!("{runs}/{id}"), most_bytes, read: RefCell::default(), listed: RefCell::default() }
    }

    fn bytes(&self, name: &str) -> Result<Option<Vec<u8>>, Reason> {
        let path = format!("{}/{name}", self.folder);
        let Some(file) = found(self.root.file(&path, libc::O_NONBLOCK))? else { return Ok(None) };
        let held = file.metadata().map_err(|_| Reason::VaultLayout)?;
        if !held.is_file() || held.nlink() != 1 {
            return Err(Reason::VaultLayout);
        }
        let mut bytes = Vec::new();
        file.take(self.most_bytes + 1).read_to_end(&mut bytes).map_err(|_| Reason::PageUnported)?;
        if bytes.len() as u64 > self.most_bytes { Err(Reason::PageUnported) } else { Ok(Some(bytes)) }
    }

    fn entries(&self, name: &str) -> Result<Option<Listing>, Reason> {
        let Some(entries) = found(self.root.list(&format!("{}/{name}", self.folder)))? else { return Ok(None) };
        let mut listing = Vec::new();
        for entry in entries {
            let entry = entry.map_err(|_| Reason::VaultLayout)?;
            let name = entry.file_name().into_string().map_err(|_| Reason::VaultLayout)?;
            listing.push((name, entry.file_type().map_err(|_| Reason::VaultLayout)?.is_dir()));
        }
        listing.sort();
        Ok(Some(listing))
    }

    /// The value of the file `name`, or none where there is no such file.
    pub fn json(&self, name: &str) -> Result<Option<J>, Reason> {
        let bytes = self.bytes(name)?;
        self.read.borrow_mut().insert(name.to_owned(), bytes.clone());
        let Some(bytes) = bytes else { return Ok(None) };
        let text = std::str::from_utf8(&bytes).map_err(|_| Reason::PageUnported)?;
        J::from_canonical(text).map(Some).ok_or(Reason::PageUnported)
    }

    /// The entries of the folder `name` by name. A folder that is not there has none.
    pub fn list(&self, name: &str) -> Result<Listing, Reason> {
        let listing = self.entries(name)?;
        self.listed.borrow_mut().insert(name.to_owned(), listing.clone());
        Ok(listing.unwrap_or_default())
    }

    /// Every file and folder that was read is still as it was. A run that goes on beside the read goes back.
    pub fn unchanged(&self) -> Result<(), Reason> {
        for (name, bytes) in self.read.borrow().iter() {
            if self.bytes(name)? != *bytes {
                return Err(Reason::PageUnported);
            }
        }
        for (name, listing) in self.listed.borrow().iter() {
            if self.entries(name)? != *listing {
                return Err(Reason::PageUnported);
            }
        }
        Ok(())
    }
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use std::fs;

    use super::*;

    #[test]
    fn a_run_is_named_by_a_day_and_twelve_digits() {
        assert!(is_run_id("cur-20260102-0123456789ab"));
        for id in ["", "cur-", "cur-20260102-0123456789AB", "cur-2026010-0123456789ab", "cur-20260102-0123456789ab\n",
                   "cur-20260102-0123456789abc", "../cur-20260102-0123456789ab", "cur-2026010a-0123456789ab"] {
            assert!(!is_run_id(id), "{id}");
        }
    }

    /// Catches an answer from files of two moments of a run.
    #[test]
    fn a_file_that_changed_comes_or_goes_is_seen() {
        let folder = std::env::temp_dir().join(format!("evermatter-run-{}", std::process::id()));
        fs::create_dir_all(folder.join("runs/one/receipts/000-a")).unwrap();
        fs::write(folder.join("runs/one/plan.json"), "{\"a\":1}").unwrap();
        let root = Root::open(&folder).unwrap();
        let files = || {
            let files = Files::new(&root, "runs", "one", 100);
            assert!(files.json("plan.json").unwrap().is_some());
            assert!(files.json("state.json").unwrap().is_none());
            assert_eq!(files.list("receipts").unwrap(), [("000-a".to_owned(), true)]);
            assert_eq!(files.list("compensation").unwrap(), []);
            assert_eq!(files.unchanged(), Ok(()));
            files
        };
        for (path, text) in [("plan.json", "{\"a\":2}"), ("state.json", "{}"), ("receipts/0", ""), ("compensation/0", "")] {
            let held = files();
            let path = folder.join("runs/one").join(path);
            let before = fs::read(&path).ok();
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, text).unwrap();
            assert_eq!(held.unchanged(), Err(Reason::PageUnported), "{path:?}");
            match before {
                Some(before) => fs::write(&path, before).unwrap(),
                None => fs::remove_file(&path).unwrap(),
            }
            let _ = fs::remove_dir(folder.join("runs/one/compensation"));
        }
        fs::write(folder.join("runs/one/state.json"), "{\"a\": 1}").unwrap();
        assert_eq!(Files::new(&root, "runs", "one", 100).json("state.json"), Err(Reason::PageUnported), "another spelling");
        assert_eq!(Files::new(&root, "runs", "one", 5).json("plan.json"), Err(Reason::PageUnported), "too large");
        fs::hard_link(folder.join("runs/one/plan.json"), folder.join("second.json")).unwrap();
        assert_eq!(Files::new(&root, "runs", "one", 100).json("plan.json"), Err(Reason::VaultLayout), "a second name");
        fs::remove_dir_all(&folder).unwrap();
    }
}
