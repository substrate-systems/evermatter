//! Bare links in prose (`linkify_it`, with its default options): the spans that name mentions leave out.
//!
//! The library's patterns backtrack over host names. A label ends where its characters end, and every rule after a
//! host needs a character that no label can hold, so one maximal split is the only one that can match. This
//! module walks that split directly.

use std::cell::Cell;

use super::linkify_tables::{CONTROL, PUNCTUATION, SPACE, TLDS};
use super::unicode::is_digit;
use super::work;

fn within(ranges: &[(u32, u32)], c: char) -> bool {
    let at = ranges.partition_point(|&(start, _)| start <= c as u32);
    at > 0 && c as u32 <= ranges[at - 1].1
}

fn is_separator(c: char) -> bool {
    matches!(c, '>' | '<' | '\u{ff5c}')
}

/// A space or a control character.
fn is_blank(c: char) -> bool {
    if c.is_ascii() {
        return c <= ' ' || c == '\x7f';
    }
    within(&SPACE, c) || within(&CONTROL, c)
}

fn is_edge(c: char) -> bool {
    !c.is_ascii_alphanumeric() && (is_blank(c) || within(&PUNCTUATION, c))
}

/// The library's class of any character ends at U+FFFF.
fn is_letter(c: char) -> bool {
    if c.is_ascii_alphanumeric() {
        return true;
    }
    c <= '\u{ffff}' && !is_separator(c) && !is_edge(c)
}

/// The lower-case letter that a pattern under IGNORECASE compares.
fn folded(c: char) -> char {
    match c {
        'İ' | 'ı' => 'i',
        'ſ' => 's',
        'K' => 'k',
        _ => {
            let mut lower = c.to_lowercase();
            lower.next().unwrap_or(c)
        }
    }
}

/// The labels of a host: where the last one starts and ends, whether it holds letters only, and whether it is the
/// only one.
#[derive(Clone, Copy)]
struct Host {
    start: usize,
    end: usize,
    is_plain: bool,
    is_single: bool,
}

/// The last run of one kind: from where to where it was read. A later start inside it ends where it ends, so a line
/// without a blank is read once, however many addresses start on it.
#[derive(Clone)]
struct Run(Cell<(usize, usize)>);

impl Default for Run {
    fn default() -> Run {
        Run(Cell::new((1, 0)))
    }
}

struct Text<'a> {
    characters: &'a [char],
    names: Run,
    /// The runs to each mark that closes a part of a path.
    closed: [Run; 5],
    /// The host that was read last, by its start: many names may stand before one `@`.
    host: Cell<Option<(usize, Option<Host>)>>,
}

impl<'a> Text<'a> {
    fn new(characters: &'a [char]) -> Text<'a> {
        Text { characters, names: Run::default(), closed: Default::default(), host: Cell::new(None) }
    }

    /// The end of the run that starts at `start`, by what `run` read last.
    fn run_end(&self, run: &Run, start: usize, test: impl Fn(char) -> bool) -> usize {
        let (from, to) = run.0.get();
        if from <= start && start <= to {
            return to;
        }
        let end = start + self.run(start, test);
        run.0.set((start, end));
        end
    }

    fn at(&self, at: usize) -> Option<char> {
        self.characters.get(at).copied()
    }

    fn is(&self, at: usize, test: impl Fn(char) -> bool) -> bool {
        self.at(at).is_some_and(test)
    }

    fn run(&self, start: usize, test: impl Fn(char) -> bool) -> usize {
        work::over(self.characters[start.min(self.characters.len())..].iter().take_while(|&&c| test(c)).count())
    }

    /// Whether the ASCII or lower-case `word` stands here in any case.
    fn word(&self, at: usize, word: &str) -> bool {
        let mut at = at;
        word.chars().all(|c| {
            at += 1;
            self.at(at - 1).map(folded) == Some(c)
        })
    }

    /// `$`: the end, or the newline that ends the text.
    fn is_end(&self, at: usize) -> bool {
        at >= self.characters.len() || (at + 1 == self.characters.len() && self.characters[at] == '\n')
    }

    fn ends_host(&self, at: usize) -> bool {
        let Some(c) = self.at(at) else { return true };
        let next = |test: fn(char) -> bool| self.is(at + 1, test);
        self.is_end(at)
            || ((is_separator(c) || is_edge(c))
                && !matches!(c, '-' | '_')
                && !(c == ':' && next(is_digit))
                && !(c == '.' && (next(|c| c == '-') || !(self.is_end(at + 1) || next(is_edge)))))
    }

    /// The end of an optional port and the check that the host ends after it.
    fn port_and_end(&self, at: usize) -> Option<usize> {
        if self.at(at) == Some(':') {
            let digits = self.run(at + 1, is_digit);
            let valid = digits > 0
                && match self.characters[at + 1..at + 1 + digits] {
                    [_, _, _, _] | [_, _, _] | [_, _] | [_] => true,
                    ['1'..='5', ..] | ['6', '0'..='4', ..] => digits == 5,
                    ['6', '5', '0'..='4', ..] | ['6', '5', '5', '0'..='2', _] => digits == 5,
                    ['6', '5', '5', '3', '0'..='5'] => true,
                    _ => false,
                };
            if valid && self.ends_host(at + 1 + digits) {
                return Some(at + 1 + digits);
            }
        }
        self.ends_host(at).then_some(at)
    }

    /// The end of the domain label that starts here, and whether it holds letters only.
    fn label(&self, start: usize) -> Option<(usize, bool)> {
        if self.word(start, "xn--") {
            let body = self.run(start + 4, |c| c == '-' || matches!(folded(c), 'a'..='z' | '0'..='9'));
            let end = start + 4 + body;
            if (1..=59).contains(&body) && !self.is(end, |c| c == '-' || is_letter(c)) {
                return Some((end, true));
            }
        }
        let length = self.run(start, |c| c == '-' || is_letter(c));
        let end = start + length;
        let valid = (1..=63).contains(&length) && self.is(start, is_letter) && self.is(end - 1, is_letter);
        valid.then(|| (end, self.run(start, is_letter) == length))
    }

    /// The labels from `start` on.
    fn labels(&self, start: usize) -> Option<Host> {
        if let Some((_, host)) = self.host.get().filter(|&(known, _)| known == start) {
            return host;
        }
        let (mut host, mut at) = (None, start);
        while let Some((end, is_plain)) = self.label(at) {
            host = Some(Host { start: at, end, is_plain, is_single: at == start });
            if self.at(end) != Some('.') {
                break;
            }
            at = end + 1;
        }
        self.host.set(Some((start, host)));
        host
    }

    fn is_tld(&self, start: usize, end: usize) -> bool {
        TLDS.iter().any(|tld| tld.chars().count() == end - start && self.word(start, tld))
            || (self.word(start, "xn--") && matches!(self.label(start), Some((stop, _)) if stop == end)
                && self.run(start + 4, |c| c == '-' || matches!(folded(c), 'a'..='z' | '0'..='9')) == end - start - 4)
    }

    /// A host of at least two labels whose last one is a known top-level domain.
    fn fuzzy_host(&self, start: usize) -> Option<usize> {
        let host = self.labels(start)?;
        (!host.is_single && self.is_tld(host.start, host.end)).then_some(host.end)
    }

    fn after_auth(&self, start: usize) -> Option<usize> {
        let length = self.run(start, |c| !is_blank(c) && !matches!(c, '@' | '/' | '[' | ']' | '(' | ')'));
        (length > 0 && self.at(start + length) == Some('@')).then_some(start + length + 1)
    }

    fn path(&self, start: usize) -> usize {
        if !self.is(start, |c| matches!(c, '/' | '?' | '#')) {
            return start;
        }
        let mut at = start + 1;
        while let Some(end) = self.path_part(at) {
            at = end;
        }
        if at > start + 1 || self.at(start) == Some('/') {
            at
        } else {
            start
        }
    }

    fn path_part(&self, at: usize) -> Option<usize> {
        let c = self.at(at)?;
        let open = |at: usize| !self.is_end(at) && !self.is(at, is_blank);
        let enclosed = |run: usize, close: char, least: usize| {
            let end = self.run_end(&self.closed[run], at + 1, |c| !is_blank(c) && c != close);
            (end > at + least && self.at(end) == Some(close)).then_some(end + 1)
        };
        match c {
            '[' => enclosed(0, ']', 0),
            '(' => enclosed(1, ')', 0),
            '{' => enclosed(2, '}', 0),
            '"' => enclosed(3, '"', 1),
            '\'' => enclosed(4, '\'', 1)
                .or_else(|| self.is(at + 1, |c| c == '-' || is_letter(c)).then_some(at + 1)),
            '.' => {
                let dots = self.run(at, |c| c == '.');
                let next = |c: char| matches!(folded(c), 'a'..='z' | '0'..='9' | '%' | '/' | '&');
                if dots > 1 && self.is(at + dots, next) {
                    Some(at + dots + 1)
                } else {
                    (dots == 1 && open(at + 1)).then_some(at + 1)
                }
            }
            '-' => Some(at + self.run(at, |c| c == '-')),
            ',' | ';' => open(at + 1).then_some(at + 1),
            '!' => {
                let end = at + self.run(at, |c| c == '!');
                open(end).then_some(end)
            }
            '?' => (open(at + 1) && self.at(at + 1) != Some('?')).then_some(at + 1),
            ')' | ']' | '}' => None,
            _ => (!is_blank(c) && !is_separator(c)).then_some(at + 1),
        }
    }

    fn http(&self, at: usize) -> Option<usize> {
        if !(self.at(at) == Some('/') && self.at(at + 1) == Some('/')) {
            return None;
        }
        let host = |start: usize| {
            let end = self.labels(start)?.end;
            self.port_and_end(end).map(|end| self.path(end))
        };
        self.after_auth(at + 2).and_then(host).or_else(|| host(at + 2))
    }

    /// `at` stands behind the two slashes, and `cut` is where the text begins.
    fn double_slash(&self, at: usize, cut: usize) -> Option<usize> {
        if at >= cut + 3 && matches!(self.characters[at - 3], ':' | '/') {
            return None;
        }
        let host = |start: usize| {
            let local = self.word(start, "localhost").then(|| self.port_and_end(start + 9)).flatten();
            local
                .or_else(|| {
                    let host = self.labels(start)?;
                    (!host.is_single && host.is_plain).then(|| self.port_and_end(host.end)).flatten()
                })
                .map(|end| self.path(end))
        };
        self.after_auth(at).and_then(host).or_else(|| host(at))
    }

    fn email_name(&self, start: usize) -> Option<usize> {
        let part = |c: char| {
            matches!(folded(c), 'a'..='z' | '0'..='9' | '-' | ':' | '&' | '=' | '+' | '$' | ',' | '.' | '_')
        };
        if !self.is(start, part) {
            return None;
        }
        let end = self.run_end(&self.names, start, |c| part(c) || c == '"');
        (self.at(end) == Some('@')).then_some(end + 1)
    }

    fn mailto(&self, at: usize) -> Option<usize> {
        let end = self.labels(self.email_name(at)?)?.end;
        self.ends_host(end).then_some(end)
    }

    fn ip4(&self, start: usize) -> Option<usize> {
        let mut at = start;
        for part in 0..4 {
            let digits = self.run(at, |c| c.is_ascii_digit());
            let value: u32 = self.characters[at..at + digits.min(3)].iter().filter_map(|c| c.to_digit(10)).fold(0, |n, d| n * 10 + d);
            if !(1..=3).contains(&digits) || value > 255 {
                return None;
            }
            at += digits;
            if part < 3 {
                if self.at(at) != Some('.') {
                    return None;
                }
                at += 1;
            }
        }
        Some(at)
    }

    fn fuzzy_email(&self, start: usize) -> Option<usize> {
        let host = self.email_name(start)?;
        let ends = |end: &usize| self.ends_host(*end);
        self.ip4(host).filter(ends).or_else(|| self.fuzzy_host(host).filter(ends))
    }

    fn fuzzy_link(&self, start: usize) -> Option<usize> {
        if self.is(start, |c| matches!(c, '$' | '+' | '<' | '=' | '>' | '^' | '`' | '|' | '\u{ff5c}')) {
            return None;
        }
        self.port_and_end(self.fuzzy_host(start)?).map(|end| self.path(end))
    }

    /// The first place from `cut` on that could hold a link without a scheme.
    fn fuzzy_test(&self, cut: usize) -> Option<usize> {
        (cut..self.characters.len()).find(|&at| match self.characters[work::one(at)] {
            '.' => {
                let digits = self.run(at + 1, is_digit);
                ((1..=3).contains(&digits) && self.at(at + 1 + digits) == Some('.')) || self.tld_test(at + 1)
            }
            c => match folded(c) {
                'l' => self.word(at, "localhost"),
                'w' => self.word(at, "www."),
                _ => false,
            },
        })
    }

    fn tld_test(&self, start: usize) -> bool {
        let ends = |at: usize| self.is_end(at) || self.is(at, |c| c == '>' || is_edge(c));
        TLDS.iter().any(|tld| self.word(start, tld) && ends(start + tld.chars().count()))
            || (self.word(start, "xn--") && {
                let body = self.run(start + 4, |c| c == '-' || matches!(folded(c), 'a'..='z' | '0'..='9'));
                (1..=body.min(59)).any(|length| ends(start + 4 + length))
            })
    }

    /// The first place from `cut` on where a link without a scheme may follow a mark: the mark and the link's end.
    fn link_after_mark(&self, cut: usize) -> Option<(usize, usize)> {
        (cut..self.characters.len()).find_map(|at| {
            let c = self.characters[work::one(at)];
            let before = !matches!(c, '.' | ':' | '/' | '-' | '_' | '@')
                && (matches!(c, '$' | '+' | '<' | '=' | '>' | '^' | '`' | '|' | '\u{ff5c}') || is_edge(c));
            before.then(|| self.fuzzy_link(at + 1)).flatten().map(|end| (at, end))
        })
    }

    /// The same for an email address.
    fn email_after_mark(&self, cut: usize) -> Option<(usize, usize)> {
        if !self.characters[cut..].contains(&'@') {
            return None;
        }
        (cut..self.characters.len()).find_map(|at| {
            let c = self.characters[work::one(at)];
            let before = is_separator(c) || matches!(c, '"' | '(') || is_blank(c);
            before.then(|| self.fuzzy_email(at + 1)).flatten().map(|end| (at, end))
        })
    }

    /// The first address with a scheme from `cut` on. `known` keeps what the last walk found.
    fn schema(&self, cut: usize, known: &mut Option<Schemas>) -> Option<(usize, usize)> {
        let mut failed = Vec::new();
        // `finditer` goes on from each match's end, so a schema that no address follows is passed whole.
        let mut at = cut;
        'walk: while at <= self.characters.len() {
            work::add(1);
            for start in [Some(at).filter(|&at| at == cut), Some(at + 1)].into_iter().flatten() {
                if start > at {
                    if let Some(known) = known.as_ref().filter(|known| known.holds(at)) {
                        return known.found;
                    }
                    if !self.is(at, |c| c != '_' && (is_separator(c) || is_edge(c))) {
                        continue;
                    }
                }
                let Some(schema) = ["http:", "https:", "ftp:", "//", "mailto:"].into_iter().find(|s| self.word(start, s))
                else {
                    continue;
                };
                let after = start + schema.len();
                let end = match schema {
                    "//" => self.double_slash(after, cut),
                    "mailto:" => self.mailto(after),
                    _ => self.http(after),
                };
                if let Some(end) = end {
                    let found = Some((start, end));
                    // What stands at the cut itself says nothing of the text ahead.
                    if start > at {
                        *known = Some(Schemas { found, failed });
                    }
                    return found;
                }
                failed.push((at, after));
                at = after;
                continue 'walk;
            }
            at += 1;
        }
        *known = Some(Schemas { found: None, failed });
        None
    }
}

/// What one walk over the schemes found.
struct Schemas {
    found: Option<(usize, usize)>,
    /// From where to where the walk passed over a scheme without an address.
    failed: Vec<(usize, usize)>,
}

impl Schemas {
    /// Whether a later walk that stands at `at` ends as this one did: this one stood there too.
    fn holds(&self, at: usize) -> bool {
        let before = self.failed.partition_point(|&(from, _)| from < at);
        self.found.is_none_or(|(start, _)| at < start) && (before == 0 || self.failed[before - 1].1 <= at)
    }
}

/// What a search from an earlier cut found; a cut that has not passed the find changes nothing.
#[derive(Default)]
struct Ahead(Option<Option<(usize, usize)>>);

impl Ahead {
    fn from(&mut self, cut: usize, search: impl FnOnce() -> Option<(usize, usize)>) -> Option<(usize, usize)> {
        if self.0.is_none_or(|found| found.is_some_and(|(at, _)| at < cut)) {
            self.0 = Some(search());
        }
        self.0.flatten()
    }
}

/// `LinkifyIt().match(text)`: the span of every link.
///
/// The library cuts the text after each link and starts again, so a link's end is a new line start. The finds ahead
/// of a cut stay valid, and reading them again for each link would cost the square of a page's length.
pub fn links(text: &[char]) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    let text = Text::new(text);
    let (mut schemas, mut test, mut link, mut email) = (None, Ahead::default(), Ahead::default(), Ahead::default());
    let mut cut = 0;
    loop {
        let mut found = text.schema(cut, &mut schemas);
        let test = test.from(cut, || text.fuzzy_test(cut).map(|at| (at, at)));
        if test.is_some_and(|(test, _)| found.is_none_or(|(start, _)| test < start)) {
            let after_mark = || link.from(cut, || text.link_after_mark(cut)).map(|(at, end)| (at + 1, end));
            if let Some((start, end)) = text.fuzzy_link(cut).map(|end| (cut, end)).or_else(after_mark) {
                if found.is_none_or(|(known, _)| start < known) {
                    found = Some((start, end));
                }
            }
        }
        let after_mark = || email.from(cut, || text.email_after_mark(cut)).map(|(at, end)| (at + 1, end));
        if let Some((start, end)) = text.fuzzy_email(cut).map(|end| (cut, end)).or_else(after_mark) {
            if found.is_none_or(|(known, last)| start < known || (start == known && end > last)) {
                found = Some((start, end));
            }
        }
        let Some((start, end)) = found else { return out };
        out.push((start, end));
        cut = end;
    }
}

#[cfg(test)]
mod tests {
    use super::links;

    /// A find kept past the link that it stands in, or dropped at a cut before it, changes which words a name may
    /// match. The spans are the library's own.
    #[test]
    fn a_find_ahead_holds_until_a_cut_passes_it() {
        for (text, expected) in [
            ("see a.md, b.md and //c.com/x or d@e.org, f.md", &["a.md", "b.md", "//c.com/x", "d@e.org", "f.md"][..]),
            ("(a.md)http://b.com c.md http: d.md //e.com", &["a.md", "http://b.com", "c.md", "d.md", "//e.com"]),
            ("http: a.md://b.com", &["a.md"]),
            ("x@y.org z@w.com,(v@u.net)t@s.net", &["x@y.org", "z@w.com", "v@u.net"]),
        ] {
            let text: Vec<char> = text.chars().collect();
            let found: Vec<String> = links(&text).iter().map(|&(start, end)| text[start..end].iter().collect()).collect();
            assert_eq!(found, expected);
        }
    }
}
