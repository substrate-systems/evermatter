//! The fields that a save adds to its collection: their types, the manifest that declares them, and the cells of a row
//! that holds them (`automatic_collection.fields_to_add`, `with_added_fields`, `native_rows.encode_row`).
//!
//! The manifest and its published page are edited in place, so every other byte stays. A layout or a name that would
//! need the writer of YAML itself goes back to Python.

use rusqlite::types::Value as Cell;
use rusqlite::Connection;

use super::values;
use crate::calendar::iso_date;
use crate::json::J;
use crate::rows::Layout;
use crate::save::Refusal;
use crate::yaml::{self, Mode, Y};

/// The longest name that is written here. PyYAML breaks a long one, and writes a longer one in another form.
const MAX_NAME_BYTES: usize = 60;
const SCHEMA: &str = "item_schema";
const FIELDS: &str = "fields";
/// The indent of a field in a page that Python rendered.
const RENDERED_INDENT: usize = 4;

/// A new field: its name and its type.
pub type Added = (String, &'static str);

/// `automatic_collection._field_type` of a value that has one by itself.
pub fn type_of(value: &J) -> Option<&'static str> {
    match value {
        J::Bool(_) => Some("boolean"),
        J::Int(_) | J::Float(_) => Some("number"),
        J::Str(text) => Some(if iso_date(text).is_some_and(|day| day.iso() == *text) { "date" } else { "string" }),
        _ => None,
    }
}

/// Whether PyYAML writes the name as it is, on one line.
pub fn is_plain(name: &str) -> bool {
    let is_part = |part: &str| !part.is_empty() && part.chars().all(|letter| letter.is_ascii_alphanumeric() || matches!(letter, '_' | '-'));
    name.len() <= MAX_NAME_BYTES
        && name.starts_with(|letter: char| letter.is_ascii_alphabetic() || letter == '_')
        && name.split(' ').all(is_part)
        && matches!(yaml::resolve(name), Ok(Y::Str(text)) if text == name)
}

/// The header of a manifest, with what comes before it and after it. The line break before the closing line is not the
/// header's (`vault._FM_PATTERN`).
fn split(manifest: &str) -> Option<(&str, &str, &str)> {
    let open = ["---\n", "---\r\n"].into_iter().find(|open| manifest.starts_with(open))?.len();
    let mut at = open;
    for line in manifest[open..].split_inclusive('\n') {
        if line.trim_end_matches(['\r', '\n']) == "---" {
            let header = manifest[open..at].strip_suffix('\n')?;
            let header = header.strip_suffix('\r').unwrap_or(header);
            return Some((&manifest[..open], header, &manifest[open + header.len()..]));
        }
        at += line.len();
    }
    None
}

/// The header of a manifest as YAML, whichever way its lines end.
pub fn header(manifest: &str) -> Option<Vec<(String, Y)>> {
    let (_, header, _) = split(manifest)?;
    if let Ok(Y::Map(entries)) = yaml::parse(&header.replace("\r\n", "\n"), Mode::Frontmatter) { Some(entries) } else { None }
}

/// Where in `header` the next key after the fields starts, or its end, and the indent of a field. A comment or an empty
/// line after the last field stays above that place.
fn end_of_fields(header: &str) -> Option<(usize, usize)> {
    let (mut at, mut is_in_schema, mut above, mut indent) = (0, false, None, None);
    for whole in header.split_inclusive('\n') {
        let line = whole.trim_end_matches(['\r', '\n']);
        let text = line.trim_start_matches(' ');
        let (depth, start) = (line.len() - text.len(), at);
        at += whole.len();
        if text.is_empty() || text.starts_with('#') {
            continue;
        }
        if let Some(above) = above {
            // The first field sets the indent of all.
            if depth <= above {
                return Some((start, indent?));
            }
            if depth < *indent.get_or_insert(depth) {
                return Some((start, indent?));
            }
        } else if depth == 0 {
            is_in_schema = yaml::split_key(text).is_ok_and(|(key, _)| key == SCHEMA);
        } else if is_in_schema && yaml::split_key(text).is_ok_and(|(key, rest)| key == FIELDS && rest.trim().is_empty()) {
            above = Some(depth);
        }
    }
    Some((header.len(), indent?))
}

/// `automatic_collection.with_added_fields`: the manifest with one declaration for each new field below its last one.
/// None where the fields cannot be added in place, or where the result would say anything else too.
pub fn declared(manifest: &str, added: &[Added]) -> Option<String> {
    let (before, front, after) = split(manifest)?;
    let (at, indent) = end_of_fields(front)?;
    let end = if front.contains("\r\n") { "\r\n" } else { "\n" };
    let indent = " ".repeat(indent);
    let entries: String = added.iter().map(|(name, kind)| format!("{indent}{name}:{end}{indent}  type: {kind}{end}")).collect();
    let revised = if at < front.len() {
        format!("{}{entries}{}", &front[..at], &front[at..])
    } else if front.ends_with('\n') {
        format!("{front}{entries}")
    } else {
        format!("{front}{end}{}", entries.strip_suffix(end)?)
    };
    let revised = format!("{before}{revised}{after}");

    let mut expected = header(manifest)?;
    let (_, Y::Map(schema)) = expected.iter_mut().find(|(name, _)| name == SCHEMA)? else { return None };
    let (_, Y::Map(fields)) = schema.iter_mut().find(|(name, _)| name == FIELDS)? else { return None };
    let spec = |kind: &str| Y::Map(vec![("type".to_owned(), Y::Str(kind.to_owned()))]);
    fields.extend(added.iter().map(|(name, kind)| (name.clone(), spec(kind))));
    (header(&revised)? == expected).then_some(revised)
}

/// The page that Python renders of the revised manifest, from the page that it published of the one before
/// (`views.manifest_view`). `stamps` are the version and the hash of the manifest that the page says, before and after.
pub fn page(published: &str, added: &[Added], stamps: [(i64, &str); 2]) -> Option<String> {
    let [before, after] = stamps.map(|(version, hash)| {
        let hash = hash.get(..12)?;
        // Digits alone are a number to YAML, and PyYAML quotes them.
        let is_text = matches!(yaml::resolve(hash), Ok(Y::Str(_)));
        Some(format!("\n  v: {version}\n  h: {}", if is_text { hash.to_owned() } else { format!("'{hash}'") }))
    });
    let (open, front, rest) = split(published)?;
    let front = front.strip_suffix(before?.as_str())?;
    let (at, indent) = end_of_fields(front)?;
    let entries: String = added.iter().map(|(name, kind)| format!("    {name}:\n      type: {kind}\n")).collect();
    // The stamp of the page follows the schema, so the fields never end the header.
    (indent == RENDERED_INDENT && at < front.len())
        .then(|| Some(format!("{open}{}{entries}{}{}{rest}", &front[..at], &front[at..], after?)))?
}

/// The cells of a row. A field that the layout lacks has no column, so its value joins the others of its kind in the
/// last cell, and the first counts them all.
pub fn cells(conn: &Connection, layout: &Layout, row: &[(String, J)]) -> Result<Vec<Cell>, Refusal> {
    let has_column = |(name, _): &(String, J)| layout.fields().contains(name);
    let (kept, beside): (Vec<_>, Vec<_>) = row.iter().cloned().partition(has_column);
    let mut cells = values::cells(conn, layout, &kept)?;
    if !beside.is_empty() {
        let size = J::Obj(row.to_vec()).canonical().len();
        cells[0] = Cell::Integer(size as i64);
        cells.pop();
        cells.push(Cell::Text(J::Obj(beside).canonical()));
    }
    Ok(cells)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::letters::{answered, end_no_reader};

    fn added() -> Vec<Added> {
        vec![("draught".to_owned(), "number"), ("last seen".to_owned(), "date")]
    }

    #[test]
    fn a_letter_of_several_bytes_ends_no_reader_of_a_manifest() {
        const DECLARED: &str = "item_schema:\n  fields:\n    vessel: {type: string}\n  natural_key: [vessel]\n";
        end_no_reader(&[
            ("is_plain", &|text| answered(is_plain(text))),
            ("header", &|text| answered(header(&format!("---\n{DECLARED}{text}\n---\n")))),
            ("declared", &|text| answered(declared(&format!("---\n{DECLARED}{text}\n---\n"), &added()))),
            ("declared after", &|text| answered(declared(&format!("---\ntitle: {text}\n{DECLARED}---\n"), &added()))),
            ("declared alone", &|text| answered(declared(text, &added()))),
        ]);
    }

    /// `automatic_collection.with_added_fields` made each text. Another one gives the manifest another hash.
    #[test]
    fn a_manifest_keeps_every_byte_but_the_new_lines() {
        const NEW: &str = "    draught:\n      type: number\n    last seen:\n      type: date\n";
        let schema = "---\ntitle: A # the first\nitem_schema:\n  fields:\n    # The name.\n    vessel: {type: string}\n";
        let cases = [
            // The comments and the empty line after the last field stay above the new ones.
            ("    # No more.\n\n", "  natural_key: [vessel]\n---\nText.\n"),
            ("    # No more.\n# Nor here.\n", "views: {}\n---\n"),
            ("    note:\n      type: enum\n      enum:\n      - a\n", "  natural_key:\n  - vessel\n---\n"),
        ];
        for (kept, rest) in cases {
            let manifest = format!("{schema}{kept}{rest}");
            assert_eq!(declared(&manifest, &added()).as_deref(), Some(format!("{schema}{kept}{NEW}{rest}").as_str()));
            let (manifest, revised) = (manifest.replace('\n', "\r\n"), format!("{schema}{kept}{NEW}{rest}").replace('\n', "\r\n"));
            assert_eq!(declared(&manifest, &added()), Some(revised));
        }
        // At the end of the header, with an empty line there and without one.
        assert_eq!(declared(&format!("{schema}---\n"), &added()), Some(format!("{schema}{NEW}---\n")));
        assert_eq!(declared(&format!("{schema}\n---\n"), &added()), Some(format!("{schema}{NEW}\n---\n")));
    }

    #[test]
    fn a_manifest_that_has_no_line_for_a_field_is_refused() {
        for schema in ["  fields: {vessel: {type: string}}", "  fields: {}", "  natural_key: [vessel]",
                       "  fields:\n    vessel: {type: string, description: \"a\n  b\"}"] {
            assert_eq!(declared(&format!("---\nitem_schema:\n{schema}\n---\n"), &added()), None, "{schema}");
        }
    }

    #[test]
    fn a_name_that_yaml_would_write_otherwise_is_refused() {
        for name in ["draught", "last seen", "_x", "y", "mean-low"] {
            assert!(is_plain(name), "{name}");
        }
        let long = "a".repeat(MAX_NAME_BYTES + 1);
        for name in ["Größe", "yes", "No", "null", "1", "2026-01-01", "a: b", "a #b", " a", "a ", "a  b", "-", "=", "<<", "~", "", "a.b", &long] {
            assert!(!is_plain(name), "{name}");
        }
    }

    #[test]
    fn a_value_has_the_type_that_python_gives_it() {
        let cases = [
            (J::Bool(true), Some("boolean")), (J::Int(3), Some("number")), (J::Float(0.5), Some("number")),
            (J::str("2026-01-02"), Some("date")), (J::str("20260102"), Some("string")), (J::str("2026-W01-1"), Some("string")),
            (J::str("2026-02-30"), Some("string")), (J::str(""), Some("string")), (J::Null, None), (J::Arr(Vec::new()), None),
            (J::Obj(Vec::new()), None),
        ];
        for (value, kind) in cases {
            assert_eq!(type_of(&value), kind, "{value:?}");
        }
    }

    #[test]
    fn a_page_changes_in_the_new_fields_and_its_stamp() {
        let page_of = |new: &str, stamp: &str| {
            format!("---\ntitle: A\nitem_schema:\n  fields:\n    vessel:\n      type: string\n{new}  natural_key:\n  - vessel\n\
                     exomem_view:\n  s: a\n  i: b\n{stamp}\n---\n\nText.\n")
        };
        let new = "    draught:\n      type: number\n    last seen:\n      type: date\n";
        let hashes = ["0123456789ab-", "123456789012-"];
        let published = page_of("", "  v: 1\n  h: 0123456789ab");
        assert_eq!(page(&published, &added(), [(1, hashes[0]), (2, hashes[1])]), Some(page_of(new, "  v: 2\n  h: '123456789012'")));
        assert_eq!(page(&published, &added(), [(2, hashes[0]), (3, hashes[1])]), None);
    }
}
