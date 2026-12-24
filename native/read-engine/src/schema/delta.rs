//! What a delta makes of an overlay (`registry.apply_delta`).

use serde_json::Value;

use super::grammar::{Document, Grammar};
use super::{value, Check, Registry};
use crate::derive::unicode::{casefold, strip};
use crate::derive::value::V;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::Refusal;

/// The two values of an entry's status that Python's code implements (`registry._STATUSES`).
pub const ACTIVE: &str = "active";
pub const DEPRECATED: &str = "deprecated";
/// `FixedPackAdapter.normalize_key`.
const MAX_KEY: usize = 64;
/// `sync_providers._check`.
const MAX_PATH: usize = 255;

/// `registry.Entry`.
#[derive(Clone, Debug, PartialEq)]
pub struct Entry {
    pub key: String,
    pub label: String,
    pub description: String,
    pub guidance: String,
    pub aliases: Vec<String>,
    pub status: String,
    pub replaced_by: Option<String>,
    pub parent: Option<String>,
    pub attributes: Vec<(String, V)>,
    /// Whether the product ships it, so that no save may change it.
    pub is_shipped: bool,
}

impl Entry {
    /// An entry of the pack from its `as_dict()`.
    pub fn shipped(row: &V) -> Result<Entry, Refusal> {
        let text = |name: &str| row.get(name).and_then(V::as_str).map(str::to_owned);
        let key = text("key").ok_or_else(|| back(PageUnported))?;
        let entry = Entry::over(&key, row, None, is_plain)?;
        Ok(Entry { is_shipped: true, ..entry })
    }

    /// The same for a grammar that puts the keys of every mapping in an order of its own.
    pub fn shipped_in_order(row: &V) -> Result<Entry, Refusal> {
        let key = row.get("key").and_then(V::as_str).ok_or_else(|| back(PageUnported))?;
        Ok(Entry { is_shipped: true, ..Entry::over(key, row, None, is_orderless)? })
    }

    /// `registry._patch` of a row whose fields the registry takes, over `base`. `is_kept` says which value of an
    /// attribute the engine holds as Python does.
    fn over(key: &str, row: &V, base: Option<&Entry>, is_kept: fn(&V) -> bool) -> Result<Entry, Refusal> {
        let text = |name: &str| match row.get(name) {
            None | Some(V::Null) => Ok(None),
            Some(V::Str(text)) => Ok((!text.is_empty()).then(|| strip(text).to_owned())),
            Some(_) => Err(back(ArgsUnported)),
        };
        let status = match row.get("status") {
            Some(V::Str(status)) if !status.is_empty() => status.clone(),
            Some(value) if !matches!(value, V::Null | V::Str(_)) => return Err(back(ArgsUnported)),
            _ => base.map_or_else(|| ACTIVE.to_owned(), |base| base.status.clone()),
        };
        require(status == ACTIVE || status == DEPRECATED, ArgsUnported)?;
        let given = row.get("aliases").map(strings).transpose()?.unwrap_or_default();
        let mut aliases: Vec<String> = Vec::new();
        for alias in base.iter().flat_map(|base| &base.aliases).chain(&given) {
            if !aliases.contains(alias) {
                aliases.push(alias.clone());
            }
        }
        let mut attributes = base.map(|base| base.attributes.clone()).unwrap_or_default();
        for (name, value) in fields(row.get("attributes").unwrap_or(&V::Map(Vec::new())))? {
            require(is_kept(value), ArgsUnported)?;
            match attributes.iter_mut().find(|(held, _)| held == name) {
                Some((_, held)) => *held = value.clone(),
                None => attributes.push((name.to_owned(), value.clone())),
            }
        }
        let (replaced_by, parent) = (text("replaced_by")?, text("parent")?);
        // Python keeps an empty text here, and tells it from none.
        require([&replaced_by, &parent].iter().all(|key| key.as_deref() != Some("")), ArgsUnported)?;
        let kept = |given: Option<String>, held: fn(&Entry) -> &String| {
            given.or_else(|| base.map(|base| held(base).clone())).unwrap_or_default()
        };
        Ok(Entry {
            key: key.to_owned(),
            label: kept(text("label")?, |base| &base.label),
            description: kept(text("description")?, |base| &base.description),
            guidance: kept(text("guidance")?, |base| &base.guidance),
            aliases,
            status,
            replaced_by: replaced_by.or_else(|| base.and_then(|base| base.replaced_by.clone())),
            parent: parent.or_else(|| base.and_then(|base| base.parent.clone())),
            attributes,
            is_shipped: false,
        })
    }

    pub fn is_active(&self) -> bool {
        self.status == ACTIVE
    }

    /// `Entry.as_dict`.
    pub fn as_dict(&self) -> Result<J, Refusal> {
        let mut row = self.row()?;
        row.insert(2, ("origin".into(), J::str(if self.is_shipped { "pack" } else { "vault" })));
        Ok(J::Obj(row))
    }

    /// `Entry.as_dict` without the origin.
    pub fn row(&self) -> Result<Vec<(String, J)>, Refusal> {
        let mut row = vec![("key", J::str(&self.key)), ("status", J::str(&self.status))];
        for (name, text) in self.texts() {
            row.push((name, J::str(text)));
        }
        if !self.aliases.is_empty() {
            row.push(("aliases", J::Arr(self.aliases.iter().map(J::str).collect())));
        }
        if !self.attributes.is_empty() {
            let attribute = |(name, value): &(String, V)| Ok((name.clone(), value.json()?));
            row.push(("attributes", J::Obj(self.attributes.iter().map(attribute).collect::<Result<_, Refusal>>()?)));
        }
        Ok(row.into_iter().map(|(name, value)| (name.to_owned(), value)).collect())
    }

    /// The texts that are not empty, in the order of `as_dict`.
    pub fn texts(&self) -> impl Iterator<Item = (&'static str, &str)> {
        let texts = [
            ("label", self.label.as_str()),
            ("description", &self.description),
            ("guidance", &self.guidance),
            ("parent", self.parent.as_deref().unwrap_or_default()),
            ("replaced_by", self.replaced_by.as_deref().unwrap_or_default()),
        ];
        texts.into_iter().filter(|(_, text)| !text.is_empty())
    }

    pub fn attribute(&self, name: &str) -> Option<&V> {
        self.attributes.iter().find(|(held, _)| held == name).map(|(_, value)| value)
    }

    /// Whether the two have the same attributes, in any order.
    fn has_attributes_of(&self, other: &Entry) -> bool {
        self.attributes.len() == other.attributes.len()
            && self.attributes.iter().all(|(name, value)| other.attribute(name) == Some(value))
    }

    /// Whether Python finds the two equal.
    pub fn equals(&self, other: &Entry) -> bool {
        let without = |entry: &Entry| Entry { attributes: Vec::new(), ..entry.clone() };
        self.has_attributes_of(other) && without(self) == without(other)
    }
}

/// The overlay of a registry and every entry that is then in effect.
#[derive(Clone)]
pub struct Overlay {
    pub grammar: Grammar,
    pub document: Document,
    pub entries: Vec<Entry>,
    /// The entries of each registry that this overlay holds (`Said::sharing`).
    pub sharing: Vec<(String, Vec<Entry>)>,
}

impl Overlay {
    pub fn read(registry: &Registry, grammar: Grammar, text: Option<&str>) -> Result<Overlay, Refusal> {
        let document = grammar.document(text)?;
        Overlay::parsed(registry, grammar, document)
    }

    fn parsed(registry: &Registry, grammar: Grammar, document: Document) -> Result<Overlay, Refusal> {
        let said = grammar.read(registry, &document)?;
        validate_replacements(&said.entries)?;
        Ok(Overlay { grammar, document, entries: said.entries, sharing: said.sharing })
    }

    fn put(&mut self, entry: Entry) -> Result<(), Refusal> {
        self.grammar.put(&mut self.document, &entry, find(&self.entries, &entry.key))?;
        match self.entries.iter_mut().find(|held| held.key == entry.key) {
            Some(held) => *held = entry,
            None => self.entries.push(entry),
        }
        Ok(())
    }

    pub fn own(&self) -> impl Iterator<Item = &Entry> {
        self.entries.iter().filter(|entry| !entry.is_shipped)
    }
}

/// What a delta does (`registry.apply_delta`).
pub struct Change {
    pub after: Overlay,
    /// The entries that it changes, in the order of the reply.
    pub touched: Vec<String>,
    /// The entries that `remove` names, which it deprecates because nothing counts their use.
    pub removal: Vec<String>,
}

impl Change {
    /// The entry of a key that the delta names.
    pub fn entry(&self, key: &str) -> Result<&Entry, Refusal> {
        find(&self.after.entries, key).ok_or_else(|| back(ArgsUnported))
    }

    /// `contract._removal_report`.
    pub fn report(&self) -> Result<J, Refusal> {
        let row = |key: &String| {
            let replacement = self.entry(key)?.replaced_by.as_ref().map_or(J::Null, J::str);
            Ok((key.clone(), J::obj([("action", J::str("deprecated")), ("replaced_by", replacement)])))
        };
        Ok(J::Obj(self.removal.iter().map(row).collect::<Result<_, Refusal>>()?))
    }
}

pub fn apply(registry: &Registry, before: &Overlay, delta: &Value) -> Result<Change, Refusal> {
    let delta = delta.as_object().filter(|delta| !delta.is_empty()).ok_or_else(|| back(ArgsUnported))?;
    let is_verb = |name: &String| matches!(name.as_str(), "upsert" | "alias" | "deprecate" | "remove");
    require(delta.keys().all(is_verb), ArgsUnported)?;
    let grammar = &before.grammar;
    let upsert = only(grammar, delta.get("upsert"))?;
    let alias = only(grammar, delta.get("alias"))?;
    let deprecate = only(grammar, delta.get("deprecate"))?;
    let remove = match delta.get("remove") {
        None => Vec::new(),
        Some(Value::Array(keys)) => keys.iter().map(|key| canonical(grammar, key.as_str())).collect::<Result<_, _>>()?,
        Some(_) => return Err(back(ArgsUnported)),
    };
    let mut after = before.clone();
    let mut touched: Vec<String> = Vec::new();
    let mut touch = |after: &mut Overlay, entry: Entry| {
        if !touched.contains(&entry.key) {
            touched.push(entry.key.clone());
        }
        after.put(entry)
    };
    if let Some((key, row)) = upsert {
        let base = find(&after.entries, key);
        let row = after.grammar.ordered(ordered(registry, value(row)?)?)?;
        let entry = patched(registry, key, &row, base)?;
        if let Some(base) = base {
            check_in_place(registry, base, &entry)?;
        }
        touch(&mut after, entry)?;
    }
    if let Some((key, given)) = alias {
        let base = known(&after, key)?;
        // Python takes the row of an alias as one with that field, which a registry without aliases then refuses.
        let row = V::Map(vec![(V::str("aliases"), value(given)?)]);
        let entry = patched(registry, key, &row, Some(base))?;
        touch(&mut after, entry)?;
    }
    let named: Vec<&str> = [upsert, alias, deprecate].into_iter().flatten().map(|(key, _)| key).collect();
    let mut turned = Vec::new();
    if let Some((key, replacement)) = deprecate {
        let replacement = match replacement {
            Value::Null => None,
            Value::String(replacement) => Some(replacement.as_str()).filter(|replacement| !replacement.is_empty()),
            _ => return Err(back(ArgsUnported)),
        };
        require(replacement.is_some() || !grammar.needs_replacement(), ArgsUnported)?;
        turned.push((key, replacement));
    }
    for (at, key) in remove.iter().enumerate() {
        require(!named.contains(key) && !remove[..at].contains(key), ArgsUnported)?;
        let base = known(&after, key)?;
        require(!base.is_shipped, ArgsUnported)?;
        after.grammar.remove()?;
        if base.is_active() {
            turned.push((key, None));
        }
    }
    for (key, replacement) in turned {
        let base = known(&after, key)?;
        if !base.is_active() {
            require(base.replaced_by.as_deref() == replacement, ArgsUnported)?;
            continue;
        }
        let (status, replaced_by) = (DEPRECATED.to_owned(), replacement.map(str::to_owned));
        let entry = Entry { status, replaced_by, ..base.clone() };
        touch(&mut after, entry)?;
    }
    let sent: Vec<Entry> = touched.iter().filter_map(|key| find(&after.entries, key).cloned()).collect();
    // The text that is there had no fault, so one that is there now is the proposal's.
    let after = Overlay::parsed(registry, after.grammar, after.document)
        .map_err(|refusal| if refusal == back(PageUnported) { back(ArgsUnported) } else { refusal })?;
    after.grammar.admits(&before.entries, &sent, &after.entries)?;
    if after.grammar.hangs_on_order() {
        // Python saves such a text, and finds the fault when it reads it.
        Overlay::read(registry, after.grammar.clone(), Some(&after.render()?)).map_err(|_| back(ArgsUnported))?;
    }
    require(after.own().count() <= registry.cap, ArgsUnported)?;
    check(&registry.check, before, &after)?;
    let is_unreplaced = |entry: &Entry| !entry.is_active() && entry.replaced_by.is_none();
    // A revert left such an entry. A save keeps it but adds none.
    let was_so = |entry: &Entry| find(&before.entries, &entry.key).is_some_and(is_unreplaced);
    let is_sound = |entry: &Entry| !is_unreplaced(entry) || was_so(entry);
    require(!grammar.needs_replacement() || after.entries.iter().all(is_sound), ArgsUnported)?;
    before.keeps_spellings(&after)?;
    Ok(Change { after, touched, removal: remove.into_iter().map(str::to_owned).collect() })
}

/// The one key of a verb and what it gives. The engine's own reading of the call loses the order of several.
fn only<'a>(grammar: &Grammar, verb: Option<&'a Value>) -> Result<Option<(&'a str, &'a Value)>, Refusal> {
    let Some(verb) = verb else { return Ok(None) };
    let rows = verb.as_object().filter(|rows| rows.len() <= 1).ok_or_else(|| back(ArgsUnported))?;
    rows.iter().next().map(|(key, row)| Ok((canonical(grammar, Some(key))?, row))).transpose()
}

fn canonical<'a>(grammar: &Grammar, key: Option<&'a str>) -> Result<&'a str, Refusal> {
    key.filter(|key| grammar.is_key(key)).ok_or_else(|| back(ArgsUnported))
}

/// Whether the key is the one that `FixedPackAdapter.normalize_key` makes of it.
pub fn is_key(key: &str) -> bool {
    key.len() <= MAX_KEY && key.starts_with(|first: char| first.is_ascii_lowercase()) && token(key) == key
}

/// `registry.token`.
pub fn token(text: &str) -> String {
    let folded = casefold(strip(text));
    let words = folded.split(|c: char| !c.is_ascii_lowercase() && !c.is_ascii_digit());
    words.filter(|word| !word.is_empty()).collect::<Vec<_>>().join("-")
}

pub fn find<'a>(entries: &'a [Entry], key: &str) -> Option<&'a Entry> {
    entries.iter().find(|entry| entry.key == key)
}

/// An entry that a verb changes. The grammar says whether a shipped one may be.
fn known<'a>(overlay: &'a Overlay, key: &str) -> Result<&'a Entry, Refusal> {
    find(&overlay.entries, key).ok_or_else(|| back(ArgsUnported))
}

/// `registry._patch`. Each field and attribute of the row must be one that the registry takes.
pub fn patched(registry: &Registry, key: &str, row: &V, base: Option<&Entry>) -> Result<Entry, Refusal> {
    require(fields(row)?.iter().all(|(name, _)| registry.fields.iter().any(|field| field == name)), ArgsUnported)?;
    if let Some(attributes) = row.get("attributes") {
        let is_known = |(name, _): &(&str, &V)| registry.attributes.iter().any(|attribute| attribute == name);
        require(fields(attributes)?.iter().all(is_known), ArgsUnported)?;
    }
    let is_kept = match registry.grammar {
        word if word.orders_mappings() => is_orderless,
        word if word.holds_words() => is_worded,
        _ => is_plain,
    };
    Entry::over(key, row, base, is_kept)
}

/// The row of the call with its attributes in the caller's order.
fn ordered(registry: &Registry, mut row: V) -> Result<V, Refusal> {
    let V::Map(fields) = &mut row else { return Err(back(ArgsUnported)) };
    if let Some((_, V::Map(attributes))) = fields.iter_mut().find(|(name, _)| name.as_str() == Some("attributes")) {
        let place = |name: &V| registry.attribute_order.iter().position(|given| Some(given.as_str()) == name.as_str());
        require(attributes.len() == registry.attribute_order.len(), ArgsUnported)?;
        require(attributes.iter().all(|(name, _)| place(name).is_some()), ArgsUnported)?;
        attributes.sort_by_key(|(name, _)| place(name));
    }
    Ok(row)
}

/// `registry._check_in_place`: what an entry means never changes, and a deprecated one stays so.
fn check_in_place(registry: &Registry, before: &Entry, after: &Entry) -> Result<(), Refusal> {
    let keeps = |rule: &String| match rule.as_str() {
        "parent" => before.parent == after.parent,
        "description" => before.description == after.description,
        rule => match rule.strip_prefix("attributes.") {
            // Python finds an attribute that is missing equal to one that is null.
            Some(name) => {
                same(before.attribute(name).unwrap_or(&V::Null), after.attribute(name).unwrap_or(&V::Null))
            }
            None => false,
        },
    };
    require(registry.immutable.iter().all(keeps), ArgsUnported)?;
    let is_fixed = before.is_active() || !after.is_active() && after.replaced_by == before.replaced_by;
    require(is_fixed, ArgsUnported)
}

/// `registry.validate_replacements`: every chain of replacements ends in an active entry.
fn validate_replacements(entries: &[Entry]) -> Result<(), Refusal> {
    for entry in entries {
        let mut survivor = entry;
        for _ in 0..entries.len() {
            if survivor.is_active() {
                break;
            }
            match (&survivor.replaced_by, survivor.key == entry.key) {
                (Some(next), _) => survivor = find(entries, next).ok_or_else(|| back(ArgsUnported))?,
                (None, true) => break, // deprecated with no replacement
                (None, false) => return Err(back(ArgsUnported)),
            }
        }
        require(survivor.is_active() || survivor.key == entry.key && entry.replaced_by.is_none(), ArgsUnported)?;
    }
    Ok(())
}

/// The adapter's own check of every entry of `after`. Python has judged each one of `before`.
pub fn check(check: &Check, before: &Overlay, after: &Overlay) -> Result<(), Refusal> {
    if let Some(values) = &check.values {
        let text = |entry: &Entry, name: &str| entry.attribute(name).and_then(V::as_str).map(str::to_owned);
        let is_sound = |entry: &Entry| {
            values.iter().all(|(name, known)| text(entry, name).is_some_and(|value| known.contains(&value)))
                && check.paths.iter().all(|name| text(entry, name).is_some_and(|value| is_short_path(&value)))
        };
        return require(after.own().all(is_sound), ArgsUnported);
    }
    // Python's check reads these fields of each entry and compares it with those before it. So it finds no fault with
    // the entries that stand as they stood, in the same order, whichever of them are gone.
    let is_same = |one: &Entry, two: &Entry| {
        let reads = |field: &str| check.reads.iter().any(|name| name == field);
        one.key == two.key
            && one.has_attributes_of(two)
            && (!reads("label") || one.label == two.label)
            && (!reads("description") || one.description == two.description)
            && (!reads("aliases") || one.aliases == two.aliases)
    };
    let is_known = |field: &String| matches!(field.as_str(), "label" | "description" | "aliases");
    require(check.reads.iter().all(is_known), ArgsUnported)?;
    let mut held = before.own();
    require(after.own().all(|entry| held.any(|held| is_same(held, entry))), ArgsUnported)
}

/// `sync_providers._check` of a path below a folder.
fn is_short_path(path: &str) -> bool {
    !strip(path).is_empty()
        && path.chars().count() <= MAX_PATH
        && !path.contains('\\')
        && path.chars().nth(1) != Some(':') // a drive
        && path.split('/').all(|part| !matches!(part, "" | "." | ".."))
}

/// `registry._string_list`.
pub fn strings(given: &V) -> Result<Vec<String>, Refusal> {
    let V::Seq(items) = given else { return Err(back(ArgsUnported)) };
    let texts = items.iter().map(|item| item.as_str().map(strip).ok_or_else(|| back(ArgsUnported)));
    Ok(texts.collect::<Result<Vec<_>, _>>()?.into_iter().filter(|text| !text.is_empty()).map(str::to_owned).collect())
}

/// The entries of a mapping with keys of text.
fn fields(row: &V) -> Result<Vec<(&str, &V)>, Refusal> {
    let V::Map(entries) = row else { return Err(back(ArgsUnported)) };
    entries.iter().map(|(name, value)| Ok((name.as_str().ok_or_else(|| back(ArgsUnported))?, value))).collect()
}

/// Whether JSON and YAML both keep the value: no date, no number that is none, and no mapping whose order would count.
fn is_plain(value: &V) -> bool {
    match value {
        V::Null | V::Bool(_) | V::Int(_) | V::Str(_) => true,
        V::Float(value) => value.is_finite(),
        V::Seq(items) => items.iter().all(|item| !matches!(item, V::Seq(_) | V::Map(_)) && is_plain(item)),
        // Of lists alone: in a mapping below a mapping another order could hide.
        V::Map(entries) => entries.len() <= 1 && entries.iter().all(|(_, held)| matches!(held, V::Seq(_)) && is_plain(held)),
        V::Date(_) | V::DateTime(_) => false,
    }
}

/// `is_plain` where the grammar settles the order of a mapping, so that one of several texts or lists loses nothing.
fn is_orderless(value: &V) -> bool {
    match value {
        V::Map(entries) => entries.iter().all(|(_, held)| !matches!(held, V::Map(_)) && is_plain(held)),
        _ => is_plain(value),
    }
}

/// `is_plain`, or a mapping of texts to texts. The dump sorts it, and the digest too.
fn is_worded(value: &V) -> bool {
    let is_words = |entries: &[(V, V)]| entries.iter().all(|(name, held)| name.as_str().is_some() && held.as_str().is_some());
    is_plain(value) || matches!(value, V::Map(entries) if is_words(entries))
}

/// Whether Python finds the two values equal: a mapping has no order, and a list has one.
pub fn same(one: &V, two: &V) -> bool {
    match (one, two) {
        (V::Map(one), V::Map(two)) => {
            let held = |key: &V| two.iter().find(|(name, _)| name == key).map(|(_, held)| held);
            one.len() == two.len() && one.iter().all(|(key, value)| held(key).is_some_and(|held| same(value, held)))
        }
        (V::Seq(one), V::Seq(two)) => one.len() == two.len() && one.iter().zip(two).all(|(one, two)| same(one, two)),
        (one, two) => one == two,
    }
}

/// `registry.added_keys`.
pub fn added(before: &[Entry], after: &[Entry]) -> Vec<String> {
    let was_active = |key: &str| find(before, key).is_some_and(Entry::is_active);
    let mut added: Vec<String> =
        after.iter().filter(|entry| entry.is_active() && !was_active(&entry.key)).map(|entry| entry.key.clone()).collect();
    added.sort();
    added
}
