//! A missing row is decidable in the store snapshot. Failure to prove a page, by contrast, can
//! mean a cold index, another spelling or an access decision, and must still go back to Python.

use std::collections::BTreeMap;

use super::{fold, links, read, Query, Reason, Shown, J};

/// `structured_collections.RECORD_NAMESPACE`.
const RECORD: &str = "record/";
/// `structured_collections.PLAN_NAMESPACE`.
const PLAN: &str = "plan/";
/// `structured_collections._MAX_ITEM_KEY_BYTES`.
const KEY_BYTES: usize = 512;
/// `record_formats._MAX_OBSERVED_VALUES`.
const VALUES: usize = 20;
/// `record_formats._MAX_OBSERVED_VALUE_CHARS`.
const CHARS: usize = 120;
/// `record_governance._LISTED_TEXT_BYTES`.
const BYTES: usize = 2048;
/// `record_governance._LINKS_WITHOUT_PAGE_NOTE`.
const NOTE: &str = "These saved link values did not resolve to a page or row in this read, so they show the text that was saved. A title or path among them links by itself once exactly one page you can open matches it; a ref to a deleted page stays text.";

/// The first row showing each unresolved text. A shorter page must lose the notes of its discarded rows.
#[derive(Default)]
pub(super) struct Notes(BTreeMap<String, usize>);

impl Notes {
    pub(super) fn collect(query: &Query, parts: &[Shown]) -> Result<Self, Reason> {
        let mut notes = Self::default();
        for (index, part) in parts.iter().enumerate() {
            for (_, value) in &part.row {
                notes.visit(query, index, value)?;
            }
        }
        Ok(notes)
    }

    fn visit(&mut self, query: &Query, index: usize, value: &J) -> Result<(), Reason> {
        match value {
            J::Obj(fields) => fields.iter().try_for_each(|(_, item)| self.visit(query, index, item)),
            J::Arr(items) => items.iter().try_for_each(|item| self.visit(query, index, item)),
            J::Str(text) => {
                let text = text.trim_matches(fold::is_space);
                if self.0.contains_key(text) {
                    return Ok(());
                }
                match query.proved_values([value].into_iter()) {
                    Err(Reason::ProjectedLinks) if absent(query, text)? => {
                        self.0.insert(text.to_owned(), index);
                        Ok(())
                    }
                    result => result,
                }
            }
            _ => Ok(()),
        }
    }

    /// `record_governance.links_without_page` counts distinct texts before cutting the list.
    pub(super) fn shown(&self, rows: usize) -> Option<(&'static str, J)> {
        let shown = self.0.iter().filter(|(_, first)| **first < rows);
        let count = shown.clone().count();
        if count == 0 {
            return None;
        }
        let mut listed = Vec::new();
        let mut spent = 0;
        for (text, _) in shown.take(VALUES) {
            let mut chars = text.chars();
            let mut cut: String = chars.by_ref().take(CHARS).collect();
            if chars.next().is_some() {
                cut.push('…');
            }
            let value = J::Str(cut);
            spent += value.canonical().len();
            if spent > BYTES {
                break;
            }
            listed.push(value);
        }
        Some(("links_without_page", J::obj([
            ("values", J::Arr(listed)), ("count", J::Int(count as i64)), ("note", J::str(NOTE)),
        ])))
    }
}

/// A canonical row reference never falls through to the page resolver. An existing row may be
/// withheld, so only absence of the key itself proves a miss.
fn absent(query: &Query, text: &str) -> Result<bool, Reason> {
    let Some(row) = text.strip_prefix(links::SCHEMES[1]) else { return Ok(false) };
    let target = row.strip_prefix(RECORD).or_else(|| row.strip_prefix(PLAN));
    let Some((id, key)) = target.and_then(|rest| rest.split_once('/')) else { return Ok(false) };
    if !read::canonical_uuid(id) || key.is_empty() || key.len() > KEY_BYTES || links::quoted(key) != key {
        return Ok(false);
    }
    query.exists("SELECT 1 FROM items WHERE collection_id=? AND item_key=?", [id, key]).map(|found| !found)
}
