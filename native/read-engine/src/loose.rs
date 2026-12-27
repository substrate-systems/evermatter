//! The Markdown files that the store does not own: a page outside the managed root, a file with a dot-named part,
//! and every file of a collection layer. Python's title lookup counts them beside the stored pages, and proves them
//! by a walk of the vault for each lookup (`semantic_contract._disk_page_census`). So does this one, but it reads a
//! folder again only after a change in it (`listing`), and a file only when its signature changed.
//!
//! The walk may list a file that Python leaves out, never the reverse: a file found here only stops the engine from
//! answering, so one file too many costs a refusal and one too few would name the wrong page.

use std::collections::HashMap;
use std::fs;
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use unicode_normalization::UnicodeNormalization;

use crate::fold;
use crate::held;
use crate::listing::{self, Read};
use crate::protocol::Reason;
use crate::read::{display_title, split_frontmatter};
use crate::skill;
use crate::yaml::{self, Mode};

/// Which names a walk of the vault meets as loose files.
pub struct Rule<'a> {
    pub root: &'a Path,
    /// The managed root's name below the vault root.
    pub managed: &'a str,
    /// The vault-relative roots of the collection layers.
    pub layers: &'a [String],
    /// Folder names that no scan enters.
    pub skipped: &'a [String],
    /// How the names of a part folder and a frame folder end. No scan enters any other dot-named folder.
    pub own: [&'a str; 2],
    /// The folders of captured text, by their names below the managed root or the vault root.
    pub append_only: &'a [String],
}

/// A page name as each lookup compares it.
#[derive(Debug, PartialEq, Eq)]
pub struct Wanted {
    pub title: String,
    /// The file stem a bare name may give, as spelled.
    pub stem: String,
}

/// The title of a file's bytes, as the lookup keys it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Title {
    Key(String),
    /// Bytes that are no UTF-8 text have no title.
    None,
    /// A title that this port cannot read.
    Unread,
}

type Signature = (i64, i64, i64, i64, u64, u64);

#[derive(Clone)]
struct Kept {
    signature: Signature,
    /// The file was unchanged for longer than a clock tick when it was read, so a later edit moves its signature.
    settled: bool,
    title: Title,
}

type Titles = HashMap<String, Kept>;

/// The titles read so far, of the one vault this process serves.
static KEPT: Mutex<Option<Arc<Titles>>> = Mutex::new(None);

/// A file edited twice within the file system's clock tick keeps its signature.
const TICK: Duration = Duration::from_secs(2);

/// Whether a folder of this name is dot-named and none of Evermatter's own, whose names end in one of `own`
/// (`vault.is_hidden_folder_name`). No scan enters one.
fn hidden(name: &str, own: [&str; 2]) -> bool {
    let kept = |rest: &str| own.iter().any(|end| rest.strip_suffix(end).is_some_and(|file| !file.is_empty()));
    name.strip_prefix('.').is_some_and(|rest| !kept(rest))
}

/// Whether the file at `path` lies below such a folder (`vault.in_hidden_folder`).
pub(crate) fn in_hidden(path: &str, own: [&str; 2], managed: &str) -> bool {
    let below = path.split_once('/').filter(|(head, _)| *head == managed).map_or(path, |(_, tail)| tail);
    below.rsplit('/').skip(1).any(|folder| hidden(folder, own))
}

impl Rule<'_> {
    /// Whether a folder is the root of a collection layer (`structured_collections._portable_path_key`), or may be one.
    fn layered(&self) -> impl Fn(&str) -> bool {
        let layers: Vec<_> = self.layers.iter().map(|layer| fold::label_key(layer)).collect();
        move |folder| {
            let folder = fold::label_key(folder);
            folder.is_none() || layers.contains(&folder)
        }
    }

    /// Whether no scan enters a folder with this name.
    fn closed(&self, name: &str) -> bool {
        hidden(name, self.own) || self.skipped.iter().any(|skipped| skipped == name)
    }

    /// Whether a file is certainly no captured text (`vault.in_append_only_tree` finds no tree).
    pub(crate) fn authored(&self, path: &str) -> bool {
        let mut names = path.split('/').map(fold::casefold);
        let mut head = names.next().flatten();
        if head == fold::casefold(self.managed) {
            head = names.next().flatten();
        }
        head.is_some() && !self.append_only.iter().any(|folder| fold::casefold(folder) == head)
    }
}

/// The loose files of a vault, as one walk found them.
pub struct Files {
    root: PathBuf,
    kept: Arc<Titles>,
}

impl Files {
    pub fn list(rule: &Rule, deadline: Instant) -> Result<Files, Reason> {
        let paths = listing::KEPT.walk(rule.root, deadline, |read| walk(rule, deadline, read))?;
        let before = KEPT.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).clone().unwrap_or_default();
        let mut found = Titles::new();
        let titled: Result<(), Reason> = paths.into_iter().try_for_each(|path| {
            if let Some(kept) = title_of(rule, &path, before.get(&path), deadline)? {
                found.insert(path, kept);
            }
            Ok(())
        });
        if titled.is_err() {
            // The next lookup goes on from what this one read before it had to stop.
            for (path, kept) in before.iter() {
                found.entry(path.clone()).or_insert_with(|| kept.clone());
            }
        }
        let kept = Arc::new(found);
        *KEPT.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = Some(kept.clone());
        titled.map(|()| Files { root: rule.root.to_owned(), kept })
    }

    pub fn paths(&self) -> impl Iterator<Item = &str> {
        self.kept.keys().map(String::as_str)
    }

    /// Each file whose title this port reads, by the key of that title.
    pub fn titles(&self) -> impl Iterator<Item = (&str, &str)> {
        self.kept.iter().filter_map(|(path, kept)| match &kept.title {
            Title::Key(key) => Some((key.as_str(), path.as_str())),
            Title::None | Title::Unread => None,
        })
    }

    /// Each file whose title this port cannot read.
    fn untitled(&self) -> impl Iterator<Item = &str> {
        self.kept.iter().filter(|(_, kept)| kept.title == Title::Unread).map(|(path, _)| path.as_str())
    }

    /// The text of a file while `live` holds, none for a file that is gone by now.
    fn text(&self, path: &str, live: &dyn Fn() -> bool) -> Result<Option<String>, Reason> {
        if !live() {
            return Err(Reason::Deadline);
        }
        let bytes = held::plain(&self.root.join(path)).ok().flatten();
        Ok(bytes.map(|bytes| String::from_utf8_lossy(&bytes).into_owned()))
    }

    /// Each file whose title this port cannot read, with its text.
    pub fn unread(&self, live: &dyn Fn() -> bool) -> Result<Vec<(&str, Option<String>)>, Reason> {
        self.untitled().map(|path| self.text(path, live).map(|text| (path, text))).collect()
    }

    /// Whether a file has the title that `key` keys, or may have it. The files that may are read one by one up to the
    /// first that does.
    pub fn titled(&self, key: &str, live: &dyn Fn() -> bool) -> Result<bool, Reason> {
        if self.titles().any(|(held, _)| held == key) {
            return Ok(true);
        }
        for path in self.untitled() {
            if self.text(path, live)?.is_none_or(|text| may_hold(key, path, &text)) {
                return Ok(true);
            }
        }
        Ok(false)
    }

    pub fn filed(&self, stem: &str) -> bool {
        self.paths().any(|path| stem_of(path) == stem)
    }
}

/// The link key of a Markdown path: the path without its extension (`vault.wikilink_keys`).
pub fn key_of(path: &str) -> &str {
    path.strip_suffix(".md").unwrap_or(path)
}

pub fn stem_of(path: &str) -> &str {
    key_of(path).rsplit('/').next().unwrap_or_default()
}

/// The path of each loose file. `read` gives the names in a folder.
pub fn walk(rule: &Rule, deadline: Instant, read: Read) -> Result<Vec<String>, Reason> {
    let layered = rule.layered();
    let mut found = Vec::new();
    // Each folder to list, and whether every Markdown file in it is loose.
    let mut folders = vec![(String::new(), true)];
    while let Some((folder, loose)) = folders.pop() {
        if Instant::now() >= deadline {
            return Err(Reason::Deadline);
        }
        let names = read(&folder)?;
        let path = |name: &str| if folder.is_empty() { name.to_owned() } else { format!("{folder}/{name}") };
        let outside = |name: &str| loose && !(folder.is_empty() && name == rule.managed);
        for name in names.folders.iter() {
            let wrapper = folder.is_empty() && name.as_ref() == rule.managed;
            if !wrapper && rule.closed(name) {
                continue;
            }
            let path = path(name);
            let loose = !wrapper && (loose || name.starts_with('.') || layered(&path));
            folders.push((path, loose));
        }
        found.extend(names.pages.iter().filter(|name| outside(name) || name.starts_with('.')).map(|name| path(name)));
    }
    Ok(found)
}

/// The file's title, read again only when its signature changed. None for a file that is gone.
fn title_of(rule: &Rule, path: &str, before: Option<&Kept>, deadline: Instant) -> Result<Option<Kept>, Reason> {
    let file = rule.root.join(path);
    let found = match fs::symlink_metadata(&file) {
        Ok(found) => found,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(_) => return Err(Reason::NameUnresolved),
    };
    let signature =
        (found.mtime(), found.mtime_nsec(), found.ctime(), found.ctime_nsec(), found.size(), found.ino());
    if let Some(kept) = before.filter(|kept| kept.settled && kept.signature == signature) {
        return Ok(Some(kept.clone()));
    }
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default();
    let settled = u64::try_from(found.ctime()).is_ok_and(|changed| Duration::from_secs(changed) + TICK < now);
    let Some(bytes) = held::plain(&file).map_err(|_| Reason::NameUnresolved)? else {
        return Ok(None);
    };
    let title = key_of_title(title_in(path, &bytes, rule.authored(path), &|| Instant::now() < deadline))?;
    Ok(Some(Kept { signature, settled, title }))
}

/// `vault.title_key_from_bytes`: the key of the title that a page's bytes give. The only refusal is the deadline: a
/// title that nobody finished reading is not one that this port cannot read.
pub fn title_of_bytes(path: &str, bytes: &[u8], live: &dyn Fn() -> bool) -> Result<Title, Reason> {
    key_of_title(display_of_bytes(path, bytes, live))
}

fn key_of_title(title: Result<Option<String>, Reason>) -> Result<Title, Reason> {
    match title {
        Ok(None) => Ok(Title::None),
        Ok(Some(title)) => Ok(fold::title_key(&title).map_or(Title::Unread, Title::Key)),
        Err(Reason::Deadline) => Err(Reason::Deadline),
        Err(_) => Ok(Title::Unread),
    }
}

/// `vault.display_title_from_bytes`: the title that a page's bytes give, none for bytes that are no UTF-8 text. It is
/// read while `live` holds.
pub fn display_of_bytes(path: &str, bytes: &[u8], live: &dyn Fn() -> bool) -> Result<Option<String>, Reason> {
    title_in(path, bytes, false, live)
}

/// `named` says that a skill file at this path takes its title from its name. Without it a skill file refuses.
fn title_in(path: &str, bytes: &[u8], named: bool, live: &dyn Fn() -> bool) -> Result<Option<String>, Reason> {
    let Ok(text) = std::str::from_utf8(bytes) else {
        return Ok(None);
    };
    let skill = skill::is_file(path);
    if skill && !named {
        return Err(Reason::PageUnported);
    }
    // `vault.markdown_lf`: a text read translates each line end.
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    if !text.trim_start_matches('\u{feff}').starts_with("---") {
        return display_title(path, None, None, &text).map(Some);
    }
    let (header, body) =
        split_frontmatter(text.strip_prefix('\u{feff}').unwrap_or(&text)).ok_or(Reason::PageUnported)?;
    let frontmatter = yaml::parse_while(header, Mode::Frontmatter, live)
        .map_err(|error| if error == yaml::STOPPED { Reason::Deadline } else { Reason::PageUnported })?;
    let name = if skill { skill::name(&frontmatter)? } else { None };
    display_title(path, name.as_deref(), Some(&frontmatter), body).map(Some)
}

/// The words that Python writes for a value that is no string, such as a time in a list.
pub(crate) const WRITTEN: [&str; 13] = [
    "true", "false", "none", "inf", "nan", "datetime", "date", "tzinfo", "timezone", "utc", "timedelta", "days", "seconds",
];

/// Whether a page whose title this port cannot read may have the title that `wanted` keys.
///
/// YAML keeps each run of letters of a string as written, unless an escape or a tag in the header writes it, or an
/// escaped line end joins it. So a title is ruled out when its longest run of letters is nowhere in the page or its
/// path. For a list or a mapping Python writes an escape too, for a character that it does not print.
pub fn may_hold(wanted: &str, path: &str, text: &str) -> bool {
    let header = split_frontmatter(text).map_or(text, |(header, _)| header);
    let escapes = ["\\x", "\\u", "\\U", "\\\n", "\\\r", "!!", "!<"];
    if wanted.contains('\\') || escapes.iter().any(|written| header.contains(written)) {
        return true;
    }
    let letters = wanted
        .split(|character: char| !character.is_ascii_lowercase())
        .filter(|run| run.len() > 2 && !WRITTEN.contains(run))
        .max_by_key(|run| run.len());
    let text = text.nfc().collect::<String>().to_lowercase();
    letters.is_none_or(|run| text.contains(run) || path.to_lowercase().contains(run))
}

#[cfg(test)]
mod tests {
    use super::*;

    const OWN: [&str; 2] = [".parts", ".frames"];

    #[test]
    fn a_loose_part_below_a_dot_named_managed_wrapper_is_found() {
        let rule = Rule {
            root: Path::new("/"),
            managed: ".brain",
            layers: &[],
            skipped: &[],
            own: OWN,
            append_only: &[],
        };
        let mut read = |folder: &str| {
            let (folders, pages): (&[&str], &[&str]) = match folder {
                "" => (&[".brain", ".backup"], &[]),
                ".brain" => (&[".scan.parts", ".backup"], &["stored.md"]),
                ".brain/.scan.parts" => (&[], &["part-02.md"]),
                other => panic!("walk entered {other}"),
            };
            Ok(Arc::new(crate::listing::Folder {
                folders: folders.iter().map(|name| Box::<str>::from(*name)).collect(),
                pages: pages.iter().map(|name| Box::<str>::from(*name)).collect(),
            }))
        };
        let paths = walk(&rule, Instant::now() + Duration::from_secs(5), &mut read).unwrap();
        assert_eq!(paths, [".brain/.scan.parts/part-02.md"]);
    }

    /// Catches a header that is read to its end after the deadline, and a title that is kept although nobody finished
    /// reading it.
    #[test]
    fn a_title_is_read_only_while_there_is_time() {
        let root = std::env::temp_dir().join(format!("evermatter-late-title-{}", std::process::id()));
        fs::create_dir_all(&root).unwrap();
        fs::write(root.join("quay.md"), "---\ntitle: Old quay\n---\n").unwrap();
        let rule = Rule { root: &root, managed: "Base", layers: &[], skipped: &[], own: OWN, append_only: &[] };
        let read = |deadline| title_of(&rule, "quay.md", None, deadline).map(|kept| kept.map(|kept| kept.title));
        let late = read(Instant::now()).err();
        let title = read(Instant::now() + Duration::from_secs(60)).unwrap();
        fs::remove_dir_all(&root).unwrap();
        assert_eq!(late, Some(Reason::Deadline));
        assert!(title == Some(Title::Key("old quay".into())));
    }

    /// Catches a walk through a folder of pictures, or the reading of pages whose title nobody can read, that goes on
    /// after the caller stopped waiting or after the answer is known.
    #[test]
    fn a_walk_ends_in_time_where_no_file_is_a_page() {
        let root = std::env::temp_dir().join(format!("evermatter-late-walk-{}", std::process::id()));
        fs::create_dir_all(root.join("Pictures")).unwrap();
        for at in 0..3 {
            fs::write(root.join(format!("Pictures/{at}.png")), "").unwrap();
        }
        let rule = Rule { root: &root, managed: "Base", layers: &[], skipped: &[], own: OWN, append_only: &[] };
        let later = Instant::now() + Duration::from_secs(60);
        assert_eq!(Files::list(&rule, Instant::now()).err(), Some(Reason::Deadline));
        assert_eq!(Files::list(&rule, later).unwrap().paths().count(), 0);

        for name in ["odd.md", "odder.md"] {
            fs::write(root.join(name), "---\ntitle: !odd >-\n  Harbour\n  log\n---\n").unwrap();
        }
        let files = Files::list(&rule, later).unwrap();
        assert_eq!(files.titled("harbour log", &|| false), Err(Reason::Deadline));
        let first = std::cell::Cell::new(true);
        assert_eq!(files.titled("harbour log", &|| first.replace(false)), Ok(true), "the first file decides");
        assert_eq!(files.titled("tide table", &|| true), Ok(false));
        fs::remove_dir_all(&root).unwrap();
    }

    /// Catches a lookup that keeps an old title after an edit, that misses a row file, a dot-named note, a part of an
    /// extraction or a frame of a dot-named video, or that counts the projected file of a stored page or a copy that a tool left in a folder of its own.
    #[test]
    fn a_loose_file_is_found_by_the_title_it_has_now() {
        let root = std::env::temp_dir().join(format!("evermatter-loose-{}", std::process::id()));
        let write = |path: &str, text: &str| {
            let file = root.join(path);
            fs::create_dir_all(file.parent().unwrap()).unwrap();
            fs::write(file, text).unwrap();
        };
        write("Outside/quay.md", "---\ntitle: Old quay\n---\n");
        write("Base/Records/Tides/r-1.md", "# High tide\n");
        write("Base/Notes/.draft.md", "# Draft\n");
        write("Base/Notes/stored.md", "# Stored\n");
        write(".git/x.md", "# Object\n");
        write("Base/Notes/.scan.pdf.parts/part-02.md", "# Scan part\n");
        write("Base/Notes/.talk.mp4.frames/one.jpg.md", "# Talk frame\n");
        write("Base/Skills/.tool-backups/tides/SKILL.md", "# Backup\n");
        write("Outside/.parts/odd.md", "# Odd\n");
        let (layers, skipped) = (["Base/Records".to_owned()], [".git".to_owned()]);
        let rule = Rule {
            root: &root,
            managed: "Base",
            layers: &layers,
            skipped: &skipped,
            own: OWN,
            append_only: &[],
        };
        let deadline = Instant::now() + Duration::from_secs(60);
        let ask = |name: &str| {
            let files = Files::list(&rule, deadline).unwrap();
            (files.titled(&name.to_lowercase(), &|| true).unwrap(), files.filed(name))
        };
        for title in ["Old quay", "High tide", "Draft", "Scan part", "Talk frame"] {
            assert_eq!(ask(title), (true, false), "{title}");
        }
        for other in ["Stored", "stored", "Object", "Backup", "Odd", "odd"] {
            assert_eq!(ask(other), (false, false), "{other}");
        }
        assert_eq!(ask("quay"), (false, true));
        write("Outside/quay.md", "---\ntitle: New quay\n---\n");
        assert_eq!((ask("Old quay").0, ask("New quay").0), (false, true));
        assert_eq!(Files::list(&rule, Instant::now()).err(), Some(Reason::Deadline));
        fs::remove_dir_all(&root).unwrap();
    }

    /// Catches a skill that a lookup finds by its heading or under a name with other spaces, and a source file that is
    /// taken for a skill.
    #[test]
    fn a_skill_is_titled_by_its_name() {
        let captured = ["Sources".to_owned()];
        let rule = Rule {
            root: Path::new("/"),
            managed: "Base",
            layers: &[],
            skipped: &[],
            own: OWN,
            append_only: &captured,
        };
        let title = |path: &str, header: &str| {
            let text = format!("---\n{header}\n---\n\n# Heading\n");
            title_in(path, text.as_bytes(), rule.authored(path), &|| true).map(|title| title.unwrap())
        };
        let kept = "Base/Guides/.kept/tides/SKILL.md";
        for (header, wanted) in [
            ("name: \" tide\\t logs \"\ndescription: d", "tide logs"),
            ("name: n\ndescription: d\ntitle: Tides", "Tides"),
            ("name: n\ndescription: d\ntitle: ' '", "n"),
            ("name: n\ndescription: ' '", "Heading"),
            ("name: 1\ndescription: d", "Heading"),
        ] {
            assert_eq!(title(kept, header).as_deref(), Ok(wanted), "{header}");
        }
        assert!(title(kept, "name: a [[b]]\ndescription: d").is_err(), "a link is no part of a name");
        for unsure in ["Base/Sources/.kept/SKILL.md", "base/SOURCES/SKILL.md", "Sources/SKILL.md", "\u{17f}ources/SKILL.md"] {
            assert!(title(unsure, "name: n\ndescription: d").is_err(), "{unsure}");
        }
    }

    /// Catches a captured file that is taken for a skill, and a row file that no name finds, in a vault whose folders are
    /// spelled with other letters on the disk than in its settings.
    #[test]
    fn a_folder_is_known_however_its_letters_are_written() {
        let (layers, captured) = (["Gro\u{df}e Ablage/\u{dc}bersicht".to_owned()], ["Sources".to_owned()]);
        let rule = Rule {
            root: Path::new("/"),
            managed: "Gro\u{df}e Ablage",
            layers: &layers,
            skipped: &[],
            own: OWN,
            append_only: &captured,
        };
        for (path, authored) in [
            ("GROSSE ABLAGE/Sources/SKILL.md", false),
            ("Gro\u{df}e Ablage/\u{17f}ources/SKILL.md", false),
            ("grosse ablage/Skills/tides/SKILL.md", true),
            ("\u{c4}mter/SKILL.md", true),
        ] {
            assert_eq!(rule.authored(path), authored, "{path}");
        }
        let is_layered = rule.layered();
        for (folder, layered) in [
            ("GROSSE Ablage/\u{fc}bersicht", true),
            ("Gro\u{df}e Ablage/U\u{308}bersicht", true),
            ("Gro\u{df}e Ablage/Notes", false),
        ] {
            assert_eq!(is_layered(folder), layered, "{folder}");
        }
    }

    /// Catches a title that Python reads from a page this port cannot read, and a stray page that would stop every
    /// lookup in the vault.
    #[test]
    fn a_page_with_an_unread_title_is_ruled_out_only_by_a_word_it_lacks() {
        let page = "---\ntitle: !odd >-\n  Harbour\n  log\n---\n";
        assert_eq!(title_of_bytes("a.md", page.as_bytes(), &|| true), Ok(Title::Unread));
        assert!(may_hold("harbour log", "a.md", page));
        assert!(!may_hold("tide table", "a.md", page));
        assert!(may_hold("tide table", "a.md", "---\ntitle: \"T\\x69de table\"\n---\n"), "an escape");
        assert!(may_hold("tide table", "a.md", "---\ntitle: \"Tide ta\\\n  ble\"\n---\n"), "an escaped line end");
        assert!(!may_hold("tide table", "a.md", "---\ntitle: !odd \"Log\\n\"\n---\nWrite \\x41.\n"), "none of them");
        assert!(may_hold("2026-01-02", "a.md", page), "no word to look for");
        assert!(may_hold("true", "a.md", "---\ntitle: yes\n---\n"), "a value that is no string");
        let day = "---\ntitle: [2024-01-01]\n---\n";
        assert!(may_hold("[datetime.date(2024, 1, 1)]", "a.md", day), "a day in a list");
        assert!(may_hold("['tide\\ttable']", "a.md", "---\ntitle: [\"Tide\tTable\"]\n---\n"), "a tab in a list");
    }

    /// Catches one file of the vault that stops the engine at every title lookup.
    #[test]
    fn a_file_that_nests_too_deep_has_an_unread_title() {
        for nested in ["[".repeat(10_000), format!("{}1{}", "{a: ".repeat(10_000), "}".repeat(10_000))] {
            let page = format!("---\ntitle: Deep one\na: {nested}\n---\n");
            assert_eq!(title_of_bytes("a.md", page.as_bytes(), &|| true), Ok(Title::Unread));
            assert!(may_hold("deep one", "a.md", &page));
        }
    }
}
