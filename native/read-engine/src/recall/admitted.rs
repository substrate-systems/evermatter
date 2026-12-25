//! The words of every page that a turn is ranked over in a vault whose collections may withhold a page
//! (`lexstore._request_admitted_paths` and `_admitted_corpus_statistics`).
//!
//! The worker does not rank by the text index there: that counts every page, also one that a caller may not see. It counts
//! the words of the pages that it admits, which for an owner are all of the scope but the raw material: generated lists
//! and pages out of use are counted too, and only never found.

use rusqlite::{Connection, OptionalExtension};

use crate::journal::Position;
use crate::protocol::Reason;
use crate::store::Control;

use super::work::corpus::{texts, FOLLOWED, PAGE, TEXT, VOCABULARY};
use super::work::okapi::Corpus;
use super::work::Stand;

pub struct PageWords {
    at: Position,
    /// The folders whose pages are raw material, with their end.
    raw: Vec<String>,
    pub pages: Corpus,
}

/// A read of the words of every page. Where its window ends, it goes on in the next one.
pub struct PageLoad {
    raw: Vec<String>,
    read: Option<PageWords>,
    /// The last page whose text was read.
    row: i64,
}

fn admits(raw: &[String], path: &str) -> bool {
    !raw.iter().any(|folder| path.starts_with(folder))
}

impl PageLoad {
    pub fn new(raw: Vec<String>) -> PageLoad {
        PageLoad { raw, read: None, row: i64::MIN }
    }

    /// Read on at the snapshot of `conn`.
    pub fn read(&mut self, conn: &Connection, control: &Control) -> Result<PageWords, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        if let Some(read) = &mut self.read {
            if matches!(read.follow(conn, &self.raw, control)?, Stand::Older | Stand::Lost) {
                *self = PageLoad::new(std::mem::take(&mut self.raw));
            }
        }
        let read = match &mut self.read {
            Some(read) => read,
            none => none.insert(PageWords {
                at: Position::read(conn).map_err(fail)?.ok_or(Reason::RowsOutdated)?,
                raw: self.raw.clone(),
                pages: Corpus::default(),
            }),
        };
        texts(conn, control, &mut self.row, &mut read.pages, |path| admits(&self.raw, path))?;
        self.read.take().ok_or(Reason::Warming)
    }
}

impl PageWords {
    /// About how many bytes a load will hold at most. `Corpus::bytes` tells it afterwards.
    pub fn size(conn: &Connection) -> rusqlite::Result<u64> {
        let pages: i64 = conn.query_row("SELECT COUNT(*) FROM pages WHERE in_kb = 1", [], |row| row.get(0))?;
        Ok(VOCABULARY + pages as u64 * PAGE)
    }

    /// Catch up with the snapshot that `conn` reads. Nothing is changed unless all of it could be read.
    pub fn follow(&mut self, conn: &Connection, raw: &[String], control: &Control) -> Result<Stand, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        let Some(now) = Position::read(conn).map_err(fail)? else { return Ok(Stand::Lost) };
        if self.at.follows(&now) {
            return Ok(Stand::Older);
        }
        if self.raw != raw {
            return Ok(Stand::Lost);
        }
        let Some(changed) = self.at.changed(&now, conn, FOLLOWED).map_err(fail)? else { return Ok(Stand::Lost) };
        let mut statement = conn.prepare_cached(TEXT).map_err(fail)?;
        let mut read: Vec<(String, Option<String>)> = Vec::new();
        for path in changed.into_iter().filter(|path| admits(raw, path)) {
            let text = statement.query_row([&path], |row| row.get(0)).optional().map_err(fail)?;
            read.push((path, text));
        }
        let moved = !read.is_empty();
        for (path, text) in read {
            match text {
                Some(text) if !self.pages.hold(path.as_str().into(), &text) => return Ok(Stand::Lost),
                Some(_) => {}
                None => self.pages.drop(path.as_str()),
            }
        }
        self.at = now;
        Ok(if moved { Stand::Moved(self.pages.bytes()) } else { Stand::Current })
    }
}
