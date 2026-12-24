//! The link values of a record row as the vault owner sees them (`record_governance._LinkProjector`). A link that
//! names a page or a row shows its text, with a reference in the current scheme. Python adds a note on each shown
//! text that names nothing. The port proves that a text names something, or leaves the reply to Python.

use std::cell::RefCell;
use std::collections::HashMap;

use rusqlite::{Connection, OptionalExtension};

use crate::fold::is_space;
use crate::json::J;
use crate::read;

/// Each of `context_refs.SCHEMES` as it stands before a reference. A store keeps a reference with the first one, and a
/// row shows the last one.
pub(crate) const SCHEMES: [&str; 2] = ["exomem://", "evermatter://"];
/// `memory_refs.NAMESPACE`.
pub(crate) const PAGE: &str = "memory/";
/// `structured_collections.parse_row_ref`: the namespace of a row's reference, and the collection type of its row.
const ROWS: [(&str, &str); 2] = [("record/", "records"), ("plan/", "planning")];

/// The link texts that one query read and that it has not proved yet.
#[derive(Default)]
pub(crate) struct Links {
    /// By the text that a row shows, whether Python reads every spelling of it as the port does.
    read: RefCell<HashMap<String, bool>>,
}

/// What decides whether a link names something that this caller can open.
pub(crate) struct Targets<'a> {
    pub conn: &'a Connection,
    /// `kbdir.managed_join("")`.
    pub managed: &'a str,
    /// The collections that the store owns.
    pub admitted: &'a [String],
    pub tombstones: &'a [String],
}

impl Links {
    /// The text that a row shows for a link.
    pub fn show(&self, text: &str) -> String {
        let shown = emitted(text);
        let bare = |text: &str| text.trim_matches(is_space).to_owned();
        // Python looks up the saved text without its blanks, and only a reference in lower case is canonical.
        let plain = bare(text) == text && (shown == text || SCHEMES.iter().any(|scheme| text.starts_with(scheme)));
        *self.read.borrow_mut().entry(bare(&shown)).or_insert(true) &= plain;
        shown
    }

    /// Whether each text of a shown row that equals a link which the query read names something, also when the text
    /// itself is no link: Python's note names the text then too (`LinkText.shown_in`).
    pub fn prove(&self, shown: &J, targets: &Targets) -> rusqlite::Result<bool> {
        let all = |mut values: Box<dyn Iterator<Item = &J> + '_>| {
            values.try_fold(true, |proved, value| Ok(proved && self.prove(value, targets)?))
        };
        match shown {
            J::Str(text) => {
                let text = text.trim_matches(is_space);
                let read = self.read.borrow().get(text).copied();
                let proved = match read {
                    None => true,
                    Some(plain) => plain && targets.name(text)?,
                };
                if proved {
                    self.read.borrow_mut().remove(text);
                }
                Ok(proved)
            }
            J::Arr(items) => all(Box::new(items.iter())),
            J::Obj(entries) => all(Box::new(entries.iter().map(|(_, value)| value))),
            _ => Ok(true),
        }
    }
}

/// What follows the scheme of a reference, whose letters may have any case (`context_refs.parse_ref`).
pub(crate) fn unschemed(text: &str) -> Option<&str> {
    SCHEMES.iter().find_map(|scheme| {
        let (head, rest) = text.split_at_checked(scheme.len())?;
        head.eq_ignore_ascii_case(scheme).then_some(rest)
    })
}

/// `context_refs.emitted`.
pub(crate) fn emitted(text: &str) -> String {
    spelled(text, SCHEMES[1])
}

/// `context_refs.stored`: a reference as the store keeps it, and any other text as it is.
pub(crate) fn stored(text: &str) -> String {
    spelled(text, SCHEMES[0])
}

fn spelled(text: &str, scheme: &str) -> String {
    unschemed(text).map_or_else(|| text.to_owned(), |rest| format!("{scheme}{rest}"))
}

impl Targets<'_> {
    /// Whether the text surely names a page or a row that the caller can open.
    fn name(&self, text: &str) -> rusqlite::Result<bool> {
        if let Some(rest) = text.strip_prefix(SCHEMES[1]) {
            if let Some(id) = rest.strip_prefix(PAGE) {
                return if read::canonical_uuid(id) { self.identified(id) } else { Ok(false) };
            }
            let row = ROWS.iter().find_map(|(namespace, kind)| Some((*kind, rest.strip_prefix(namespace)?)));
            return match row.and_then(|(kind, rest)| Some((kind, rest.split_once('/')?))) {
                Some((kind, (collection, key))) if read::canonical_uuid(collection) && !key.is_empty() && quoted(key) == key => {
                    self.row(kind, collection, key)
                }
                _ => Ok(false),
            };
        }
        let Some(key) = page_key(text) else {
            return Ok(false);
        };
        let page = format!("{key}.md");
        match self.placed(&page)? {
            Some(named) => Ok(named),
            None if key.starts_with(self.managed) => Ok(false),
            None => Ok(self.placed(&format!("{}{page}", self.managed))?.unwrap_or(false)),
        }
    }

    /// Whether exactly one page holds the id, and nothing that waits to be derived could change that.
    fn identified(&self, id: &str) -> rusqlite::Result<bool> {
        let mut statement = self
            .conn
            .prepare("SELECT path FROM identities WHERE status='valid' AND exomem_id=?")?;
        let paths = statement.query_map([id], |row| row.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
        let claimed: bool = self.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM store_derivation_queue WHERE operation='derive' AND claim=?)",
            [id],
            |row| row.get(0),
        )?;
        match paths.as_slice() {
            [path] if !claimed => Ok(self.placed(path)?.unwrap_or(false)),
            _ => Ok(false),
        }
    }

    /// Whether the page at a path is one that a link to the path names: it holds an id, so no page that left the path
    /// can claim the link. None when the store holds no page there.
    fn placed(&self, path: &str) -> rusqlite::Result<Option<bool>> {
        let found: Option<(Option<String>, bool)> = self
            .conn
            .query_row(
                "SELECT (SELECT exomem_id FROM identities WHERE path=p.path AND status='valid'),\
                 EXISTS(SELECT 1 FROM store_derivation_queue WHERE path=p.path AND operation='derive') \
                 FROM store_pages p WHERE p.path=?",
                [path],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?;
        Ok(found.map(|(id, waits)| match id {
            // A folder or a page that starts so is kept from some callers.
            Some(id) => !waits && !path.split('/').any(|part| part.starts_with(['.', '_'])) && self.open(&id, &[path]),
            None => false,
        }))
    }

    /// `row_labels.RowLabels._release`, where governance releases every row alike.
    fn row(&self, kind: &str, collection: &str, key: &str) -> rusqlite::Result<bool> {
        if !self.admitted.iter().any(|admitted| admitted == collection) {
            return Ok(false);
        }
        let found: Option<(String, String, Option<String>, bool)> = self
            .conn
            .query_row(
                "SELECT c.manifest_path,c.source_path,i.view_path,\
                 EXISTS(SELECT 1 FROM held_candidates WHERE collection_id=c.collection_id) \
                 FROM collections c JOIN items i ON i.collection_id=c.collection_id \
                 WHERE c.collection_id=? AND i.item_key=? AND c.type_name=? AND NOT c.derived",
                [collection, key, kind],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
            )
            .optional()?;
        Ok(found.is_some_and(|(manifest, source, file, held)| {
            let folder = manifest.rsplit_once('/').map_or("", |(folder, _)| folder);
            let places = [folder, &source, file.as_deref().unwrap_or(&source)];
            self.tombstones.is_empty() || (!held && self.open(collection, &places))
        }))
    }

    fn open(&self, id: &str, places: &[&str]) -> bool {
        untouched(self.tombstones, id, places)
    }
}

/// Whether no tombstone could name the id, one of the places or something that holds it. Python compares a path without
/// its percent escapes and backslashes, and folds its case, so a place that this reading cannot be sure of is touched.
pub(crate) fn untouched(tombstones: &[String], id: &str, places: &[&str]) -> bool {
    if tombstones.is_empty() {
        return true;
    }
    if places.iter().any(|place| place.is_empty() || !place.is_ascii() || place.contains(['%', '\\'])) {
        return false;
    }
    !tombstones.iter().any(|tombstone| {
        let path = tombstone.trim_end_matches('/');
        tombstone.contains(id)
            || places.iter().map(|place| place.to_ascii_lowercase()).any(|place| under(&place, path) || under(path, &place))
    })
}

/// Whether `inner` is the path `outer` or lies below it.
pub(crate) fn under(outer: &str, inner: &str) -> bool {
    inner.strip_prefix(outer).is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
}

/// The path that a link gives, without `.md`: `[[folder/page#anchor|alias]]`, or the bare path of a page. None for a
/// title, which Python resolves over all pages, and for a path that Python could read as another one.
fn page_key(text: &str) -> Option<&str> {
    let target = match text.strip_prefix("[[") {
        Some(rest) => {
            let inner = rest.strip_suffix("]]").filter(|inner| !inner.contains(['[', ']']))?;
            let (target, alias) = inner.split_once('|').unwrap_or((inner, ""));
            if alias.contains('|') {
                return None;
            }
            target.trim_matches(is_space).split('#').next()?.trim_end_matches(is_space)
        }
        None if text.contains(['[', ']', '#', '|']) => return None,
        None => text,
    };
    let key = target.strip_suffix(".md").unwrap_or(target);
    let sure = |part: &str| !part.is_empty() && part.trim_matches(is_space) == part && !part.ends_with('.');
    let plain = !key.contains(['%', '\\']) && !key.contains(char::is_control);
    (key.contains('/') && plain && key.split('/').all(sure)).then_some(key)
}

/// The reference of a row (`structured_collections._profile_item_ref`), or none for another type of collection.
pub(crate) fn row_ref(profile: &str, collection: &str, key: &str) -> Option<String> {
    let (namespace, _) = ROWS.iter().find(|(_, kind)| *kind == profile)?;
    read::canonical_uuid(collection).then(|| format!("{}{namespace}{collection}/{}", SCHEMES[1], quoted(key)))
}

/// A row's key or a unit's name as its reference spells it (`urllib.parse.quote(key, safe="")`).
pub(crate) fn quoted(key: &str) -> String {
    key.bytes()
        .map(|byte| match byte {
            b'0'..=b'9' | b'A'..=b'Z' | b'a'..=b'z' | b'_' | b'.' | b'-' | b'~' => char::from(byte).to_string(),
            _ => format!("%{byte:02X}"),
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_reference_shows_the_current_scheme_and_keeps_its_other_bytes() {
        assert_eq!(emitted("exomem://memory/AB c"), "evermatter://memory/AB c");
        assert_eq!(emitted("EXOMEM://x"), "evermatter://x");
        for other in ["evermatter://x", " exomem://x", "[[exomem://x]]", "exomem:/", "\u{e9}xomem://x", ""] {
            assert_eq!(emitted(other), other);
        }
    }

    #[test]
    fn a_link_gives_a_path_only_where_python_reads_the_same_one() {
        for (link, key) in [
            ("[[Notes/Quay]]", "Notes/Quay"),
            ("[[ Notes/Quay.md #Berths | the quay ]]", "Notes/Quay"),
            ("Notes/Old quay.md", "Notes/Old quay"),
        ] {
            assert_eq!(page_key(link), Some(key), "{link}");
        }
        for link in [
            "Quay", "[[Quay]]", "[[Notes/Quay|a|b]]", "[[Notes/Quay]] ", "[[/Notes/Quay]]", "[[Notes/Quay/]]",
            "[[Notes//Quay]]", "[[Notes/../Quay]]", "[[Notes/%51uay]]", "Notes\\Quay/x", "Notes/Quay#Berths", "[[]]", "",
        ] {
            assert_eq!(page_key(link), None, "{link}");
        }
    }

    #[test]
    fn a_tombstone_touches_what_holds_its_path_and_what_lies_below_it() {
        let gone = |path: &str| [path.to_owned()];
        assert!(untouched(&[], "7f3e", &["caf\u{e9}/%"]));
        assert!(untouched(&gone("notes/quayside"), "7f3e", &["Notes/Quay"]));
        for (path, place) in [
            ("notes/", "Notes/Quay"), ("notes/quay/old.md", "Notes/Quay"), ("x/7f3e", "Notes"), ("x", "caf\u{e9}"), ("x", ""),
        ] {
            assert!(!untouched(&gone(path), "7f3e", &[place]), "{path} {place}");
        }
    }
}
