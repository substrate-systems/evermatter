//! What an anchor's current state is (`working_set_state.current_state_for`): a statement and where it stands.

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::protocol::Reason;
use crate::read::Reader;
use crate::records::header_value;
use crate::search::pages::Pages;
use crate::search::rank;
use crate::yaml::Y;

use super::anchors::Anchor;
use super::map::{length, State};
use super::text::unlinked;

/// `read_engine_recall_state._states`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The anchor kinds whose state is a page that they name.
    canonical_kinds: Vec<String>,
    /// The page property that names it.
    canonical_field: String,
    stateful_kinds: Vec<String>,
    /// The page properties that hold a state, most specific first.
    fields: Vec<String>,
    /// The spellings of the canonical statuses whose class is live.
    live: Vec<String>,
    /// The spellings of every canonical status.
    statuses: Vec<String>,
    statement_chars: i64,
    profile: String,
    note: String,
}

pub struct States<'a> {
    pub reader: &'a Reader<'a>,
    pub pages: &'a Pages<'a>,
    pub rules: &'a Rules,
    /// Whether some Records collection is held in files, which only Python queries.
    pub filed: bool,
}

impl States<'_> {
    pub fn of(&self, anchor: &Anchor) -> Result<Option<State>, Reason> {
        if self.rules.canonical_kinds.contains(&anchor.kind) {
            return self.canonical(anchor);
        }
        if !self.rules.stateful_kinds.contains(&anchor.kind) {
            return Ok(None);
        }
        // A collection that the store holds gives no state outside a write.
        if self.filed {
            return Err(Reason::CollectionShape);
        }
        match self.profile(anchor)? {
            Some(state) => Ok(Some(state)),
            None => self.neighbour(anchor),
        }
    }

    /// A page that names its current page is left to Python; one that names none has no state.
    fn canonical(&self, anchor: &Anchor) -> Result<Option<State>, Reason> {
        if !anchor.path.ends_with(".md") {
            return Ok(None);
        }
        match self.frontmatter(&anchor.path)? {
            Some(page) if page.contains_key(&self.rules.canonical_field) => Err(Reason::PageUnported),
            _ => Ok(None),
        }
    }

    fn profile(&self, anchor: &Anchor) -> Result<Option<State>, Reason> {
        if !anchor.path.ends_with(".md") {
            return Ok(None);
        }
        let Some(page) = self.frontmatter(&anchor.path)? else {
            return Ok(None);
        };
        for name in &self.rules.fields {
            let value = match page.get(name) {
                None | Some(Value::Null | Value::Array(_) | Value::Object(_)) => continue,
                // The store writes a date as text, and Python reads no state from a date.
                Some(Value::String(text)) if text.starts_with(|c: char| c.is_ascii_digit()) => {
                    return Err(Reason::PageUnported)
                }
                Some(Value::String(text)) => text.trim_matches(crate::search::query::space).to_owned(),
                Some(Value::Bool(value)) => (if *value { "True" } else { "False" }).to_owned(),
                Some(Value::Number(value)) if value.is_i64() || value.is_u64() => value.to_string(),
                Some(Value::Number(_)) => return Err(Reason::PageUnported),
            };
            if !value.is_empty() {
                return Ok(Some(State {
                    statement: self.bounded(&format!("{name}: {value}")),
                    as_of: Some(written(page.get("updated"))?),
                    source: Some(self.rules.profile.clone()),
                    path: Some(anchor.path.clone()),
                }));
            }
        }
        Ok(None)
    }

    /// The newest live page that the anchor is linked to.
    fn neighbour(&self, anchor: &Anchor) -> Result<Option<State>, Reason> {
        let mut best: Option<(String, String, &str)> = None;
        for path in anchor.neighbourhood.iter().filter(|path| path.ends_with(".md")) {
            let Some(page) = self.frontmatter(path)? else {
                continue;
            };
            if !self.live(page.get("status"))? {
                continue;
            }
            let updated = written(page.get("updated"))?;
            let title = match written(page.get("title"))? {
                // The heading of the page, or its file's name.
                title if title.is_empty() => self.pages.page(path)?.title.clone(),
                title => title,
            };
            let title = title.trim_matches(crate::search::query::space);
            if !title.is_empty() && best.as_ref().is_none_or(|best| updated > best.0) {
                best = Some((updated, title.to_owned(), path));
            }
        }
        Ok(best.map(|(updated, title, path)| State {
            statement: self.bounded(&format!("latest active note: {title}")),
            as_of: Some(updated),
            source: Some(self.rules.note.clone()),
            path: Some(path.to_owned()),
        }))
    }

    /// A page's properties, None for a page that the vault no longer has. A page without front matter has none of them.
    pub(super) fn frontmatter(&self, path: &str) -> Result<Option<serde_json::Map<String, Value>>, Reason> {
        if self.pages.in_layer(path)? {
            return self.manifest(path).map(Some);
        }
        let text = match self.reader.page_frontmatter(path)? {
            None => return Ok(None),
            Some(None) => return Ok(Some(Map::new())),
            Some(Some(text)) => text,
        };
        match serde_json::from_str(&text) {
            Ok(Value::Object(page)) => Ok(Some(page)),
            _ => Err(Reason::PageUnported),
        }
    }

    /// The properties of a collection's manifest that a state can name. The state of any other page of a collection is
    /// in its row, which Python reads.
    fn manifest(&self, path: &str) -> Result<Map<String, Value>, Reason> {
        let text = self.pages.manifest_text(path)?;
        let named = [self.rules.canonical_field.as_str(), "status", "title", "updated"];
        let mut found = Map::new();
        for name in self.rules.fields.iter().map(String::as_str).chain(named) {
            let Some(value) = header_value(&text, name).ok_or(Reason::PageUnported)? else { continue };
            let value = match value {
                Y::Null => Value::Null,
                Y::Bool(value) => value.into(),
                Y::Int(value) => value.into(),
                Y::Str(text) => text.into(),
                // A day is written alike as a property and as a date of Python's. An instant is not.
                Y::Time(day) if day.len() == 10 => day.into(),
                Y::Seq(_) => Value::Array(Vec::new()),
                Y::Map(_) => Value::Object(Map::new()),
                Y::Float(_) | Y::Time(_) => return Err(Reason::PageUnported),
            };
            found.insert(name.to_owned(), value);
        }
        Ok(found)
    }

    /// `Basis.classify(...).live`. A status that the shipped set lacks refuses: the vault's own set decides it.
    pub fn live(&self, status: Option<&Value>) -> Result<bool, Reason> {
        let text = match status {
            None | Some(Value::Null) => return Ok(true),
            Some(Value::String(text)) => text,
            Some(_) => return Err(Reason::PageUnported),
        };
        if text.trim_matches(crate::search::query::space).is_empty() {
            return Ok(true);
        }
        let token = rank::registry_token(text)?;
        if !self.rules.statuses.contains(&token) {
            return Err(Reason::PageUnported);
        }
        Ok(self.rules.live.contains(&token))
    }

    /// `_served_state` of a `bounded_statement`.
    fn bounded(&self, text: &str) -> String {
        if length(text) <= self.rules.statement_chars {
            return unlinked(text);
        }
        let cut: String = text.chars().take(self.rules.statement_chars as usize).collect();
        let kept = match cut.rfind("[[") {
            Some(open) if !cut[open..].contains("]]") => cut[..open].trim_end_matches(crate::search::query::space),
            _ => &cut,
        };
        unlinked(kept)
    }
}

/// `str(value or "")` of a property that is text or absent.
fn written(value: Option<&Value>) -> Result<String, Reason> {
    match value {
        None | Some(Value::Null) => Ok(String::new()),
        Some(Value::String(text)) => Ok(text.clone()),
        Some(_) => Err(Reason::PageUnported),
    }
}
