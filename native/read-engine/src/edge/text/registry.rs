//! The overlay of a registry (`FixedPackAdapter.render`) and the versions of it that a save keeps
//! (`registry_history`).

use super::Body;
use crate::derive::pyjson::{dumps, UNICODE_COMPACT_SORTED};
use crate::derive::value::{load, Loaded, V};
use crate::derive::yaml_dump::safe_dump_unicode;
use crate::json::J;
use crate::model::PageRef;
use crate::save::Refusal;

/// `registry_history.NO_OVERRIDE`: what the version of a registry without an overlay holds.
pub const NO_OVERRIDE: &str = "schema_version: 1\n";
/// `registry_history._HEADER_PREFIX`.
const HEADER: &str = "# exomem-history: ";

/// The version of an overlay that a save replaces: a header line, then the text exactly as it was.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Kept {
    page: PageRef,
    of: PageRef,
    /// Where the kept text begins.
    from: usize,
    body: Body,
}

impl Kept {
    /// The version at `page` of the overlay `of`, whose text is `before`, or None where the vault has none.
    pub fn keep(page: PageRef, of: PageRef, header: &J, before: Option<&str>) -> Kept {
        let mut text = format!("{HEADER}{}\n", dumps(header, UNICODE_COMPACT_SORTED));
        let from = text.len();
        text.push_str(before.unwrap_or(NO_OVERRIDE));
        Kept { page, of, from, body: Body(text.into_bytes()) }
    }

    pub fn page(&self) -> &PageRef {
        &self.page
    }

    pub fn of(&self) -> &PageRef {
        &self.of
    }

    pub fn body(&self) -> &Body {
        &self.body
    }

    /// Whether these are the bytes that the store holds of the overlay.
    pub fn holds(&self, before: Option<&[u8]>) -> bool {
        self.body.0.get(self.from..) == Some(before.unwrap_or(NO_OVERRIDE.as_bytes()))
    }
}

/// `registry_history._split`: the text of a kept version without its header line.
pub fn split(kept: &str) -> &str {
    if !kept.starts_with(HEADER) {
        return kept;
    }
    kept.split_once('\n').map_or("", |(_, text)| text)
}

/// The text of `document`. Refuses one that does not read back as the same document.
pub fn rendered(document: &V) -> Result<String, Refusal> {
    let text = safe_dump_unicode(document)?;
    match load(&text)? {
        Loaded::Value { value, unique: true } if sorted(&value) == sorted(document) => Ok(text),
        _ => Err(Refusal::EdgeCheck),
    }
}

/// The overlay with this text.
pub fn overlay(text: &str) -> Body {
    Body(text.as_bytes().to_vec())
}

/// The value with the keys of its mappings in one order.
fn sorted(value: &V) -> V {
    match value {
        V::Seq(items) => V::Seq(items.iter().map(sorted).collect()),
        V::Map(entries) => {
            let mut entries: Vec<(V, V)> = entries.iter().map(|(key, value)| (key.clone(), sorted(value))).collect();
            entries.sort_by(|(one, _), (two, _)| one.as_str().cmp(&two.as_str()));
            V::Map(entries)
        }
        other => other.clone(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_version_keeps_the_text_as_it_was() {
        let page = |path: &str| PageRef::new(path).expect("a page");
        let header = J::obj([("why", J::str("a\nb é")), ("at", J::str("x"))]);
        let kept = |before| Kept::keep(page("_Schema/history/a/b.yaml"), page("_Schema/a.yaml"), &header, before);
        let text = "entries: {}\r\nschema_version: 1";
        let whole = String::from_utf8(kept(Some(text)).body().bytes().to_vec()).expect("text");
        assert_eq!(whole, format!("# exomem-history: {{\"at\":\"x\",\"why\":\"a\\nb é\"}}\n{text}"));
        assert_eq!(split(&whole), text);
        assert!(kept(Some(text)).holds(Some(text.as_bytes())) && !kept(Some(text)).holds(None));
        assert!(kept(None).holds(None) && !kept(None).holds(Some(text.as_bytes())));
        assert_eq!((split(text), split("# exomem-history: {}")), (text, ""));
    }
}
