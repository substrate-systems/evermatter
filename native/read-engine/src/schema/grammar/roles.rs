//! The grammar of the roles that a relationship to the vault's owner names (`relationship_roles._Adapter`): an overlay
//! adds roles, and it gives a shipped one more forms or takes it out of service.
//!
//! The forms of a role are its key, its label and its aliases, folded as recall folds a turn. A form belongs to one role
//! that is in service.

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::Value;

use super::narrowed::Narrowed;
use super::{Document, Said};
use crate::derive::unicode::{casefold, class, nfkc, require_assigned, strip, Class};
use crate::derive::value::V;
use crate::note::{back, require};
use crate::protocol::Reason::{PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::Entry;
use crate::schema::Registry;

/// The state of the grammar (`save_state_schema._roles`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Roles {
    pub narrowed: Narrowed,
    /// The attribute that lists the forms which need no word before them.
    bare: String,
    /// How many forms a role has, and how many words and characters a form has.
    most_forms: usize,
    most_words: usize,
    most_letters: usize,
}

impl Roles {
    pub fn stated(state: &Value) -> Result<Roles, Refusal> {
        Roles::deserialize(state).map_err(|_| back(RegistrySkew))
    }

    /// `_Adapter.parse_document`. Each row meets the roles as the rows before it left them.
    pub fn read(&self, registry: &Registry, document: &Document) -> Result<Said, Refusal> {
        // The forms of each role that is in service.
        let mut held: BTreeMap<String, Vec<String>> = BTreeMap::new();
        for entry in self.narrowed.shipped.iter().filter(|entry| entry.is_active()) {
            held.insert(entry.key.clone(), self.forms(entry)?);
        }
        self.narrowed.read(registry, document, |entry, _, _| {
            let forms = self.check(entry)?;
            held.remove(&entry.key);
            if entry.is_active() {
                let is_taken = |form: &String| held.values().any(|others| others.contains(form));
                require(!forms.iter().any(is_taken), PageUnported)?;
                held.insert(entry.key.clone(), forms);
            }
            Ok(())
        })
    }

    /// `_Adapter.put`. The row of a shipped role holds the aliases that the pack lacks.
    pub fn put(&self, document: &mut Document, entry: &Entry) -> Result<(), Refusal> {
        self.narrowed.put(document, entry, |narrowed, entry, base| {
            let added: Vec<V> = entry.aliases.iter().filter(|alias| !base.aliases.contains(alias)).map(V::str).collect();
            let changed = narrowed.changed(entry);
            let mut parts = Vec::new();
            if !added.is_empty() {
                parts.push((V::str("aliases"), V::Seq(added)));
            }
            if !changed.is_empty() {
                parts.push((V::str("attributes"), V::Map(changed)));
            }
            parts
        })
    }

    /// `_check` of the role alone, which gives its forms.
    fn check(&self, entry: &Entry) -> Result<Vec<String>, Refusal> {
        let forms = self.forms(entry)?;
        require(forms.len() <= self.most_forms, PageUnported)?;
        for form in &forms {
            let words = words(form);
            // A form of words alone is printable: no letter, number or mark is hidden.
            let is_sound = form.chars().count() <= self.most_letters
                && (1..=self.most_words).contains(&words.len())
                && words.join(" ") == *form;
            require(is_sound, PageUnported)?;
        }
        for form in self.bare_forms(entry)? {
            require(forms.contains(&form) && words(&form).len() == 1, PageUnported)?;
        }
        Ok(forms)
    }

    /// `forms_of`.
    fn forms(&self, entry: &Entry) -> Result<Vec<String>, Refusal> {
        let names = [&entry.key, &entry.label].into_iter().chain(&entry.aliases);
        self.folded(names.map(String::as_str))
    }

    /// `_bare_forms`. Python takes any value that is false for an empty list.
    fn bare_forms(&self, entry: &Entry) -> Result<Vec<String>, Refusal> {
        match entry.attribute(&self.bare) {
            None | Some(V::Null) => Ok(Vec::new()),
            Some(V::Seq(items)) => {
                let texts: Option<Vec<&str>> = items.iter().map(V::as_str).collect();
                self.folded(texts.ok_or_else(|| back(PageUnported))?.into_iter())
            }
            Some(_) => Err(back(PageUnported)),
        }
    }

    /// Each name folded, without those that are empty then, and none twice. Refuses a letter that the worker's version
    /// of Unicode lacks or folds otherwise.
    fn folded<'a>(&self, names: impl Iterator<Item = &'a str>) -> Result<Vec<String>, Refusal> {
        let mut folded = Vec::new();
        for name in names {
            require_assigned(self.narrowed.unicode, name)?;
            let form = strip(&normalize(name)).to_owned();
            if !form.is_empty() && !folded.contains(&form) {
                folded.push(form);
            }
        }
        Ok(folded)
    }
}

/// `working_set_index.normalize`: the apostrophe and the hyphen of a typesetter are the plain ones, and a soft hyphen
/// goes.
fn normalize(text: &str) -> String {
    let folded = casefold(strip(&nfkc(text)));
    let plain = |c: char| match c {
        '\u{2019}' => Some('\''),
        '\u{2010}' => Some('-'),
        '\u{ad}' => None,
        c => Some(c),
    };
    folded.chars().filter_map(plain).collect()
}

/// `working_set_index.tokens_of`: runs of letters, numbers and marks, which may hold an apostrophe or a hyphen after the
/// first character.
fn words(text: &str) -> Vec<String> {
    let mut words: Vec<String> = Vec::new();
    let mut is_open = false;
    for c in normalize(text).chars() {
        let class = class(c);
        let starts = matches!(class, Class::Letter | Class::Decimal | Class::Number);
        let is_mark = matches!(class, Class::NonspacingMark | Class::SpacingMark | Class::EnclosingMark);
        match words.last_mut() {
            Some(word) if is_open && (starts || is_mark || matches!(c, '\'' | '-')) => word.push(c),
            _ => {
                is_open = starts;
                if starts {
                    words.push(c.to_string());
                }
            }
        }
    }
    words
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_form_is_folded_and_cut_into_words() {
        assert_eq!(normalize(" Quay\u{2010}Ma\u{ad}ster\u{2019}s "), "quay-master's");
        assert_eq!((normalize("STRAßE").as_str(), normalize("ﬁne Ｒope").as_str()), ("strasse", "fine rope"));
        let cut = |text: &str| words(text).join("|");
        assert_eq!((cut("the quay's rope-maker").as_str(), cut("-a 'b' c.d").as_str()), ("the|quay's|rope-maker", "a|b'|c|d"));
        assert_eq!((cut("o\u{301}ar õpetaja 3rd").as_str(), cut("--").as_str()), ("óar|õpetaja|3rd", ""));
        assert_eq!(cut("\u{301}a").as_str(), "a");
    }
}
