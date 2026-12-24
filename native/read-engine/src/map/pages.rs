//! The pages of a map: each page of the graph that recall may name, and whether its edges can count.

use std::collections::BTreeMap;

use rusqlite::types::Value as Sql;
use rusqlite::OptionalExtension;

use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::Reader;
use crate::search::pages::Pages;

use super::{Cut, Frame, Limits, Parts};

/// The pages that count, by path. The order is that of the text's bytes, as Python sorts them.
pub struct Counted {
    pub pages: BTreeMap<String, Counts>,
    /// Another page than those was there when the limit was reached.
    pub cut: Option<Cut>,
}

/// One page of the map.
pub struct Counts {
    /// The page's node in the graph.
    pub key: String,
    /// The revision at which the page was counted.
    pub revision: i64,
    /// Why no edge at this page counts (`GraphView.interrupted`).
    pub closed: Option<Closed>,
}

/// The work on a page that its edges need is too much (`GraphView._bounded_summaries`). The names sort as Python's.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Closed {
    Preparation,
    Source,
    Summary,
}

impl Closed {
    pub fn cut(self, limits: &Limits) -> Cut {
        let (reason, limit) = match self {
            Closed::Preparation => ("preparation_work_limit", limits.preparation_bytes),
            Closed::Source => ("source_work_limit", limits.source_bytes),
            Closed::Summary => ("summary_work_limit", limits.summary_bytes),
        };
        Cut { stage: "inspection_edges", reason, limit: Some(limit) }
    }

    /// Python's estimate of the work, with its own factors.
    fn of(size: i64, summary: i64, items: i64, limits: &Limits) -> Option<Closed> {
        if size > limits.source_bytes {
            Some(Closed::Source)
        } else if summary > limits.summary_bytes {
            Some(Closed::Summary)
        } else if 8 * size + 4 * summary + 4096 * items > limits.preparation_bytes {
            Some(Closed::Preparation)
        } else {
            None
        }
    }
}

impl Parts {
    /// Whether the page is a further part of an extraction, which is the text of its Source and no page of its own.
    fn hold(&self, path: &str) -> Result<bool, Reason> {
        let Some((above, name)) = path.rsplit_once('/') else { return Ok(false) };
        let folder = above.rsplit('/').next().unwrap_or(above);
        let Some(stem) = folder.strip_suffix(&self.folder) else { return Ok(false) };
        if !name.starts_with(&self.file) || !name.ends_with(".md") {
            return Ok(false);
        }
        // Raw protection also marks a name that is written with escapes.
        if stem.starts_with('.') {
            return Ok(true);
        }
        match fold::casefold(stem) {
            Some(folded) if !folded.contains('%') && !folded.contains(&self.marked) => Ok(false),
            _ => Err(Reason::PageUnported),
        }
    }
}

/// How many pages are looked at between two looks at the clock.
const BATCH: usize = 64;

/// Reads the pages in the order of their nodes, up to the limit.
pub fn read(reader: &Reader, pages: &Pages, frame: &Frame) -> Result<Counted, Reason> {
    let fail = reader.fail(Reason::GraphBehind);
    let silence = pages.silence()?;
    // The size of the summary is asked before its text, which is parsed only for a page within the limits.
    let mut statement = reader
        .conn
        .prepare_cached(
            "SELECT n.node_key, n.path, p.size, length(CAST(n.metadata AS BLOB)), \
             CASE WHEN p.size <= ?1 AND length(CAST(n.metadata AS BLOB)) <= ?2 THEN \
             coalesce(json_extract(n.metadata, '$.structural.body_wikilinks'), 0) \
             + coalesce((SELECT sum(value) FROM json_each(n.metadata, '$.structural.frontmatter_link_counts')), 0) \
             + coalesce(json_array_length(n.metadata, '$.structural.structure.rich'), 0) \
             + coalesce(json_array_length(n.metadata, '$.structural.structure.compact'), 0) \
             + coalesce(json_array_length(n.metadata, '$.structural.structure.notes'), 0) ELSE 0 END, p.revision \
             FROM graph_nodes n LEFT JOIN store_pages p ON p.path = n.path \
             WHERE n.kind = 'file' ORDER BY n.node_key",
        )
        .map_err(&fail)?;
    let mut rows = statement.query([frame.limits.source_bytes, frame.limits.summary_bytes]).map_err(&fail)?;
    let mut found = Counted { pages: Default::default(), cut: None };
    let mut seen = 0;
    while let Some(row) = rows.next().map_err(&fail)? {
        seen += 1;
        if seen % BATCH == 0 {
            if let Some(reason) = reader.control.stop_reason() {
                return Err(reason);
            }
        }
        let path: String = row.get(1).map_err(&fail)?;
        if silence.covers(&path) || frame.parts.hold(&path)? {
            continue;
        }
        // Python asks the file rules about a page that the store does not own, and about a name that is not plain.
        let size: Option<i64> = row.get(2).map_err(&fail)?;
        let plain = !path.contains(['\\', '\0']) && !path.split('/').any(|part| matches!(part, "" | "." | ".."));
        let (Some(size), true) = (size, plain) else { return Err(Reason::PageUnported) };
        if found.pages.len() == frame.limits.pages {
            let limit = Some(frame.limits.pages as i64);
            found.cut = Some(Cut { stage: "inspection_pages", reason: "work_limit", limit });
            break;
        }
        let key: String = row.get(0).map_err(&fail)?;
        let (summary, items) = (row.get(3).map_err(&fail)?, row.get(4).map_err(&fail)?);
        let revision = row.get(5).map_err(&fail)?;
        found.pages.insert(path, Counts { key, revision, closed: Closed::of(size, summary, items, &frame.limits) });
    }
    Ok(found)
}

/// The record of a page that only the numbers of the map hold: it is counted, and its edges decide the ranks.
pub fn counted(path: &str, page: &Counts) -> Record {
    Record {
        path: path.to_owned(),
        unit: path.to_owned(),
        revision: page.revision,
        fragment: String::new(),
        whole: false,
    }
}

/// A page as the map draws it, with the record by which the door releases it.
pub fn draw(
    reader: &Reader,
    pages: &Pages,
    key: &str,
    incoming: Option<usize>,
) -> Result<(J, Record), Reason> {
    let mut statement = reader
        .conn
        .prepare_cached(
            "SELECT n.path, n.title, n.source_hash, n.exomem_id, n.page_type, n.origin_date, n.updated_date, p.revision \
             FROM graph_nodes n JOIN store_pages p ON p.path = n.path WHERE n.node_key = ? AND n.kind = 'file'",
        )
        .map_err(reader.fail(Reason::GraphBehind))?;
    type Row = (String, Option<String>, String, Option<String>, [Sql; 3], i64);
    let (path, title, hash, id, facts, revision): Row = statement
        .query_row([key], |row| {
            let facts = [row.get(4)?, row.get(5)?, row.get(6)?];
            Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, facts, row.get(7)?))
        })
        .optional()
        .map_err(reader.fail(Reason::GraphBehind))?
        .ok_or(Reason::GraphBehind)?;
    let title = title.unwrap_or_default();
    // A reply leaves out a comment that says where a text came from, by rules that the port does not have.
    if pages.passages.attributed(&title) {
        return Err(Reason::PageUnported);
    }
    let reference = match id.filter(|id| !id.is_empty()) {
        None => None,
        Some(id) if plain_id(&id) => Some(format!("{}{id}", reader.state.names.ref_prefix)),
        Some(_) => return Err(Reason::PageUnported),
    };
    let [page_type, origin, updated] = facts.map(|fact| match fact {
        Sql::Null => Ok(J::Null),
        Sql::Text(text) => Ok(J::Str(text)),
        _ => Err(Reason::PageUnported),
    });
    let node = J::obj([
        ("node_key", J::str(key)),
        ("kind", J::str("file")),
        ("path", J::str(&path)),
        ("title", J::Str(title.chars().take(TITLE_CHARS).collect())),
        ("source_hash", J::Str(hash)),
        ("incoming_edges", incoming.map_or(J::Null, |count| J::Int(count as i64))),
        ("memory_ref", reference.as_ref().map_or(J::Null, J::str)),
        ("page_type", page_type?),
        ("origin_date", origin?),
        ("updated_date", updated?),
    ]);
    let fragment = serde_json::to_string(&node).map_err(|_| Reason::StoreError)?;
    let record = Record { unit: reference.unwrap_or_else(|| path.clone()), path, revision, fragment, whole: false };
    Ok((node, record))
}

/// How much of a title a map shows.
const TITLE_CHARS: usize = 240;

/// The spelling of an identity that `memory_refs.normalize_id` keeps as it is.
fn plain_id(id: &str) -> bool {
    id.len() == 36
        && id.bytes().enumerate().all(|(at, byte)| match at {
            8 | 13 | 18 | 23 => byte == b'-',
            _ => matches!(byte, b'0'..=b'9' | b'a'..=b'f'),
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A part that counted as a page would stand beside its own Source, and a folder that only looks like one would
    /// drop its pages.
    #[test]
    fn a_part_is_told_by_its_folder_and_its_name() {
        let parts = Parts { folder: ".parts".into(), file: "part-".into(), marked: "raw_v1".into() };
        assert_eq!(parts.hold("a/.talk.mp4.parts/part-02.md"), Ok(true));
        for path in ["a/talk.parts/part-02.md", "a/.talk.parts/notes.md", "part-02.md", "a/.talk.frames/part-02.md"] {
            assert_eq!(parts.hold(path), Ok(false), "{path}");
        }
        for path in ["a/RAW_v1talk.parts/part-02.md", "a/%5Ftalk.parts/part-02.md"] {
            assert_eq!(parts.hold(path), Err(Reason::PageUnported), "{path}");
        }
    }

    /// Each bound takes the page that just meets it. The first that a page passes is the one that is named.
    #[test]
    fn a_page_is_closed_past_each_bound() {
        let limits: Limits = serde_json::from_value(serde_json::json!({
            "pages": 1, "edges": 1, "source_bytes": 100, "summary_bytes": 200, "preparation_bytes": 5696,
            "max_nodes": 1, "max_edges": 1,
        }))
        .unwrap();
        assert_eq!(Closed::of(100, 200, 1, &limits), None);
        assert_eq!(Closed::of(101, 201, 9, &limits), Some(Closed::Source));
        assert_eq!(Closed::of(100, 201, 9, &limits), Some(Closed::Summary));
        assert_eq!(Closed::of(100, 200, 2, &limits), Some(Closed::Preparation));
    }
}
