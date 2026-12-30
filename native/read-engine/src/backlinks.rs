//! What links to a page and what the page links (`link_summary.link_summary`), for a page read with `options.links`.
//!
//! The store holds each link of a page under the name that the link writes, so the read follows the links to one page and
//! never the vault. The engine reads a page only where no policy exists and no folder is hidden, so every page counts.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::LazyLock;

use rusqlite::{OptionalExtension, Row};

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::Reader;
use crate::shown;
use crate::silence::Silence;

/// The links to the page at `path`, below `prefix`, and the targets that `body` links, with the pages that the links to
/// it stand in. The door decides each of those, so there are at most `linking_pages` of them.
pub(crate) fn summary(
    reader: &Reader, path: &str, prefix: &str, body: &str, silence: &Silence,
) -> Result<(J, Vec<Record>), Reason> {
    reader.links_settled()?;
    let full = path.strip_suffix(".md").unwrap_or(path);
    let below = full.strip_prefix(prefix).ok_or(Reason::PageUnported)?;
    let name = full.rsplit('/').next().unwrap_or(full);
    // A link by the bare name is no path, and Python takes it in its own letter case alone.
    for path in [full, below].iter().skip(usize::from(below == full)).filter(|path| path.contains('/')) {
        no_other_case(reader, path)?;
    }
    no_escaped_spelling(reader, &[full, below, name])?;
    let names = [full, below, if only_one(reader, name)? { name } else { full }];
    let failed = reader.fail(Reason::StoreError);
    let mut inbound = Vec::new();
    let mut sources = BTreeSet::new();
    // By page and then as each page holds them (`vault._select_inbound_wikilinks`).
    let mut rows = reader
        .conn
        .prepare_cached(
            "SELECT source_path, line, context, raw_target FROM inbound_links WHERE bucket_key IN (?, ?, ?) \
             ORDER BY source_path, seq",
        )
        .map_err(&failed)?;
    for link in rows.query_map(names, Link::read).map_err(&failed)? {
        let link = link.map_err(&failed)?;
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        // A page's links to itself lead nowhere else, and a Source that a correction replaced links nothing.
        let source = link.source.strip_suffix(".md").unwrap_or(&link.source);
        if source == full || source == below || silence.covers(&link.source) {
            continue;
        }
        inbound.push(J::obj([
            ("path", J::str(&link.source)),
            ("line_number", J::Int(link.line)),
            ("context", J::Str(link.context)),
            ("raw_target", J::Str(link.target)),
        ]));
        sources.insert(link.source);
        if sources.len() > reader.state.store.linking_pages {
            return Err(Reason::LinkingPages);
        }
    }
    // The rows of the links do not say which revision of a page they are of, and the door decides a page by its path.
    let record = |path: String| Record { unit: path.clone(), path, revision: 0, fragment: String::new(), whole: false };
    let records = sources.into_iter().map(record).collect();
    // `link_summary.outbound_link_targets`.
    let mut named = HashSet::new();
    let mut outbound = shown::targets(body)?;
    outbound.retain(|target| !target.is_empty() && named.insert(target.clone()));
    let outbound = outbound.into_iter().map(J::Str).collect();
    Ok((J::obj([("inbound", J::Arr(inbound)), ("outbound", J::Arr(outbound))]), records))
}

/// One link, as the page that holds it writes it.
struct Link {
    source: String,
    line: i64,
    context: String,
    target: String,
}

impl Link {
    fn read(row: &Row) -> rusqlite::Result<Link> {
        Ok(Link { source: row.get(0)?, line: row.get(1)?, context: row.get(2)?, target: row.get(3)? })
    }
}

/// Whether one page alone has this file name, so that a link by the name alone leads to it.
fn only_one(reader: &Reader, name: &str) -> Result<bool, Reason> {
    reader
        .conn
        .prepare_cached("SELECT count(*) = 1 FROM (SELECT 1 FROM inbound_sources WHERE stem = ? LIMIT 2)")
        .and_then(|mut statement| statement.query_row([name], |row| row.get(0)))
        .map_err(reader.fail(Reason::StoreError))
}

/// Refuses where a link spells `path` in another letter case (`vault._store_case_keys`). Python follows such a link with
/// its whole resolver, which can find another page or none.
fn no_other_case(reader: &Reader, path: &str) -> Result<(), Reason> {
    let mut held = reader
        .conn
        .prepare_cached("SELECT bucket_key FROM inbound_links WHERE bucket_key >= ? ORDER BY bucket_key LIMIT 1")
        .map_err(reader.fail(Reason::StoreError))?;
    let seek = |bound: &str| {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        held.query_row([bound], |row| row.get(0)).optional().map_err(reader.fail(Reason::StoreError))
    };
    if other_case(seek, path)? { Err(Reason::LinkCase) } else { Ok(()) }
}

/// Refuses where a row that an earlier release derived keeps one of `names` as a quoted header writes it, such as
/// `Anna''s page` (`header_links.written_forms`). Python answers such a row under the name that it reads as.
fn no_escaped_spelling(reader: &Reader, names: &[&str]) -> Result<(), Reason> {
    let failed = reader.fail(Reason::StoreError);
    let mut held = reader
        .conn
        .prepare_cached("SELECT EXISTS(SELECT 1 FROM inbound_links WHERE bucket_key = ?)")
        .map_err(&failed)?;
    for name in names {
        // Python writes such a character as one of several escapes. No ordinary file name holds one.
        if name.contains(|c: char| c.is_control() || matches!(c, '\u{2028}' | '\u{2029}' | '\u{feff}' | '\u{fffe}' | '\u{ffff}')) {
            return Err(Reason::LinkEscaped);
        }
        for written in [name.replace('\'', "''"), name.replace('\\', "\\\\").replace('"', "\\\"")] {
            if written != *name && held.query_row([&written], |row| row.get(0)).map_err(&failed)? {
                return Err(Reason::LinkEscaped);
            }
        }
    }
    Ok(())
}

/// Whether an ordered index holds `path` in another letter case (`vault._seek_spellings`). `seek` gives its first key at
/// or after a text, and each step skips to the next spelling that the index can still hold.
fn other_case<E>(mut seek: impl FnMut(&str) -> Result<Option<String>, E>, path: &str) -> Result<bool, E> {
    let choices: Vec<Vec<char>> = path
        .chars()
        .map(|letter| LETTER_CASES.get(&case_fold(letter)).cloned().unwrap_or_else(|| vec![letter]))
        .collect();
    let mut bound: String = choices.iter().map(|letters| letters[0]).collect();
    loop {
        let Some(key) = seek(&bound)? else { return Ok(false) };
        let held: Vec<char> = key.chars().take(choices.len() + 1).collect();
        let shared = held.iter().zip(&choices).take_while(|(letter, letters)| letters.contains(letter)).count();
        if shared == choices.len() && held.len() == shared && key != path {
            return Ok(true);
        }
        let last = shared.min(choices.len().saturating_sub(1));
        let next = choices[..choices.len().min(last + 1)].iter().enumerate().rev().find_map(|(at, letters)| {
            letters.iter().find(|letter| Some(*letter) > held.get(at)).map(|letter| (at, *letter))
        });
        let Some((at, letter)) = next else { return Ok(false) };
        bound = held[..at].iter().copied().chain([letter]).chain(choices[at + 1..].iter().map(|letters| letters[0])).collect();
    }
}

/// What the letter cases of `letter` have in common. A letter that a newer Unicode gave a case counts too: that refuses
/// a page which an older Python reads without the link, and never hides a link.
fn case_fold(letter: char) -> String {
    if letter == 'ı' {
        return letter.into();
    }
    letter.to_lowercase().flat_map(char::to_uppercase).flat_map(char::to_lowercase).collect()
}

/// Each folded letter with the characters that fold to it, in code point order (`vault._letter_cases`).
static LETTER_CASES: LazyLock<HashMap<String, Vec<char>>> = LazyLock::new(|| {
    let mut cases: HashMap<String, Vec<char>> = HashMap::new();
    // Unicode's letters with case all lie in its first two planes.
    for letter in '\0'..='\u{1ffff}' {
        let folded = case_fold(letter);
        if !folded.chars().eq([letter]) {
            let letters = cases.entry(folded.clone()).or_default();
            letters.push(letter);
            let mut single = folded.chars();
            if let (Some(own), None) = (single.next(), single.next()) {
                letters.push(own);
            }
        }
    }
    for letters in cases.values_mut() {
        letters.sort_unstable();
        letters.dedup();
    }
    cases
});

impl Reader<'_> {
    /// Every page's links are in the store's rows. Python reads the links of a waiting page from its text, and says that
    /// it does not know them where a store that an older build set up lacks some (`read.require_link_rows`).
    fn links_settled(&self) -> Result<(), Reason> {
        let store = &self.state.store;
        let owners: Option<String> = self
            .conn
            .query_row("SELECT value FROM store_meta WHERE key = ?", [&store.owner_schema_key], |row| row.get(0))
            .optional()
            .map_err(self.fail(Reason::StoreError))?;
        if owners.and_then(|owners| owners.parse::<i64>().ok()).is_none_or(|owners| owners < store.link_rows) {
            return Err(Reason::DerivationBehind);
        }
        // None: no page waits. One whose derivation has failed can wait until somebody saves it again.
        let failed: Option<bool> = self
            .conn
            .query_row(
                "SELECT max(failed_code IS NOT NULL) FROM store_derivation_queue WHERE operation = 'derive'",
                [],
                |row| row.get(0),
            )
            .map_err(self.fail(Reason::StoreError))?;
        match failed {
            None => Ok(()),
            Some(false) => Err(Reason::DerivationBehind),
            Some(true) => Err(Reason::DerivationFailed),
        }
    }
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;
    use std::convert::Infallible;

    use super::other_case;

    /// Whether `keys` hold `path` in another case, and how often the index was asked.
    fn asked(keys: &[&str], path: &str) -> (bool, usize) {
        let keys: BTreeSet<String> = keys.iter().map(|key| (*key).to_owned()).collect();
        let mut seeks = 0;
        let seek = |bound: &str| {
            seeks += 1;
            Ok::<_, Infallible>(keys.range(bound.to_owned()..).next().cloned())
        };
        let Ok(found) = other_case(seek, path);
        (found, seeks)
    }

    #[test]
    fn a_path_in_another_case_is_found_among_its_neighbours() {
        let near = ["", "Bay", "Bay/", "Bay/mol", "Bay/mole", "Bay/mole/x", "Bay/moles", "bay/Mol", "BAY/MOLES", "zoo"];
        assert!(!asked(&near, "Bay/mole").0);
        assert!(!asked(&[], "Bay/mole").0);
        for other in ["bay/mole", "BAY/MOLE", "Bay/molE", "Bay/Mole", "bAY/mole"] {
            assert!(asked(&[&near[..], &[other]].concat(), "Bay/mole").0, "{other}");
        }
        for (path, other) in [("Höhe/kai", "HÖHE/kai"), ("kiosk/s", "\u{212a}iosk/ſ"), ("Σας/a", "σασ/a"), ("ß/a", "ẞ/a"), ("Ꭰ/a", "ꭰ/a")] {
            assert!(asked(&[path, other], path).0, "{other}");
            assert!(!asked(&[path], path).0, "{path}");
        }
        // Python compares letter by letter, so a spelling of another length is another path.
        assert!(!asked(&["STRASSE/a", "ı/a"], "straße/a").0);
        assert!(!asked(&["I/a", "i/a"], "ı/a").0);
    }

    #[test]
    fn the_seeks_follow_the_letters_and_not_the_keys() {
        let many: Vec<String> = (0..5_000).map(|number| format!("Bay/mole-{number}")).collect();
        let many: Vec<&str> = many.iter().map(String::as_str).collect();
        let (found, seeks) = asked(&many, "Bay/mole-77");
        assert!(!found);
        assert!(seeks <= 1 + 2 * "Bay/mole-77".len(), "{seeks}");
    }
}
