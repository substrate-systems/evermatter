//! The page as a context shows it: its text up to a bound, its sources, what it replaces and what the log says of it.

use rusqlite::OptionalExtension;

use crate::connect::graph::View;
use crate::connect::{front, Front};
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{self, py_strip, Identity};
use crate::search::pages::Page;
use crate::units::python_str;
use crate::yaml::Y;

/// Behind a text that was cut.
const CUT: &str = "\n\n[truncated]";
/// How many entries of the log a context shows.
const ENTRIES: usize = 10;
/// The fields of a header that name evidence.
const EVIDENCE: [&str; 4] = ["evidence", "evidences", "evidence_paths", "evidence_file"];

pub struct Document {
    pub path: String,
    pub page: std::rc::Rc<Page>,
    pub header: Y,
    pub body: String,
    listed: Option<String>,
    /// The page's reference, when it alone has its id.
    pub reference: Option<String>,
}

impl Document {
    pub fn read(view: &View, path: &str) -> Result<Document, Reason> {
        let (reader, pages) = (view.reader, view.pages);
        let page = pages.page(path)?;
        let (body, _) = pages.body(path)?;
        let text: Vec<u8> = reader
            .conn
            .prepare_cached("SELECT body FROM store_pages WHERE path = ?")
            .and_then(|mut rows| rows.query_row([path], |row| row.get(0)))
            .map_err(reader.fail(Reason::StoreError))?;
        let text = String::from_utf8(text).map_err(|_| Reason::PageUnported)?.replace("\r\n", "\n").replace('\r', "\n");
        let header = match front(&text, reader.control)? {
            Front::Held(header @ Y::Map(_)) => header,
            Front::None => Y::Map(Vec::new()),
            Front::Held(_) | Front::Unread => return Err(Reason::PageUnported),
        };
        // A page of an original can hold readings, which a context leaves out of the text and says so.
        if page.part || view.state.readings.iter().any(|key| header.get(key).is_some()) {
            return Err(Reason::PageUnported);
        }
        let reference = match read::identity(&header, &reader.state.names.identity_keys)? {
            Identity::Missing => None,
            Identity::Valid(id) => {
                let (owners, whole) = reader.owners(&id)?;
                if !whole || owners.len() != 1 {
                    return Err(Reason::PageUnported);
                }
                Some(format!("{}{id}", reader.state.names.ref_prefix))
            }
        };
        let listed = pages.listed_type(path, &page)?.map(str::to_owned);
        Ok(Document { path: path.to_owned(), page, header, body, listed, reference })
    }

    /// `ParsedPage.status`.
    pub fn status(&self) -> Option<&str> {
        match self.header.get("status") {
            Some(Y::Str(status)) if !status.is_empty() => Some(status),
            _ => None,
        }
    }

    /// The document with its text up to `most` characters, and what the reply says of a cut.
    pub fn shown(&self, most: usize) -> (J, Option<String>) {
        let cut = self.body.char_indices().nth(most).map(|_| {
            let kept: String = self.body.chars().take(most - CUT.len()).collect();
            format!("{}{CUT}", kept.trim_end_matches(crate::fold::is_space))
        });
        let mut fields = vec![
            ("path", J::str(&self.path)),
            ("title", J::str(&self.page.title)),
            ("type", self.listed.as_ref().map_or(J::Null, J::str)),
            ("status", self.status().map_or(J::Null, J::str)),
            ("body", J::str(cut.as_ref().unwrap_or(&self.body))),
        ];
        fields.extend(self.reference.as_ref().map(|reference| ("ref", J::str(reference))));
        fields.extend(cut.as_ref().map(|_| ("body_truncated", J::Bool(true))));
        (J::obj(fields), cut.map(|_| format!("body capped at {most} characters: {}", self.path)))
    }

    /// The pages that some fields of the header name.
    fn named(&self, fields: &[&str]) -> Result<J, Reason> {
        let mut named = Vec::new();
        for field in fields {
            if let Some(value) = self.header.get(field) {
                values(value, &mut named)?;
            }
        }
        Ok(J::Arr(named.into_iter().map(J::Str).collect()))
    }

    pub fn provenance(&self) -> Result<J, Reason> {
        Ok(J::obj([
            ("path", J::str(&self.path)), ("sources", self.named(&["sources"])?), ("evidence", self.named(&EVIDENCE)?),
        ]))
    }

    pub fn supersession(&self) -> Result<J, Reason> {
        Ok(J::obj([
            ("path", J::str(&self.path)),
            ("status", self.status().map_or(J::Null, J::str)),
            ("supersedes", self.named(&["supersedes"])?),
            ("superseded_by", self.named(&["superseded_by"])?),
        ]))
    }

    /// The newest entries that the log has for the page (`vault.read_log_entries`).
    pub fn history(&self, view: &View) -> Result<Vec<J>, Reason> {
        let reader = view.reader;
        let log: Option<Vec<u8>> = reader
            .conn
            .prepare_cached("SELECT body FROM store_pages WHERE path = ?")
            .and_then(|mut rows| rows.query_row([&view.state.log], |row| row.get(0)).optional())
            .map_err(reader.fail(Reason::StoreError))?;
        let log = String::from_utf8(log.unwrap_or_default()).map_err(|_| Reason::PageUnported)?;
        let title = self.path.strip_suffix(".md").unwrap_or(&self.path);
        let title = title.strip_prefix(&reader.state.vault.managed_prefix).unwrap_or(title);
        let mut entries = read::history::entries(&log, title)?;
        entries.truncate(ENTRIES);
        Ok(entries)
    }
}

/// `memory_context._link_values`: every text of a value once, a link by its page.
fn values(value: &Y, named: &mut Vec<String>) -> Result<(), Reason> {
    match value {
        Y::Seq(items) => items.iter().try_for_each(|item| values(item, named)),
        Y::Map(entries) => entries.iter().try_for_each(|(_, item)| values(item, named)),
        value => {
            let Some(text) = python_str(value)? else { return Ok(()) };
            let text = py_strip(&text);
            let link = text.strip_prefix("[[").filter(|_| text.ends_with("]]"));
            // The marks of `[[]` and of `[[]]` share their characters, or hold nothing.
            let page = link.map(|rest| rest.strip_suffix("]]").unwrap_or_default());
            let page = page.map_or(text, |page| page.split('|').next().unwrap_or(page));
            if !page.is_empty() && !named.iter().any(|known| known == page) {
                named.push(page.to_owned());
            }
            Ok(())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a list in a list that is read as one text, a link that keeps its label, and a name given twice.
    #[test]
    fn a_header_names_each_page_once() {
        let of = |value: Y| {
            let mut named = Vec::new();
            values(&value, &mut named).map(|()| named)
        };
        let text = |text: &str| Y::Str(text.to_owned());
        let nested = Y::Seq(vec![Y::Seq(vec![text("Oak")]), text(" [[Oak|the oak]] "), Y::Null, text(""), Y::Int(7)]);
        assert_eq!(of(nested), Ok(vec!["Oak".to_owned(), "7".to_owned()]));
        assert_eq!(of(text("[[]]")), Ok(Vec::new()));
        assert_eq!(of(text("[[]")), Ok(vec!["[[]".to_owned()]));
        assert_eq!(of(Y::Float(1.5)), Err(Reason::PageUnported));
    }
}
