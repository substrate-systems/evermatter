//! The persisted title fold `title-v1` (`title_fold.title_fold_v1`): NFC, `str.lower`, one space for each run
//! of whitespace, trimmed. Python wrote the stored keys under its interpreter's Unicode version, and an index
//! records that version. So the fold takes the version, and it answers only for a version it can reproduce.

use unicode_normalization::UnicodeNormalization;

/// A Unicode version that a supported Python folds under.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Unicode(u8, u8, u8);

/// The first version `AGES` starts from: Python 3.11.
const OLDEST: Unicode = Unicode(14, 0, 0);

type Ranges = &'static [(u32, u32)];

/// The characters that each version after `OLDEST` assigned. Python's tables know nothing of a character newer
/// than they are: it has no composition, no case and no combining class there, and it ends every context.
/// Generated from the category of every code point under Python 3.11 to 3.15, and from the crate's own table
/// for 18.0.
#[rustfmt::skip]
const AGES: [(Unicode, Ranges); 5] = [
    (Unicode(15, 0, 0), &[
        (0xcf3, 0xcf3), (0xece, 0xece), (0x10efd, 0x10eff), (0x1123f, 0x11241),
        (0x11b00, 0x11b09), (0x11f00, 0x11f10), (0x11f12, 0x11f3a), (0x11f3e, 0x11f59),
        (0x1342f, 0x1342f), (0x13439, 0x13455), (0x1b132, 0x1b132), (0x1b155, 0x1b155),
        (0x1d2c0, 0x1d2d3), (0x1df25, 0x1df2a), (0x1e030, 0x1e06d), (0x1e08f, 0x1e08f),
        (0x1e4d0, 0x1e4f9), (0x1f6dc, 0x1f6dc), (0x1f774, 0x1f776), (0x1f77b, 0x1f77f),
        (0x1f7d9, 0x1f7d9), (0x1fa75, 0x1fa77), (0x1fa87, 0x1fa88), (0x1faad, 0x1faaf),
        (0x1fabb, 0x1fabd), (0x1fabf, 0x1fabf), (0x1face, 0x1facf), (0x1fada, 0x1fadb),
        (0x1fae8, 0x1fae8), (0x1faf7, 0x1faf8), (0x2b739, 0x2b739), (0x31350, 0x323af),
    ]),
    (Unicode(15, 1, 0), &[
        (0x2ffc, 0x2fff), (0x31ef, 0x31ef), (0x2ebf0, 0x2ee5d),
    ]),
    (Unicode(16, 0, 0), &[
        (0x897, 0x897), (0x1b4e, 0x1b4f), (0x1b7f, 0x1b7f), (0x1c89, 0x1c8a),
        (0x2427, 0x2429), (0x31e4, 0x31e5), (0xa7cb, 0xa7cd), (0xa7da, 0xa7dc),
        (0x105c0, 0x105f3), (0x10d40, 0x10d65), (0x10d69, 0x10d85), (0x10d8e, 0x10d8f),
        (0x10ec2, 0x10ec4), (0x10efc, 0x10efc), (0x11380, 0x11389), (0x1138b, 0x1138b),
        (0x1138e, 0x1138e), (0x11390, 0x113b5), (0x113b7, 0x113c0), (0x113c2, 0x113c2),
        (0x113c5, 0x113c5), (0x113c7, 0x113ca), (0x113cc, 0x113d5), (0x113d7, 0x113d8),
        (0x113e1, 0x113e2), (0x116d0, 0x116e3), (0x11bc0, 0x11be1), (0x11bf0, 0x11bf9),
        (0x11f5a, 0x11f5a), (0x13460, 0x143fa), (0x16100, 0x16139), (0x16d40, 0x16d79),
        (0x18cff, 0x18cff), (0x1cc00, 0x1ccf9), (0x1cd00, 0x1ceb3), (0x1e5d0, 0x1e5fa),
        (0x1e5ff, 0x1e5ff), (0x1f8b2, 0x1f8bb), (0x1f8c0, 0x1f8c1), (0x1fa89, 0x1fa89),
        (0x1fa8f, 0x1fa8f), (0x1fabe, 0x1fabe), (0x1fac6, 0x1fac6), (0x1fadc, 0x1fadc),
        (0x1fadf, 0x1fadf), (0x1fae9, 0x1fae9), (0x1fbcb, 0x1fbef),
    ]),
    (Unicode(17, 0, 0), &[
        (0x88f, 0x88f), (0xc5c, 0xc5c), (0xcdc, 0xcdc), (0x1acf, 0x1add),
        (0x1ae0, 0x1aeb), (0x20c1, 0x20c1), (0x2b96, 0x2b96), (0xa7ce, 0xa7cf),
        (0xa7d2, 0xa7d2), (0xa7d4, 0xa7d4), (0xa7f1, 0xa7f1), (0xfbc3, 0xfbd2),
        (0xfd90, 0xfd91), (0xfdc8, 0xfdce), (0x10940, 0x10959), (0x10ec5, 0x10ec7),
        (0x10ed0, 0x10ed8), (0x10efa, 0x10efb), (0x11b60, 0x11b67), (0x11db0, 0x11ddb),
        (0x11de0, 0x11de9), (0x16ea0, 0x16eb8), (0x16ebb, 0x16ed3), (0x16ff2, 0x16ff6),
        (0x187f8, 0x187ff), (0x18d09, 0x18d1e), (0x18d80, 0x18df2), (0x1ccfa, 0x1ccfc),
        (0x1ceba, 0x1ced0), (0x1cee0, 0x1cef0), (0x1e6c0, 0x1e6de), (0x1e6e0, 0x1e6f5),
        (0x1e6fe, 0x1e6ff), (0x1f6d8, 0x1f6d8), (0x1f777, 0x1f77a), (0x1f8d0, 0x1f8d8),
        (0x1fa54, 0x1fa57), (0x1fa8a, 0x1fa8a), (0x1fa8e, 0x1fa8e), (0x1fac8, 0x1fac8),
        (0x1facd, 0x1facd), (0x1faea, 0x1faea), (0x1faef, 0x1faef), (0x1fbfa, 0x1fbfa),
        (0x2b73a, 0x2b73f), (0x2cea2, 0x2cead), (0x323b0, 0x33479),
    ]),
    (Unicode(18, 0, 0), &[
        (0x558, 0x558), (0x58b, 0x58c), (0x5c8, 0x5c9), (0xb53, 0xb54),
        (0x1ade, 0x1adf), (0x1aec, 0x1af0), (0x208f, 0x208f), (0x209d, 0x209f),
        (0x20c2, 0x20c4), (0x2e60, 0x2e63), (0xa7dd, 0xa7dd), (0xa7e2, 0xa7e2),
        (0xab6c, 0xab6d), (0x107bb, 0x107bf), (0x10ec9, 0x10ecf), (0x10ed9, 0x10eee),
        (0x10ef0, 0x10ef9), (0x11b0a, 0x11b0a), (0x11df0, 0x11df1), (0x1246f, 0x1246f),
        (0x12475, 0x1247f), (0x12550, 0x12686), (0x18cd6, 0x18cda), (0x18d1f, 0x18d20),
        (0x18e00, 0x19191), (0x191a0, 0x191d2), (0x1b123, 0x1b128), (0x1b168, 0x1b168),
        (0x1ced2, 0x1ced4), (0x1cedd, 0x1cedf), (0x1cef1, 0x1cefd), (0x1d127, 0x1d128),
        (0x1d1eb, 0x1d1ff), (0x1d250, 0x1d281), (0x1d6a6, 0x1d6a6), (0x1db00, 0x1db1c),
        (0x1df1f, 0x1df24), (0x1df2b, 0x1df81), (0x1df90, 0x1df96), (0x1dfcd, 0x1dfff),
        (0x1f1ae, 0x1f1ae), (0x1f6d9, 0x1f6d9), (0x1f7da, 0x1f7db), (0x1f7f1, 0x1f7ff),
        (0x1fa8b, 0x1fa8d), (0x1facc, 0x1facc), (0x1fadd, 0x1fadd), (0x1faeb, 0x1faeb),
        (0x1faf9, 0x1fafa), (0x2b81e, 0x2b81e), (0x3d000, 0x3fc3f),
    ]),
];

/// Characters whose part in the final-sigma rule a later version changed, with that version.
const RECLASSED: [(char, Unicode); 2] = [
    ('\u{1171e}', Unicode(16, 0, 0)),
    ('\u{295}', Unicode(17, 0, 0)),
];

/// The version of the tables behind `str::to_lowercase`, which come with the toolchain.
const LOWERCASE: Unicode = {
    let (major, minor, update) = char::UNICODE_VERSION;
    Unicode(major, minor, update)
};
const COMPOSITION: Unicode = {
    let (major, minor, update) = unicode_normalization::UNICODE_VERSION;
    Unicode(major, minor, update)
};

impl Unicode {
    /// The version that `unicodedata.unidata_version` spells, or none when this build cannot fold as it does:
    /// its own tables are older than the version, or newer than `AGES` covers.
    pub fn named(text: &str) -> Option<Unicode> {
        let mut parts = text.split('.').map(|part| part.parse().ok());
        let version = Unicode(parts.next()??, parts.next()??, parts.next()??);
        let known = version == OLDEST || AGES.iter().any(|(added, _)| *added == version);
        let covered = [LOWERCASE, COMPOSITION]
            .iter()
            .all(|tables| (version..=AGES[AGES.len() - 1].0).contains(tables));
        (known && covered && parts.next().is_none()).then_some(version)
    }

    /// Whether a later version assigned `character`.
    pub fn predates(self, character: char) -> bool {
        let code = character as u32;
        AGES.iter()
            .filter(|(added, _)| *added > self)
            .any(|(_, ranges)| {
                let after = ranges.partition_point(|(first, _)| *first <= code);
                after > 0 && code <= ranges[after - 1].1
            })
    }

    /// NFC, or none for a text with a character that a later version assigned. The tables of this build may compose or
    /// reorder it, and a hash or a key of that text would be one that the Python of this version never makes.
    pub fn nfc(self, text: &str) -> Option<String> {
        if text.is_ascii() {
            return Some(text.to_owned());
        }
        (!text.contains(|character| self.predates(character))).then(|| text.nfc().collect())
    }

    /// `unicodedata.normalize("NFC", text)` under this version, for any text.
    pub fn composed(self, text: &str) -> String {
        self.folded(text, |known| known.nfc().collect())
    }

    /// Fold what this version knows. A later character has no composition, no case and no combining class in it, so it
    /// ends every context and stays as it is.
    fn folded(self, text: &str, fold: impl Fn(&str) -> String) -> String {
        let mut out = String::with_capacity(text.len());
        let mut rest = text;
        while !rest.is_empty() {
            let end = rest.find(|character| self.predates(character)).unwrap_or(rest.len());
            out.push_str(&fold(&rest[..end]));
            rest = &rest[end..];
            if let Some(newer) = rest.chars().next() {
                out.push(newer);
                rest = &rest[newer.len_utf8()..];
            }
        }
        out
    }

    /// Whether `str.lower` gives another answer in this version than in this build: the text has a capital sigma beside
    /// a character whose part in the final-sigma rule changed in between.
    pub fn is_sigma_unsettled(self, text: &str) -> bool {
        let is_reclassed = |character: char| {
            RECLASSED.iter().any(|(changed, since)| *changed == character && (self < *since) != (LOWERCASE < *since))
        };
        text.contains('Σ') && text.contains(is_reclassed)
    }
}

/// Whether every Python that serves a worker knows `character`, so that its category is the same there.
pub(crate) fn settled(character: char) -> bool {
    !OLDEST.predates(character)
}

/// The text for a pattern of ASCII letters that ignores case. Python's `re.IGNORECASE` also takes the dotless and the
/// dotted i of Turkish for an i, which the case table of `regex` keeps apart.
pub fn caseless(text: &str) -> std::borrow::Cow<'_, str> {
    if text.contains(['\u{131}', '\u{130}']) { text.replace(['\u{131}', '\u{130}'], "i").into() } else { text.into() }
}

/// A pattern of Python's `re` in the spelling that has the same meaning here. A word of Python's holds no combining mark,
/// and its white space holds the four information separators. A `\b` at the end of the pattern ends a word there, and any
/// other one begins a word, so the pattern can tell whether a text matches, but not where.
pub fn python_pattern(pattern: &str) -> String {
    let mut out = String::with_capacity(pattern.len() * 2);
    let mut chars = pattern.chars();
    while let Some(c) = chars.next() {
        match (c == '\\').then(|| chars.next()).flatten() {
            Some('b') if chars.as_str().is_empty() => out.push_str(r"(?:[^\p{L}\p{N}_]|$)"),
            Some('b') => out.push_str(r"(?:^|[^\p{L}\p{N}_])"),
            Some('w') => out.push_str(r"[\p{L}\p{N}_]"),
            Some('s') => out.push_str(r"[\s\x1c-\x1f]"),
            Some(escaped) => out.extend(['\\', escaped]),
            None => out.push(c),
        }
    }
    out
}

/// `str.isspace()`: Unicode's White_Space, and the four information separators that Python counts too.
pub fn is_space(character: char) -> bool {
    character.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&character)
}

/// `preserve.extracted_heading_at`: where the line that `heading` opens starts. A site's own title above it can hold the
/// same words.
pub fn heading_at(text: &str, heading: &str) -> Option<usize> {
    text.match_indices(heading).map(|(at, _)| at).find(|at| *at == 0 || text[..*at].ends_with('\n'))
}

/// `str.lower()`, or none where the supported Pythons do not agree: the text holds a case pair that a version
/// after `OLDEST` added, or a capital sigma beside a character whose part in the final-sigma rule changed.
pub fn lower(text: &str) -> Option<String> {
    if text.is_ascii() {
        return Some(text.to_ascii_lowercase());
    }
    let sigma = text.contains('Σ');
    let unsettled = |character: char| {
        (sigma && RECLASSED.iter().any(|(changed, _)| *changed == character))
            || (OLDEST.predates(character) && (sigma || !character.to_lowercase().eq([character])))
    };
    (!text.chars().any(unsettled)).then(|| text.to_lowercase())
}

/// `vault.title_key`: NFC, trimmed, lower-case. None where the supported Pythons do not agree: as `lower`, and for
/// a character newer than `OLDEST`, which may compose.
pub fn title_key(text: &str) -> Option<String> {
    if newer(text) {
        return None;
    }
    lower(text.nfc().collect::<String>().trim_matches(is_space))
}

/// Whether the supported Pythons may not agree on a composition, a case or the edge of a word at `character`: a version
/// after `OLDEST` added it. A newer pictograph has neither of the first two, and it parts words in every version.
pub(crate) fn recent(character: char) -> bool {
    OLDEST.predates(character) && !('\u{1f000}'..='\u{1faff}').contains(&character)
}

/// Whether the text holds a `recent` character.
fn newer(text: &str) -> bool {
    text.chars().any(recent)
}

/// `held_fs.vault_name_key`: NFC, then `str.casefold()`. None as for `title_key` and for `casefold`.
pub fn name_key(text: &str) -> Option<String> {
    if newer(text) {
        return None;
    }
    casefold(&text.nfc().collect::<String>())
}

/// `unicodedata.normalize("NFKC", text)`, or none where the supported Pythons do not agree.
pub fn nfkc(text: &str) -> Option<String> {
    if text.is_ascii() {
        return Some(text.to_owned());
    }
    (!newer(text)).then(|| text.nfkc().collect())
}

/// The key under which a registry of labels keeps a spelling (`semantic_labels.fold`): NFKC, then
/// `str.casefold()`.
pub fn label_key(text: &str) -> Option<String> {
    casefold(&nfkc(text)?)
}

/// `str.casefold()`. None for a character newer than `OLDEST`.
///
/// A Cherokee letter folds to its upper case. The fold of any other character is the lower case of the upper case of its
/// lower case, but for the dotless i.
/// Checked against every code point of Python 3.12.
pub fn casefold(text: &str) -> Option<String> {
    if text.is_ascii() {
        return Some(text.to_ascii_lowercase());
    }
    if newer(text) {
        return None;
    }
    let mut folded = String::with_capacity(text.len());
    for character in text.chars() {
        match character {
            'ı' => folded.push(character),
            '\u{13a0}'..='\u{13ff}' | '\u{ab70}'..='\u{abbf}' => folded.extend(character.to_uppercase()),
            _ => folded.extend(
                character.to_lowercase().flat_map(char::to_uppercase).flat_map(char::to_lowercase),
            ),
        }
    }
    Some(folded)
}

/// The folded text, or none where this build cannot reproduce the version's result.
pub fn title_fold_v1(text: &str, version: Unicode) -> Option<String> {
    if version.is_sigma_unsettled(text) {
        return None;
    }
    let lowered = version.folded(text, |known| known.nfc().collect::<String>().to_lowercase());
    let words: Vec<&str> = lowered
        .split(is_space)
        .filter(|word| !word.is_empty())
        .collect();
    Some(words.join(" "))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_toolchain_or_crate_with_newer_tables_is_named_here_and_not_in_a_stored_index() {
        for version in ["14.0.0", "15.0.0", "15.1.0", "16.0.0", "17.0.0"] {
            assert!(
                Unicode::named(version).is_some(),
                "{version}: lowercase tables {LOWERCASE:?}, composition tables {COMPOSITION:?}"
            );
        }
        for version in ["13.0.0", "19.0.0", "15.0", "15.0.0.0", ""] {
            assert_eq!(Unicode::named(version), None, "{version}");
        }
    }

    #[test]
    fn a_case_pair_that_only_newer_pythons_know_has_no_settled_lower_case() {
        assert_eq!(lower("Ä ΟΔΟΣ").as_deref(), Some("ä οδος"));
        // An emoji that 15.0 added has no case; U+1C89 is an uppercase letter that 16.0 added.
        assert_eq!(lower("A \u{1fae8}").as_deref(), Some("a \u{1fae8}"));
        assert_eq!(lower("A \u{1c89}"), None);
    }

    /// Catches a pattern of Python's that ends its words elsewhere here: beside a combining mark or a raised digit.
    #[test]
    fn a_pattern_of_pythons_keeps_its_meaning() {
        let found = |pattern: &str, text: &str| regex::Regex::new(&python_pattern(pattern)).unwrap().is_match(text);
        for (text, held) in [
            ("week", true), ("last week\u{301}", true), ("\u{301}year", true),
            ("weeks", false), ("week\u{b2}", false), ("a_year", false),
        ] {
            assert_eq!(found(r"\b(week|year)\b", text), held, "{text}");
        }
        assert!(found(r"\bby\s$", "by\u{1c}"));
        assert!(found(r"^\d[\s-]$", "1\u{1f}"));
    }

    /// Catches a fold that is only a lower case: Python's name key joins `Straße` and `STRASSE`.
    #[test]
    fn a_name_key_folds_what_a_lower_case_keeps() {
        for (name, key) in [("STRASSE", "strasse"), ("Straße", "strasse"), ("ΟΔΟΣ", "οδοσ"), ("ﬁn ſ µ", "fin s μ"),
                            ("ı İ", "ı i\u{307}"), ("Cafe\u{301}", "café")] {
            assert_eq!(name_key(name).as_deref(), Some(key), "{name}");
        }
        assert_eq!(name_key("ꭰ").as_deref(), Some("Ꭰ"));
    }

    /// Catches a label key without its compatibility forms: a full-width heading names the same kind.
    #[test]
    fn a_label_key_joins_compatibility_forms_that_a_name_key_keeps() {
        assert_eq!(label_key("Ｃｌａｉｍ ﬁ ①").as_deref(), Some("claim fi 1"));
        assert_eq!(name_key("Ｃｌａｉｍ").as_deref(), Some("ｃｌａｉｍ"));
        assert_eq!(casefold("Cafe\u{301}").as_deref(), Some("cafe\u{301}"));
    }

    #[test]
    fn a_character_newer_than_the_version_stays_as_it_is() {
        // U+1C89 is an uppercase letter that 16.0 added.
        let fold = |version| title_fold_v1("A\u{1c89}", Unicode::named(version).unwrap());
        assert_eq!(fold("15.0.0").as_deref(), Some("a\u{1c89}"));
        assert_eq!(fold("16.0.0").as_deref(), Some("a\u{1c8a}"));
    }

    /// Python 3.14 (16.0.0) gave the composed text. U+1ACF is a mark that 17.0 added: newer tables put U+0323 before it.
    #[test]
    fn a_mark_newer_than_the_version_is_not_reordered_and_gives_no_hash() {
        let (python, text) = (Unicode::named("16.0.0").unwrap(), "e\u{301} a\u{1acf}\u{323}");
        assert_eq!(python.composed(text), "é a\u{1acf}\u{323}");
        assert_eq!(python.nfc(text), None);
        assert_eq!(python.nfc("e\u{301} a\u{323}").as_deref(), Some("é ạ"));
        assert_ne!(Unicode::named("17.0.0").unwrap().composed(text), python.composed(text));
    }
}
