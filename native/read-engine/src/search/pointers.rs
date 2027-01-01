//! The pictures that a note among the hits links (`picture_pointers.attach`, `picture_terms.label`). The hits
//! share a few places for them, in their order.

use std::collections::HashMap;

use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;

use super::links::Links;
use super::pages::{Page, Pages};
use super::query::space;
use super::rank;

/// `read_engine_search_state._pictures`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Pictures {
    /// The catalogue's `file_type` of a picture.
    pub kind: String,
    separator: String,
    /// What a label calls each tree of kept files, by the tree's name in lower case.
    trees: HashMap<String, String>,
    months: Vec<String>,
    /// How many linked pictures the hits of one search show together.
    pointers: usize,
    /// How many links of a note are read.
    links: usize,
    /// `picture_pointers.MORE`: what a hit says when its note links more than the search showed or looked at.
    pub more: String,
}

/// A picture that a hit shows: its page and what the hit says about it.
pub struct Pointer {
    pub path: String,
    pub file: String,
    pub shown: J,
}

#[derive(Default)]
pub struct Pointed {
    pub pictures: Vec<Pointer>,
    /// The note links more pictures than the search shows.
    pub more: bool,
    /// The note links more pages than the search looks at.
    pub cut: bool,
}

impl Pictures {
    /// The pictures of each of these hits. `attributed` tells of a note that holds a comment which a reply leaves
    /// out: its links may stand in there.
    pub fn attach(
        &self,
        reader: &Reader,
        pages: &Pages,
        links: &Links,
        hits: &[(&str, &Page, bool)],
    ) -> Result<Vec<Pointed>, Reason> {
        let mut free = self.pointers;
        let mut attached = Vec::new();
        for (path, page, attributed) in hits {
            let mut pointed = Pointed::default();
            if page.media_type.is_none() && !page.links.is_empty() {
                if *attributed {
                    return Err(Reason::PageUnported);
                }
                let (found, cut) = self.linked(reader, links, path, page)?;
                pointed.cut = cut;
                for linked in found {
                    if free == 0 {
                        pointed.more = true;
                        break;
                    }
                    if let Some(pointer) = self.pointer(reader, pages, &linked)? {
                        free -= 1;
                        pointed.pictures.push(pointer);
                    }
                }
            }
            attached.push(pointed);
        }
        Ok(attached)
    }

    /// The pictures among the pages that a note links, in its order, and whether it links more than are looked at.
    fn linked(&self, reader: &Reader, links: &Links, owner: &str, page: &Page) -> Result<(Vec<String>, bool), Reason> {
        let mut targets: Vec<&str> = Vec::new();
        for target in &page.links {
            let target = target.split('#').next().unwrap_or(target).trim_matches(space);
            if !target.is_empty() && !targets.contains(&target) {
                targets.push(target);
            }
        }
        let mut found: Vec<String> = Vec::new();
        for target in targets.iter().take(self.links).filter(|target| !target.ends_with('/')) {
            let picture = |path: &str| Ok(!links.silence.covers(path) && self.held(reader, path)?);
            if let Some(path) = links.target(target, picture)? {
                if path != owner && !found.contains(&path) && picture(&path)? {
                    found.push(path);
                }
            }
        }
        Ok((found, targets.len() > self.links))
    }

    fn held(&self, reader: &Reader, path: &str) -> Result<bool, Reason> {
        reader
            .conn
            .prepare_cached("SELECT EXISTS(SELECT 1 FROM pages WHERE path = ? AND file_type = ?)")
            .and_then(|mut statement| statement.query_row([path, &self.kind], |row| row.get(0)))
            .map_err(reader.fail(Reason::StoreError))
    }

    /// What a hit says about a linked picture, or None for one whose page names no file.
    fn pointer(&self, reader: &Reader, pages: &Pages, path: &str) -> Result<Option<Pointer>, Reason> {
        // Python reads the picture's page from its file, which must then be the stored page.
        super::projected(reader, path)?;
        pages.lacks_refused_keys(path)?;
        let page = pages.page(path)?;
        let Some(file) = page.media_file.as_ref().filter(|file| !file.is_empty()) else { return Ok(None) };
        let mut shown = vec![
            ("path".to_owned(), J::str(path)),
            ("media_type".to_owned(), J::str(&self.kind)),
            ("media_file".to_owned(), J::str(file)),
        ];
        if let Some(label) = self.label(reader, path)? {
            shown.push(("label".to_owned(), J::Str(label)));
        }
        Ok(Some(Pointer { path: path.to_owned(), file: file.clone(), shown: J::Obj(shown) }))
    }

    /// `picture_terms.label` of a picture that names no album: its tree, its last folder and when it was taken.
    pub fn label(&self, reader: &Reader, path: &str) -> Result<Option<String>, Reason> {
        let segments: Vec<&str> = path.split('/').collect();
        let placed = segments.iter().enumerate().find_map(|(at, segment)| {
            let folder = segments[at + 1..].split_last().and_then(|(_, folders)| folders.last());
            Some((self.trees.get(&segment.to_lowercase())?.as_str(), folder.copied()))
        });
        let (tree, folder) = placed.map_or((None, None), |(tree, folder)| (Some(tree), folder));
        let taken = self.taken(reader, path)?;
        let parts: Vec<&str> =
            [tree, folder, taken.as_deref()].into_iter().flatten().filter(|part| !part.is_empty()).collect();
        Ok((!parts.is_empty()).then(|| parts.join(&self.separator)))
    }

    /// `picture_terms._when`: the day the file states, and the time when it is of that day.
    fn taken(&self, reader: &Reader, path: &str) -> Result<Option<String>, Reason> {
        let text = |key: &str| format!(
            "CASE coalesce(json_type(frontmatter_json, '$.{key}'), 'null') \
             WHEN 'null' THEN '' WHEN 'text' THEN json_extract(frontmatter_json, '$.{key}') END"
        );
        let (date, time): (Option<String>, Option<String>) = reader
            .conn
            .prepare_cached(&format!(
                "SELECT {}, {} FROM store_pages WHERE path = ?",
                text("capture_date"),
                text("capture_time"),
            ))
            .and_then(|mut statement| {
                statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))).optional()
            })
            .map_err(reader.fail(Reason::PageUnported))?
            .ok_or(Reason::PageUnported)?;
        // A value of another type, and a day or a time of another shape, are read by rules that are not ported.
        let (date, time) = (date.ok_or(Reason::PageUnported)?, time.ok_or(Reason::PageUnported)?);
        let time = match time.trim_matches(space) {
            "" => None,
            time => Some(moment(time).ok_or(Reason::PageUnported)?),
        };
        let day = if date.is_empty() { None } else { Some(rank::calendar_day(&date).ok_or(Reason::PageUnported)?) };
        let Some((year, month, number)) = day.or(time.map(|(day, _)| day)) else { return Ok(None) };
        let month_name = self.months.get(month as usize - 1).ok_or(Reason::PageUnported)?;
        let mut taken = format!("{number} {month_name} {year}");
        if let Some((_, (hour, minute))) = time.filter(|(at, _)| *at == (year, month, number)) {
            taken.push_str(&format!(" {hour:02}:{minute:02}"));
        }
        Ok(Some(taken))
    }
}

/// The day and the clock of a time as files state it: `2024-07-14T18:02[:00[.5]][Z|+03:00]`.
fn moment(text: &str) -> Option<((u32, u32, u32), (u32, u32))> {
    let day = rank::calendar_day(text.get(..10)?)?;
    let clock = text.get(10..)?.strip_prefix(['T', ' '])?;
    let (clock, zone) = match clock.find(['Z', '+', '-']) {
        Some(at) => clock.split_at(at),
        None => (clock, ""),
    };
    let two = |text: &str, below: u32| -> Option<u32> {
        let digits = text.len() == 2 && text.bytes().all(|c| c.is_ascii_digit());
        digits.then(|| text.parse().ok()).flatten().filter(|value| *value < below)
    };
    let zoned = match zone.strip_prefix(['+', '-']) {
        None => zone.is_empty() || zone == "Z",
        Some(offset) => {
            offset.split_once(':').is_some_and(|(hours, minutes)| two(hours, 24).is_some() && two(minutes, 60).is_some())
        }
    };
    let mut fields = clock.splitn(3, ':');
    let (hour, minute) = (two(fields.next()?, 24)?, two(fields.next()?, 60)?);
    let seconds = match fields.next() {
        None => true,
        Some(seconds) => {
            let (whole, part) = seconds.split_once('.').unwrap_or((seconds, "0"));
            two(whole, 60).is_some() && matches!(part.len(), 1..=6) && part.bytes().all(|c| c.is_ascii_digit())
        }
    };
    (zoned && seconds).then_some((day, (hour, minute)))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A label that shifts a time to another zone, or drops a time it could read, names another moment.
    #[test]
    fn a_time_is_read_as_the_file_states_it() {
        let taken = Some(((2024, 7, 14), (18, 2)));
        for text in [
            "2024-07-14T18:02", "2024-07-14 18:02:59", "2024-07-14T18:02:59.5Z", "2024-07-14T18:02:59+03:00",
        ] {
            assert_eq!(moment(text), taken, "{text}");
        }
        for text in ["2024-07-14", "2024-02-30T18:02", "2024-07-14T24:00", "2024-07-14T1802", "2024-07-14T18:02+3"] {
            assert_eq!(moment(text), None, "{text}");
        }
    }
}
