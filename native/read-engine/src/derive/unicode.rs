//! Character facts and string operations as Python answers them.
//!
//! `unicodedata` and `str` methods read one Unicode version; `unicode_tables.rs` holds that version's classes and
//! foldings. Normalization and case mapping of an assigned character never change between versions, so those come
//! from the crate and the standard library, and `require_assigned` refuses text with a character that this
//! version does not assign.

use unicode_normalization::UnicodeNormalization;

use super::unicode_tables::{CLASSES, FOLDS, VERSION};
use super::{Derived, Refusal};
use crate::fold::Unicode;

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

/// Refuse a character that this Unicode version does not assign: another version may fold or class it otherwise. The
/// same for a sigma whose lower case is another one in the tables of the toolchain.
pub fn require_assigned(text: &str) -> Derived<()> {
    if text.is_ascii() {
        return Ok(());
    }
    if text.chars().any(|c| !c.is_ascii() && class(c) == Class::Unassigned) {
        return Err(Refusal("unassigned character"));
    }
    if text.contains('Σ') && Unicode::named(VERSION).is_none_or(|version| version.is_sigma_unsettled(text)) {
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
    use super::*;

    /// Unicode 17 counts U+0295 as a letter without a case, so the toolchain ends the word before it.
    #[test]
    fn a_sigma_whose_lower_case_differs_from_the_worker_s_is_refused() {
        assert!(require_assigned("ΟΔΟΣ ʕ").is_err());
        assert!(require_assigned("ΟΔΟΣ").is_ok() && require_assigned("ʕ").is_ok());
        assert!(require_assigned("a\u{1acf}").is_err(), "a mark that Unicode 17 added");
    }
}
