//! Frontmatter as Python holds it: `vault.yaml_safe_load` (libyaml's parser and PyYAML's safe constructor).
//!
//! The same libyaml reads the text here, so the two agree on every text that libyaml refuses. Tags, anchors and
//! merges are refused by name: PyYAML builds shared or merged objects from them.

use std::collections::HashMap;
use std::ffi::CStr;
use std::mem::MaybeUninit;

use unsafe_libyaml as sys;

use super::temporal::{Date, DateTime};
use super::{work, Derived, Refusal};
use crate::json::J;
use crate::yaml::{self, NoValue, Y};

/// One loaded value. A mapping keeps its keys in the order Python's `dict` holds them.
#[derive(Clone, Debug)]
pub enum V {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(String),
    Date(Date),
    DateTime(DateTime),
    Seq(Vec<V>),
    Map(Vec<(V, V)>),
}

/// As Python compares two loaded headers. PyYAML gives every `.nan` the same object, and a container takes an object
/// as equal to itself.
impl PartialEq for V {
    fn eq(&self, other: &V) -> bool {
        match (self, other) {
            (V::Null, V::Null) => true,
            (V::Bool(one), V::Bool(two)) => one == two,
            (V::Int(one), V::Int(two)) => one == two,
            (V::Float(one), V::Float(two)) => one == two || one.is_nan() && two.is_nan(),
            (V::Str(one), V::Str(two)) => one == two,
            (V::Date(one), V::Date(two)) => one == two,
            (V::DateTime(one), V::DateTime(two)) => one == two,
            (V::Seq(one), V::Seq(two)) => one == two,
            (V::Map(one), V::Map(two)) => one == two,
            _ => false,
        }
    }
}

/// A YAML text either loads or fails in Python, and a page's rows depend on which.
pub enum Loaded {
    /// `unique` says that no mapping names a key twice, which the strict reading refuses.
    Value { value: V, unique: bool },
    Invalid,
}

impl V {
    pub fn str(text: impl Into<String>) -> V {
        V::Str(text.into())
    }

    pub fn get(&self, key: &str) -> Option<&V> {
        match self {
            V::Map(entries) => entries
                .iter()
                .find(|(name, _)| matches!(name, V::Str(name) if name == key))
                .map(|(_, value)| value),
            _ => None,
        }
    }

    pub fn has(&self, key: &str) -> bool {
        self.get(key).is_some()
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            V::Str(text) => Some(text),
            _ => None,
        }
    }

    pub fn as_float(&self) -> Option<f64> {
        match self {
            V::Float(value) => Some(*value),
            _ => None,
        }
    }

    /// `bool(value)`.
    pub fn truthy(&self) -> bool {
        match self {
            V::Null => false,
            V::Bool(value) => *value,
            V::Int(value) => *value != 0,
            V::Float(value) => *value != 0.0,
            V::Str(value) => !value.is_empty(),
            V::Date(_) | V::DateTime(_) => true,
            V::Seq(items) => !items.is_empty(),
            V::Map(entries) => !entries.is_empty(),
        }
    }

    /// `str(value)` of a scalar. The `repr` of a list or a mapping is not ported.
    pub fn text(&self) -> Derived<String> {
        Ok(match self {
            V::Null => "None".into(),
            V::Bool(value) => if *value { "True" } else { "False" }.into(),
            V::Int(value) => value.to_string(),
            V::Float(value) => super::pyjson::float_repr(*value),
            V::Str(value) => value.clone(),
            V::Date(value) => value.iso(),
            V::DateTime(value) => value.iso(' '),
            V::Seq(_) | V::Map(_) => return Err(Refusal("text of a collection value")),
        })
    }

    /// The value as `json.dumps(value, default=str)` takes it.
    pub fn json(&self) -> Derived<J> {
        Ok(match self {
            V::Null => J::Null,
            V::Bool(value) => J::Bool(*value),
            V::Int(value) => J::Int(*value),
            V::Float(value) => J::Float(*value),
            V::Str(value) => J::str(value),
            V::Date(_) | V::DateTime(_) => J::Str(self.text()?),
            V::Seq(items) => J::Arr(items.iter().map(V::json).collect::<Derived<_>>()?),
            V::Map(entries) => {
                let entry = |(key, value): &(V, V)| match key {
                    V::Str(key) => Ok((key.clone(), value.json()?)),
                    _ => Err(Refusal("a key that is no text")),
                };
                J::Obj(entries.iter().map(entry).collect::<Derived<_>>()?)
            }
        })
    }

    /// `str(value) if value else None`, the reading most frontmatter fields get.
    pub fn text_if_truthy(value: Option<&V>) -> Derived<Option<String>> {
        match value {
            Some(value) if value.truthy() => value.text().map(Some),
            _ => Ok(None),
        }
    }
}

/// PyYAML raises `RecursionError` at its interpreter's depth; far below it the two agree.
const MAX_DEPTH: usize = 64;

pub fn load(text: &str) -> Derived<Loaded> {
    // libyaml drops the mark for PyYAML. But what looks for a field in the lines of a header would miss the one behind it.
    if text.starts_with('\u{feff}') {
        return Err(Refusal("byte-order mark in the header"));
    }
    // SAFETY: the parser is initialised before its first use, it borrows `text`, which outlives it, and every event
    // that it returns is deleted once, by `Event`'s drop. `Parser`'s drop deletes the parser itself.
    unsafe {
        let mut parser = MaybeUninit::<sys::yaml_parser_t>::uninit();
        if sys::yaml_parser_initialize(parser.as_mut_ptr()).fail {
            return Err(Refusal("yaml parser memory"));
        }
        let mut parser = Parser { raw: parser, open: 0, unique: true };
        let raw = parser.raw.as_mut_ptr();
        sys::yaml_parser_set_input_string(raw, text.as_ptr(), text.len() as u64);
        sys::yaml_parser_set_encoding(raw, sys::YAML_UTF8_ENCODING);
        match parser.document() {
            Ok(value) => Ok(Loaded::Value { value, unique: parser.unique }),
            Err(Stop::Invalid) => Ok(Loaded::Invalid),
            Err(Stop::Refused(refusal)) => Err(refusal),
        }
    }
}

enum Stop {
    /// PyYAML raises: libyaml reads no document there, or no value can be made. Only what is known to raise says so, for
    /// the page then counts as one without a header.
    Invalid,
    Refused(Refusal),
}

struct Parser {
    raw: MaybeUninit<sys::yaml_parser_t>,
    /// The lists and mappings that are open. libyaml looks at each of them again at every mark.
    open: usize,
    unique: bool,
}

impl Drop for Parser {
    fn drop(&mut self) {
        // SAFETY: `load` initialised it.
        unsafe { sys::yaml_parser_delete(self.raw.as_mut_ptr()) }
    }
}

struct Event(sys::yaml_event_t);

impl Drop for Event {
    fn drop(&mut self) {
        // SAFETY: libyaml filled it, and nothing else deletes it.
        unsafe { sys::yaml_event_delete(&mut self.0) }
    }
}

impl Parser {
    fn next(&mut self) -> Result<Event, Stop> {
        let mut event = MaybeUninit::<sys::yaml_event_t>::uninit();
        // SAFETY: the parser is initialised; a successful call fills the event.
        unsafe {
            if sys::yaml_parser_parse(self.raw.as_mut_ptr(), event.as_mut_ptr()).fail {
                return Err(Stop::Invalid);
            }
            let event = Event(event.assume_init());
            match event.0.type_ {
                sys::YAML_SEQUENCE_START_EVENT | sys::YAML_MAPPING_START_EVENT => self.open += 1,
                sys::YAML_SEQUENCE_END_EVENT | sys::YAML_MAPPING_END_EVENT => self.open -= 1,
                _ => {}
            }
            work::add(self.open);
            Ok(event)
        }
    }

    /// `get_single_node`: at most one document, and nothing after it.
    fn document(&mut self) -> Result<V, Stop> {
        self.next()?; // the stream start
        let first = self.next()?;
        if first.0.type_ == sys::YAML_STREAM_END_EVENT {
            return Ok(V::Null);
        }
        let event = self.next()?;
        let value = self.node(event, 0);
        // PyYAML composes the whole document before it constructs a value, so a later syntax error wins over a
        // refusal: read on to the end before the answer. Not through a pile of brackets, which costs its square.
        if let Err(Stop::Refused(refusal)) = value {
            while self.open <= 2 * MAX_DEPTH && self.next()?.0.type_ != sys::YAML_STREAM_END_EVENT {}
            return Err(Stop::Refused(refusal));
        }
        let value = value?;
        self.next()?; // the document end
        if self.next()?.0.type_ != sys::YAML_STREAM_END_EVENT {
            return Err(Stop::Invalid);
        }
        Ok(value)
    }

    fn node(&mut self, event: Event, depth: usize) -> Result<V, Stop> {
        if depth > MAX_DEPTH {
            return Err(Stop::Refused(Refusal("deep frontmatter")));
        }
        // SAFETY: each union field is read only for its own event type.
        unsafe {
            match event.0.type_ {
                sys::YAML_ALIAS_EVENT => Err(Stop::Refused(Refusal("yaml alias"))),
                sys::YAML_SCALAR_EVENT => {
                    let scalar = &event.0.data.scalar;
                    if !scalar.anchor.is_null() {
                        return Err(Stop::Refused(Refusal("yaml anchor")));
                    }
                    if !scalar.tag.is_null() {
                        return Err(Stop::Refused(Refusal("yaml tag")));
                    }
                    let bytes = std::slice::from_raw_parts(scalar.value, scalar.length as usize);
                    let text = std::str::from_utf8(bytes).map_err(|_| Stop::Refused(Refusal("yaml scalar")))?;
                    if scalar.plain_implicit {
                        plain(text)
                    } else {
                        Ok(V::str(text))
                    }
                }
                sys::YAML_SEQUENCE_START_EVENT => {
                    let start = &event.0.data.sequence_start;
                    refuse_marked(start.anchor, start.tag)?;
                    let mut items = Vec::new();
                    loop {
                        let next = self.next()?;
                        if next.0.type_ == sys::YAML_SEQUENCE_END_EVENT {
                            return Ok(V::Seq(items));
                        }
                        items.push(self.node(next, depth + 1)?);
                    }
                }
                sys::YAML_MAPPING_START_EVENT => {
                    let start = &event.0.data.mapping_start;
                    refuse_marked(start.anchor, start.tag)?;
                    let mut entries: Vec<(V, V)> = Vec::new();
                    let mut places: HashMap<Key, usize> = HashMap::new();
                    loop {
                        let next = self.next()?;
                        if next.0.type_ == sys::YAML_MAPPING_END_EVENT {
                            return Ok(V::Map(entries));
                        }
                        let key = self.key(next, depth)?;
                        let next = self.next()?;
                        let value = self.node(next, depth + 1)?;
                        // A later pair replaces the value of an equal key and keeps its place.
                        let place = Key::of(&key).map(|key| *places.entry(key).or_insert(entries.len()));
                        match place.and_then(|place| entries.get_mut(place)) {
                            Some(entry) => {
                                entry.1 = value;
                                self.unique = false;
                            }
                            None => entries.push((key, value)),
                        }
                    }
                }
                _ => Err(Stop::Refused(Refusal("yaml event"))),
            }
        }
    }

    fn key(&mut self, event: Event, depth: usize) -> Result<V, Stop> {
        // SAFETY: as in `node`.
        unsafe {
            if event.0.type_ == sys::YAML_SCALAR_EVENT && event.0.data.scalar.plain_implicit {
                let scalar = &event.0.data.scalar;
                match std::slice::from_raw_parts(scalar.value, scalar.length as usize) {
                    b"<<" => return Err(Stop::Refused(Refusal("yaml merge"))),
                    b"=" => return Ok(V::str("=")),
                    _ => {}
                }
            }
        }
        match self.node(event, depth + 1)? {
            // Python cannot hash either: the constructor raises.
            V::Seq(_) | V::Map(_) => Err(Stop::Invalid),
            // Two spellings of one instant are one key of a `dict`.
            V::DateTime(_) => Err(Stop::Refused(Refusal("instant as a key"))),
            key => Ok(key),
        }
    }
}

/// What two equal keys of a `dict` share: a truth value and a number with no fraction are one integer.
#[derive(PartialEq, Eq, Hash)]
enum Key {
    Null,
    Int(i64),
    /// The bits of a number with a fraction, or of one that no integer here holds.
    Float(u64),
    Str(String),
    Date(Date),
}

impl Key {
    /// None for a key that equals no other one: `.nan`.
    fn of(value: &V) -> Option<Key> {
        const WHOLE: std::ops::Range<f64> = -9_223_372_036_854_775_808.0..9_223_372_036_854_775_808.0;
        Some(match value {
            V::Bool(value) => Key::Int(*value as i64),
            V::Int(value) => Key::Int(*value),
            V::Float(value) if value.is_nan() => return None,
            V::Float(value) if value.fract() == 0.0 && WHOLE.contains(value) => Key::Int(*value as i64),
            V::Float(value) => Key::Float(value.to_bits()),
            V::Str(value) => Key::Str(value.clone()),
            V::Date(value) => Key::Date(*value),
            V::Null | V::DateTime(_) | V::Seq(_) | V::Map(_) => Key::Null,
        })
    }
}

unsafe fn refuse_marked(anchor: *const u8, tag: *const u8) -> Result<(), Stop> {
    if !anchor.is_null() {
        return Err(Stop::Refused(Refusal("yaml anchor")));
    }
    if !tag.is_null() {
        let _ = CStr::from_ptr(tag.cast());
        return Err(Stop::Refused(Refusal("yaml tag")));
    }
    Ok(())
}

/// A plain scalar with the type that PyYAML's resolvers and constructors give it.
fn plain(text: &str) -> Result<V, Stop> {
    match yaml::resolve(text) {
        Ok(Y::Null) => Ok(V::Null),
        Ok(Y::Bool(value)) => Ok(V::Bool(value)),
        Ok(Y::Int(value)) => Ok(V::Int(value)),
        Ok(Y::Float(value)) => Ok(V::Float(value)),
        Ok(Y::Str(value)) => Ok(V::Str(value)),
        Ok(Y::Time(value)) => match (Date::parse(&value), DateTime::parse(&value)) {
            (Some(date), _) => Ok(V::Date(date)),
            (None, Some(moment)) => Ok(V::DateTime(moment)),
            _ => Err(Stop::Refused(Refusal("timestamp"))),
        },
        Ok(Y::Seq(_) | Y::Map(_)) => Err(Stop::Refused(Refusal("yaml scalar"))),
        // An impossible date, or a merge or value mark that is no key.
        Err(NoValue::Raises(_)) => Err(Stop::Invalid),
        Err(NoValue::Unported(why)) => Err(Stop::Refused(Refusal(why))),
    }
}
