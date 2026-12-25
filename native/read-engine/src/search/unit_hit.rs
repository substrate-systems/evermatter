//! A unit as a reader names it: its address, which recall and search give it alike.

use rusqlite::OptionalExtension;

use crate::protocol::Reason;
use crate::read::Reader;
use crate::sha256;

use super::units::{Page, Unit};

/// The bytes that the store holds of the page at `path`: their digest, and the revision that wrote them.
pub struct Image<'a> {
    pub path: &'a str,
    pub hash: &'a str,
    pub revision: i64,
}

/// Where a reader finds a unit.
pub struct Address {
    /// The page's own reference with the anchor behind it.
    pub reference: String,
    pub anchor: String,
}

/// The address of a unit of `page`, whose own reference is `parent`. None when the address belongs to a unit that held
/// it before.
pub fn address(
    reader: &Reader,
    page: &Page,
    unit: &Unit,
    parent: &str,
    image: &Image,
) -> Result<Option<Address>, Reason> {
    let Image { path, hash, revision } = image;
    if page.units.iter().filter(|other| unit.anchor.is_some() && other.anchor == unit.anchor).count() > 1 {
        // Two units with one name have no address each.
        return Err(Reason::PageUnported);
    }
    let anchor = match &unit.anchor {
        Some(anchor) => anchor.clone(),
        None => {
            let bound = format!("{}\0{hash}\0{revision}", unit.fingerprint);
            format!("unit-{}", sha256::hex_digest(bound.as_bytes()))
        }
    };
    let reference = format!("{parent}#{}", quoted(&anchor));
    if unit.anchor.is_some() && shadowed(reader, path, parent, &anchor, &reference)? {
        return Ok(None);
    }
    Ok(Some(Address { reference, anchor }))
}

/// Whether an address belongs to a unit that held it before (`unit_anchors.shadowed_refs`).
fn shadowed(reader: &Reader, path: &str, parent: &str, anchor: &str, reference: &str) -> Result<bool, Reason> {
    let held: Option<(String, Option<String>, String)> = {
        reader
            .conn
            .prepare_cached(
                "SELECT u.parent_path, u.parent_ref, u.anchor FROM store_unit_aliases a \
                 JOIN store_unit_ids u ON u.id = a.unit_id WHERE a.old_ref IN (?, ?)",
            )
            .and_then(|mut statement| {
                statement
                    .query_row(spellings(reference), |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))
                    .optional()
            })
            .map_err(reader.fail(Reason::StoreError))?
    };
    Ok(held.is_some_and(|(held, by, name)| {
        held != path || by.is_some_and(|by| rest(&by) != rest(parent)) || name != anchor
    }))
}

/// `urllib.parse.quote` with no safe character.
fn quoted(anchor: &str) -> String {
    let mut out = String::new();
    for byte in anchor.bytes() {
        if byte.is_ascii_alphanumeric() || b"_.-~".contains(&byte) {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

/// A reference without its scheme (`context_refs.stored`).
fn rest(reference: &str) -> &str {
    reference.split_once("://").map_or(reference, |(_, rest)| rest)
}

/// Both spellings of a reference.
fn spellings(reference: &str) -> [String; 2] {
    ["exomem", "evermatter"].map(|scheme| format!("{scheme}://{}", rest(reference)))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches an address that no longer opens the unit: Python writes every byte outside the plain set as an escape.
    #[test]
    fn an_anchor_is_escaped_as_python_does() {
        assert_eq!(quoted("who is-it_a.b~c/d é"), "who%20is-it_a.b~c%2Fd%20%C3%A9");
    }
}
