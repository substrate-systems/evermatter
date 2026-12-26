//! The words of a title in a file name (`vault.slugify_title`): python-slugify 8.0.4 over text-unidecode.

use unicode_normalization::UnicodeNormalization;

/// The ASCII letters and digits of `title` in words with `-` between them, the words that fit in `max` letters. Empty
/// where the title has none. None for a letter whose ASCII spelling this module does not know.
pub fn of(title: &str, max: usize) -> Option<String> {
    let mut ascii = String::new();
    // A typed apostrophe parts two words. One that comes from another mark, a wide one too, joins them.
    for c in title.replace('\'', "-").nfkd() {
        match spelled(c)? {
            "'" => {}
            spelled if spelled.is_empty() && c.is_ascii() => ascii.push(c.to_ascii_lowercase()),
            spelled => ascii.push_str(spelled),
        }
    }
    if ascii.contains('&') && ascii.contains(';') {
        return None; // Python reads an HTML character reference, and reads it here: wide letters can spell one
    }
    let bytes = ascii.as_bytes();
    let is_digit = |at: usize| bytes.get(at).is_some_and(u8::is_ascii_digit);
    let mut plain = String::with_capacity(bytes.len());
    for (at, &byte) in bytes.iter().enumerate() {
        match byte {
            b',' if at > 0 && is_digit(at - 1) && is_digit(at + 1) => {}
            byte if byte.is_ascii_alphanumeric() => plain.push(byte as char),
            _ => plain.push('-'),
        }
    }
    let words: Vec<&str> = plain.split('-').filter(|word| !word.is_empty()).collect();
    let whole = words.join("-");
    if whole.len() < max {
        return Some(whole);
    }
    if words.len() == 1 {
        return Some(whole[..max].to_owned());
    }
    // `smart_truncate`: a word that does not fit is left out, and a later one that does comes in.
    let mut cut = String::new();
    for word in words {
        match cut.len() + word.len() {
            length if length < max => cut = cut + word + "-",
            length if length == max => {
                cut += word;
                break;
            }
            _ => {}
        }
    }
    let cut = if cut.is_empty() { &whole[..max] } else { &cut };
    Some(cut.trim_matches('-').to_owned())
}

/// The lowercase ASCII spelling of a decomposed letter, `-` for any mark that parts words. A plain ASCII letter spells
/// itself, which the empty text says.
fn spelled(c: char) -> Option<&'static str> {
    Some(match c {
        '\0' => return None,
        '\'' => "'",
        c if c.is_ascii() => "",
        // An accent goes, and a pictograph past the 16-bit letters too.
        '\u{300}'..='\u{34e}' | '\u{360}'..='\u{362}' | '\u{ad}' | '\u{200c}'..='\u{200f}' | '\u{10000}'.. => "'",
        '\u{2018}' | '\u{2019}' | '\u{201b}' | '\u{2032}' => "'",
        '\u{201a}' => ",",
        'ß' => "ss",
        'Æ' | 'æ' => "ae",
        'Œ' | 'œ' => "oe",
        'Ø' | 'ø' => "o",
        'Đ' | 'đ' | 'Ð' | 'ð' => "d",
        'Ł' | 'ł' => "l",
        'Þ' | 'þ' => "th",
        'Ħ' | 'ħ' => "h",
        'ı' => "i",
        '×' => "x",
        '°' => "deg",
        '€' => "eur",
        '£' => "ps",
        '\u{2010}'..='\u{2017}' | '\u{201c}'..='\u{201f}' | '\u{2022}' | '\u{2044}' | '\u{2190}'..='\u{2199}' => "-",
        '\u{2200}'..='\u{22b7}' | '\u{fe0f}' | '¡' | '«' | '»' | '¬' | '±' | '·' | '¿' | '÷' => "-",
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Each name is what Python gives. Another one makes a second file for the page, which no later save of the
    /// episode finds.
    #[test]
    fn a_title_has_the_name_that_python_gives_it() {
        for (title, name) in [
            ("Größe der hemp", "grosse-der-hemp"),
            ("naïve ½", "naive-1-2"),
            ("It's 1,000 kg — “hemp” rope", "it-s-1000-kg-hemp-rope"),
            ("Tõnu’s õ Š ž → ok", "tonus-o-s-z-ok"),
            ("Winch\u{ff07}s 'log'", "winchs-log"),
            ("a\u{1f331}b, £5 and 5€", "ab-ps5-and-5eur"),
            ("a\u{fe0f}b x≈y x² ﬁne", "a-b-x-y-x2-fine"),
            ("Harbor keeper\u{ff07}s log", "harbor-keepers-log"),
            ("--", ""),
            ("aaaaaaaaaaaaaaaaaaaa bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb cc dd", "aaaaaaaaaaaaaaaaaaaa-cc-dd"),
            ("word word word word word word word word abcdefgh", "word-word-word-word-word-word-word-word"),
        ] {
            assert_eq!(of(title, 40).as_deref(), Some(name), "{title}");
        }
        assert_eq!(of(&"a".repeat(50), 40), Some("a".repeat(40)));
        for unknown in ["港口", "R&amp;D", "Rope \u{ff06}amp\u{ff1b} tar", "Rope \u{fe60}amp\u{37e} tar", "Ω"] {
            assert_eq!(of(unknown, 40), None, "{unknown}");
        }
    }
}
