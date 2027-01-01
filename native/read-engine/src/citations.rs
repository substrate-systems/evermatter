//! The rows and plan items that cite a page, which a page read shows as `cited_by`
//! (`page_citations.inbound_citations`). The engine reads a page only where no policy exists, so every collection
//! releases its rows whole and the reference index answers alone.

use std::collections::BTreeMap;

use rusqlite::Connection;
use serde::Deserialize;

use crate::cells::{Fault, Memo};
use crate::json::J;
use crate::links;
use crate::merged;
use crate::protocol::{Reason, Record};
use crate::records::header_text;
use crate::rows::Stored;
use crate::store::Control;

/// `commands._CITED_BY_LIMIT`.
pub(crate) const LISTED: usize = 10;
/// `query_engine.runtime._MAX_DECODE_BYTES`.
const MAX_LABEL_BYTES: usize = 256 * 1024;

/// What the index reads of a declared field. The other parts of a field change no citation.
#[derive(Deserialize)]
struct Field {
    #[serde(rename = "type")]
    kind: String,
    items: Option<Box<Field>>,
    relation: Option<String>,
}

impl Field {
    /// The link that the field holds, by itself or in a list (`structured_collections._link_spec`).
    fn link(&self) -> Option<&Field> {
        match self.kind.as_str() {
            "link" => Some(self),
            "array" => self.items.as_deref()?.link(),
            _ => None,
        }
    }
}

/// A collection that could cite a page.
struct Citing {
    id: String,
    fields: BTreeMap<String, Field>,
    natural_key: Vec<String>,
}

/// One citation: a row, and the link field that names the page.
struct Entry<'a> {
    citing: &'a Citing,
    field: &'a str,
    relation: Option<&'a str>,
    row_id: i64,
    key: String,
    row_version: i64,
}

/// What a citation shows of its collection.
struct Shown {
    title: String,
    profile: String,
    stored: Stored,
}

/// What `item_references` finds the citations of one page by.
struct Match {
    /// `DISTINCT ` where one row can hold more than one of the references.
    each: &'static str,
    rule: &'static str,
    bound: String,
}

impl Match {
    /// A page is cited by its own reference and by that of each page that was merged into it, which rows keep.
    fn of(conn: &Connection, id: &str) -> rusqlite::Result<Match> {
        let own = format!("{}{id}", merged::MEMORY);
        let others = merged::ids(conn, id)?;
        if others.is_empty() {
            return Ok(Match { each: "", rule: "match=?3", bound: own });
        }
        let every = others.into_iter().map(|id| format!("{}{id}", merged::MEMORY)).chain([own]).collect::<Vec<_>>();
        let rule = "match IN (SELECT value FROM json_each(?3))";
        Ok(Match { each: "DISTINCT ", rule, bound: serde_json::Value::from(every).to_string() })
    }
}

struct Reader<'a> {
    conn: &'a Connection,
    control: &'a Control,
}

/// The link fields of the store, which answer for any number of pages.
pub(crate) struct Citations<'a> {
    reader: Reader<'a>,
    declared: Vec<Citing>,
}

/// The members of a citation, by name.
pub(crate) type Members = Vec<(String, J)>;

/// The citations of one page.
pub(crate) struct Cited {
    pub count: i64,
    /// The members of each one that is listed.
    pub items: Vec<Members>,
    /// Where the list goes on, when it is longer than was asked for.
    more: Option<String>,
    /// The stored units that `items` shows, and each other collection that `count` counts a row of.
    pub records: Vec<Record>,
}

impl Cited {
    /// The `cited_by` of a page read.
    pub fn reply(&mut self) -> J {
        J::obj([
            ("state", J::str("ready")),
            ("items", J::Arr(std::mem::take(&mut self.items).into_iter().map(J::Obj).collect())),
            ("count", J::Int(self.count)),
            ("count_complete", J::Bool(true)),
            ("more", self.more.take().map_or(J::Null, J::Str)),
        ])
    }
}

impl<'a> Citations<'a> {
    pub(crate) fn open(conn: &'a Connection, control: &'a Control) -> Result<Citations<'a>, Reason> {
        let reader = Reader { conn, control };
        Ok(Citations { declared: reader.declared(false)?.0, reader })
    }

    /// The warming answer precedes looking for the cited page, so it needs no published page index.
    /// The door decides the release of the collection that makes the state observable.
    pub(crate) fn page(
        conn: &'a Connection, control: &'a Control, id: &str, corrected: bool,
    ) -> Result<(J, Vec<Record>, i64), Reason> {
        let reader = Reader { conn, control };
        let (declared, warming) = reader.declared(true)?;
        if let Some(source) = warming {
            return Ok((J::obj([("state", J::str("warming"))]), vec![source], 0));
        }
        // A ready citation needs the worker's published corpus to settle even an empty answer.
        if corrected && !declared.is_empty() {
            return Err(Reason::Citations);
        }
        let mut cited = Citations { reader, declared }.of(id, LISTED)?;
        Ok((cited.reply(), cited.records, cited.count))
    }

    /// The citations of the page with `id`, the first `listed` of them with what they show.
    pub fn of(&self, id: &str, listed: usize) -> Result<Cited, Reason> {
        let (counted, mut entries) = self.entries(id, listed + 1, |_, _| true)?;
        let more = (entries.len() > listed).then(|| cursor(&entries[listed - 1]));
        entries.truncate(listed);
        let (count, items, records) = self.items(&counted, &entries)?;
        Ok(Cited { count, items, more, records })
    }

    /// How many rows cite the page with `id`, and the first `most` of them that are of a `listed` link field of
    /// their collection, with the stored units that they show and each collection that the number counts a row of.
    pub(crate) fn first(
        &self, id: &str, most: usize, listed: impl Fn(&str, &str) -> bool,
    ) -> Result<(i64, Vec<Members>, Vec<Record>), Reason> {
        let (counted, entries) = self.entries(id, most, listed)?;
        self.items(&counted, &entries)
    }

    /// Each collection that cites the page, with the number of its citations, and the first `most` of the listed ones.
    fn entries(
        &self, id: &str, most: usize, listed: impl Fn(&str, &str) -> bool,
    ) -> Result<(Vec<(&Citing, i64)>, Vec<Entry<'_>>), Reason> {
        let cited = Match::of(self.reader.conn, id).map_err(|error| self.reader.failed(error))?;
        let (mut counted, mut entries) = (Vec::new(), Vec::new());
        // Python lists citations by collection, field and row, which is the order of these loops.
        for citing in &self.declared {
            let mut count = 0;
            for (field, link) in citing.fields.iter().filter_map(|(name, field)| Some((name, field.link()?))) {
                self.reader.check()?;
                let entered = self.reader.entered(&citing.id, field, &cited)?;
                count += entered;
                if entered > 0 && entries.len() < most && listed(&citing.id, field) {
                    let rows = self.reader.rows(&citing.id, field, &cited, most - entries.len())?;
                    entries.extend(rows.into_iter().map(|(row_id, key, row_version)| Entry {
                        citing, field, relation: link.relation.as_deref(), row_id, key, row_version,
                    }));
                }
            }
            if count > 0 {
                counted.push((citing, count));
            }
        }
        Ok((counted, entries))
    }

    /// How many citations there are, and the members of the `entries`. A number leaves with a record of each collection
    /// that it counts a row of, also of one that has no entry.
    fn items(&self, counted: &[(&Citing, i64)], entries: &[Entry]) -> Result<(i64, Vec<Members>, Vec<Record>), Reason> {
        let (mut items, mut records) = (Vec::new(), Vec::new());
        for of_one in entries.chunk_by(|left, right| std::ptr::eq(left.citing, right.citing)) {
            self.reader.check()?;
            let (shown, source) = self.reader.shown(of_one[0].citing)?;
            for entry in of_one {
                self.reader.check()?;
                items.push(self.reader.citation(entry, &shown)?);
                records.push(Record { unit: entry.key.clone(), revision: entry.row_version, ..source.clone() });
            }
            records.push(source);
        }
        for (citing, _) in counted {
            self.reader.check()?;
            if !entries.iter().any(|entry| std::ptr::eq(entry.citing, *citing)) {
                records.push(self.reader.source(citing)?);
            }
        }
        Ok((counted.iter().map(|(_, count)| count).sum(), items, records))
    }
}

/// `page_citations._encode`: the ASCII text of `json.dumps` in lower-case hex.
fn cursor(last: &Entry) -> String {
    let mut text = String::from("[");
    for part in [&last.citing.id, last.field] {
        J::str(part).write_compact(&mut text, false);
        text.push_str(", ");
    }
    text.push_str(&format!("{}]", last.row_id));
    let mut ascii = String::new();
    for unit in text.encode_utf16() {
        match u8::try_from(unit) {
            Ok(byte @ b' '..=b'~') => ascii.push(byte.into()),
            _ => ascii.push_str(&format!("\\u{unit:04x}")),
        }
    }
    ascii.bytes().map(|byte| format!("{byte:02x}")).collect()
}

/// `str(value)`, for a value that can name a row.
fn text_of(value: J) -> Option<String> {
    match value {
        J::Str(text) => Some(text),
        J::Bool(value) => Some(if value { "True" } else { "False" }.to_owned()),
        J::Int(_) | J::Big(_) | J::Float(_) => Some(value.canonical()),
        J::Null | J::Arr(_) | J::Obj(_) => None,
    }
}

impl Reader<'_> {
    fn failed(&self, _error: rusqlite::Error) -> Reason {
        self.control.stop_reason().unwrap_or(Reason::StoreError)
    }

    fn check(&self) -> Result<(), Reason> {
        self.control.stop_reason().map_or(Ok(()), Err)
    }

    /// The declarations that decide whether the index has read every link field whole.
    fn declared(&self, page: bool) -> Result<(Vec<Citing>, Option<Record>), Reason> {
        #[derive(Deserialize)]
        struct Schema {
            fields: BTreeMap<String, Field>,
            #[serde(default)]
            natural_key: Vec<String>,
        }
        let mut statement = self.conn.prepare(
            "SELECT c.collection_id,m.schema_json FROM collections c JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
             WHERE NOT c.derived AND instr(m.schema_json,'\"link\"')>0 ORDER BY c.collection_id",
        ).map_err(|error| self.failed(error))?;
        let mut rows = statement.query([]).map_err(|error| self.failed(error))?;
        let mut declared = Vec::new();
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            self.check()?;
            let schema: String = row.get(1).map_err(|error| self.failed(error))?;
            let Schema { fields, natural_key } = serde_json::from_str(&schema).map_err(|_| Reason::Citations)?;
            let citing = Citing { id: row.get(0).map_err(|error| self.failed(error))?, fields, natural_key };
            for (name, _) in citing.fields.iter().filter(|(_, field)| field.link().is_some()) {
                self.check()?;
                let built: bool = self
                    .conn
                    .query_row(
                        "SELECT EXISTS(SELECT 1 FROM item_reference_state \
                         WHERE collection_id=? AND field_path=? AND target_id='' AND ready=1)",
                        [&citing.id, name],
                        |row| row.get(0),
                    )
                    .map_err(|error| self.failed(error))?;
                if !built {
                    if !page {
                        return Err(Reason::Citations);
                    }
                    let (_, source) = self.shown(&citing)?;
                    return Ok((Vec::new(), Some(source)));
                }
            }
            if citing.fields.values().any(|field| field.link().is_some()) {
                declared.push(citing);
            }
        }
        Ok((declared, None))
    }

    fn entered(&self, collection: &str, field: &str, cited: &Match) -> Result<i64, Reason> {
        let Match { each, rule, bound } = cited;
        self.conn
            .prepare_cached(&format!(
                "SELECT count({each}row_id) FROM item_references WHERE collection_id=?1 AND field_path=?2 AND {rule}"
            ))
            .and_then(|mut statement| statement.query_row([collection, field, bound], |row| row.get(0)))
            .map_err(|error| self.failed(error))
    }

    /// The first rows that cite the page through one field: each one's id, key and version.
    fn rows(&self, collection: &str, field: &str, cited: &Match, most: usize) -> Result<Vec<(i64, String, i64)>, Reason> {
        let Match { each, rule, bound } = cited;
        let mut statement = self.conn.prepare_cached(&format!(
            "SELECT {each}r.row_id,i.item_key,i.row_version FROM item_references r JOIN items i ON i.row_id=r.row_id \
             WHERE r.collection_id=?1 AND r.field_path=?2 AND r.{rule} ORDER BY r.row_id LIMIT ?4",
        )).map_err(|error| self.failed(error))?;
        let failed = |error| self.failed(error);
        let mut rows = statement.query((collection, field, bound, most as i64)).map_err(failed)?;
        let mut found = Vec::new();
        while let Some(row) = rows.next().map_err(failed)? {
            self.check()?;
            found.push((row.get(0).map_err(failed)?, row.get(1).map_err(failed)?, row.get(2).map_err(failed)?));
        }
        Ok(found)
    }

    /// The unit that the rows of a collection are counted from.
    fn source(&self, citing: &Citing) -> Result<Record, Reason> {
        let (path, revision) = self
            .conn
            .query_row("SELECT manifest_path,generation FROM collections WHERE collection_id=?", [&citing.id], |row| {
                Ok((row.get(0)?, row.get(1)?))
            })
            .map_err(|error| self.failed(error))?;
        Ok(Record { path, unit: citing.id.clone(), revision, fragment: String::new(), whole: false })
    }

    /// What the citations show of their collection, and the unit that it is read from.
    fn shown(&self, citing: &Citing) -> Result<(Shown, Record), Reason> {
        let (path, revision, encoding, manifest) = self
            .conn
            .query_row(
                "SELECT c.manifest_path,c.generation,c.encoding,m.manifest_text FROM collections c \
                 JOIN collection_manifests m ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
                 WHERE c.collection_id=?",
                [&citing.id],
                |row| Ok((row.get(0)?, row.get(1)?, row.get::<_, String>(2)?, row.get::<_, String>(3)?)),
            )
            .map_err(|error| self.failed(error))?;
        let stored = Stored::open(self.conn, &citing.id, &encoding).map_err(|error| self.failed(error))?;
        let shown = || {
            Some(Shown {
                title: header_text(&manifest, "title", self.control)?,
                profile: header_text(&manifest, "semantic_profile", self.control)?,
                stored: stored?,
            })
        };
        let source = Record { path, unit: citing.id.clone(), revision, fragment: String::new(), whole: false };
        Ok((shown().ok_or_else(|| self.control.refusal(Reason::Citations))?, source))
    }

    /// `page_citations._citation`.
    fn citation(&self, entry: &Entry, shown: &Shown) -> Result<Vec<(String, J)>, Reason> {
        let collection = &entry.citing.id;
        let row = links::row_ref(&shown.profile, collection, &entry.key).ok_or(Reason::Citations)?;
        let mut members = vec![
            ("profile", J::str(&shown.profile)),
            ("collection", J::str(collection)),
            ("collection_title", J::str(&shown.title)),
            ("ref", J::Str(row)),
            ("label", J::Str(self.label(entry, shown)?)),
            ("field", J::str(entry.field)),
        ];
        members.extend(entry.relation.map(|relation| ("relation", J::str(relation))));
        Ok(members.into_iter().map(|(name, value)| (name.to_owned(), value)).collect())
    }

    /// `reference_resolution.row_label`: the values of the row's natural key, or its key where it has none.
    fn label(&self, entry: &Entry, shown: &Shown) -> Result<String, Reason> {
        let names: Vec<&str> = entry.citing.natural_key.iter().map(String::as_str).collect();
        let (stored, memo) = (&shown.stored, Memo::default());
        let values = self
            .conn
            .query_row(
                &format!("SELECT {},{} FROM {} WHERE i.row_id=?", stored.current(), stored.columns(&names), stored.join()),
                [entry.row_id],
                |row| {
                    if row.get::<_, Option<bool>>(0)? != Some(true) {
                        return Ok(Err(Fault::Cell("cells of another version of the row")));
                    }
                    let read = || {
                        let cells = stored.cells(row, 1, &names, MAX_LABEL_BYTES)?;
                        names.iter().enumerate().map(|(at, name)| cells.value(self.conn, &memo, row, at, name)).collect()
                    };
                    Ok(read())
                },
            )
            .map_err(|error| self.failed(error))?;
        let values: Vec<J> = values.map_err(|fault| match fault {
            Fault::Cell(_) => Reason::Citations,
            Fault::Sql(error) => self.failed(error),
        })?;
        let named = values.into_iter().filter(|value| !matches!(value, J::Null) && *value != J::str(""));
        let named = named.map(text_of).collect::<Option<Vec<_>>>().ok_or(Reason::Citations)?;
        Ok(if named.is_empty() { entry.key.clone() } else { named.join(" / ") })
    }
}
