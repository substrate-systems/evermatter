//! The rows that a page's stored bytes give, computed as Python's writer computes them.
//!
//! Two stages. The first reads a text into units, links and fields and knows no page. The second turns those into
//! rows and takes the page only as a reference. Nothing here opens a transaction or changes a store.
//!
//! An input that this code cannot answer exactly as Python does is refused by name; no row is approximate.

pub(crate) mod carriers;
pub mod compare;
pub(crate) mod edges;
pub(crate) mod graph;
#[cfg(test)]
mod hostile;
pub(crate) mod inputs;
pub(crate) mod interpret;
pub(crate) mod land;
pub(crate) mod lineage;
mod linkify;
mod linkify_tables;
pub mod markdown;
mod media;
pub(crate) mod mentions;
mod names;
pub(crate) mod page;
pub(crate) mod parse;
pub(crate) mod pyjson;
mod readings;
pub(crate) mod regions;
pub(crate) mod resolve;
pub(crate) mod rows;
pub(crate) mod rows_lexical;
mod rows_page;
pub(crate) mod scopes;
pub mod standing;
mod stem;
mod stored;
pub(crate) mod temporal;
pub(crate) mod text;
pub(crate) mod tokens;
pub(crate) mod unicode;
pub(crate) mod unicode_tables;
pub(crate) mod units;
pub(crate) mod value;
pub(crate) mod work;
mod yaml_dump;

use crate::sha256::hex_digest;

/// Why this engine does not derive an input. The reason names a form, never the page or its text.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Refusal(pub &'static str);

pub type Derived<T> = Result<T, Refusal>;

/// Why a reading of a text stops.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Halt {
    Refused(Refusal),
    /// Python raises here too, and the page goes without what the reading gives.
    Raised,
}

impl From<Refusal> for Halt {
    fn from(refusal: Refusal) -> Halt {
        Halt::Refused(refusal)
    }
}

impl From<regions::Unplaced> for Halt {
    fn from(_: regions::Unplaced) -> Halt {
        Halt::Raised
    }
}

/// What Python has where it does not raise, and None where it does.
pub fn unless_raised<T>(read: Result<T, Halt>) -> Derived<Option<T>> {
    match read {
        Ok(value) => Ok(Some(value)),
        Err(Halt::Raised) => Ok(None),
        Err(Halt::Refused(refusal)) => Err(refusal),
    }
}

/// The bytes of a page, read as far as they are text. Stage one: it knows no page but the one it stands in.
pub struct Source<'a> {
    path: &'a str,
    place: &'a inputs::Place,
    mtime_ns: i64,
    source_hash: String,
    /// None for bytes that Python does not read as Markdown.
    reading: Option<parse::Reading>,
}

impl<'a> Source<'a> {
    pub fn read(
        path: &'a str,
        place: &'a inputs::Place,
        body: &[u8],
        mtime_ns: i64,
        inputs: &inputs::Inputs,
    ) -> Derived<Source<'a>> {
        let text = std::str::from_utf8(body).ok().filter(|_| inputs::is_markdown(path));
        let reading = text.map(|text| parse::read(text.to_owned(), inputs.grammar(place))).transpose()?;
        Ok(Source { path, place, mtime_ns, source_hash: hex_digest(body), reading })
    }
}

/// What a page's bytes give by themselves: its reading and its own rows, made before a store has the page. They hold for
/// these bytes at this place, under the `Inputs` that they were made with, but for the names of the Entities, which this
/// step does not read.
pub struct Ahead {
    place: inputs::Place,
    body: Vec<u8>,
    source_hash: String,
    reading: Option<parse::Reading>,
    rows: Vec<rows::Row>,
}

impl Ahead {
    pub fn make(
        path: &str,
        place: &inputs::Place,
        body: &[u8],
        inputs: &inputs::Inputs,
        tokens: &mut tokens::Tokenizer,
    ) -> Derived<Ahead> {
        let source = Source::read(path, place, body, 0, inputs)?;
        let rows = Derivation::new(&source, inputs)?.own(tokens)?;
        let Source { source_hash, reading, .. } = source;
        Ok(Ahead { place: place.clone(), body: body.to_vec(), source_hash, reading, rows })
    }

    pub fn holds(&self, place: &inputs::Place, body: &[u8]) -> bool {
        self.place == *place && self.body == body
    }

    /// Read the pages that the page's links name, for a catalogue that takes over what this one has read.
    pub fn read_linked(&self, path: &str, inputs: &inputs::Inputs, catalogue: &land::Catalogue) -> Derived<()> {
        let Some(reading) = &self.reading else { return Ok(()) };
        graph::rows(&page::Page::new(path, &self.place, reading, inputs)?, catalogue).map(drop)
    }

    /// The page and its own rows, as they are for a file of the time `mtime_ns`, which no other cell comes from.
    pub fn at<'a>(self, path: &'a str, place: &'a inputs::Place, mtime_ns: i64) -> (Source<'a>, Vec<rows::Row>) {
        let Ahead { source_hash, reading, mut rows, .. } = self;
        let cells = rows.iter_mut().filter(|row| row.table == "pages").flat_map(|row| &mut row.cells);
        for (_, cell) in cells.filter(|(name, _)| *name == "mtime_ns") {
            *cell = mtime_ns.into();
        }
        (Source { path, place, mtime_ns, source_hash, reading }, rows)
    }
}

/// Stage two: a page's rows, in the steps in which Python writes them. A later step of one page may read what an earlier
/// step of every other page left in the store.
pub struct Derivation<'a> {
    source: &'a Source<'a>,
    inputs: &'a inputs::Inputs,
    page: Option<page::Page<'a>>,
}

impl<'a> Derivation<'a> {
    pub fn new(source: &'a Source<'a>, inputs: &'a inputs::Inputs) -> Derived<Derivation<'a>> {
        let page = |reading| page::Page::new(source.path, source.place, reading, inputs);
        Ok(Derivation { source, inputs, page: source.reading.as_ref().map(page).transpose()? })
    }

    pub fn path(&self) -> &'a str {
        self.source.path
    }

    pub fn source_hash(&self) -> &str {
        &self.source.source_hash
    }

    /// The rows that the page's own bytes give, whatever other pages hold.
    pub fn own(&self, tokens: &mut tokens::Tokenizer) -> Derived<Vec<rows::Row>> {
        let Source { path, place, mtime_ns, source_hash, .. } = self.source;
        if let Some(page) = &self.page {
            let mut rows = rows_lexical::rows(page, *mtime_ns, tokens)?;
            rows.extend(rows_page::rows(page)?);
            return Ok(rows);
        }
        let is_markdown = inputs::is_markdown(path);
        let mut rows = if is_markdown { rows_lexical::unreadable(path, place, *mtime_ns) } else { Vec::new() };
        rows.extend(rows_page::unread(path, place, source_hash.clone(), self.inputs));
        Ok(rows)
    }

    pub fn graph(&self, catalogue: &land::Catalogue) -> Derived<Vec<rows::Row>> {
        self.page.as_ref().map_or(Ok(Vec::new()), |page| graph::rows(page, catalogue))
    }

    /// The edges of the relationships that the store records for the page's units.
    pub fn stored_edges(&self, catalogue: &land::Catalogue) -> Derived<Vec<rows::Row>> {
        self.page.as_ref().map_or(Ok(Vec::new()), |page| stored::edges(page, catalogue))
    }

    /// `derived` holds the page's rows of the two steps before.
    pub fn lineage(&self, derived: &[rows::Row], catalogue: &land::Catalogue) -> Derived<Vec<rows::Row>> {
        let Source { path, place, source_hash, .. } = self.source;
        if !place.owned {
            return Ok(Vec::new());
        }
        if !inputs::is_markdown(path) {
            return Ok(lineage::other(path, source_hash, self.inputs));
        }
        let is_graphed = derived.iter().any(|row| row.table == "graph_dependency_coverage");
        match &self.page {
            Some(page) if is_graphed => lineage::rows(page, derived, catalogue),
            // Python reads the names and the claims of such a page from its text alone (`_text_alone`).
            _ => Err(Refusal("a page without graph rows")),
        }
    }

    pub fn scopes(&self, catalogue: &land::Catalogue) -> Derived<Vec<rows::Row>> {
        self.page.as_ref().map_or(Ok(Vec::new()), |page| rows_page::scopes(page, catalogue))
    }
}

/// All rows of one page of a store that holds the rows of every other.
pub fn derive(
    path: &str,
    place: &inputs::Place,
    body: &[u8],
    mtime_ns: i64,
    inputs: &inputs::Inputs,
    catalogue: &land::Catalogue,
    tokens: &mut tokens::Tokenizer,
) -> Derived<Vec<rows::Row>> {
    let source = Source::read(path, place, body, mtime_ns, inputs)?;
    let page = Derivation::new(&source, inputs)?;
    let mut rows = page.own(tokens)?;
    rows.extend(page.graph(catalogue)?);
    rows.extend(page.lineage(&rows, catalogue)?);
    rows.extend(page.scopes(catalogue)?);
    rows.extend(page.stored_edges(catalogue)?);
    Ok(rows)
}
