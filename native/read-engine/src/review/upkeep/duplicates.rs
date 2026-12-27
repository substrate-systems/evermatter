//! The proposals that a collection row and a page it cites state one fact in the same words
//! (`duplicate_facts.candidates`, `dreamer_families._duplicate_release`).
//!
//! The sidecar holds no value of a row, so each proposal is computed anew from the page's units and the rows that cite
//! it. Where Python cannot read those now it leaves the row out, which the caller cannot tell from a fact that was put
//! right. This port never leaves a row out for that: it hands the call back.

use std::collections::{HashMap, HashSet};
use std::io::ErrorKind;
use std::path::Path;

use serde::Deserialize;

use crate::cells::{Fault, Memo};
use crate::citations::{Citations, Entry};
use crate::connect::identity_key;
use crate::derive::unicode::is_alnum;
use crate::fold::is_space;
use crate::held::Root;
use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Record};
use crate::read::{self, Identity, Reader};
use crate::records::{header_value, Kind, Spec};
use crate::rows::Stored;
use crate::sha256;
use crate::units::{Source, Units, Vocabulary};
use crate::yaml::Y;

use super::names::{self, Names};
use super::serve::Proposal;
use super::Pages;

/// The cells that one row can have here. Python has no such bound, so a larger row goes to it.
const MAX_ROW_BYTES: usize = 4 * 1024 * 1024;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The family and the kind whose rows are computed here.
    family: String,
    kind: String,
    /// How many citations of one page are compared.
    rows: usize,
    /// The least characters of a value.
    least: usize,
    /// How many characters of a value an item quotes.
    quote: usize,
    /// The relation that an item proposes. Without one Python has no such item.
    relation: Option<String>,
    /// Whether the asking process has the index in which Python finds a cited page. Without it Python reads no citation.
    published: bool,
    /// What tells the units of a page. None where the engine cannot tell them as Python does.
    units: Option<Vocabulary>,
}

/// The pages whose rows were compared in this call, each once, and the records of what was read for them.
pub struct Duplicates<'a> {
    rules: Option<&'a Rules>,
    pages: HashMap<String, Option<Page>>,
    citations: Option<Citations<'a>>,
    pub records: Vec<Record>,
}

/// What a page shares with the rows that cite it.
struct Page {
    reference: String,
    title: J,
    units: Vec<Unit>,
    /// How many citations were compared, and whether the page has no more.
    compared: usize,
    complete: bool,
    /// By the key of the proposal.
    found: HashMap<String, Candidate>,
}

struct Unit {
    reference: String,
    text: String,
    folded: String,
}

/// One text field of one row that one unit of the page restates (`duplicate_facts.Candidate`).
struct Candidate {
    row: String,
    label: String,
    field: String,
    value: String,
    unit: usize,
    /// Where the value stands in the folded text of the unit, in characters.
    at: usize,
}

/// A row that cites the page.
struct Citing {
    reference: String,
    label: String,
}

impl<'a> Duplicates<'a> {
    pub fn new(rules: Option<&'a Rules>) -> Duplicates<'a> {
        Duplicates { rules, pages: HashMap::new(), citations: None, records: Vec::new() }
    }

    /// `_duplicate_release`: the stored row as its page and the citing rows stand now, or None where the fact is gone.
    pub fn release(&mut self, row: Proposal, names: &Names, pages: &mut Pages<'a>) -> Result<Option<Proposal>, Reason> {
        let rules = self.rules.filter(|rules| rules.family == row.family).ok_or(Reason::NotPorted)?;
        let path = row.subject_path.as_str();
        if path.is_empty() || !pages.visible(path)? {
            return Ok(None);
        }
        let Some(relation) = &rules.relation else { return Ok(None) };
        if !self.pages.contains_key(path) {
            let page = self.page(rules, path, names, pages)?;
            self.pages.insert(path.to_owned(), page);
        }
        let Some(page) = &self.pages[path] else { return Ok(None) };
        let Some(found) = page.found.get(&row.proposal_key) else { return Ok(None) };
        let unit = &page.units[found.unit];
        let folded = identity_key(&found.value)?;
        let version = digest(&[&folded, &unit.folded]);
        let measures = J::obj([
            ("row_ref", J::str(found.row.as_str())),
            ("field", J::str(found.field.as_str())),
            ("unit_ref", J::str(unit.reference.as_str())),
            ("relation", J::str(relation.as_str())),
            ("label", J::Str(excerpt(&found.label, rules.quote, None)?)),
            ("row_value", J::Str(excerpt(&found.value, rules.quote, None)?)),
            ("unit_text", J::Str(excerpt(&unit.text, rules.quote, Some((found.at, found.at + folded.chars().count())))?)),
            ("rows_compared", J::Int(page.compared as i64)),
            ("rows_complete", J::Bool(page.complete)),
        ]);
        let entry = J::obj([
            ("path", J::str(path)),
            ("ref", J::str(page.reference.as_str())),
            ("role", J::str("subject")),
            ("origin", J::str("")),
            ("title", page.title.clone()),
        ]);
        let route = J::obj([("tool", J::str("read_memory")), ("args", J::obj([("identifier", J::str(path))]))]);
        Ok(Some(Proposal {
            fingerprint: names::fingerprint(&row.family, &page.reference, &version, vec![links::stored(&page.reference)]),
            kind: rules.kind.clone(),
            subject_ref: page.reference.clone(),
            reason_code: "row_value_restated".to_owned(),
            evidence: J::Arr(vec![entry]),
            route,
            measures,
            ..row
        }))
    }

    /// `duplicate_facts.candidates` of the page at `path`. None for a page that no row can cite: one that is gone, or that
    /// has no identity.
    fn page(&mut self, rules: &Rules, path: &str, names: &Names, pages: &Pages<'a>) -> Result<Option<Page>, Reason> {
        let reader = pages.loader.reader;
        let Some((front, body)) = names::parsed(path, pages)? else {
            return if on_disk(reader, path)? { Err(Reason::NameUnresolved) } else { Ok(None) };
        };
        let Identity::Valid(id) = read::identity(&front, &reader.state.names.identity_keys)? else { return Ok(None) };
        let known = names.known(path, pages)?;
        if self.citations.is_none() {
            self.citations = Some(Citations::open(reader.conn, reader.control)?);
        }
        let citations = self.citations.as_ref().ok_or(Reason::Citations)?;
        let (counted, entries) = citations.entries(&id, rules.rows, |_, _| true)?;
        let (count, items, records) = citations.items(&counted, &entries)?;
        let mut page = Page {
            reference: known.reference,
            title: known.title,
            units: Vec::new(),
            compared: entries.len(),
            complete: count <= rules.rows as i64,
            found: HashMap::new(),
        };
        if count == 0 {
            return Ok(Some(page));
        }
        self.records.extend(records);
        if !rules.published {
            return Err(Reason::Citations);
        }
        // Python finds a cited page, and its units, in what it derived of it, which a page that was just saved has later.
        if reader.pending(path)? {
            return Err(Reason::DerivationBehind);
        }
        let (owners, _) = reader.owners(&id)?;
        if reader.settled_id(path)?.as_deref() != Some(id.as_str())
            || owners.len() != 1
            || !owners.contains(path)
            || read::duplicated(reader, &id)?
        {
            return Err(Reason::PageUnported);
        }
        page.units = units(reader, rules, path, &body, &page.reference)?;
        if page.units.is_empty() {
            return Ok(Some(page));
        }
        let text = |item: &[(String, J)], name: &str| match item.iter().find(|(member, _)| member == name) {
            Some((_, J::Str(text))) => Ok(text.clone()),
            _ => Err(Reason::Citations),
        };
        // A row that cites the page through two fields has two entries, and is one row.
        let mut seen = HashSet::new();
        let rows: Vec<(&Entry, Citing)> = entries
            .iter()
            .zip(&items)
            .filter(|(entry, _)| seen.insert(entry.row_id))
            .map(|(entry, item)| Ok((entry, Citing { reference: text(item, "ref")?, label: text(item, "label")? })))
            .collect::<Result<_, Reason>>()?;
        for of_one in rows.chunk_by(|(left, _), (right, _)| std::ptr::eq(left.citing, right.citing)) {
            let Some(collection) = Collection::read(reader, &of_one[0].0.citing.id)? else { continue };
            for (entry, citing) in of_one {
                reader.control.stop_reason().map_or(Ok(()), Err)?;
                compare(rules, &collection, &collection.values(reader, entry.row_id)?, citing, &mut page)?;
            }
        }
        Ok(Some(page))
    }
}

/// Whether a file stands at the path of a page that the store does not have. Python reads such a page from its file.
fn on_disk(reader: &Reader, path: &str) -> Result<bool, Reason> {
    let root = Root::open(Path::new(&reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
    match root.look(path) {
        Ok(_) => Ok(true),
        Err(error) if matches!(error.kind(), ErrorKind::NotFound | ErrorKind::NotADirectory) => Ok(false),
        Err(_) => Err(Reason::VaultLayout),
    }
}

/// `duplicate_facts._units`: the units of the page that have an address and a text.
fn units(reader: &Reader, rules: &Rules, path: &str, body: &str, parent: &str) -> Result<Vec<Unit>, Reason> {
    let vocabulary = rules.units.as_ref().ok_or(Reason::RegistrySkew)?;
    let (sha256, revision): (String, i64) = reader
        .conn
        .prepare_cached("SELECT sha256, revision FROM store_pages WHERE path = ?")
        .and_then(|mut page| page.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))))
        .map_err(reader.fail(Reason::StoreError))?;
    let source = Source { path, sha256: &sha256, revision, body, parent: parent.to_owned() };
    let mut units = Vec::new();
    for shown in Units::read(reader, vocabulary, source)?.units {
        if let Some(reference) = shown.reference.filter(|_| !shown.content.is_empty()) {
            units.push(Unit { reference, folded: identity_key(&shown.content)?, text: shown.content });
        }
    }
    Ok(units)
}

/// The fields of a citing collection that name a row, and those that state something of it.
struct Collection {
    stored: Stored,
    /// The names of both, those that name a row first.
    fields: Vec<String>,
    named: usize,
}

impl Collection {
    /// None for a collection without a field of either sort.
    fn read(reader: &Reader, id: &str) -> Result<Option<Collection>, Reason> {
        #[derive(Deserialize)]
        struct Schema {
            fields: HashMap<String, Spec>,
            #[serde(default)]
            natural_key: Vec<String>,
        }
        let failed = reader.fail(Reason::StoreError);
        let (encoding, manifest, schema): (String, String, String) = reader
            .conn
            .query_row(
                "SELECT c.encoding, m.manifest_text, m.schema_json FROM collections c JOIN collection_manifests m \
                 ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version WHERE c.collection_id = ?",
                [id],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
            )
            .map_err(&failed)?;
        let Schema { fields: specs, natural_key } = serde_json::from_str(&schema).map_err(|_| Reason::CollectionShape)?;
        let shape = || reader.control.refusal(Reason::CollectionShape);
        // `related_pages.subject_fields`.
        let mut named = natural_key;
        if let Some(recipe) = header_value(&manifest, "item_presentation", reader.control).ok_or_else(shape)? {
            let title = recipe.get("title").ok_or_else(shape)?;
            let Y::Str(title) = title.get("field").unwrap_or(title) else { return Err(shape()) };
            if !named.contains(title) {
                named.push(title.clone());
            }
        }
        if named.iter().any(|name| !specs.contains_key(name)) {
            return Err(Reason::CollectionShape);
        }
        named.retain(|name| specs[name].kind != Kind::Link);
        let stating = |name: &String, spec: &Spec| {
            !named.contains(name)
                && spec.kind == Kind::String
                && spec.choices.as_ref().is_none_or(Vec::is_empty)
                && spec.references.is_none()
        };
        let texts: Vec<String> = specs.iter().filter(|(name, spec)| stating(name, spec)).map(|(name, _)| name.clone()).collect();
        if named.is_empty() || texts.is_empty() {
            return Ok(None);
        }
        let stored = Stored::open(reader.conn, id, &encoding).map_err(&failed)?.ok_or(Reason::CollectionShape)?;
        Ok(Some(Collection { stored, named: named.len(), fields: named.into_iter().chain(texts).collect() }))
    }

    /// The texts of one row, by the place of their field.
    fn values(&self, reader: &Reader, row_id: i64) -> Result<Vec<Option<String>>, Reason> {
        let names: Vec<&str> = self.fields.iter().map(String::as_str).collect();
        let (stored, memo) = (&self.stored, Memo::default());
        let sql = format!("SELECT {},{} FROM {} WHERE i.row_id=?", stored.current(), stored.columns(&names), stored.join());
        let read = reader
            .conn
            .prepare_cached(&sql)
            .and_then(|mut statement| {
                statement.query_row([row_id], |row| {
                    if row.get::<_, Option<bool>>(0)? != Some(true) {
                        return Ok(Err(Fault::Cell("cells of another version of the row")));
                    }
                    let read = || {
                        let cells = stored.cells(row, 1, &names, MAX_ROW_BYTES)?;
                        let value = |(at, name): (usize, &&str)| cells.value(reader.conn, &memo, row, at, name);
                        names.iter().enumerate().map(value).collect::<Result<Vec<J>, Fault>>()
                    };
                    Ok(read())
                })
            })
            .map_err(reader.fail(Reason::StoreError))?;
        let values = read.map_err(|fault| match fault {
            Fault::Cell(_) => Reason::CollectionShape,
            Fault::Sql(error) => reader.fail(Reason::StoreError)(error),
        })?;
        Ok(values.into_iter().map(|value| if let J::Str(text) = value { Some(text) } else { None }).collect())
    }
}

/// `duplicate_facts._row_candidates`: the texts of one row that a unit of the page states beside a name of the row.
fn compare(
    rules: &Rules, collection: &Collection, values: &[Option<String>], row: &Citing, page: &mut Page,
) -> Result<(), Reason> {
    let mut names = HashSet::new();
    for name in values[..collection.named].iter().flatten() {
        names.insert(identity_key(read::py_strip(name))?);
    }
    names.remove("");
    if names.is_empty() {
        return Ok(());
    }
    let mut texts = Vec::new();
    for (field, value) in collection.fields.iter().zip(values).skip(collection.named) {
        let Some(value) = value else { continue };
        let folded = identity_key(value)?;
        if folded.chars().count() >= rules.least.max(1) {
            texts.push((field, value, folded));
        }
    }
    for (at, unit) in page.units.iter().enumerate() {
        // Which name is tried first decides nothing: a value must stand clear of every one.
        let labels: Vec<(usize, usize)> =
            names.iter().flat_map(|name| occurrences(&unit.folded, name).map(|start| (start, start + name.len()))).collect();
        if labels.is_empty() {
            continue;
        }
        for (field, value, folded) in &texts {
            let clear = |start: &usize| !labels.iter().any(|(from, to)| start < to && *from < start + folded.len());
            let Some(start) = occurrences(&unit.folded, folded).find(clear) else { continue };
            let key = digest(&[&links::stored(&row.reference), field, &links::stored(&unit.reference)]);
            let candidate = Candidate {
                row: row.reference.clone(),
                label: row.label.clone(),
                field: (*field).clone(),
                value: (*value).clone(),
                unit: at,
                at: unit.folded[..start].chars().count(),
            };
            page.found.insert(key, candidate);
        }
    }
    Ok(())
}

/// `duplicate_facts._occurrences`: where `needle`, which is not empty, stands in `text` with no letter or digit on either
/// side, in bytes.
fn occurrences<'t>(text: &'t str, needle: &'t str) -> impl Iterator<Item = usize> + 't {
    let step = needle.chars().next().map_or(1, char::len_utf8);
    let mut from = 0;
    std::iter::from_fn(move || loop {
        let start = from + text.get(from..)?.find(needle)?;
        from = start + step;
        let before = text[..start].chars().next_back();
        let after = text[start + needle.len()..].chars().next();
        if !before.is_some_and(is_alnum) && !after.is_some_and(is_alnum) {
            return Some(start);
        }
    })
}

/// `duplicate_facts._digest`: the hash of the texts as `json.dumps` writes a list of them.
fn digest(parts: &[&str]) -> String {
    let mut text = String::from("[");
    for (at, part) in parts.iter().enumerate() {
        text.push_str(if at > 0 { ", " } else { "" });
        J::str(*part).write_compact(&mut text, false);
    }
    text.push(']');
    let mut digest = sha256::hex_digest(text.as_bytes());
    digest.truncate(16);
    digest
}

/// `duplicate_facts.excerpt`: `limit` characters of a longer text, around the words that hold `found` of its folded form.
fn excerpt(text: &str, limit: usize, found: Option<(usize, usize)>) -> Result<String, Reason> {
    let chars: Vec<char> = text.chars().collect();
    if chars.len() <= limit {
        return Ok(text.to_owned());
    }
    let start = match found {
        None => 0,
        Some((first, last)) => {
            let (first, last) = raw_span(&chars, first, last)?;
            first.saturating_sub(limit.saturating_sub(last - first) / 2).min(chars.len() - limit)
        }
    };
    let end = start + limit;
    let kept: String = chars[start..end].iter().collect();
    let mark = |cut: bool| if cut { "…" } else { "" };
    Ok(format!("{}{}{}", mark(start > 0), kept.trim_matches(is_space), mark(end < chars.len())))
}

/// `duplicate_facts._raw_span`: the words of `text` that hold `first..last` of its folded form.
fn raw_span(text: &[char], first: usize, last: usize) -> Result<(usize, usize), Reason> {
    let (mut start, mut end) = (None, None);
    let (mut folded_at, mut raw_at) = (0, 0);
    for word in text.split(|c| is_space(*c)) {
        let (from, to) = (raw_at, raw_at + word.len());
        raw_at = to + 1;
        for piece in identity_key(&word.iter().collect::<String>())?.split(' ').filter(|piece| !piece.is_empty()) {
            let length = piece.chars().count();
            if start.is_none() && folded_at + length > first {
                start = Some(from);
            }
            if start.is_some() && end.is_none() && folded_at + length >= last {
                end = Some(to);
            }
            folded_at += length + 1;
        }
    }
    Ok((start.unwrap_or(0), end.unwrap_or(text.len())))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn found(text: &str, needle: &str) -> Vec<usize> {
        occurrences(text, needle).collect()
    }

    #[test]
    fn a_text_counts_only_with_no_letter_or_digit_beside_it() {
        assert_eq!(found("the annual audit at ann's office, ann", "ann"), [20, 34]);
        assert_eq!(found("oak oak2 2oak _oak_ öoak oakö", "oak"), [0, 15]);
        // An occurrence can start inside the one before it, and a letter can have more than one byte.
        assert_eq!(found("a a a", "a a"), [0, 2]);
        assert_eq!(found("élan élan", "élan"), [0, 6]);
        assert_eq!(found("é", "é"), [0]);
        assert!(found("", "a").is_empty());
    }

    /// The spaces after the commas are Python's.
    #[test]
    fn a_digest_is_that_of_the_list_as_python_writes_it() {
        let whole = sha256::hex_digest("[\"a\\\"b\", \"é\\n\"]".as_bytes());
        assert_eq!(digest(&["a\"b", "é\n"]), whole[..16]);
    }

    #[test]
    fn an_excerpt_shows_the_words_that_it_is_made_for() {
        let cut = |text: &str, found| excerpt(text, 10, found).unwrap();
        assert_eq!(cut("ten chars.", Some((0, 3))), "ten chars.");
        assert_eq!(cut("one two three four", None), "one two th…");
        assert_eq!(cut("one two three four", Some((14, 18))), "…three four");
        assert_eq!(cut("one two three four five six", Some((8, 13))), "…o three fo…");
        // The fold is shorter than the text, which has more spaces, and longer where one letter becomes two.
        assert_eq!(cut("one     two     three     four", Some((8, 13))), "…three…");
        assert_eq!(cut("ßßßßßßßß oak pine elm", Some((17, 20))), "…ßß oak pin…");
    }
}
