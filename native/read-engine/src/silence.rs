//! The Sources that no reply names or quotes, because a successor speaks for them (`source_corrections.silence`).
//!
//! A receipt in the vault's corrections folder is named after the identity of the Source that it replaced, and that name
//! alone decides: a receipt that nobody can read still silences its Source. Page reads, searches and recalls all ask
//! here. It is no admission check. It asks which page speaks, whoever reads, and the indexes keep and count the silent
//! pages, so a lane that is cut to a size reads past them (`Silence::refill`).
//!
//! A row below a folder that no scan enters is silent too (`vault.in_hidden_folder`): an earlier release took such a copy
//! for a page, and its row stands until the next sweep of the vault drops it.

use std::collections::{BTreeSet, HashSet};
use std::fs;
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime};

use crate::fold;
use crate::loose;
use crate::protocol::Reason;
use crate::read::{self, Identity, Reader, Sources};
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
    let held = names.iter().filter_map(|name| identity(name.to_str()?.strip_suffix(".json")?).transpose());
    let held = Arc::new(held.collect::<Result<BTreeSet<_>, _>>()?);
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

/// `memory_refs.normalize_id` for the name of a receipt: the identity that it spells, or none where Python finds none.
/// `uuid.UUID` reads its 32 characters as a number, so it takes a sign, a prefix, underscores and the digits of other
/// scripts too. No code writes such a name, but a copy made by hand can have one, and the Source that it silences must
/// not speak: the call goes to Python.
fn identity(name: &str) -> Result<Option<String>, Reason> {
    let name = read::py_strip(name).replace("urn:", "").replace("uuid:", "");
    let digits = name.trim_matches(['{', '}']).replace('-', "").to_ascii_lowercase();
    if digits.chars().count() != 32 {
        return Ok(None);
    }
    if !digits.bytes().all(|digit| digit.is_ascii_hexdigit()) {
        let number = |c: char| c.is_ascii_hexdigit() || c.is_numeric() || "_+x".contains(c) || fold::is_space(c);
        return if digits.chars().all(number) { Err(Reason::Replaced) } else { Ok(None) };
    }
    let part = |from: usize, to: usize| &digits[from..to];
    Ok(Some([part(0, 8), part(8, 12), part(12, 16), part(16, 20), part(20, 32)].join("-")))
}

/// `raw_protection.marked` for one name, which can hold quoted characters (`%5F`). No letter outside ASCII folds to one
/// of `prefix`.
fn marked(name: &str, prefix: &str) -> bool {
    let (bytes, prefix) = (name.as_bytes(), prefix.as_bytes());
    let digit = |at: usize| (*bytes.get(at)? as char).to_digit(16);
    let (mut plain, mut at) = (Vec::with_capacity(bytes.len()), 0);
    while let Some(&byte) = bytes.get(at) {
        match (byte, digit(at + 1), digit(at + 2)) {
            (b'%', Some(high), Some(low)) => {
                plain.push((high * 16 + low) as u8);
                at += 3;
            }
            _ => {
                plain.push(byte);
                at += 1;
            }
        }
    }
    let mut parts = plain.split(|byte| matches!(byte, b'/' | b'\\'));
    parts.any(|part| part.get(..prefix.len()).is_some_and(|start| start.eq_ignore_ascii_case(prefix)))
}

/// The silent pages of the vault that one request reads.
#[derive(Debug, Default, Clone, PartialEq)]
pub struct Silence {
    identities: Identities,
    pages: BTreeSet<String>,
    /// The folders beside those pages that hold further parts and frames of the same original.
    folders: HashSet<String>,
    /// How the names of a part folder and a frame folder end. A page below any other dot-named folder is silent.
    own: [String; 2],
    managed: String,
}

impl Silence {
    pub fn read(reader: &Reader) -> Result<Silence, Reason> {
        let state = reader.state;
        let identities = identities(&state.sources.corrections, &state.vault.managed)?;
        let pages = if identities.is_empty() { BTreeSet::new() } else { reader.holding(&identities)? };
        Ok(Silence::of(pages, identities, &state.sources, state.vault.managed_prefix.trim_end_matches('/')))
    }

    /// `source_corrections._folders_of`.
    fn of(pages: BTreeSet<String>, identities: Identities, sources: &Sources, managed: &str) -> Silence {
        let mut folders = HashSet::new();
        for page in &pages {
            let (above, name) = page.split_at(page.rfind('/').map_or(0, |at| at + 1));
            // `extraction_parts.folder_for`: a folder with a dot before its name, but not for a page that raw protection
            // marks. A folder without the dot is a person's own.
            let stem = name.strip_suffix(".md").unwrap_or(name);
            let dot = if marked(stem, &sources.protected_prefix) { "" } else { "." };
            folders.insert(format!("{above}{dot}{stem}{}", sources.parts));
            // `scene_frames.frames_dir_for` of the page without its ending, in whatever letters that is written.
            let bare = name.rfind('.').filter(|&at| at > 0 && at + 1 < name.len()).map_or(name, |at| &name[..at]);
            folders.insert(format!("{above}{bare}{}", sources.frames));
        }
        let own = [sources.parts.clone(), sources.frames.clone()];
        Silence { identities, pages, folders, own, managed: managed.to_owned() }
    }

    /// Whether the page at `path` is a replaced Source, or a part or a frame of one, or lies below a hidden folder.
    pub fn covers(&self, path: &str) -> bool {
        self.pages.contains(path)
            || path.rsplit_once('/').is_some_and(|(folder, _)| self.folders.contains(folder))
            || loose::in_hidden(path, self.own.each_ref().map(String::as_str), &self.managed)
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

    const OLD: &str = "aaaaaaaa-0000-4000-8000-000000000001";

    fn sources() -> Sources {
        serde_json::from_value(serde_json::json!({
            "corrections": "/none", "parts": ".parts", "frames": ".frames", "protected_prefix": "__raw__",
            "extracted": "## Extracted text", "window": 5, "passage": 3, "ends": [], "withheld": "", "ocr_text": "",
            "video_hosts": [],
            "readings": {"open": "", "close": "", "note": ""},
        }))
        .unwrap()
    }

    fn silent(page: &str) -> Silence {
        Silence::of([page.to_owned()].into(), Arc::new([OLD.to_owned()].into()), &sources(), "")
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

    /// A receipt that a person copied under another name still takes the old words back, and a stray file beside the
    /// receipts must not stop each search.
    #[test]
    fn a_receipt_whose_name_only_python_reads_leaves_the_call_to_python() {
        let bare = OLD.replace('-', "");
        for name in [OLD.to_uppercase(), format!("{{{OLD}}}"), format!("urn:uuid:{bare}"), format!("\u{1c}{OLD} ")] {
            assert_eq!(identity(&name), Ok(Some(OLD.to_owned())), "{name:?}");
        }
        for start in ["1234_678", "+2345678", "0x345678", "0X345678", "\u{661}\u{662}345678"] {
            assert_eq!(identity(&format!("{start}-1234-4123-8123-123456789012")), Err(Reason::Replaced), "{start}");
        }
        for name in ["", "notes", &bare[1..], "notes about the old tide tables."] {
            assert_eq!(identity(name), Ok(None), "{name}");
        }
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

    /// A person's own folder can be named like the folder of a silent page, and its pages must be found. A page with a
    /// capital ending has frames too, and those hold words that were taken back.
    #[test]
    fn only_the_folders_that_python_names_after_a_silent_page_are_silent() {
        for (page, folder, is_silent) in [
            ("a/plan.md", "a/.plan.parts", true),
            ("a/plan.md", "a/plan.parts", false),
            ("a/plan.md", "a/.plan.frames", false),
            ("a/day.MD", "a/day.frames", true),
            ("a/day.MD", "a/day.MD.frames", false),
            ("a/day.MD", "a/.day.MD.parts", true),
            ("a/__RAW__plan.md", "a/__RAW__plan.parts", true),
            ("a/__RAW__plan.md", "a/.__RAW__plan.parts", false),
            ("a/%5f_raw__plan.md", "a/%5f_raw__plan.parts", true),
            ("a/x%2F__raw__plan.md", "a/x%2F__raw__plan.parts", true),
            ("a/100% plan.md", "a/.100% plan.parts", true),
        ] {
            assert_eq!(silent(page).covers(&format!("{folder}/one.md")), is_silent, "{page}: {folder}");
        }
    }

    /// An earlier release took the copy that a tool keeps in a folder of its own for a page. Its row stands until a sweep,
    /// and must neither answer nor take the place of the real page. The folders of an extraction's parts
    /// and of a dot-named video's frames are dot-named as well.
    #[test]
    fn an_old_row_below_a_hidden_folder_is_silent_and_a_part_page_speaks() {
        let old = ["Base/Skills/.tool-backups/tides/SKILL.md", "Base/Notes/.parts/odd.md", ".tool-backups/tides.md"];
        let pages = [
            "Base/Skills/tides/SKILL.md",
            "Base/Sources/.scan.pdf.parts/part-02.md",
            "Base/Notes/.talk.mp4.frames/one.jpg.md",
            "Base/Notes/.draft.md",
        ];
        for silence in [silent("a/talk.md"), Silence::of(BTreeSet::new(), Identities::default(), &sources(), "Base")] {
            assert!(old.iter().all(|path| silence.covers(path)));
            assert!(!pages.iter().any(|path| silence.covers(path)));
            let ranked =
                |depth: usize| Ok(old.iter().chain(&pages).take(depth).map(|path| (*path).to_owned()).collect());
            assert_eq!(silence.refill(1, ranked), Ok(vec![pages[0].to_owned()]));
        }
    }

    #[test]
    fn the_managed_wrapper_is_not_a_hidden_folder() {
        let silence = Silence::of(BTreeSet::new(), Identities::default(), &sources(), ".brain");
        assert!(!silence.covers(".brain/Notes/Plan.md"));
        assert!(silence.covers(".brain/Notes/.brain/Copy.md"));
        assert!(silence.covers(".backup/Notes/Copy.md"));
    }

    /// The successor names the old identity in its own front matter, and it is the page that must answer.
    #[test]
    fn a_page_is_silent_by_its_own_identity_and_not_by_one_that_it_names() {
        let keys = ["exomem_id", "evermatter_id"].map(str::to_owned);
        let silence = silent("moved.md");
        assert_eq!(silence.admit(&format!("evermatter_id: {OLD}"), &keys), Err(Reason::Replaced));
        let successor = format!("exomem_id: bbbbbbbb-0000-4000-8000-000000000002\nsupersedes: evermatter://memory/{OLD}");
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
