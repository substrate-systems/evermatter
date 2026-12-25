//! Units in the order in which they fit a turn, within the bound of their block (`positions.ranked`, `positions.fill`).

use std::cmp::Reverse;
use std::collections::{BTreeMap, HashSet};

use crate::protocol::Reason;
use crate::recall::map::length;
use crate::recall::turn::Language;

use super::session::Line;

/// A unit in force, its place among those that its block admitted, and the date of its review when that has passed.
pub struct Asked<'l> {
    pub line: &'l Line,
    pub place: usize,
    pub review_due: Option<String>,
}

/// What `fill` serves: lines, then the references that share their bound, then a count.
pub struct Filled<'l, T> {
    pub lines: Vec<T>,
    pub references: Vec<&'l Line>,
    pub omitted: i64,
}

/// `ranked`: the units that share the most words with the turn first, then those whose own text shares the most, then
/// the newest, then the later on its page.
pub fn ranked(
    units: &mut [Asked],
    said: &HashSet<String>,
    page_dates: &BTreeMap<String, String>,
    with_title: bool,
    language: &Language,
) -> Result<(), Reason> {
    let mut keys = Vec::with_capacity(units.len());
    for unit in units.iter() {
        let line = unit.line;
        let own = language.content_stems(&line.text)?.intersection(said).count();
        let shared = match with_title {
            true => language.content_stems(&format!("{}\n{}", line.title, line.text))?.intersection(said).count(),
            false => own,
        };
        let day = if line.date.is_empty() { page_dates.get(&line.path).map_or("", String::as_str) } else { &line.date };
        keys.push((unit.place, (Reverse(shared), Reverse(own), descending(day), Reverse(unit.place))));
    }
    let key = |place: usize| keys.iter().find(|(own, _)| *own == place).map(|(_, key)| key);
    units.sort_by(|one, other| key(one.place).cmp(&key(other.place)));
    Ok(())
}

/// `_descending`: the newest day first, and no day last.
fn descending(day: &str) -> Vec<i64> {
    let day: String = day.chars().take(10).collect();
    let parts: Vec<i64> =
        day.split('-').filter(|part| part.bytes().all(|b| b.is_ascii_digit())).filter_map(|part| part.parse().ok()).collect();
    if parts.len() == 3 { parts.into_iter().map(|part| -part).collect() } else { vec![1] }
}

/// `fill`, for a caller that may read each page whole. `choices` gives what may stand for a unit, the best first, each
/// with the text that the bound counts. `overflow` writes the line of the references.
pub fn fill<'l, T>(
    units: &[Asked<'l>],
    limit: i64,
    choices: impl Fn(&Asked<'l>) -> Result<Vec<(T, String)>, Reason>,
    overflow: impl Fn(&[&str]) -> String,
) -> Result<Filled<'l, T>, Reason> {
    let mut filled = Filled { lines: Vec::new(), references: Vec::new(), omitted: 0 };
    let mut used = 0;
    let mut leftover = Vec::new();
    for unit in units {
        // Each line ends in a line break of its own.
        match choices(unit)?.into_iter().find(|(_, text)| used + length(text) < limit) {
            Some((line, text)) => {
                used += length(&text) + 1;
                filled.lines.push(line);
            }
            None => leftover.push(unit.line),
        }
    }
    for line in leftover {
        filled.references.push(line);
        let named: Vec<&str> = filled.references.iter().map(|line| line.reference.as_str()).collect();
        if used + length(&overflow(&named)) >= limit {
            filled.references.pop();
            filled.omitted += 1;
        }
    }
    Ok(filled)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches an undated rule that hides the dated ones, and an older one that comes first.
    #[test]
    fn the_newest_day_comes_first_and_none_last() {
        let mut days = ["2025-01-02", "", "2026-01-02", "0000-00-00", "2026-01-10"];
        days.sort_by_key(|day| descending(day));
        assert_eq!(days, ["2026-01-10", "2026-01-02", "2025-01-02", "0000-00-00", ""]);
    }
}
