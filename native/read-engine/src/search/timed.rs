//! Text whose lines start with a time, as a transcript's do: the passage and the moment that a hit shows of it
//! (`transcript_passages.py`, `find_parts._whole_timed_lines`, `find_results.transcript_ts_for_hit`).
//!
//! Positions and lengths count characters, as Python counts them, and times are whole seconds.

use crate::protocol::Reason;
use crate::recall::anaphora;

use super::query::space;

/// Some of a text, and the time of the line that it was found in.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Moment {
    pub start: usize,
    pub end: usize,
    pub time: i64,
}

/// `semantic_segments.TIMED_LINE_RE`: the time that the line starts with, `[1:02]` or `[1:02:03]`.
fn mark(line: &[char]) -> Result<Option<i64>, Reason> {
    let Some(('[', rest)) = line.split_first().map(|(first, rest)| (*first, rest)) else { return Ok(None) };
    let Some(end) = rest.iter().position(|c| *c == ']') else { return Ok(None) };
    let fields: Vec<&[char]> = rest[..end].split(|c| *c == ':').collect();
    let (hours, minutes, seconds) = match fields[..] {
        [minutes, seconds] => (None, minutes, seconds),
        [hours, minutes, seconds] => (Some(hours), minutes, seconds),
        _ => return Ok(None),
    };
    if !(1..=2).contains(&minutes.len()) || seconds.len() != 2 || hours.is_some_and(<[char]>::is_empty) {
        return Ok(None);
    }
    let mut time = 0;
    for field in [hours.unwrap_or_default(), minutes, seconds] {
        if !field.iter().all(|c| c.is_numeric()) {
            return Ok(None);
        }
        // Python also reads the digits of other scripts, and hours of any length.
        let digits: Option<Vec<i64>> = field.iter().map(|c| c.to_digit(10).map(i64::from)).collect();
        let value = digits.filter(|digits| digits.len() <= 9).ok_or(Reason::PageUnported)?;
        time = time * 60 + value.into_iter().fold(0, |value, digit| value * 10 + digit);
    }
    Ok(Some(time))
}

/// `transcript_passages.timed_lines`: where each timed line starts, and its time.
pub fn lines(text: &[char]) -> Result<Vec<(usize, i64)>, Reason> {
    let mut found = Vec::new();
    if text.contains(&'[') {
        for (start, end) in anaphora::lines(text) {
            found.extend(mark(&text[start..end])?.map(|time| (start, time)));
        }
    }
    Ok(found)
}

/// `transcript_passages.turns`: each timed line with the lines that follow it, of a text that holds two or more.
fn turns(text: &[char]) -> Result<Vec<Moment>, Reason> {
    let lines = lines(text)?;
    if lines.len() < 2 {
        return Ok(Vec::new());
    }
    let ends = lines[1..].iter().map(|(start, _)| *start).chain([text.len()]);
    Ok(lines
        .iter()
        .zip(ends)
        .map(|((start, time), end)| {
            let blank = text[*start..end].iter().rev().take_while(|c| space(**c)).count();
            Moment { start: *start, end: end - blank, time: *time }
        })
        .collect())
}

/// `transcript_passages.match`: the turns that hold the query's own words, or the turn that holds the whole chunk.
/// `query` is the query as asked, and `most` and `context` are the most characters that a passage shows and those
/// that it keeps before its match.
pub fn quote(
    text: &[char],
    title: &str,
    chunk: Option<&str>,
    query: &str,
    most: usize,
    context: usize,
) -> Result<Option<Moment>, Reason> {
    let turns = turns(text)?;
    if turns.is_empty() {
        return Ok(None);
    }
    let query = query.trim_matches(space).trim_matches('"');
    let copied = |chunk: &str| -> String {
        let rest = chunk.strip_prefix(title).and_then(|rest| rest.strip_prefix("\n\n"));
        rest.unwrap_or(chunk).to_owned()
    };
    let dense = chunk.and_then(|chunk| locate(text, &copied(chunk), false, true));
    let turn = dense.and_then(|(low, high)| turns.iter().find(|turn| turn.start <= low && high <= turn.end));
    let within = |start: usize, end: usize| {
        locate(&text[start..end], query, true, false).map(|(low, high)| (start + low, start + high))
    };
    let exact = dense
        .zip(turn)
        .and_then(|((low, high), turn)| within(low, high).or_else(|| within(turn.start, turn.end)))
        .or_else(|| locate(text, query, true, true));
    // A chunk of several turns says nothing of which one, so only the words can.
    for (low, high) in [exact, dense.filter(|_| turn.is_some())].into_iter().flatten() {
        let mut held = turns.iter().filter(|turn| turn.start < high && turn.end > low);
        let Some(first) = held.next() else { continue };
        let (mut start, mut end) = (first.start, held.next_back().unwrap_or(first).end);
        if end - start > most {
            let (low, high) = (low.max(start), high.min(end));
            if high - low > most {
                continue;
            }
            start = start.max(high.saturating_sub(most)).max(low.saturating_sub(context).min(end - most));
            end = start + most;
        }
        return Ok(Some(Moment { start, end, time: first.time }));
    }
    Ok(None)
}

/// `transcript_passages._locate`: the first run of `text` with the words of `piece`, whatever white space parts
/// them. None too when it must be the only one and is not.
fn locate(text: &[char], piece: &str, any_case: bool, only: bool) -> Option<(usize, usize)> {
    let alike = |one: char, other: char| match any_case {
        true if one.is_ascii() && other.is_ascii() => one.eq_ignore_ascii_case(&other),
        true => fold(one) == fold(other),
        false => one == other,
    };
    let words: Vec<Vec<char>> =
        piece.split(space).filter(|word| !word.is_empty()).map(|word| word.chars().collect()).collect();
    if words.is_empty() {
        return None;
    }
    let ends = |start: usize| {
        let mut at = start;
        for (word, place) in words.iter().zip(0..) {
            if place > 0 {
                let gap = text[at..].iter().take_while(|c| space(**c)).count();
                if gap == 0 {
                    return None;
                }
                at += gap;
            }
            let run = text.get(at..at + word.len())?;
            if !run.iter().zip(word).all(|(one, other)| alike(*one, *other)) {
                return None;
            }
            at += word.len();
        }
        Some(at)
    };
    let mut found = (0..text.len()).filter_map(|start| ends(start).map(|end| (start, end)));
    let first = found.next()?;
    if only && found.next().is_some() { None } else { Some(first) }
}

/// One character for all those that Python's `re.IGNORECASE` holds alike: the ones with the same capital.
fn fold(c: char) -> char {
    let c = match c {
        '\u{1fd3}' => '\u{390}',
        '\u{1fe3}' => '\u{3b0}',
        '\u{fb05}' => '\u{fb06}',
        c => c,
    };
    let lower = c.to_lowercase().next().unwrap_or(c);
    let mut upper = lower.to_uppercase();
    match (upper.next(), upper.next()) {
        (Some(upper), None) => upper,
        _ => lower,
    }
}

/// `find_parts._whole_timed_lines`: the window `start..end` on whole lines around the timed line that holds
/// `focus`. None when no timed line holds it, or when that line is longer than a passage may be.
pub fn whole(text: &[char], start: usize, end: usize, focus: usize, most: usize) -> Result<Option<Moment>, Reason> {
    let ends = |from: usize, to: usize| text[from..to].iter().rposition(|c| *c == '\n').map(|at| from + at);
    let floor = ends(0, start.min(focus).saturating_sub(most)).map_or(0, |at| at + 1);
    // `focus` can lie behind the end: it counts lowercased text, where one letter can be two.
    let line = text.get(focus..).and_then(|rest| rest.iter().position(|c| *c == '\n'));
    let need = line.map_or(text.len(), |at| focus + at);
    let mut held = lines(&text[floor..need])?;
    held.iter_mut().for_each(|(at, _)| *at += floor);
    held.retain(|(at, _)| *at <= focus);
    let Some((matched, time)) = held.last().copied() else { return Ok(None) };
    let lower = start.max(need.saturating_sub(most));
    let start = held.iter().map(|(at, _)| *at).find(|at| *at >= lower).unwrap_or(matched);
    let upper = end.max(need).min(start + most);
    let stop = if upper == text.len() || text[upper] == '\n' { Some(upper) } else { ends(start, upper) };
    Ok(stop.filter(|stop| *stop >= need).map(|end| Moment { start, end, time }))
}

/// `transcript_ts_for_hit` without a passage: the first time in the chunk, else the last one before the place where
/// the body holds the query's first needle.
pub fn before(chunk: Option<&str>, body: &str, needles: &[String]) -> Result<Option<i64>, Reason> {
    let chars = |text: &str| -> Vec<char> { text.chars().collect() };
    if let Some((_, time)) = chunk.map(|chunk| lines(&chars(chunk))).transpose()?.and_then(|held| held.first().copied()) {
        return Ok(Some(time));
    }
    let Some(needle) = needles.first().filter(|_| body.contains('[')) else { return Ok(None) };
    let lowered = body.to_lowercase();
    let Some(at) = lowered.find(needle.as_str()).map(|at| lowered[..at].chars().count()) else { return Ok(None) };
    Ok(lines(&chars(body))?.into_iter().take_while(|(start, _)| *start <= at).last().map(|(_, time)| time))
}

/// `find_types._format_timestamp`.
pub fn shown(seconds: f64) -> String {
    let total = seconds.round_ties_even() as i64;
    let (hours, minutes, seconds) = (total / 3600, total % 3600 / 60, total % 60);
    if hours > 0 { format!("{hours}:{minutes:02}:{seconds:02}") } else { format!("{minutes}:{seconds:02}") }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn chars(text: &str) -> Vec<char> {
        text.chars().collect()
    }

    /// A word in brackets read as a time, or a time read in another unit, opens another moment of the recording.
    #[test]
    fn a_line_that_starts_with_a_time_counts() {
        let text = "[0:01] a\n[51:20] [Alice]: b\n see [1:00]\n[1:02:03]\r\n[100:00:00] c\n[1:2] d\n[123:00] e\n- [1:00]";
        let times: Vec<i64> = lines(&chars(text)).unwrap().into_iter().map(|(_, time)| time).collect();
        assert_eq!(times, [1, 3080, 3723, 360_000]);
        assert_eq!(lines(&chars("[x]\n[[1]]\n[1]\n[a:10]\n[:10]")).unwrap(), []);
        assert_eq!(lines(&chars("[\u{661}:\u{662}\u{663}] a")), Err(Reason::PageUnported));
        assert_eq!((shown(59.5), shown(62.5), shown(3723.0)), ("1:00".to_owned(), "1:02".to_owned(), "1:02:03".to_owned()));
    }

    /// The words name one turn, whatever chunk ranked; a chunk names one only when it lies in it; and words that
    /// stand in two turns name none, because the reader would open the wrong one.
    #[test]
    fn a_quote_is_the_turn_that_holds_the_words() {
        let text = chars("[0:01] Harbor  tide\nat noon\n[0:09] ferry\n\n[0:20] harbor FERRY tide\n");
        let found = |query: &str, chunk: Option<&str>| {
            quote(&text, "T", chunk, query, 4000, 600).unwrap().map(|held| {
                (text[held.start..held.end].iter().collect::<String>(), held.time)
            })
        };
        let first = Some(("[0:01] Harbor  tide\nat noon".to_owned(), 1));
        assert_eq!(found("\"harbor TIDE at\"", None), first);
        assert_eq!(found("buoy", Some("T\n\nHarbor tide at noon")), first);
        assert_eq!(found("ferry", None), None);
        assert_eq!(found("ferry", Some("T\n\nharbor FERRY tide")).map(|(_, time)| time), Some(20));
        assert_eq!(found("buoy", Some("noon\n[0:09] ferry")), None);
        assert_eq!(found("", None), None);
    }

    /// A long turn is cut around its words, which must stay inside.
    #[test]
    fn a_long_turn_keeps_its_words() {
        let text = chars(&format!("[0:01] {}harbor {}\n[0:09] x", "a ".repeat(50), "b ".repeat(50)));
        let held = quote(&text, "", None, "harbor", 40, 10).unwrap().unwrap();
        let shown: String = text[held.start..held.end].iter().collect();
        assert_eq!((held.end - held.start, held.time, shown.find("harbor")), (40, 1, Some(10)));
    }

    /// A window that opens inside a line shows words without their time.
    #[test]
    fn a_window_moves_onto_whole_lines() {
        let text = chars("[0:01] one\n[0:02] two harbor\n[0:03] three\nmore\n[0:04] four");
        let held = whole(&text, 5, 40, 22, 4000).unwrap().unwrap();
        assert_eq!(text[held.start..held.end].iter().collect::<String>(), "[0:02] two harbor");
        assert_eq!(held.time, 2);
        let held = whole(&text, 13, 50, 30, 4000).unwrap().unwrap();
        assert_eq!((text[held.start..held.end].iter().collect::<String>().as_str(), held.time), ("[0:03] three\nmore", 3));
        assert_eq!(whole(&chars("plain\n[0:01] x"), 0, 5, 2, 4000).unwrap(), None);
        assert_eq!(whole(&text, 0, 60, 22, 5).unwrap(), None);
        // A match counted in lowercased text can lie behind the end, where a slice would end the engine.
        let held = whole(&text, 30, text.len(), text.len() + 3, 4000).unwrap().unwrap();
        assert_eq!((text[held.start..held.end].iter().collect::<String>().as_str(), held.time), ("[0:04] four", 4));
    }

    /// A hit names the moment before its words, not the next one.
    #[test]
    fn a_match_falls_into_the_line_before_it() {
        let body = "intro\n[0:01] one\n[0:05] two\nharbor\n[0:09] three";
        assert_eq!(before(None, body, &["harbor".to_owned()]).unwrap(), Some(5));
        assert_eq!(before(Some("T\n\n[0:07] x\n[0:08] y"), body, &["harbor".to_owned()]).unwrap(), Some(7));
        assert_eq!(before(None, body, &["intro".to_owned()]).unwrap(), None);
        assert_eq!(before(None, body, &["buoy".to_owned()]).unwrap(), None);
    }
}
