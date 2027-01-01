//! The words of a turn and of a name, as the activation index compares them (`working_set_index.py`): one fold for
//! both sides, and a turn without the paths and addresses it cites.

use std::borrow::Cow;
use std::collections::HashSet;

use regex::{Captures, Regex};
use unicode_properties::{GeneralCategoryGroup as Group, UnicodeGeneralCategory};

use crate::protocol::Reason;
use crate::search::query::space;
use crate::search::words;

/// `normalize`: the one form in which names and turns are compared. Text that the engine folds otherwise than the
/// worker is not ported. Nor is a turn that another fold changes, such as one with an accent on a sharp s: the worker
/// compares the first fold of it in some places and the second one in others.
pub fn normalize(text: &str) -> Result<String, Reason> {
    let once = name(text);
    let settled = once.is_ascii() || name(&once) == once;
    if !settled || !words::portable(text) || !words::portable(&words::folded(text)) {
        return Err(Reason::NotPorted);
    }
    Ok(once)
}

/// `normalize` of a name. A character that no readable turn holds may be folded otherwise than in Python: its word then
/// equals none of the turn's words, as in Python.
pub fn name(text: &str) -> String {
    words::folded(text).trim_matches(space).chars().filter(|c| *c != '\u{ad}').map(plain).collect()
}

/// `working_set_resolve._CONTINUA_RANGES`: the scripts in which a word may hold a name, or another word, without a space
/// around it. Korean is not among them.
const GLUED: [(u32, u32, &str); 16] = [
    (0x0E00, 0x0E7F, "thai"), (0x0E80, 0x0EFF, "lao"), (0x1000, 0x109F, "myanmar"), (0x1780, 0x17FF, "khmer"),
    (0x19E0, 0x19FF, "khmer"), (0x3005, 0x3007, "cjk"), (0x3040, 0x309F, "cjk"), (0x30A0, 0x30FF, "cjk"),
    (0x31F0, 0x31FF, "cjk"), (0x3400, 0x4DBF, "cjk"), (0x4E00, 0x9FFF, "cjk"), (0xA9E0, 0xA9FF, "myanmar"),
    (0xAA60, 0xAA7F, "myanmar"), (0xF900, 0xFAFF, "cjk"), (0xFF66, 0xFF9F, "cjk"), (0x20000, 0x323AF, "cjk"),
];

pub(super) fn glued(c: char) -> Option<&'static str> {
    let point = c as u32;
    GLUED.iter().find(|(low, high, _)| (*low..=*high).contains(&point)).map(|(.., script)| *script)
}

/// `_continua_class`: the one such script in which all of `text` is written.
pub fn script(text: &str) -> Option<&'static str> {
    let mut chars = text.chars();
    let first = glued(chars.next()?)?;
    chars.all(|c| glued(c) == Some(first)).then_some(first)
}

/// Whether the word holds a character of such a script.
pub fn run(word: &str) -> bool {
    !word.is_ascii() && word.chars().any(|c| glued(c).is_some())
}

/// Whether `embedded_words` finds no word inside this one: it is all in one such script, and has none of the hiragana
/// that ends a word in Japanese.
pub fn whole(word: &str) -> bool {
    !run(word) || (script(word).is_some() && !word.chars().any(|c| ('\u{3040}'..='\u{309f}').contains(&c)))
}

fn plain(c: char) -> char {
    match c {
        '\u{2019}' => '\'',
        '\u{2010}' => '-',
        _ => c,
    }
}

/// `tokens_of` of normalised text: runs of letters, digits and marks, which may carry an apostrophe or a hyphen after
/// the first character.
pub fn tokens(normal: &str) -> Vec<String> {
    let mut tokens = Vec::new();
    let mut current = String::new();
    for c in normal.chars() {
        let group = c.general_category_group();
        let starts = matches!(group, Group::Letter | Group::Number);
        if starts || (!current.is_empty() && (group == Group::Mark || matches!(c, '\'' | '-'))) {
            current.push(c);
        } else if !current.is_empty() {
            tokens.push(std::mem::take(&mut current));
        }
    }
    if !current.is_empty() {
        tokens.push(current);
    }
    tokens
}

/// `tokens_of` of a name that was normalised before, which the worker folds once more. That joins an accent with the
/// letter that the first fold left before it, as with the second s of a sharp s.
pub fn tokens_again(normal: &str) -> Vec<String> {
    if normal.is_ascii() { tokens(normal) } else { tokens(&name(normal)) }
}

pub fn tokens_of(text: &str) -> Result<Vec<String>, Reason> {
    Ok(tokens(&normalize(text)?))
}

/// Those of `working_set_runtime.content_stems` of a saved text that `wanted` knows, which are stems of a readable turn.
/// A word of the text that the engine cannot read stops the recall only where it could hold one of them.
pub fn stems_among(
    text: &str,
    stopword: impl Fn(&str) -> bool,
    wanted: impl Fn(&str) -> bool,
) -> Result<HashSet<String>, Reason> {
    let stems = |normal: &str| {
        let words: Vec<String> = tokens(normal).into_iter().filter(|word| !stopword(word)).collect();
        let units = words::readable_units(&words.join(" "));
        units.into_iter().flat_map(|unit| unit.stems).filter(|stem| wanted(stem)).collect::<HashSet<String>>()
    };
    let mut found = HashSet::new();
    // No word goes over a space, so each stretch stands for itself.
    for stretch in text.split(space).filter(|stretch| !stretch.is_empty()) {
        let normal = name(stretch);
        let (raw, plain) = (words::cleared(stretch), words::cleared(&normal));
        if raw.is_none() && plain.is_none() {
            found.extend(stems(&normal));
            continue;
        }
        let readings = [raw.map(|raw| name(&raw)), plain, Some(normal)];
        if readings.iter().flatten().any(|text| !stems(text).is_empty()) {
            return Err(Reason::NotPorted);
        }
    }
    Ok(found)
}

/// `fold_plural`: a regular plural in its singular's spelling.
pub fn singular(term: &str) -> String {
    let once = singular_once(term);
    singular_once(&once).into_owned()
}

fn singular_once(term: &str) -> Cow<'_, str> {
    let length = term.chars().count();
    if length <= 3 {
        return Cow::Borrowed(term);
    }
    if let Some(stem) = term.strip_suffix("ies").filter(|_| length > 4) {
        return Cow::Owned(format!("{stem}y"));
    }
    if ["ses", "xes", "zes", "ches", "shes"].iter().any(|end| term.ends_with(end)) {
        return Cow::Borrowed(&term[..term.len() - 2]);
    }
    if term.ends_with('s') && !["ss", "us", "is"].iter().any(|end| term.ends_with(end)) {
        return Cow::Borrowed(&term[..term.len() - 1]);
    }
    Cow::Borrowed(term)
}

/// `fold_possessive`: one word without its possessive ending.
pub fn unpossessed(token: &str) -> &str {
    if token.chars().count() <= 3 {
        return token;
    }
    token.strip_suffix("'s").or_else(|| token.strip_suffix('\'')).unwrap_or(token)
}

/// `working_set_index._CLOSERS`: what may follow a path without being part of it.
const CLOSERS: &str = ".,;:!?)]}>\"'`*_\u{2018}\u{2019}\u{201c}\u{201d}";

/// The patterns that find a path or an address in a turn (`subject_text`).
pub struct References {
    address: Regex,
    start: Regex,
    whole: Regex,
    run: Regex,
    file: Regex,
    /// A path into each folder that wraps the pages, spaces included.
    managed: Vec<Regex>,
}

impl References {
    /// `hosts`: the endings that make a dotted name before a slash a host. `roots`: the folders around the pages.
    pub fn new(hosts: &str, roots: &[String]) -> Result<References, Reason> {
        let quotes = "\u{2018}\u{2019}\u{201c}\u{201d}";
        let gap = r"\s\x1c-\x1f";
        let word = r"[\p{L}\p{N}_]";
        let part = format!("[^{gap}\"'`<>()\\[\\]{{}},{quotes}]");
        let segment = format!("[^{gap}\"'`<>()\\[\\]{{}},\\\\/{quotes}]+");
        let root = format!(r"(?:~|[A-Za-z]:|\$\{{{word}+\}}|\${word}+|%{word}+%)?[\\/]");
        let rooted = format!(
            r"(?:www\.(?:[A-Za-z0-9-]+\.)*[A-Za-z0-9-]+(?::\d+)?|(?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]+:\d+|(?:[A-Za-z0-9-]+\.)+(?:{hosts}))/|[\p{{L}}\p{{N}}_.+-]+@[\p{{L}}\p{{N}}_-]+(?:\.[\p{{L}}\p{{N}}_-]+)*:|{root}"
        );
        let relative = r"\.\.?[\\/]";
        let start = format!("(?:(?P<rooted>{rooted})|(?P<relative>{relative}))");
        let built = |pattern: String| Regex::new(&pattern).map_err(|_| Reason::BadFrame);
        Ok(References {
            address: built(format!(r"[A-Za-z][A-Za-z0-9+.\-]*://{part}*"))?,
            start: built(format!("^{start}"))?,
            whole: built(format!("^{start}{part}*"))?,
            run: built(format!(r"^(?:{segment}[\\/])+{part}*"))?,
            file: built(r"[^.]\.[A-Za-z0-9]{1,8}$".to_owned())?,
            managed: roots
                .iter()
                .map(|root_folder| {
                    built(format!(
                        "^((?:{relative}|{root}(?:{segment}[\\\\/])*)?{}[\\\\/][^\\n\"'`<>()\\[\\]{{}}{quotes}]*?[^.{gap}\\\\/]\\.[A-Za-z0-9]{{1,8}})[{}]*(?:[{gap}]|$)",
                        regex::escape(root_folder),
                        regex::escape(CLOSERS),
                    ))
                })
                .collect::<Result<_, _>>()?,
        })
    }

    /// `subject_text`: the turn without the words of its paths and addresses. A relative path keeps its last part.
    pub fn removed(&self, turn: &str) -> String {
        let text = self.address.replace_all(turn, |found: &Captures| format!(" {}", trailing(&found[0])));
        let mut out = String::new();
        let mut cursor = 0;
        for (start, end) in quoted_spans(&text) {
            out.push_str(&text[cursor..start]);
            out.push_str(&self.quoted(&text[start..end]));
            cursor = end;
        }
        out.push_str(&text[cursor..]);
        for managed in &self.managed {
            out = replaced(&out, |rest| {
                let path = managed.captures(rest)?.get(1)?;
                Some((path.end(), last_part(path.as_str()).to_owned()))
            });
        }
        out = replaced(&out, |rest| {
            let found = self.whole.captures(rest)?;
            let whole = found.get(0)?.as_str();
            let tail = trailing(whole);
            let kept = if found.name("relative").is_some() { last_part(&whole[..whole.len() - tail.len()]) } else { "" };
            Some((whole.len(), format!("{}{tail}", if kept.is_empty() { " " } else { kept })))
        });
        replaced(&out, |rest| {
            let whole = self.run.find(rest)?.as_str();
            let tail = trailing(whole);
            let core = &whole[..whole.len() - tail.len()];
            let kept = if self.names_a_file(core) { format!("{}{tail}", last_part(core)) } else { whole.to_owned() };
            Some((whole.len(), kept))
        })
    }

    fn quoted(&self, span: &str) -> String {
        let mut inner = span.chars();
        inner.next();
        inner.next_back();
        let content = inner.as_str().trim_matches(space);
        if let Some(found) = self.start.captures(content) {
            let kept = if found.name("relative").is_some() { last_part(content) } else { "" };
            return format!(" {kept} ");
        }
        if content.contains(['\\', '/']) && self.names_a_file(content) {
            return format!(" {} ", last_part(content));
        }
        span.to_owned()
    }

    fn names_a_file(&self, reference: &str) -> bool {
        self.file.is_match(last_part(reference))
    }
}

/// The punctuation that ends a reference and is not part of it.
fn trailing(reference: &str) -> &str {
    &reference[reference.trim_end_matches(|c| CLOSERS.contains(c)).len()..]
}

fn last_part(reference: &str) -> &str {
    let reference = reference.trim_end_matches(['\\', '/']);
    reference.rsplit(['\\', '/']).next().unwrap_or(reference)
}

/// `text` with what `found` reads at each place where a reference may start: the length it covers and its new text.
fn replaced(text: &str, found: impl Fn(&str) -> Option<(usize, String)>) -> String {
    let opens = |c: char| space(c) || "([{<\"'`=*_,\u{2018}\u{2019}\u{201c}\u{201d}".contains(c);
    let mut out = String::with_capacity(text.len());
    let mut at = 0;
    let mut before = None;
    while let Some(c) = text[at..].chars().next() {
        if before.is_none_or(opens) {
            if let Some((length, kept)) = found(&text[at..]).filter(|(length, _)| *length > 0) {
                out.push_str(&kept);
                before = text[..at + length].chars().next_back();
                at += length;
                continue;
            }
        }
        out.push(c);
        before = Some(c);
        at += c.len_utf8();
    }
    out
}

/// `_quoted_spans`: the text between two quotation marks or backticks of one line, marks included.
fn quoted_spans(text: &str) -> Vec<(usize, usize)> {
    let mut spans = Vec::new();
    let mut offset = 0;
    for line in text.split('\n') {
        let mut unclosed: Vec<char> = Vec::new();
        let mut index = 0;
        while let Some(c) = line[index..].chars().next() {
            let inside = index + c.len_utf8();
            let closer = match c {
                '`' | '"' => Some(c),
                '\u{201c}' => Some('\u{201d}'),
                '\u{2018}' => Some('\u{2019}'),
                _ => None,
            };
            index = inside;
            if let Some(closer) = closer.filter(|closer| !unclosed.contains(closer)) {
                match line[inside..].find(closer) {
                    None => unclosed.push(closer),
                    Some(0) => {}
                    Some(length) => {
                        index = inside + length + closer.len_utf8();
                        spans.push((offset + inside - c.len_utf8(), offset + index));
                    }
                }
            }
        }
        offset += line.len() + 1;
    }
    spans
}

#[cfg(test)]
mod tests {
    use super::*;

    const SUBJECTS: &[(&str, &str)] = &[
        ("See /srv/harbor/tides.md, then go.", "See  , then go."),
        ("Open `docs/tide list.md` and \"notes/x\" now", "Open  tide list.md  and \"notes/x\" now"),
        ("and/or read ./logs/Tide.md!", "and/or read Tide.md!"),
        ("at https://example.org/a/b?c=d.", "at  ."),
        ("example.com/x/y is up, Node.js/React is not", "  is up, Node.js/React is not"),
        ("mail me@host.dev:repo/x.git please", "mail   please"),
        ("Harbor Base/Notes/Tide tables 2024.md, please", "Tide tables 2024.md, please"),
        ("(/srv/x/Harbor Base/Notes/Tide tables.md) ok", "(Tide tables.md) ok"),
        ("records/tide.json; a/b/c", "tide.json; a/b/c"),
        ("~/x and $HOME/y or %TEMP%\\z or C:\\path\\b.txt", "  and   or   or  "),
        ("\u{201c}notes/tide.md\u{201d} vs \u{2018}plain words\u{2019}", " tide.md  vs \u{2018}plain words\u{2019}"),
        ("``x` y`z", "``x` y`z"),
        ("cost=./a/b/c.txt=5", "cost=c.txt=5"),
        ("x ../up/one", "x one"),
        ("Harbor Base/a.b/c d.md.bak x", "c d.md.bak x"),
        ("say \"/x y\" twice \"", "say    twice \""),
        ("3/4 of a/b.c", "3/4 of b.c"),
        ("/", " "),
        ("a /", "a  "),
        ("www.tide.example/x and www.tide/x:9/y host.example:80/x", "  and    "),
        ("'./a.b' *./c/d.e*", "'a.b' *d.e*"),
    ];

    /// A path read as words names a page that nobody asked about. The expected texts are Python's own.
    #[test]
    fn a_path_leaves_no_words_but_a_relative_ones_last() {
        let references = References::new("com|org|dev", &["Harbor Base".to_owned()]).unwrap();
        for (turn, expected) in SUBJECTS {
            assert_eq!(references.removed(turn), *expected, "{turn}");
        }
    }

    /// Two spellings of one name must meet, whichever side of the comparison writes them.
    #[test]
    fn a_word_reads_the_same_however_it_is_typed() {
        assert_eq!(tokens_of(" The Harbor\u{2019}s re\u{2010}opening, S\u{f5}le 3B! ").unwrap(), ["the", "harbor's", "re-opening", "s\u{f5}le", "3b"]);
        assert_eq!(tokens_of("'tis -x x- a'").unwrap(), ["tis", "x", "x-", "a'"]);
        assert_eq!(normalize("\u{3b1}lpha").err(), Some(Reason::NotPorted));
        assert_eq!(normalize("Stra\u{df}e"), Ok("strasse".to_owned()));
        // An accent on a sharp s: the first fold leaves it apart, the second one joins it with an s.
        for accented in ["Ma\u{df}\u{301} kiln", "Mas\u{ad}\u{301} kiln"] {
            assert_eq!(normalize(accented).err(), Some(Reason::NotPorted), "{accented}");
        }
        assert_eq!(tokens(&name("Ma\u{df}\u{301} kiln")), ["mass\u{301}", "kiln"]);
        assert_eq!(tokens_again(&name("Ma\u{df}\u{301} kiln")), ["mas\u{15b}", "kiln"]);
        for (plural, one) in [("berries", "berry"), ("ties", "tie"), ("classes", "class"), ("aliases", "alia"), ("boats", "boat"), ("bus", "bus"), ("status", "status"), ("gas", "gas")] {
            assert_eq!(singular(plural), one, "{plural}");
        }
        assert_eq!((unpossessed("gamma's"), unpossessed("gammas'"), unpossessed("x's")), ("gamma", "gammas", "x's"));
    }

    /// Only words that could hold another need a search for boundaries.
    #[test]
    fn a_word_that_may_hold_another_is_told_from_one_that_cannot() {
        for alone in ["tide", "s\u{f5}le", "\u{6e2f}\u{53e3}", "\u{30ab}\u{30ab}", "\u{ac00}\u{ac00}", "\u{e01}\u{e32}"] {
            assert!(whole(alone), "{alone}");
        }
        // A particle ends a name, a Latin word or a digit is glued to one, and two scripts meet.
        for holding in ["\u{6e2f}\u{306e}\u{6f6e}", "tide\u{6f6e}", "\u{6f6e}2", "\u{6f6e}\u{e01}"] {
            assert!(!whole(holding), "{holding}");
        }
    }

    /// One word in a script or a sign that the engine cannot read must not keep a recall from it, and must not be
    /// passed over where it can hold a word of the turn.
    #[test]
    fn an_unreadable_word_stops_a_line_only_where_it_may_say_what_the_turn_says() {
        let among = |text: &str| {
            let found = stems_among(text, |word| word == "the", |stem| ["kiln", "clay", "the"].contains(&stem));
            found.map(|found| {
                let mut found: Vec<String> = found.into_iter().collect();
                found.sort_unstable();
                found.join(" ")
            })
        };
        for (text, found) in [
            ("The kilns hold clay", "clay kiln"),
            ("The kiln \u{3b2}\u{3b9}\u{3b2}\u{3bb}\u{3af}\u{3bf}, \u{433}\u{43b}\u{438}\u{43d}\u{430}", "kiln"),
            ("clay-\u{3a9} and kiln\u{3a9}", "clay"),
            ("\u{1e900}\u{1e923} clay", "clay"),
            ("\u{130}ris kiln", "kiln"),
            ("\u{390}\u{1e9e} kiln", "kiln"),
        ] {
            assert_eq!(among(text).as_deref(), Ok(found), "{text}");
        }
        // A letter of a late script beside the word, and the word in mathematical letters.
        for text in ["kiln\u{1e900}", "\u{1d424}\u{1d422}\u{1d425}\u{1d427}"] {
            assert_eq!(among(text), Err(Reason::NotPorted), "{text}");
        }
    }
}
