//! The English Snowball stemmer, as `snowballstemmer` 3.1.0 computes it (`english.sbl`).
//!
//! The index holds stems that the worker's package wrote, so a query must be cut the same way. The worker names
//! its package version in every frame and `admit` refuses any other than `VERSION`.
//! Algorithm: (c) 2001 Dr Martin Porter and the Snowball contributors, BSD-3-Clause.

/// The package version whose stems this module gives.
pub const VERSION: &str = "3.1.0";

const WHOLE: [(&str, &str); 15] = [
    ("andes", "andes"),
    ("atlas", "atlas"),
    ("bias", "bias"),
    ("cosmos", "cosmos"),
    ("early", "earli"),
    ("gently", "gentl"),
    ("howe", "howe"),
    ("idly", "idl"),
    ("news", "news"),
    ("only", "onli"),
    ("singly", "singl"),
    ("skies", "sky"),
    ("skis", "ski"),
    ("sky", "sky"),
    ("ugly", "ugli"),
];

const REGION_PREFIXES: [&str; 9] = [
    "arsen", "commun", "emerg", "gener", "inter", "later", "organ", "past", "univers",
];

/// Step 2 endings and what replaces each; `li` and `ogi` are read on their own.
const STEP_2: [(&str, &str); 23] = [
    ("anci", "ance"),
    ("enci", "ence"),
    ("bli", "ble"),
    ("abli", "able"),
    ("alli", "al"),
    ("fulli", "ful"),
    ("lessli", "less"),
    ("ousli", "ous"),
    ("entli", "ent"),
    ("aliti", "al"),
    ("biliti", "ble"),
    ("iviti", "ive"),
    ("tional", "tion"),
    ("ational", "ate"),
    ("alism", "al"),
    ("ation", "ate"),
    ("ization", "ize"),
    ("izer", "ize"),
    ("ator", "ate"),
    ("iveness", "ive"),
    ("fulness", "ful"),
    ("ousness", "ous"),
    ("ogist", "og"),
];

const STEP_3: [(&str, &str); 8] = [
    ("icate", "ic"),
    ("alize", "al"),
    ("iciti", "ic"),
    ("ical", "ic"),
    ("tional", "tion"),
    ("ational", "ate"),
    ("ful", ""),
    ("ness", ""),
];

const STEP_4: [&str; 17] = [
    "ic", "ance", "ence", "able", "ible", "ate", "ive", "ize", "iti", "al", "ism", "er", "ous",
    "ant", "ent", "ment", "ement",
];

fn vowel(byte: u8) -> bool {
    matches!(byte, b'a' | b'e' | b'i' | b'o' | b'u' | b'y')
}

struct Word {
    text: Vec<u8>,
    first: usize,
    second: usize,
}

impl Word {
    fn ends(&self, suffix: &str) -> bool {
        self.text.ends_with(suffix.as_bytes())
    }

    fn cut(&mut self, count: usize) {
        self.text.truncate(self.text.len() - count);
    }

    fn swap(&mut self, count: usize, with: &str) {
        self.cut(count);
        self.text.extend_from_slice(with.as_bytes());
    }

    /// The end of the region that starts after the first consonant which follows a vowel, from `from`.
    fn region(&self, from: usize) -> Option<usize> {
        let rest = &self.text[from..];
        let vowel_at = rest.iter().position(|byte| vowel(*byte))?;
        let after = &rest[vowel_at + 1..];
        let consonant = after.iter().position(|byte| !vowel(*byte))?;
        Some(from + vowel_at + 1 + consonant + 1)
    }

    fn mark_regions(&mut self) {
        self.first = self.text.len();
        self.second = self.text.len();
        let prefix = REGION_PREFIXES
            .iter()
            .find(|prefix| self.text.starts_with(prefix.as_bytes()));
        let Some(first) = prefix.map(|text| text.len()).or_else(|| self.region(0)) else {
            return;
        };
        self.first = first;
        if let Some(second) = self.region(first) {
            self.second = second;
        }
    }

    /// Whether the text before `end` closes with a short syllable.
    fn short(&self, end: usize) -> bool {
        let text = &self.text[..end];
        let at = |back: usize| end.checked_sub(back).map(|index| text[index]);
        let closed = |byte: u8| vowel(byte) || matches!(byte, b'w' | b'x' | b'Y');
        match (at(1), at(2), at(3)) {
            (Some(last), Some(middle), Some(before))
                if !closed(last) && vowel(middle) && !vowel(before) =>
            {
                true
            }
            (Some(last), Some(middle), None) if !vowel(last) && vowel(middle) => true,
            _ => text.ends_with(b"past"),
        }
    }

    fn step_1a(&mut self) {
        for suffix in ["'s'", "'s", "'"] {
            if self.ends(suffix) {
                self.cut(suffix.len());
                break;
            }
        }
        if self.ends("sses") {
            self.swap(4, "ss");
        } else if self.ends("ied") || self.ends("ies") {
            let with = if self.text.len() >= 5 { "i" } else { "ie" };
            self.swap(3, with);
        } else if self.ends("ss") || self.ends("us") {
        } else if self.ends("s") {
            // Kept when the only vowel stands right before it.
            let stem = self.text.len() - 1;
            if stem > 0 && self.text[..stem - 1].iter().any(|byte| vowel(*byte)) {
                self.cut(1);
            }
        }
    }

    fn step_1b(&mut self) {
        let ending = ["eedly", "ingly", "edly", "eed", "ing", "ed"]
            .into_iter()
            .find(|suffix| self.ends(suffix));
        let Some(ending) = ending else { return };
        let stem = self.text.len() - ending.len();
        match ending {
            "eed" | "eedly" => {
                let whole = |text: &str| self.text[..stem] == *text.as_bytes();
                if self.first <= stem && !["succ", "proc", "exc"].into_iter().any(whole) {
                    self.swap(ending.len(), "ee");
                }
                return;
            }
            "ing" => {
                if stem == 2 && self.text[1] == b'y' && !vowel(self.text[0]) {
                    self.text.truncate(1);
                    self.text.extend_from_slice(b"ie");
                    return;
                }
                let kept = ["even", "cann", "inn", "earr", "herr", "out"];
                if kept.iter().any(|text| self.text[..stem] == *text.as_bytes()) {
                    return;
                }
            }
            _ => {}
        }
        if !self.text[..stem].iter().any(|byte| vowel(*byte)) {
            return;
        }
        self.text.truncate(stem);
        if ["bl", "at", "iz"].into_iter().any(|end| self.ends(end)) {
            self.text.push(b'e');
        } else if ["bb", "dd", "ff", "gg", "mm", "nn", "pp", "rr", "tt"]
            .into_iter()
            .any(|end| self.ends(end))
        {
            if !(self.text.len() == 3 && matches!(self.text[0], b'a' | b'e' | b'o')) {
                self.cut(1);
            }
        } else if self.text.len() == self.first && self.short(self.text.len()) {
            self.text.push(b'e');
        }
    }

    fn step_1c(&mut self) {
        let length = self.text.len();
        if length > 2 && matches!(self.text[length - 1], b'y' | b'Y') && !vowel(self.text[length - 2]) {
            self.text[length - 1] = b'i';
        }
    }

    /// The longest of `endings` that closes the word.
    fn longest<'a, T: Copy>(&self, endings: &'a [T], text: impl Fn(T) -> &'a str) -> Option<T> {
        endings
            .iter()
            .copied()
            .filter(|ending| self.ends(text(*ending)))
            .max_by_key(|ending| text(*ending).len())
    }

    fn in_first(&self, suffix: usize) -> bool {
        self.first <= self.text.len() - suffix
    }

    fn in_second(&self, suffix: usize) -> bool {
        self.second <= self.text.len() - suffix
    }

    fn before(&self, suffix: usize) -> Option<u8> {
        (self.text.len() - suffix).checked_sub(1).map(|index| self.text[index])
    }

    fn step_2(&mut self) {
        if let Some((ending, with)) = self.longest(&STEP_2, |pair| pair.0) {
            if self.in_first(ending.len()) {
                self.swap(ending.len(), with);
            }
        } else if self.ends("ogi") {
            if self.in_first(3) && self.before(3) == Some(b'l') {
                self.cut(1);
            }
        } else if self.ends("li")
            && self.in_first(2)
            && matches!(
                self.before(2),
                Some(b'c' | b'd' | b'e' | b'g' | b'h' | b'k' | b'm' | b'n' | b'r' | b't')
            )
        {
            self.cut(2);
        }
    }

    fn step_3(&mut self) {
        if let Some((ending, with)) = self.longest(&STEP_3, |pair| pair.0) {
            if self.in_first(ending.len()) {
                self.swap(ending.len(), with);
            }
        } else if self.ends("ative") && self.in_first(5) && self.in_second(5) {
            self.cut(5);
        }
    }

    fn step_4(&mut self) {
        if let Some(ending) = self.longest(&STEP_4, |text| text) {
            if self.in_second(ending.len()) {
                self.cut(ending.len());
            }
        } else if self.ends("ion")
            && self.in_second(3)
            && matches!(self.before(3), Some(b's' | b't'))
        {
            self.cut(3);
        }
    }

    fn step_5(&mut self) {
        if self.ends("e") {
            if self.in_second(1) || (self.in_first(1) && !self.short(self.text.len() - 1)) {
                self.cut(1);
            }
        } else if self.ends("l") && self.in_second(1) && self.before(1) == Some(b'l') {
            self.cut(1);
        }
    }
}

/// The stem of one lower-case ASCII word.
pub fn english(word: &str) -> String {
    debug_assert!(word.is_ascii());
    if let Some((_, stem)) = WHOLE.iter().find(|(whole, _)| *whole == word) {
        return (*stem).to_owned();
    }
    if word.len() < 3 {
        return word.to_owned();
    }
    let mut text = word.strip_prefix('\'').unwrap_or(word).as_bytes().to_vec();
    let mut marked = false;
    for index in 0..text.len() {
        if text[index] == b'y' && (index == 0 || vowel(text[index - 1])) {
            text[index] = b'Y';
            marked = true;
        }
    }
    let mut word = Word { text, first: 0, second: 0 };
    word.mark_regions();
    word.step_1a();
    word.step_1b();
    word.step_1c();
    word.step_2();
    word.step_3();
    word.step_4();
    word.step_5();
    if marked {
        for byte in &mut word.text {
            if *byte == b'Y' {
                *byte = b'y';
            }
        }
    }
    String::from_utf8(word.text).expect("an ASCII word keeps an ASCII stem")
}

#[cfg(test)]
mod tests {
    /// Words and stems from the package the index was built with. A wrong ending cuts a query to a stem that no
    /// page holds, so a page that Python finds goes missing. Each word takes one branch of the algorithm.
    #[test]
    fn stems_equal_the_index_package() {
        for pair in include_str!("stem_vectors.txt").lines() {
            let (word, stem) = pair.split_once(' ').expect("a word and its stem");
            assert_eq!(super::english(word), stem, "{word}");
        }
    }
}
