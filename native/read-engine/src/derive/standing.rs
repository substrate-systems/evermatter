//! Whether a store's rows were derived under the rules that this engine derives by.

use rusqlite::Connection;

use super::inputs::Inputs;
use super::Refusal;

/// The limit of the rows of a store that records none: every release before the first that records it had this one.
const UNRECORDED_LIMIT: usize = 8;

/// Why a save of this store is Python's: until its last pass, a page here may hold a line that is a unit by today's limit
/// on the categories of a unit and that has no row yet.
pub fn behind(store: &Connection, inputs: &Inputs) -> rusqlite::Result<Option<Refusal>> {
    let marks = "SELECT (SELECT value FROM store_meta WHERE key = 'vault_store_category_limit'), \
                 EXISTS (SELECT 1 FROM store_meta WHERE key = 'vault_store_category_limit_pass')";
    let (recorded, is_open): (Option<String>, bool) = store.query_row(marks, [], |row| Ok((row.get(0)?, row.get(1)?)))?;
    let limit = recorded.map_or(Some(UNRECORDED_LIMIT), |text| text.parse().ok());
    let is_behind = is_open || limit != Some(inputs.max_categories);
    Ok(is_behind.then_some(Refusal("the store's rows follow another limit on the categories of a unit")))
}
