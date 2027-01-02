//! A records query for a caller that is not the MCP `query_records` tool: over REST, for the owner. Python's path is
//! `record_formats.query_collection` without a `page` -> `project_query_result(output_format="json")`. Beside a flat
//! page it repeats the whole query, leaves no long text out, and shows the rows once more as a text (`rendered`), by
//! whose length the page is cut.

use std::time::{SystemTime, UNIX_EPOCH};

use super::{
    bounded_json_with_reserve, records_of, reply_of, sources_of, units_of, with_id, Collection, Query, Shown, Spec,
};
use crate::calendar;
use crate::filters::Filter;
use crate::json::J;
use crate::page;
use crate::protocol::{Reason, Record};

/// What a call asks for, once its arguments are read.
pub(super) struct Page<'a> {
    pub filters: &'a [Filter],
    pub columns: Option<&'a [String]>,
    pub sort_by: Option<&'a str>,
    pub descending: bool,
    pub limit: usize,
    pub continuation: Option<&'a str>,
    /// Python projects the leading rows of the collection.
    pub infers: bool,
    /// The call as Python repeats it. A continuation holds it too.
    pub query: J,
}

/// `record_formats._render_query` for `json`: the text of a page, or of an answer without rows.
pub(super) fn rendered(
    collection: &Collection, query: &J, sources: &[J], rows: Vec<J>, aggregate: J,
) -> Result<String, Reason> {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).ok().and_then(calendar::utc_iso).ok_or(Reason::PageUnported)?;
    let hash = |source: &J| match (source.get("path"), source.get("hash")) {
        (Some(J::Str(path)), Some(hash)) => (path.clone(), hash.clone()),
        _ => unreachable!("a source has a path and a hash"),
    };
    let manifest = (collection.path.clone(), J::str(collection.manifest_hash.as_str()));
    let hashes = [manifest].into_iter().chain(sources.iter().map(hash)).collect();
    let mut text = String::new();
    J::obj([
        ("collection_id", J::str(collection.id.as_str())),
        ("query", query.clone()),
        ("snapshot", J::str(collection.snapshot.as_str())),
        ("source_hashes", J::Obj(hashes)),
        ("generated_at", J::Str(now)),
        ("derived", J::Bool(true)),
        ("rows", J::Arr(rows)),
        ("aggregate", aggregate),
    ])
    .write_compact(&mut text, false);
    Ok(text)
}

/// `query_data._bounded_response_rows`: how many of the leading rows a list of `cap` bytes holds.
fn within(rows: &[Shown], cap: usize) -> usize {
    let mut size = 1;
    let fits = |part: &&Shown| {
        let mut text = String::new();
        J::Obj(part.row.clone()).write_compact(&mut text, false);
        size += text.len() + 1;
        size <= cap
    };
    rows.iter().take_while(fits).count()
}

pub(super) fn serve(query: &Query, collection: &Collection, page: Page) -> Result<(J, Vec<Record>), Reason> {
    let limits = &query.state.limits;
    let minted = |offset| page::whole_continuation(&collection.id, &collection.snapshot, &page.query, offset);
    let offset = match page.continuation {
        Some(token) => page::offset(token, minted).ok_or(Reason::ArgsUnported)?,
        None => 0,
    };
    let lead = if page.infers { limits.inference_rows } else { 0 };
    let window = offset..offset + page.limit;
    let found = query.select(collection, page.filters, page.sort_by, page.descending, window, lead)?;
    let fields: Vec<&str> = collection.fields.iter().map(|(name, _)| name.as_str()).collect();
    let held = query.held(collection, &fields, &found.leading)?;

    let mut parts = Vec::with_capacity(found.page.len());
    let mut whole_row = query.whole_row(collection)?;
    for row_id in found.page {
        if query.control.late() {
            return Err(Reason::Deadline);
        }
        let shown = query.row(&mut whole_row, collection, page.columns, row_id)?;
        // Python withholds a page with a field that no leading row holds. A table stands in each row.
        let late = |name: &String| {
            let place = fields.iter().position(|field| field == name);
            place.is_some_and(|place| held[place].is_none()) && collection.tables.iter().all(|table| table.field != *name)
        };
        if page.columns.is_none() && shown.row.iter().any(|(name, _)| late(name)) {
            return Err(Reason::PageUnported);
        }
        if !collection.tables.is_empty() && !bounded_json_with_reserve(&J::Obj(shown.row.clone()), 0) {
            return Err(Reason::PageUnported);
        }
        parts.push(shown);
    }
    query.proved(&parts)?;

    // `LINKS_WITHOUT_PAGE_MAX_BYTES`, of which a flat page keeps room for two copies.
    let links = collection.fields.iter().any(|(_, spec)| spec.is_link());
    let room = limits.response_bytes - if links { limits.links_reserve / 2 } else { 0 };
    let mut kept = within(&parts, limits.response_bytes);
    if kept == 0 && !parts.is_empty() {
        return Err(Reason::PageUnported);
    }
    let (sources, continuation, text) = loop {
        let continuation = match offset + kept {
            next if next < found.matched => J::Str(minted(next).ok_or(Reason::PageUnported)?),
            _ => J::Null,
        };
        let sources = sources_of(collection, &parts[..kept], true);
        let rows = parts[..kept].iter().map(|part| J::Obj(part.row.clone())).collect();
        let text = rendered(collection, &page.query, &sources, rows, J::Null)?;
        if text.len() <= room {
            break (sources, continuation, text);
        }
        if kept <= 1 {
            return Err(Reason::PageUnported);
        }
        kept = (kept - 1).min(kept * room / text.len()).max(1);
    };

    // The columns that the caller names, or those of the leading rows, in the order in which those show them.
    let measured = |name: &&str| collection.field(name).is_some_and(|spec| spec.unit.is_some());
    let mut names: Vec<&str> = Vec::new();
    if let Some(columns) = page.columns {
        for name in columns.iter().map(String::as_str).filter(measured) {
            if !names.contains(&name) {
                names.push(name);
            }
        }
    } else {
        let mut first: Vec<(usize, &str)> =
            fields.iter().zip(&held).filter_map(|(name, place)| Some(((*place)?, *name))).collect();
        first.sort_by_key(|(place, _)| *place);
        names.extend(first.into_iter().map(|(_, name)| name).filter(measured));
    }
    let unit = |name| Some((name, collection.field(name).and_then(|spec: &Spec| spec.unit.as_deref())?));
    let units = units_of(names.into_iter().filter_map(unit), &query.state.units);

    let mut rows = Vec::with_capacity(kept);
    for part in &parts[..kept] {
        let mut row = with_id(collection, part);
        query.mark(collection, part, &mut row)?;
        rows.push(J::Obj(row));
    }
    let reply =
        reply_of(collection, &collection.snapshot, rows, sources, found.matched, continuation, J::Null, page.query);
    let reply = reply.into_iter().chain(units).chain([("rendered", J::Str(text))]);
    Ok((J::obj(reply), records_of(collection, &parts[..kept])))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a page that ends a row before Python's or after it.
    #[test]
    fn a_page_holds_the_leading_rows_whose_list_is_within_the_cap() {
        let part = |note: &str| Shown {
            row_version: 1,
            row: vec![("note".to_owned(), J::str(note))],
            source: Default::default(),
            changed: String::new(),
            bounded: false,
        };
        let rows = [part("a"), part("\u{e9}"), part("cc"), part("d")];
        let two = "[{\"note\":\"a\"},{\"note\":\"\u{e9}\"}]".len();
        assert_eq!([0, two - 1, two, two + 13, two + 14, usize::MAX].map(|cap| within(&rows, cap)), [0, 1, 2, 2, 3, 4]);
    }
}
