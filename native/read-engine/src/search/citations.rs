//! Whether a row of a collection cites a page (`page_citations.for_hits`). A page that none cites says so; the
//! list of rows that cite a page is not ported.

use crate::protocol::Reason;
use crate::read::Reader;

/// Whether this vault keeps collections whose rows can cite a page. Refuses when the index of their links does not
/// cover every link field yet, because no count is then known.
pub fn kept(reader: &Reader) -> Result<bool, Reason> {
    if !reader.has_table("collections")? || !reader.has_table("collection_manifests")? {
        return Ok(false);
    }
    let behind: bool = reader
        .conn
        .prepare_cached(
            "SELECT EXISTS(SELECT 1 FROM collections c JOIN collection_manifests m \
             ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version, \
             json_each(m.schema_json, '$.fields') f \
             WHERE 'link' IN (json_extract(f.value, '$.type'), json_extract(f.value, '$.items.type')) \
             AND NOT EXISTS(SELECT 1 FROM item_reference_state s WHERE s.collection_id = c.collection_id \
             AND s.field_path = f.key AND s.target_id = '' AND s.ready = 1))",
        )
        .and_then(|mut statement| statement.query_row([], |row| row.get(0)))
        .map_err(reader.fail(Reason::Citations))?;
    if behind { Err(Reason::Citations) } else { Ok(true) }
}

/// Refuses when a row cites the page of this id.
pub fn uncited(reader: &Reader, id: &str) -> Result<(), Reason> {
    let cited: bool = reader
        .conn
        .prepare_cached(
            "SELECT EXISTS(SELECT 1 FROM item_reference_state s JOIN item_references r \
             ON r.collection_id = s.collection_id AND r.field_path = s.field_path AND r.match = 'memory:' || ? \
             WHERE s.target_id = '')",
        )
        .and_then(|mut statement| statement.query_row([id], |row| row.get(0)))
        .map_err(reader.fail(Reason::Citations))?;
    if cited { Err(Reason::Citations) } else { Ok(()) }
}
