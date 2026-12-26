//! The pages that stand for a page of their own Source: a frame of a video, and a further part of a long
//! extraction. In a lane, each counts as that Source (`find_candidates.collapse_frame_children`).

use std::collections::{HashMap, HashSet};

use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::protocol::Reason;
use crate::read::Reader;

use super::pages::Pages;

/// How the further parts of an extraction are filed (`read_engine_search_state._parts`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Parts {
    /// What the name of their folder ends with, after a dot and the Source page's stem.
    folder: String,
    /// What the name of a part's file starts with, before its number.
    file: String,
}

/// A lane longer than this looks its pages up among all that have a Source, in place of a read for each.
const LONG: usize = 1000;

pub struct Parents<'a> {
    reader: &'a Reader<'a>,
    pages: &'a Pages<'a>,
    parts: &'a Parts,
    /// Every page that has a Source, once a long lane has asked for them.
    sources: Option<HashMap<String, String>>,
    /// The Sources that a page of theirs brought into a lane, each with the first such page.
    pub joined: HashMap<String, Joined>,
}

/// The page that ranked for its Source.
#[derive(Clone, Debug)]
pub struct Joined {
    pub page: String,
    /// Whether it is the first one wherever the rows that score alike stand.
    pub sure: bool,
}

impl<'a> Parents<'a> {
    pub fn new(reader: &'a Reader<'a>, pages: &'a Pages<'a>, parts: &'a Parts) -> Parents<'a> {
        Parents { reader, pages, parts, sources: None, joined: HashMap::new() }
    }

    /// The lane with each such page as its Source, at the place of the best of them.
    pub fn collapse(&mut self, lane: &[String]) -> Result<Vec<String>, Reason> {
        Ok(self.standings(lane, |_, _| {})?.into_iter().map(|(_, path)| path).collect())
    }

    /// The same, each page with the index in `lane` that brought it. `moved` gives what the lane knows about a page
    /// to its Source, unless the Source has its own.
    pub fn standings(
        &mut self,
        lane: &[String],
        mut moved: impl FnMut(&str, &str),
    ) -> Result<Vec<(usize, String)>, Reason> {
        if lane.len() > LONG && self.sources.is_none() {
            self.sources = Some(self.sources()?);
        }
        let mut out = Vec::new();
        let mut seen = HashSet::new();
        for (at, path) in lane.iter().enumerate() {
            if !self.pages.recalled(path)? {
                continue;
            }
            let Some(path) = self.standing(path, &mut moved)? else { continue };
            if seen.insert(path.clone()) {
                out.push((at, path));
            }
        }
        Ok(out)
    }

    /// The page as which `path` ranks, or None when it ranks as nothing.
    fn standing(&mut self, path: &str, moved: &mut impl FnMut(&str, &str)) -> Result<Option<String>, Reason> {
        let Some(parent) = self.parent(path)? else { return Ok(Some(path.to_owned())) };
        let part = self.pages.page(path)?.part;
        if part && !self.listed(path, &parent)? {
            return Ok(None);
        }
        if !self.pages.recalled(&parent)? {
            return Ok((!part).then(|| path.to_owned()));
        }
        // A Source that itself counts as another page, or as itself, would stay in the lane without its row.
        if self.parent(&parent)?.is_some() {
            return Err(Reason::PageUnported);
        }
        // Without its ranking facts Python ranks a frame as itself, and a page that waits for them refuses.
        self.pages.facts(&parent)?;
        moved(path, &parent);
        self.joined.entry(parent.clone()).or_insert_with(|| Joined { page: path.to_owned(), sure: true });
        Ok(Some(parent))
    }

    fn sources(&self) -> Result<HashMap<String, String>, Reason> {
        let fail = self.reader.fail(Reason::StoreError);
        let mut statement = self
            .reader
            .conn
            .prepare_cached("SELECT path, emitted_parent_path FROM pages WHERE emitted_parent_path IS NOT NULL")
            .map_err(&fail)?;
        let rows = statement.query_map([], |row| Ok((row.get(0)?, row.get(1)?))).map_err(&fail)?;
        rows.collect::<Result<_, _>>().map_err(&fail)
    }

    fn parent(&self, path: &str) -> Result<Option<String>, Reason> {
        if let Some(sources) = &self.sources {
            return Ok(sources.get(path).cloned());
        }
        self.reader
            .conn
            .prepare_cached("SELECT emitted_parent_path FROM pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| row.get::<_, Option<String>>(0)).optional())
            .map_err(self.reader.fail(Reason::StoreError))?
            .ok_or(Reason::PageUnported)
    }

    /// `extraction_parts.listed`: whether the Source still has this part. A shorter extraction leaves some behind.
    fn listed(&self, path: &str, parent: &str) -> Result<bool, Reason> {
        let Some(number) = part(self.parts, path, parent).ok_or(Reason::PageUnported)? else { return Ok(false) };
        // Python reads the number from the Source's file, so the file must be the stored page.
        super::projected(self.reader, parent)?;
        Ok(number >= 2 && number <= count(self.reader, parent)?)
    }
}

/// `extraction_parts.count_of`: how many parts the extraction on a Source page has, that page's own included.
pub fn count(reader: &Reader, source: &str) -> Result<i64, Reason> {
    let parts: Option<i64> = reader
        .conn
        .prepare_cached(
            "SELECT CASE json_type(frontmatter_json, '$.extraction_parts') \
             WHEN 'integer' THEN json_extract(frontmatter_json, '$.extraction_parts') END \
             FROM store_pages WHERE path = ?",
        )
        .and_then(|mut statement| statement.query_row([source], |row| row.get(0)))
        .map_err(reader.fail(Reason::PageUnported))?;
    Ok(parts.unwrap_or(1).max(1))
}

/// The number of the part at `path`, and where its text starts in the whole extraction, of which the Source page
/// holds the first `first` characters (`extraction_parts.part_start`).
pub fn standing(
    pages: &Pages,
    parts: &Parts,
    path: &str,
    source: &str,
    first: usize,
) -> Result<(i64, usize), Reason> {
    let number = part(parts, path, source).flatten().ok_or(Reason::PageUnported)?;
    let (folder, _) = path.rsplit_once('/').ok_or(Reason::PageUnported)?;
    let mut start = first;
    for earlier in 2..number {
        let earlier = format!("{folder}/{}{earlier:02}.md", parts.file);
        let text = pages.lending(&earlier, &*pages.page(&earlier)?)?.extracted;
        start += text.ok_or(Reason::PageUnported)?.chars().count();
    }
    Ok((number, start))
}

/// The number of the part at `path`. None when the path is not the one that a part of `parent` has, and an inner
/// None when its name holds no number.
fn part(parts: &Parts, path: &str, parent: &str) -> Option<Option<i64>> {
    let (folder, file) = path.rsplit_once('/')?;
    let (above, name) = folder.rsplit_once('/').unwrap_or(("", folder));
    let stem = name.strip_suffix(parts.folder.as_str())?;
    let stands = |stem: &str| match above {
        "" => parent == format!("{stem}.md"),
        above => parent == format!("{above}/{stem}.md"),
    };
    // A page whose name raw protection marks keeps that name for its folder, without the dot.
    if !stands(stem) && !stem.strip_prefix('.').is_some_and(stands) {
        return None;
    }
    let number = file.strip_prefix(parts.file.as_str())?.strip_suffix(".md")?;
    Some(number.bytes().all(|digit| digit.is_ascii_digit()).then(|| number.parse().ok()).flatten())
}

/// `HashMap::remove` under one key and `or_insert` under another. Whether `to` has the value of `from` now.
pub fn give<V>(known: &mut HashMap<String, V>, from: &str, to: &str) -> bool {
    let given = !known.contains_key(to);
    match known.remove(from) {
        Some(value) if given => known.insert(to.to_owned(), value).is_none(),
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A part read by a looser rule brings a Source back for text that a shorter extraction no longer holds.
    #[test]
    fn a_part_is_known_by_its_place_and_its_number() {
        let parts = Parts { folder: ".parts".to_owned(), file: "part-".to_owned() };
        let number = |path, parent| part(&parts, path, parent);
        assert_eq!(number("a/.scan.pdf.parts/part-02.md", "a/scan.pdf.md"), Some(Some(2)));
        assert_eq!(number("a/-kept.parts/part-3.md", "a/-kept.md"), Some(Some(3)));
        assert_eq!(number(".scan.parts/part-12.md", "scan.md"), Some(Some(12)));
        assert_eq!(number("a/.scan.parts/part-x.md", "a/scan.md"), Some(None));
        assert_eq!(number("a/.scan.parts/part-02.md", "b/scan.md"), None);
        assert_eq!(number("a/scan-parts/part-02.md", "a/scan.md"), None);
    }

    /// The Source's own chunk or score must win over that of a frame, else the hit shows another text.
    #[test]
    fn a_source_keeps_its_own_value() {
        let mut known = HashMap::from([("page".to_owned(), 1), ("frame".to_owned(), 2), ("other".to_owned(), 3)]);
        assert!(!give(&mut known, "frame", "page") && !give(&mut known, "absent", "page"));
        assert!(give(&mut known, "other", "bare"));
        assert_eq!(known, HashMap::from([("page".to_owned(), 1), ("bare".to_owned(), 3)]));
    }
}
