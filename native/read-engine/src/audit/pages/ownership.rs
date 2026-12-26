//! `audit._check_ownership_review`: a page that was asked whether it belongs in its project and folder, while the
//! question holds. The ledger of the asked pages stands outside the vault.

use std::cell::RefCell;
use std::collections::{BTreeSet, HashMap};
use std::fs::{File, OpenOptions};
use std::io::{self, Read};
use std::os::unix::fs::OpenOptionsExt;

use serde::de::IgnoredAny;
use serde::Deserialize;

use crate::calendar::{self, Day};
use crate::dataset::rows;
use crate::json::J;
use crate::protocol::Reason;
use crate::sha256;

use super::super::corpus::{Corpus, Page};
use super::super::finding::Finding;
use super::super::links::receipts::page_id;
use super::super::{dump, fields};
use super::{now, stamp, Stamp};

pub const CATEGORY: &str = "ownership_review";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The ledger (`ownership_rotation.asked_path`).
    file: String,
    /// What the worker holds of it. None for a worker that found no ledger.
    held: Option<Held>,
    question: String,
    /// The ledger as this call read it, which it has to be at the end of the call too. The frame states none.
    #[serde(skip)]
    seen: RefCell<Option<Option<Stamp>>>,
}

/// The longest line that is read here: as many digits as Python takes for a number.
const MOST_BYTES: usize = 4300;

/// A worker reads each line of the ledger once and keeps what it said.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Held {
    inode: u64,
    /// How many bytes it has read, up to the end of a line.
    offset: usize,
    /// The hash of what they say, in their order.
    sha256: String,
}

/// The pages that were asked, each with its first day.
#[derive(Default)]
struct Asked {
    days: HashMap<String, Day>,
    /// The same in the order of the lines, as the worker hashes it.
    told: String,
}

pub fn check(corpus: &Corpus, rules: &super::Rules, own: &Rules) -> Result<Vec<Finding>, Reason> {
    let asked = own.asked()?;
    let mut found = Vec::new();
    if asked.is_empty() {
        return Ok(found);
    }
    for page in corpus.pages()? {
        corpus.live()?;
        let id = page_id(&page.front, &corpus.reader.state.names.identity_keys)?;
        let Some(day) = asked.get(id.as_ref().unwrap_or(&page.path)) else { continue };
        let mut projects = BTreeSet::new();
        fields::projects::names(page.front.get("project"), &mut projects)?;
        fields::projects::names(page.front.get("projects"), &mut projects)?;
        let Some(project) = projects.pop_first().filter(|_| projects.is_empty()) else { continue };
        if !rules.asks(corpus, page)? {
            continue;
        }
        // Whether recall takes a file that the store does not hold is Python's to say.
        if page.revision == 0 {
            return Err(Reason::PageUnported);
        }
        found.push(finding(page, own, &project, *day));
    }
    Ok(found)
}

fn finding(page: &Page, own: &Rules, project: &str, asked: Day) -> Finding {
    let folder = page.path.rsplit_once('/').map_or("", |(folder, _)| folder);
    Finding {
        category: CATEGORY,
        severity: "info",
        path: page.path.clone(),
        detail: own.question.clone(),
        meta: Some(J::obj([
            ("signal_version", J::Str(dump::short(&[project, folder, &page.title].join("\0")))),
            ("review_partition", J::str(CATEGORY)),
            ("project", J::str(project)),
            ("home_folder", J::str(folder)),
            ("due_since", J::Str(asked.iso())),
        ])),
        ..Finding::default()
    }
}

impl Rules {
    /// The ledger is still the one that this call read.
    pub fn inert(&self) -> Result<(), Reason> {
        match *self.seen.borrow() {
            Some(seen) if seen != now(&self.file)? => Err(Reason::PageUnported),
            _ => Ok(()),
        }
    }

    /// `ownership_rotation.asked`.
    fn asked(&self) -> Result<HashMap<String, Day>, Reason> {
        let Some((bytes, seen)) = read(&self.file)? else {
            *self.seen.borrow_mut() = Some(None);
            return Ok(HashMap::new());
        };
        *self.seen.borrow_mut() = Some(Some(seen));
        let mut asked = Asked::default();
        let whole = bytes.iter().rposition(|byte| *byte == b'\n').map_or(0, |at| at + 1);
        let mut start = 0;
        // A worker that has read this file reads only what was added, so what it holds has to be what the file says.
        if let Some(held) = self.held.as_ref().filter(|held| held.inode == seen.1 && held.offset <= bytes.len()) {
            start = held.offset;
            asked.add(&bytes[..start])?;
            if sha256::hex_digest(asked.told.as_bytes()) != held.sha256 {
                return Err(Reason::PageUnported);
            }
        }
        asked.add(bytes.get(start..whole).unwrap_or_default())?;
        Ok(asked.days)
    }
}

/// The bytes of a plain file. A link hands the call back.
fn read(path: &str) -> Result<Option<(Vec<u8>, Stamp)>, Reason> {
    let mut file: File = match OpenOptions::new().read(true).custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW).open(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        file => file.map_err(|_| Reason::PageUnported)?,
    };
    let found = file.metadata().map_err(|_| Reason::PageUnported)?;
    if !found.is_file() {
        return Err(Reason::PageUnported);
    }
    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes).map_err(|_| Reason::PageUnported)?;
    if bytes.len() as u64 != found.len() {
        return Err(Reason::PageUnported);
    }
    Ok(Some((bytes, stamp(&found))))
}

impl Asked {
    fn add(&mut self, lines: &[u8]) -> Result<(), Reason> {
        // `bytes.splitlines` ends a line at these alone. An empty line says nothing.
        for line in lines.split(|byte| matches!(byte, b'\n' | b'\r')).filter(|line| !line.is_empty()) {
            let Some((key, day)) = row(line)? else { continue };
            if !self.days.contains_key(&key) {
                self.told.push_str(&format!("{key}\0{}\n", day.iso()));
                self.days.insert(key, day);
            }
        }
        Ok(())
    }
}

/// What a line says, or none for one that Python passes over. Refuses a line that Python may read and this port does not.
fn row(line: &[u8]) -> Result<Option<(String, Day)>, Reason> {
    let Ok(text) = std::str::from_utf8(line) else {
        // Python also takes UTF-16, UTF-32 and half a pair of UTF-16 in UTF-8.
        let more = line.iter().any(|byte| matches!(byte, 0 | 0xed | 0xfe | 0xff));
        return if more { Err(Reason::PageUnported) } else { Ok(None) };
    };
    // Python passes over a number of too many digits.
    if text.len() > MOST_BYTES {
        return Err(Reason::PageUnported);
    }
    let Some(row) = rows::parse(text) else {
        // This port does not hold all of JSON. Python's reader takes a little more, and fails on what is too deep.
        let more = serde_json::from_str::<IgnoredAny>(text).is_ok()
            || text.contains(['\0', '\u{feff}'])
            || ["NaN", "Infinity"].iter().any(|word| text.contains(word))
            || text.matches(['[', '{']).count() > 100;
        return if more { Err(Reason::PageUnported) } else { Ok(None) };
    };
    let Some(J::Str(on)) = row.get("on") else { return Ok(None) };
    let Some(day) = calendar::iso_date(on) else { return Ok(None) };
    match row.get("key") {
        None => Ok(None),
        Some(J::Str(key)) => Ok(Some((key.clone(), day))),
        // Python takes the text of any other value.
        Some(_) => Err(Reason::PageUnported),
    }
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::os::unix::fs::MetadataExt;

    use super::*;

    /// Catches a faulty line that Python passes over, one that it reads and this port does not, and the reverse.
    #[test]
    fn a_line_is_read_passed_over_or_handed_back() {
        let read = |line: &[u8]| row(line).map(|row| row.map(|(key, day)| (key, day.iso())));
        let said = |key: &str, day: &str| Ok(Some((key.to_owned(), day.to_owned())));
        assert_eq!(read(br#"{"key":"a.md","on":"2026-02-03"}"#), said("a.md", "2026-02-03"));
        assert_eq!(read(br#" {"on": "20260203", "key": "b", "key": "a", "more": [1]} "#), said("a", "2026-02-03"));
        for passed in [
            &br#"not json"#[..], br#"{"key":"a"}"#, br#"{"on":"2026-02-03"}"#, br#"{"key":"a","on":"2026-02-30"}"#, br#"{"key":"a","on":7}"#,
            br#"["key","on"]"#, br#""on""#, br#"7"#, br#"{"key":"a","on":"2026-02-03"#, b"\xc3(", br#"{"key":"a","on":"2026-02-03T10:00"}"#,
            br#"{'key':'a'}"#, b" ", br#"{"key":"0e12","on":"2026-0{"key":"b","on":"2026-02-03"}"#,
        ] {
            assert_eq!(read(passed), Ok(None), "{:?}", String::from_utf8_lossy(passed));
        }
        for left in [
            &br#"{"key":7,"on":"2026-02-03"}"#[..], br#"{"key":"\ud800","on":"2026-02-03"}"#, b"\xff\xfe{", b"\xed\xa0\x80", b"\xef\xbb\xbf{}",
            br#"{"key":"a","on":"2026-02-03","x":NaN}"#, br#"{"key":"a","on":"2026-02-03","x":1e999}"#,
        ] {
            assert_eq!(read(left), Err(Reason::PageUnported), "{:?}", String::from_utf8_lossy(left));
        }
    }

    /// Catches a second day that moves the first one, a line cut in two, and what a worker holds that the file does not say.
    #[test]
    fn a_ledger_says_what_the_worker_holds_and_more() {
        let path = std::env::temp_dir().join(format!("evermatter-asked-{}", std::process::id()));
        let first = "{\"key\":\"a\",\"on\":\"2026-02-03\"}\n";
        let text = format!("{first}{{\"key\":\"b\",\"on\":\"2026-02-04\"}}\r\n\n{{\"key\":\"a\",\"on\":\"2026-02-05\"}}\n{{\"key\":\"c\",\"on\":\"2026-02-06\"}}");
        fs::write(&path, &text).unwrap();
        let inode = fs::metadata(&path).unwrap().ino();
        let asked = |held: Option<(u64, usize, &str)>| {
            let held = held.map(|(inode, offset, told)| Held { inode, offset, sha256: sha256::hex_digest(told.as_bytes()) });
            let rules = Rules { file: path.to_str().unwrap().to_owned(), held, question: String::new(), seen: RefCell::default() };
            let mut days: Vec<_> = rules.asked()?.into_iter().map(|(key, day)| format!("{key} {}", day.iso())).collect();
            days.sort();
            rules.inert()?;
            Ok(days)
        };
        let whole = Ok(vec!["a 2026-02-03".to_owned(), "b 2026-02-04".to_owned()]);
        assert_eq!(asked(None), whole);
        assert_eq!(asked(Some((inode, first.len(), "a\x002026-02-03\n"))), whole);
        assert_eq!(asked(Some((inode, first.len(), "z\x002026-02-03\n"))), Err(Reason::PageUnported), "a file written anew in its place");
        assert_eq!(asked(Some((inode + 1, first.len(), "z\x002026-02-03\n"))), whole, "another file");
        assert_eq!(asked(Some((inode, text.len() + 1, "z\x002026-02-03\n"))), whole, "a file that became shorter");
        let rules = Rules { file: path.to_str().unwrap().to_owned(), held: None, question: String::new(), seen: RefCell::default() };
        rules.asked().unwrap();
        fs::write(&path, first).unwrap();
        assert_eq!(rules.inert(), Err(Reason::PageUnported), "a ledger that changed while the checks read");
        fs::remove_file(&path).unwrap();
        assert_eq!(rules.inert(), Err(Reason::PageUnported));
        assert_eq!(asked(Some((inode, first.len(), "a\x002026-02-03\n"))), Ok(Vec::new()));
    }
}
