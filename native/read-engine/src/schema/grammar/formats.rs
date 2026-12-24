//! The grammar of the formats of an app's export (`source_formats._Adapter`): an overlay adds formats, and it takes a
//! shipped one out of service or changes the words that it shows.
//!
//! Which attributes a format has depends on its parser. The state gives the parsers and the form of each attribute.

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::Value;
use unicode_properties::{GeneralCategory, UnicodeGeneralCategory};

use super::narrowed::Narrowed;
use super::{Document, Said};
use crate::derive::unicode::{is_space, require_assigned, strip};
use crate::derive::value::V;
use crate::note::{back, require};
use crate::protocol::Reason::{PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::Entry;
use crate::schema::Registry;

/// The characters of a pattern that stand for others, so that it needs one more (`source_formats._check`).
const WILD: [char; 2] = ['*', '?'];
/// How the name of a hidden file begins.
const HIDDEN: char = '.';

/// The state of the grammar (`save_state_schema._formats`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SourceFormats {
    pub narrowed: Narrowed,
    /// The attribute that names the parser, and the one that holds the pattern of a file's name.
    parser: String,
    pattern: String,
    parsers: BTreeMap<String, Parser>,
    /// The form of each attribute but the parser.
    shapes: BTreeMap<String, Shape>,
}

/// `export_parsers.Parser`: the attributes that an entry of this parser has, and the keys of its words.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Parser {
    needs: Vec<String>,
    words: Vec<String>,
}

/// The form of an attribute's value (`source_formats._fact_shape`). `most` counts the characters of a text.
#[derive(Clone, Debug, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Shape {
    /// One line with none of the characters in `without`.
    Text {
        most: usize,
        #[serde(default)]
        without: String,
        #[serde(default)]
        is_word: bool,
        #[serde(default)]
        is_ascii: bool,
    },
    /// A list of lines.
    Texts {
        most: usize,
        #[serde(default)]
        least_items: usize,
        most_items: Option<usize>,
    },
    Number { least: i64, most: i64 },
    /// One character for each of some others.
    Letters { most_items: usize },
    /// A line for each of some lines.
    Labels { most_key: usize, most: usize },
    /// A line for each word of the parser.
    Words { most: usize },
}

impl SourceFormats {
    pub fn stated(state: &Value) -> Result<SourceFormats, Refusal> {
        SourceFormats::deserialize(state).map_err(|_| back(RegistrySkew))
    }

    /// `_Adapter.parse_document`.
    pub fn read(&self, registry: &Registry, document: &Document) -> Result<Said, Refusal> {
        self.narrowed.read(registry, document, |entry, _, _| self.check(entry))
    }

    /// `_Adapter.put`. The row of a shipped format holds all the words that a vault may change, changed or not.
    pub fn put(&self, document: &mut Document, entry: &Entry) -> Result<(), Refusal> {
        self.narrowed.put(document, entry, |narrowed, entry, _| vec![(V::str("attributes"), V::Map(narrowed.changed(entry)))])
    }

    /// `_check`: the entry has each attribute that its parser needs, in its form, and no other.
    fn check(&self, entry: &Entry) -> Result<(), Refusal> {
        for (name, value) in &entry.attributes {
            self.is_known(name)?;
            self.require_letters(value)?;
        }
        let parser = entry.attribute(&self.parser).and_then(V::as_str).and_then(|name| self.parsers.get(name));
        let parser = parser.ok_or_else(|| back(PageUnported))?;
        let pattern = entry.attribute(&self.pattern).and_then(V::as_str).ok_or_else(|| back(PageUnported))?;
        require(!pattern.starts_with(HIDDEN) && !pattern.trim_matches(WILD).is_empty(), PageUnported)?;
        require(entry.attributes.iter().all(|(name, _)| parser.needs.contains(name)), PageUnported)?;
        for name in parser.needs.iter().filter(|name| **name != self.parser) {
            let shape = self.shapes.get(name).ok_or_else(|| back(RegistrySkew))?;
            let value = entry.attribute(name).ok_or_else(|| back(PageUnported))?;
            require(shape.fits(value, &parser.words), PageUnported)?;
        }
        Ok(())
    }

    fn is_known(&self, name: &String) -> Result<(), Refusal> {
        require(*name == self.parser || self.shapes.contains_key(name), RegistrySkew)
    }

    /// Whether each letter of the value is one that the worker's version of Unicode has: what is printable hangs on it.
    fn require_letters(&self, value: &V) -> Result<(), Refusal> {
        match value {
            V::Str(text) => Ok(require_assigned(self.narrowed.unicode, text)?),
            V::Seq(items) => items.iter().try_for_each(|item| self.require_letters(item)),
            V::Map(entries) => entries.iter().try_for_each(|(key, held)| {
                self.require_letters(key)?;
                self.require_letters(held)
            }),
            _ => Ok(()),
        }
    }
}

impl Shape {
    fn fits(&self, value: &V, words: &[String]) -> bool {
        match (self, value) {
            (Shape::Text { most, without, is_word, is_ascii }, V::Str(text)) => {
                is_line(text, *most)
                    && !text.contains(|c| without.contains(c) || *is_word && is_space(c))
                    && (!is_ascii || text.is_ascii())
            }
            (Shape::Texts { most, least_items, most_items }, V::Seq(items)) => {
                items.len() >= *least_items
                    && most_items.is_none_or(|most| items.len() <= most)
                    && items.iter().all(|item| is_line_of(item, *most))
            }
            (Shape::Number { least, most }, V::Int(number)) => (least..=most).contains(&number),
            (Shape::Letters { most_items }, V::Map(entries)) => {
                let is_letter = |value: &V| value.as_str().is_some_and(|text| text.chars().count() == 1);
                (1..=*most_items).contains(&entries.len()) && entries.iter().all(|(one, other)| is_letter(one) && is_letter(other))
            }
            (Shape::Labels { most_key, most }, V::Map(entries)) => {
                !entries.is_empty() && entries.iter().all(|(key, label)| is_line_of(key, *most_key) && is_line_of(label, *most))
            }
            (Shape::Words { most }, V::Map(entries)) => {
                let is_word = |key: &V| key.as_str().is_some_and(|key| words.iter().any(|word| word == key));
                // No mapping has a key twice.
                entries.len() == words.len() && entries.iter().all(|(key, word)| is_word(key) && is_line_of(word, *most))
            }
            _ => false,
        }
    }
}

fn is_line_of(value: &V, most: usize) -> bool {
    value.as_str().is_some_and(|text| is_line(text, most))
}

/// `_one_line`.
fn is_line(text: &str, most: usize) -> bool {
    !strip(text).is_empty() && text.chars().count() <= most && text.chars().all(is_printable)
}

/// `str.isprintable` of a character that the worker's version of Unicode has.
fn is_printable(c: char) -> bool {
    use GeneralCategory::{
        Control, Format, LineSeparator, ParagraphSeparator, PrivateUse, SpaceSeparator, Surrogate, Unassigned,
    };
    let is_hidden = |c: char| {
        matches!(
            c.general_category(),
            Unassigned | Control | Format | Surrogate | PrivateUse | SpaceSeparator | LineSeparator | ParagraphSeparator
        )
    };
    c == ' ' || !is_hidden(c)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_line_is_what_python_prints() {
        for line in ["a chisel", " a", "höfen 港口", "a\u{301}", "🚢"] {
            assert!(is_line(line, 10), "{line:?}");
        }
        for other in ["", "  ", "a\tb", "a\nb", "a\u{a0}b", "a\u{ad}b", "\u{feff}a", "a\u{2028}b", "\u{e000}", "eleven rasps"] {
            assert!(!is_line(other, 10), "{other:?}");
        }
    }
}
