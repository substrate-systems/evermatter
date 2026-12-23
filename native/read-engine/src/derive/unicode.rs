//! Character facts and string operations as Python answers them.
//!
//! `unicodedata` and `str` methods read one Unicode version, which differs between the supported Pythons.
//! `unicode_tables.rs` holds the classes and foldings of the newest one. Normalization and case mapping of an assigned
//! character never change between versions, so those come from the crate and the standard library. `require_assigned`
//! refuses text with a character that the worker's version does not assign or that has other facts there, so these
//! functions answer for each version that a `Version` names.

use serde::de::Error as _;
use serde::{Deserialize, Deserializer};
use unicode_normalization::UnicodeNormalization;

use super::unicode_tables::{CHANGED, CLASSES, FOLDS, VERSIONS};
use super::{Derived, Refusal};
use crate::fold::Unicode;

/// The version of the worker's tables (`unicodedata.unidata_version`), one of those that `unicode_tables` knows.
#[derive(Clone, Copy, Debug)]
pub struct Version {
    pub name: &'static str,
    unicode: Unicode,
}

impl TryFrom<String> for Version {
    type Error = String;

    fn try_from(stated: String) -> Result<Version, String> {
        let known = VERSIONS.iter().find(|(name, _)| *name == stated);
        let version = known.and_then(|&(name, _)| Some(Version { name, unicode: Unicode::named(name)? }));
        version.ok_or_else(|| format!("this engine has no tables of Unicode {stated}"))
    }
}

/// By hand, because the derived one reads a `&'static str` only from input that lives as long.
impl<'de> Deserialize<'de> for Version {
    fn deserialize<D: Deserializer<'de>>(stated: D) -> Result<Version, D::Error> {
        Version::try_from(String::deserialize(stated)?).map_err(D::Error::custom)
    }
}

impl Version {
    #[cfg(test)]
    pub fn newest() -> Version {
        let [.., (name, _)] = VERSIONS;
        Version::try_from(name.to_owned()).unwrap()
    }

    /// Whether the version has other facts of `c` than the tables here, or none.
    fn differs(self, c: char) -> bool {
        let is_later = |since: &str| Unicode::named(since).is_none_or(|since| self.unicode < since);
        class(c) == Class::Unassigned
            || self.unicode.predates(c)
            || CHANGED.iter().any(|&(changed, since)| changed == c as u32 && is_later(since))
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
#[repr(u8)]
pub enum Class {
    Unassigned = 0,
    Letter = 1,
    Decimal = 2,
    /// A number that is no decimal digit (Nl, No).
    Number = 3,
    NonspacingMark = 4,
    SpacingMark = 5,
    EnclosingMark = 6,
    Symbol = 7,
    Other = 8,
}

pub fn class(c: char) -> Class {
    let at = CLASSES.partition_point(|&(start, _)| start <= c as u32) - 1;
    match CLASSES[at].1 {
        0 => Class::Unassigned,
        1 => Class::Letter,
        2 => Class::Decimal,
        3 => Class::Number,
        4 => Class::NonspacingMark,
        5 => Class::SpacingMark,
        6 => Class::EnclosingMark,
        7 => Class::Symbol,
        _ => Class::Other,
    }
}

pub fn is_letter(c: char) -> bool {
    if c.is_ascii() {
        c.is_ascii_alphabetic()
    } else {
        class(c) == Class::Letter
    }
}

/// `str.isalnum`, which is also `[^\W_]` in `re`.
pub fn is_alnum(c: char) -> bool {
    if c.is_ascii() {
        c.is_ascii_alphanumeric()
    } else {
        matches!(class(c), Class::Letter | Class::Decimal | Class::Number)
    }
}

/// `\d` in `re`.
pub fn is_digit(c: char) -> bool {
    if c.is_ascii() {
        c.is_ascii_digit()
    } else {
        class(c) == Class::Decimal
    }
}

/// Unicode M*.
pub fn is_mark(c: char) -> bool {
    !c.is_ascii() && matches!(class(c), Class::NonspacingMark | Class::SpacingMark | Class::EnclosingMark)
}

/// `str.isspace` and `\s` in `re`: White_Space, and the four information separators.
pub fn is_space(c: char) -> bool {
    match c {
        '\t'..='\r' | '\x1c'..='\x1f' | ' ' => true,
        _ if c.is_ascii() => false,
        _ => c.is_whitespace(),
    }
}

/// Refuse a character that the worker's version does not assign or that it folds or classes otherwise. The same for a
/// sigma whose lower case is another one in the tables of the toolchain.
pub fn require_assigned(version: Version, text: &str) -> Derived<()> {
    if text.is_ascii() {
        return Ok(());
    }
    if text.chars().any(|c| !c.is_ascii() && version.differs(c)) {
        return Err(Refusal("a character that the worker's Unicode version does not know as this engine does"));
    }
    if version.unicode.is_sigma_unsettled(text) {
        return Err(Refusal("a sigma beside a character that another version classes otherwise"));
    }
    Ok(())
}

/// `str.casefold`.
pub fn casefold(text: &str) -> String {
    if text.is_ascii() {
        return text.to_ascii_lowercase();
    }
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        match FOLDS.binary_search_by_key(&(c as u32), |&(code, _)| code) {
            Ok(at) => out.push_str(FOLDS[at].1),
            Err(_) => out.extend(c.to_lowercase()),
        }
    }
    out
}

/// `str.lower`.
pub fn lower(text: &str) -> String {
    text.to_lowercase()
}

pub fn nfc(text: &str) -> String {
    if text.is_ascii() {
        return text.to_owned();
    }
    text.nfc().collect()
}

pub fn nfd(text: &str) -> String {
    text.nfd().collect()
}

pub fn nfkc(text: &str) -> String {
    if text.is_ascii() {
        return text.to_owned();
    }
    text.nfkc().collect()
}

/// `str.strip()`.
pub fn strip(text: &str) -> &str {
    text.trim_matches(is_space)
}

/// `str.split()`.
pub fn split_space(text: &str) -> impl Iterator<Item = &str> {
    text.split(is_space).filter(|part| !part.is_empty())
}

#[cfg(test)]
mod tests {
    use sha2::{Digest, Sha256};

    use super::super::unicode_tables::DASHES;
    use super::super::units::is_py_digit;
    use super::*;

    /// `facts` of `tools/unicode_tables.py`.
    fn facts(version: Version, c: char) -> String {
        let is_dash = DASHES.binary_search(&(c as u32)).is_ok();
        let (kind, is_digit) = (class(c) as u8, u8::from(is_py_digit(c)));
        let text = c.to_string();
        let mut parts = vec![format!("{:x} {kind} {is_digit}{}", c as u32, u8::from(is_dash))];
        parts.extend([lower(&text), casefold(&text), nfc(&text), nfd(&text), nfkc(&text)]);
        let ends = [format!("aΣ{c}"), format!("aΣ{c}a")];
        parts.extend(ends.iter().filter(|text| require_assigned(version, text).is_ok()).map(|text| lower(text)));
        parts.join("|") + "\n"
    }

    /// A character that this engine takes and reads otherwise than the worker: a row, a key or a hash of the text would
    /// differ from Python's. Each digest comes from the Python that has the version.
    #[test]
    fn every_character_that_is_not_refused_has_the_facts_of_the_worker_s_version() {
        let mut read =
            VERSIONS.map(|(name, told)| (Version::try_from(name.to_owned()).unwrap(), told, Sha256::new()));
        for c in '\0'..=char::MAX {
            let mut found = None;
            for (version, _, digest) in &mut read {
                if require_assigned(*version, c.encode_utf8(&mut [0; 4])).is_ok() {
                    digest.update(found.get_or_insert_with(|| facts(*version, c)));
                }
            }
        }
        for (version, told, digest) in read {
            let digest: [u8; 32] = digest.finalize().into();
            assert_eq!(crate::sha256::hex(&digest), told, "Unicode {}", version.name);
        }
    }

    /// Unicode 17 counts U+0295 as a letter without a case, so the toolchain ends the word before it.
    #[test]
    fn a_text_that_the_worker_s_version_reads_otherwise_is_refused() {
        let takes = |name: &str, text| require_assigned(Version::try_from(name.to_owned()).unwrap(), text).is_ok();
        assert!(!takes("16.0.0", "ΟΔΟΣ ʕ") && takes("16.0.0", "ΟΔΟΣ") && takes("16.0.0", "ʕ"));
        assert!(!takes("16.0.0", "a\u{1acf}"), "a mark that Unicode 17 added");
        assert!(takes("16.0.0", "\u{1c89}") && !takes("15.1.0", "\u{1c89}"), "a letter that Unicode 16 added");
        assert!(takes("16.0.0", "\u{1171e}") && !takes("15.1.0", "\u{1171e}"), "a mark that Unicode 16 changed");
        assert!(["13.0.0", "17.0.0", "16.0"].iter().all(|name| Version::try_from((*name).to_owned()).is_err()));
    }
}
