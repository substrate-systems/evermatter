//! What the page of a kept text takes from the words of the call: its title (`evidence_title`) and its log entry.

use crate::derive::unicode::{class, is_digit, split_space, strip, Class};
use crate::note::back;
use crate::protocol::Reason::ArgsUnported;
use crate::save::Refusal;

/// The most letters of a title.
const TITLE: usize = 120;
/// The words that a sentence has at least, and the letters of the longest word that a full stop may only shorten.
const WORDS: usize = 3;
const SHORT: usize = 4;
/// The letters of a caption that the log takes, and those that it keeps of a longer one.
const LOGGED: usize = 280;
const CUT: usize = 277;

/// `capture_title`: the caller's own title, or the first sentence of the caption.
pub fn title(title: Option<&str>, description: Option<&str>) -> Result<Option<String>, Refusal> {
    let own = split_space(title.unwrap_or_default()).collect::<Vec<_>>().join(" ");
    if own.is_empty() {
        return description.map_or(Ok(None), first_sentence);
    }
    // Python refuses a longer one in words of its own.
    if own.chars().count() > TITLE { Err(back(ArgsUnported)) } else { Ok(Some(own)) }
}

/// `first_sentence`.
fn first_sentence(text: &str) -> Result<Option<String>, Refusal> {
    let paragraph = strip(text).split("\n\n").next().unwrap_or_default();
    let flat: Vec<char> = split_space(paragraph).collect::<Vec<_>>().join(" ").chars().collect();
    let mut end = flat.len();
    for (at, mark) in flat.iter().enumerate() {
        let is_last = at + 1 == flat.len();
        if !matches!(mark, '.' | '!' | '?') || !(is_last || flat[at + 1] == ' ') {
            continue;
        }
        if !is_last {
            let words: Vec<&[char]> = flat[..at].split(|c| *c == ' ').filter(|word| !word.is_empty()).collect();
            let goes_on = match words.last() {
                Some(word) if words.len() >= WORDS => *mark == '.' && may_abbreviate(word, flat.get(at + 2))?,
                _ => true,
            };
            if goes_on {
                continue;
            }
        }
        end = if *mark == '.' { at } else { at + 1 };
        break;
    }
    let text = |letters: &[char]| strip(&letters.iter().collect::<String>()).to_owned();
    let sentence = text(&flat[..end]);
    let letters: Vec<char> = sentence.chars().collect();
    let sentence = if letters.len() > TITLE {
        let space = letters[..=TITLE].iter().rposition(|c| *c == ' ').filter(|at| *at > 0);
        text(&letters[..space.unwrap_or(TITLE)])
    } else {
        sentence
    };
    Ok(Some(sentence).filter(|sentence| !sentence.is_empty()))
}

/// `_may_abbreviate`: whether a full stop between `word` and `next` may only shorten the word.
fn may_abbreviate(word: &[char], next: Option<&char>) -> Result<bool, Refusal> {
    let from = word.iter().position(|c| !matches!(c, '(' | '[' | '"' | '\'')).unwrap_or(word.len());
    let bare = &word[from..];
    // Python also takes some numbers that are no decimal digit for one.
    let is_odd = |c: &char| !c.is_ascii() && class(*c) == Class::Number;
    if bare.iter().chain(next).any(is_odd) {
        return Err(back(ArgsUnported));
    }
    if !bare.is_empty() && bare.iter().all(|c| is_digit(*c)) {
        return Ok(bare.len() <= 2);
    }
    let is_short = bare.len() <= SHORT;
    let is_name = bare.first().is_some_and(|c| c.is_uppercase());
    Ok(next.is_some_and(|c| c.is_lowercase()) || is_short && (is_name || next.is_some_and(|c| is_digit(*c))))
}

/// The caption as the log has it, on one line.
pub fn logged(description: &str) -> String {
    let line = description.replace('\n', " ");
    if line.chars().count() <= LOGGED { line } else { line.chars().take(CUT).chain(['…']).collect() }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn first(text: &str) -> Option<String> {
        first_sentence(text).unwrap()
    }

    /// A title that ends at an abbreviation does not say what the file shows. The rows are those of Python's tests, and
    /// `native/test_evidence_saves.py` compares more of them with Python itself.
    #[test]
    fn a_title_is_the_first_sentence_and_no_abbreviation_ends_it() {
        for (text, title) in [
            ("The tide came in. The boats left.", "The tide came in"),
            ("The letter of Dr. Kelp on fog. More.", "The letter of Dr. Kelp on fog"),
            ("Read the bell no. 45 at noon. More.", "Read the bell no. 45 at noon"),
            ("The boat left on 3. Mai at dawn. More.", "The boat left on 3. Mai at dawn"),
            ("The boats of 2024. More.", "The boats of 2024"),
            ("Fog. Bells rang all night! More.", "Fog. Bells rang all night!"),
            ("Rope store\ncounted\n\nMore.", "Rope store counted"),
            ("It costs 3.50 a rope. More.", "It costs 3.50 a rope"),
        ] {
            assert_eq!(first(text).as_deref(), Some(title), "{text}");
        }
        assert_eq!(first(" \n "), None);
        assert_eq!(first(&"é".repeat(130)).unwrap().chars().count(), TITLE);
        assert_eq!(first(&"rope ".repeat(40)).unwrap(), "rope ".repeat(24).trim_end());
    }

    /// Python counts letters, and a cut inside one would stop the save.
    #[test]
    fn the_log_takes_letters_and_not_bytes() {
        assert_eq!(logged(&"港".repeat(280)), "港".repeat(280));
        assert_eq!(logged(&"港".repeat(281)), format!("{}…", "港".repeat(277)));
        assert_eq!(logged("a\n\nb"), "a  b");
    }
}
