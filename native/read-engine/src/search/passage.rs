//! A page that holds the text of an extraction: what a search reads of it, and the passage that a hit shows with
//! where it stands in the page's extracted text (`preserve.py`, `find_parts.py`).
//!
//! Positions and lengths count characters, as Python counts them.

use std::borrow::Cow;

use serde::Deserialize;

use crate::protocol::Reason;

use super::excerpt;
use super::query::{space, Query};

/// `read_engine_search_state._passages`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Passages {
    /// The heading above the extracted text.
    heading: String,
    /// The mark above the words that the extraction withheld.
    low_confidence: String,
    /// The marks of the sections that follow an extraction.
    boundaries: [String; 2],
    legacy_artifact: String,
    legacy_notes: String,
    /// The key of a page's front matter that says that its text came from an extraction.
    pub confidence: String,
    /// `provenance`: the word of a comment that says where a text came from, which a reply leaves out.
    origin: String,
    chunk_words: usize,
    locate_words: usize,
    context: usize,
    most: usize,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Passage {
    pub text: String,
    pub offset: usize,
    pub length: usize,
}

impl Passages {
    /// `preserve._extraction_end`, from the end of the heading.
    fn end(&self, content: &str, start: usize) -> Result<usize, Reason> {
        let rest = &content[start..];
        let marked = self.boundaries.iter().filter_map(|mark| rest.rfind(&format!("\n{mark}\n"))).max();
        if let Some(at) = marked {
            return Ok(start + at);
        }
        // The older block of an artifact is told from an author's text by its whole shape: not ported.
        if rest.contains(&format!("\n{}\n", self.legacy_artifact)) {
            return Err(Reason::PageUnported);
        }
        Ok(rest.find(&format!("\n{}\n", self.legacy_notes)).map_or(content.len(), |at| start + at))
    }

    /// Where the extraction stands in `content`: after its heading, up to its withheld words, and its end.
    fn extraction(&self, content: &str) -> Result<Option<(usize, Option<usize>, usize)>, Reason> {
        let Some(heading) = content.find(&self.heading) else { return Ok(None) };
        let start = heading + self.heading.len();
        let end = self.end(content, start)?;
        let within = &content[start..content.len().min(end + 1)];
        let withheld = within.rfind(&format!("\n{}\n", self.low_confidence)).map(|at| start + at + 1);
        Ok(Some((start, withheld, end)))
    }

    /// `preserve.without_low_confidence_ocr`: the body as every search field reads it.
    pub fn searched<'t>(&self, content: &'t str) -> Result<Cow<'t, str>, Reason> {
        if !content.contains(&self.low_confidence) {
            return Ok(Cow::Borrowed(content));
        }
        Ok(match self.extraction(content)? {
            Some((_, Some(withheld), end)) => {
                Cow::Owned(format!("{}{}", &content[..withheld], content[end..].trim_start_matches('\n')))
            }
            _ => Cow::Borrowed(content),
        })
    }

    /// `preserve.extracted_text`, or None when the page holds none.
    pub fn extracted<'t>(&self, content: &'t str) -> Result<Option<&'t str>, Reason> {
        let Some((start, withheld, end)) = self.extraction(content)? else { return Ok(None) };
        let text = content[start..withheld.unwrap_or(end)].trim_matches(space);
        Ok((!text.is_empty()).then_some(text))
    }

    /// Whether `content` can hold a comment that says where a text came from (`provenance.withheld_spans`). A
    /// reply leaves it out, by rules that the port does not have.
    pub fn attributed(&self, content: &str) -> bool {
        content.contains("<!--") && content.to_lowercase().contains(&self.origin)
    }

    /// `find_parts.passage_in` for the text of a page that is its only part: the words around the chunk that
    /// matched, or around the first place where the query matches. None when the text holds no match.
    pub fn around(
        &self,
        text: &str,
        title: Option<&str>,
        chunk: Option<&str>,
        query: &Query,
    ) -> Result<Option<Passage>, Reason> {
        // A passage of a transcript moves onto whole lines and names a time.
        if timed_lines(text) > 0 || self.attributed(text) {
            return Err(Reason::PageUnported);
        }
        let text: Vec<char> = text.chars().collect();
        let words = words(&text);
        let anchor = |text: &[char]| excerpt::anchor(text, query).map_err(|_| Reason::PageUnported);
        let located = chunk.and_then(|chunk| self.locate(&text, &words, chunk, title));
        let (first, last) = match located {
            Some(found) => found,
            None => {
                let Some(at) = anchor(&text)? else { return Ok(None) };
                let Some(word) = words.iter().position(|(_, end)| *end > at) else { return Ok(None) };
                let first = word.saturating_sub(self.chunk_words / 2);
                (first, words.len().min(first + self.chunk_words))
            }
        };
        let (mut start, mut end) = self.grow(&text, words[first].0, words[last - 1].1);
        if end - start > self.most {
            let focus = anchor(&text[start..end])?.map_or(words[first].0, |at| start + at);
            start = start.max(focus.saturating_sub(self.context).min(end - self.most));
            end = start + self.most;
        }
        let shown = text[start..end].iter().collect();
        Ok(Some(Passage { text: shown, offset: start, length: end - start }))
    }

    /// `_locate_chunk`: the words of the text that the chunk copies.
    fn locate(
        &self,
        text: &[char],
        words: &[(usize, usize)],
        chunk: &str,
        title: Option<&str>,
    ) -> Option<(usize, usize)> {
        let copied = title
            .filter(|title| !title.is_empty())
            .and_then(|title| chunk.strip_prefix(title)?.strip_prefix("\n\n"))
            .unwrap_or(chunk);
        let copied: Vec<Vec<char>> =
            copied.split(space).filter(|word| !word.is_empty()).map(|word| word.chars().collect()).collect();
        let probe = &copied[..copied.len().min(self.locate_words)];
        if probe.is_empty() {
            return None;
        }
        let first = words.windows(probe.len()).position(|run| {
            run.iter().zip(probe).all(|((start, end), word)| text[*start..*end] == word[..])
        })?;
        Some((first, words.len().min(first + copied.len())))
    }

    /// `_grow`: some more text on each side, up to a whole word.
    fn grow(&self, text: &[char], start: usize, end: usize) -> (usize, usize) {
        let mut lower = start.saturating_sub(self.context);
        while 0 < lower && lower < start && !space(text[lower - 1]) {
            lower += 1;
        }
        let mut upper = text.len().min(end + self.context);
        while end < upper && upper < text.len() && !space(text[upper]) {
            upper -= 1;
        }
        (lower, upper)
    }
}

/// Where each run of characters without white space starts and ends.
fn words(text: &[char]) -> Vec<(usize, usize)> {
    let mut words = Vec::new();
    let mut start = None;
    for (at, c) in text.iter().enumerate() {
        match (space(*c), start) {
            (true, Some(from)) => {
                words.push((from, at));
                start = None;
            }
            (false, None) => start = Some(at),
            _ => {}
        }
    }
    words.extend(start.map(|from| (from, text.len())));
    words
}

/// How many lines can start with a transcript's time mark, `[1:02]` or `[1:02:03]`. It may count one that is no
/// mark, and then the page only refuses.
pub fn timed_lines(text: &str) -> usize {
    let breaks = |c: char| c.is_control() || matches!(c, '\u{2028}' | '\u{2029}');
    let marked = |line: &str| {
        let Some((mark, _)) = line.strip_prefix('[').and_then(|rest| rest.split_once(']')) else { return false };
        mark.contains(':') && mark.chars().all(|c| c == ':' || c.is_numeric())
    };
    text.split(breaks).filter(|line| marked(line)).count()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn passages() -> Passages {
        Passages {
            heading: "## Text".to_owned(),
            low_confidence: "<!-- low -->".to_owned(),
            boundaries: ["<!-- notes -->".to_owned(), "<!-- file -->".to_owned()],
            legacy_artifact: "## File".to_owned(),
            legacy_notes: "## Notes".to_owned(),
            confidence: "read_confidence".to_owned(),
            origin: "came-from".to_owned(),
            chunk_words: 4,
            locate_words: 2,
            context: 5,
            most: 20,
        }
    }

    /// Words that the extraction withheld must reach neither the search nor a passage, and the notes behind them stay.
    #[test]
    fn withheld_words_are_cut_and_the_notes_after_them_stay() {
        let page = "intro\n## Text\n\nTide table\n\n<!-- low -->\n## Low\n\nt1de\n\n<!-- notes -->\nmine\n";
        let config = passages();
        assert_eq!(
            config.searched(page).unwrap(),
            "intro\n## Text\n\nTide table\n\n<!-- notes -->\nmine\n",
        );
        assert_eq!(config.extracted(page).unwrap(), Some("Tide table"));
        // Without a mark, an author's own notes end the text.
        assert_eq!(config.extracted("## Text\nTide\n## Notes\nmine").unwrap(), Some("Tide"));
        assert_eq!(config.extracted("## Text\n\n<!-- file -->\n").unwrap(), None);
        assert_eq!(config.extracted("no heading").unwrap(), None);
        assert_eq!(config.extracted("## Text\nTide\n## File\nx"), Err(Reason::PageUnported));
        // A mark without an extraction is an author's text.
        assert_eq!(config.searched("<!-- low -->\nTide").unwrap(), "<!-- low -->\nTide");
    }

    /// An offset that counts bytes, or a window that cuts a word, opens another place of the page.
    #[test]
    fn a_passage_stands_where_its_offset_says() {
        let config = passages();
        let text = "\u{e9}l\u{e9}ment one two three harbor five six seven eight nine ten";
        let query = Query::parse("harbor", 15, 0).unwrap();
        let whole: Vec<char> = text.chars().collect();
        let holds = |passage: &Passage| -> String {
            whole[passage.offset..passage.offset + passage.length].iter().collect()
        };
        let found = config.around(text, None, None, &query).unwrap().unwrap();
        assert_eq!(found.text, holds(&found));
        // Longer than the most a passage may hold, so the match and what precedes it by one context stay.
        assert_eq!((found.offset, found.length), (17, 20));
        assert!(found.text.contains("harbor"));
        // The chunk decides where it is known, whatever the query matches first.
        let chunk = config.around(text, Some("T"), Some("T\n\nnine  ten"), &query).unwrap().unwrap();
        assert_eq!(chunk.text, "nine ten");
        assert_eq!(chunk.text, holds(&chunk));
        assert_eq!(config.around(text, None, None, &Query::parse("absent", 15, 0).unwrap()), Ok(None));
        assert_eq!(config.around("[1:02] harbor", None, None, &query), Err(Reason::PageUnported));
    }

    /// A transcript read as plain text would lose the passage and the time that Python serves with it.
    #[test]
    fn a_line_that_starts_with_a_time_counts() {
        assert_eq!(timed_lines("[0:01] a\n[51:20] [Alice]: b\n see [1:00]\n[1:02:03]"), 3);
        assert_eq!(timed_lines("- [1] note\n[x]\n[[1]]\n[1]\n[a:1]"), 0);
    }
}
