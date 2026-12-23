//! The Sources that no reply names or quotes, because a successor speaks for them (`source_corrections.silence`).
//!
//! A receipt in the vault's corrections folder is named after the identity of the Source that it replaced, and that name
//! alone decides: a receipt that nobody can read still silences its Source. Page reads, searches and recalls all ask
//! here. It is no admission check. It asks which page speaks, whoever reads, and the indexes keep and count the silent
//! pages, so a lane that is cut to a size reads past them (`Silence::refill`).

use std::collections::{BTreeSet, HashSet};
use std::fs;
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime};

use crate::protocol::Reason;
use crate::read::{self, Identity, Reader};
use crate::yaml::{self, Mode};

/// A folder that changed this short a time ago can change again without a new time stamp, so its listing is not kept.
const SETTLED: Duration = Duration::from_secs(2);

type Identities = Arc<BTreeSet<String>>;

/// The identities of the replaced Sources. `managed` is the vault's folder: one that is not there, such as a lost mount,
/// hides each receipt, so it refuses, as a folder of receipts that cannot be listed does.
pub fn identities(receipts: &str, managed: &str) -> Result<Identities, Reason> {
    type Stamp = (u64, i64, i64, i64, i64);
    static KNOWN: Mutex<Option<(String, Stamp, Identities)>> = Mutex::new(None);
    let known = || KNOWN.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let folder = match fs::metadata(receipts) {
        Ok(folder) => folder,
        Err(error) if error.kind() == io::ErrorKind::NotFound && Path::new(managed).is_dir() => {
            return Ok(Identities::default());
        }
        Err(_) => return Err(Reason::Replaced),
    };
    let stamp = (folder.ino(), folder.mtime(), folder.mtime_nsec(), folder.ctime(), folder.ctime_nsec());
    if let Some((path, at, held)) = known().as_ref() {
        if path == receipts && *at == stamp {
            return Ok(held.clone());
        }
    }
    let names = fs::read_dir(receipts).and_then(|entries| entries.map(|entry| Ok(entry?.file_name())).collect());
    let names: Vec<_> = names.map_err(|_: io::Error| Reason::Replaced)?;
    let held = names.iter().filter_map(|name| identity(name.to_str()?.strip_suffix(".json")?)).collect();
    let held = Arc::new(held);
    let since = |seconds: i64, more: i64| {
        let at = Duration::new(seconds.try_into().ok()?, more.try_into().ok()?);
        SystemTime::now().duration_since(SystemTime::UNIX_EPOCH + at).ok()
    };
    let changed = [since(stamp.1, stamp.2), since(stamp.3, stamp.4)];
    if changed.iter().all(|age| age.is_some_and(|age| age > SETTLED)) {
        *known() = Some((receipts.to_owned(), stamp, Arc::clone(&held)));
    }
    Ok(held)
}

/// `memory_refs.normalize_id`: the identity that a text spells, in any spelling of a UUID.
fn identity(text: &str) -> Option<String> {
    let text = text.trim().replace("urn:", "").replace("uuid:", "");
    let digits = text.trim_matches(['{', '}']).replace('-', "").to_ascii_lowercase();
    if digits.len() != 32 || !digits.bytes().all(|digit| digit.is_ascii_hexdigit()) {
        return None;
    }
    let part = |from: usize, to: usize| &digits[from..to];
    Some([part(0, 8), part(8, 12), part(12, 16), part(16, 20), part(20, 32)].join("-"))
}

/// The replaced Sources of the vault that one request reads.
#[derive(Debug, Default, Clone, PartialEq)]
pub struct Silence {
    identities: Identities,
    pages: BTreeSet<String>,
    /// The folders beside those pages that hold further parts and frames of the same original.
    folders: HashSet<String>,
}

impl Silence {
    pub fn read(reader: &Reader) -> Result<Silence, Reason> {
        let state = reader.state;
        let identities = identities(&state.sources.corrections, &state.vault.managed)?;
        if identities.is_empty() {
            return Ok(Silence::default());
        }
        Ok(Silence::of(reader.holding(&identities)?, identities, &state.sources.beside))
    }

    fn of(pages: BTreeSet<String>, identities: Identities, beside: &[String]) -> Silence {
        let mut folders = HashSet::new();
        for page in &pages {
            let (above, name) = page.split_at(page.rfind('/').map_or(0, |at| at + 1));
            let stem = name.strip_suffix(".md").unwrap_or(name);
            // Parts lie in a folder with a dot before its name, and those of a page that raw protection marks without.
            for suffix in beside {
                folders.extend(["", "."].map(|dot| format!("{above}{dot}{stem}{suffix}")));
            }
        }
        Silence { identities, pages, folders }
    }

    /// Whether the page at `path` is a replaced Source, or a part or a frame of one.
    pub fn covers(&self, path: &str) -> bool {
        self.pages.contains(path) || path.rsplit_once('/').is_some_and(|(folder, _)| self.folders.contains(folder))
    }

    /// Refuses a page whose own front matter holds a replaced identity. The rows that name a page by its identity can
    /// lag behind its bytes.
    pub fn admit(&self, front: &str, keys: &[String]) -> Result<(), Reason> {
        // The successor names the old identity too, so a mention alone proves nothing.
        if !self.identities.iter().any(|id| front.contains(id.as_str())) {
            return Ok(());
        }
        let front = yaml::parse(front, Mode::Frontmatter).map_err(|_| Reason::PageUnported)?;
        match read::identity(&front, keys)? {
            Identity::Valid(id) if self.identities.contains(&id) => Err(Reason::Replaced),
            _ => Ok(()),
        }
    }

    /// The first `size` pages of a ranking that speak. `ranked` reads its first rows to a depth, and is asked again only
    /// when a silent page took a place.
    pub fn refill(
        &self,
        size: usize,
        ranked: impl Fn(usize) -> Result<Vec<String>, Reason>,
    ) -> Result<Vec<String>, Reason> {
        let mut depth = size.max(1);
        loop {
            let mut rows = ranked(depth)?;
            let whole = rows.len() < depth;
            rows.retain(|path| !self.covers(path));
            if whole || rows.len() >= size {
                rows.truncate(size);
                return Ok(rows);
            }
            depth *= 2;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const OLD: &str = "181aed12-961a-4507-a291-5121428bc89e";

    fn silent(page: &str) -> Silence {
        let beside = [".parts", ".frames"].map(str::to_owned);
        Silence::of([page.to_owned()].into(), Arc::new([OLD.to_owned()].into()), &beside)
    }

    /// A person takes words back, and the receipt says so. One that is damaged, spelled in another way or hidden by a
    /// lost mount must not let the old page speak, and one that was written in the same tick as the last look must not
    /// be missed.
    #[test]
    fn each_receipt_silences_from_the_moment_it_is_there() {
        let root = std::env::temp_dir().join(format!("evermatter-receipts-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let receipts = root.join("corrections");
        let listed = || identities(receipts.to_str().unwrap(), root.to_str().unwrap());
        assert_eq!(listed(), Err(Reason::Replaced), "no vault folder");
        fs::create_dir(&root).unwrap();
        assert_eq!(listed(), Ok(Identities::default()), "a vault without receipts");
        fs::write(&receipts, "").unwrap();
        assert_eq!(listed(), Err(Reason::Replaced), "receipts that cannot be listed");
        fs::remove_file(&receipts).unwrap();
        fs::create_dir(&receipts).unwrap();
        for name in [format!("{}.json", OLD.to_uppercase()), "notes.json".to_owned(), format!("{OLD}.tmp")] {
            fs::write(receipts.join(name), "not a receipt").unwrap();
        }
        assert_eq!(listed(), Ok(Arc::new([OLD.to_owned()].into())));
        for number in 0..300 {
            let id = format!("00000000-0000-4000-8000-{number:012}");
            fs::write(receipts.join(format!("{id}.json")), "").unwrap();
            assert!(listed().unwrap().contains(&id), "receipt {number}");
        }
        fs::remove_dir_all(&root).unwrap();
    }

    /// A long recording or a scan is kept as several pages, and each of them holds words that were taken back.
    #[test]
    fn the_parts_and_the_frames_of_a_silent_page_are_silent() {
        let silence = silent("a/talk.mp4.md");
        for path in ["a/talk.mp4.md", "a/.talk.mp4.parts/part-02.md", "a/talk.mp4.frames/0001.jpg.md"] {
            assert!(silence.covers(path), "{path}");
        }
        for path in ["a/talk.md", "b/.talk.mp4.parts/part-02.md", "a/talk.mp4.frames.md", "a/.talk.parts/part-02.md"] {
            assert!(!silence.covers(path), "{path}");
        }
        assert!(silent("talk.md").covers(".talk.parts/part-02.md"));
    }

    /// The successor names the old identity in its own front matter, and it is the page that must answer.
    #[test]
    fn a_page_is_silent_by_its_own_identity_and_not_by_one_that_it_names() {
        let keys = ["exomem_id", "evermatter_id"].map(str::to_owned);
        let silence = silent("moved.md");
        assert_eq!(silence.admit(&format!("evermatter_id: {OLD}"), &keys), Err(Reason::Replaced));
        let successor = format!("exomem_id: 281aed12-961a-4507-a291-5121428bc89e\nsupersedes: evermatter://memory/{OLD}");
        assert_eq!(silence.admit(&successor, &keys), Ok(()));
    }

    /// A lane cut before the silent pages leave it loses the successor, which ranks behind the page that it replaces.
    #[test]
    fn a_bounded_lane_is_filled_past_a_silent_page() {
        let reads = std::cell::Cell::new(0);
        let ranked = |depth: usize| {
            reads.set(reads.get() + 1);
            Ok(["old.md", "new.md", "other.md"].iter().take(depth).map(|path| (*path).to_owned()).collect())
        };
        assert_eq!(silent("old.md").refill(1, ranked), Ok(vec!["new.md".to_owned()]));
        assert_eq!(silent("old.md").refill(9, ranked).unwrap().len(), 2);
        reads.set(0);
        assert_eq!(silent("other.md").refill(2, ranked).unwrap(), ["old.md", "new.md"]);
        assert_eq!(reads.get(), 1, "a silent page that took no place costs no second read");
    }
}
