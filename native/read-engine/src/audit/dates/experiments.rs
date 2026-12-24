//! `audit._check_unfinished_experiments`: trials whose stated window closed and that record no result.

use std::cmp::Reverse;
use std::collections::HashMap;

use serde::Deserialize;

use crate::calendar::Day;
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::yaml::Y;

use super::super::corpus::Corpus;
use super::super::finding::Finding;
use super::{days, info, signal_version, since, standing, truthy, typed, State};

pub const CATEGORY: &str = "unfinished_experiments";

const FIX: &str = "Surfaced for REVIEW only — nothing is auto-concluded, archived, or inferred. Write the result up \
                   (`status: concluded` plus a categorical `outcome:`), extend `duration:` if it is genuinely still \
                   running, or archive it.";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The keys of the page types of a trial.
    types: Vec<String>,
    /// The days of each unit of a duration, by its name in the singular (`audit._DURATION_UNIT_DAYS`).
    units: HashMap<String, i64>,
}

pub fn check(corpus: &Corpus, state: &State, today: Day) -> Result<Vec<Finding>, Reason> {
    let rules = &state.experiments;
    let managed = &corpus.reader.state.vault.managed_prefix;
    let mut found = Vec::new();
    for page in corpus.pages()? {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        if !rules.trial(page.front.get("type"))? || !standing(page, state, managed)? {
            continue;
        }
        let Some(started) = days::day_of(page.front.get("started"))? else { continue };
        let Some(duration) = rules.days(page.front.get("duration"))? else { continue };
        let elapsed = since(started, today);
        if elapsed <= duration || recorded(page.front.get("outcome")) {
            continue;
        }
        let (started, overdue) = (started.iso(), elapsed - duration);
        let detail = format!(
            "Experiment window closed with no result recorded — started {started}, declared {duration}d, {elapsed}d \
             elapsed ({overdue}d past the window) and no `outcome:`."
        );
        let status = match page.front.get("status") {
            Some(Y::Str(status)) if !status.is_empty() => J::str(status),
            _ => J::Null,
        };
        let meta = J::obj([
            ("signal_version", J::Str(signal_version(page)?)),
            ("started", J::Str(started)),
            ("duration_days", J::Int(duration)),
            ("elapsed_days", J::Int(elapsed)),
            ("overdue_days", J::Int(overdue)),
            ("status", status),
        ]);
        found.push((elapsed, info(CATEGORY, page, detail, FIX, meta)));
    }
    found.sort_by(|(left, a), (right, b)| (Reverse(left), &a.path).cmp(&(Reverse(right), &b.path)));
    Ok(found.into_iter().map(|(_, finding)| finding).collect())
}

/// `str(outcome or "").strip()`: any true value but a blank text writes something.
fn recorded(outcome: Option<&Y>) -> bool {
    match outcome {
        Some(Y::Str(text)) => !py_strip(text).is_empty(),
        value => value.is_some_and(truthy),
    }
}

impl Rules {
    /// Whether the page's type is one of a trial.
    fn trial(&self, kind: Option<&Y>) -> Result<bool, Reason> {
        typed(kind, &self.types)
    }

    /// `audit._experiment_duration_days`: None for a value that states no window.
    fn days(&self, value: Option<&Y>) -> Result<Option<i64>, Reason> {
        let number = |value: f64| {
            // Python fails on what is no number.
            if !value.is_finite() {
                return Err(Reason::PageUnported);
            }
            // The cast ends at the last number of this port, a window that no trial has passed.
            Ok(Some(value.trunc() as i64).filter(|days| *days >= 0))
        };
        let text = match value {
            Some(Y::Int(days)) => return Ok(Some(*days).filter(|days| *days >= 0)),
            Some(Y::Float(days)) => return number(*days),
            Some(Y::Str(text)) => py_strip(text).trim_matches('"').trim_matches('\''),
            // The text of a day, a list or a mapping is no count.
            _ => return Ok(None),
        };
        let Some(first) = text.chars().next() else { return Ok(None) };
        if !first.is_ascii_digit() {
            // Python reads the digits of other scripts too.
            return if first.is_numeric() || !fold::settled(first) { Err(Reason::PageUnported) } else { Ok(None) };
        }
        if !text.is_ascii() {
            return Err(Reason::PageUnported);
        }
        if text.bytes().all(|byte| byte.is_ascii_digit()) {
            // A number too long for this port is a window that no trial has passed, up to the length that Python reads.
            return if text.len() <= 4300 { Ok(Some(text.parse().unwrap_or(i64::MAX))) } else { Err(Reason::PageUnported) };
        }
        let end = text.find(|c: char| !c.is_ascii_digit() && c != '.').unwrap_or(text.len());
        let (count, unit) = text.split_at(end);
        let (whole, part) = count.split_once('.').unwrap_or((count, "0"));
        if whole.is_empty() || part.is_empty() || part.contains('.') {
            return Ok(None);
        }
        let unit = unit.trim_start_matches(fold::is_space).to_ascii_lowercase();
        let Some(length) = self.units.get(&unit).or_else(|| self.units.get(unit.strip_suffix('s')?)) else {
            return Ok(None);
        };
        let count: f64 = count.parse().map_err(|_| Reason::PageUnported)?;
        // `round` goes to the even neighbour.
        number((count * *length as f64).round_ties_even())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The expected windows are Python's. One that is read too long hides a trial that is over.
    #[test]
    fn a_duration_is_read_as_python_reads_it() {
        let units = [("moon", 30), ("tide", 1), ("season", 90)].map(|(name, days)| (name.to_owned(), days));
        let rules = Rules { types: Vec::new(), units: units.into() };
        let days = |value: Y| rules.days(Some(&value));
        let text = |text: &str| days(Y::Str(text.to_owned()));
        assert_eq!([days(Y::Bool(true)), days(Y::Null), days(Y::Int(-1)), days(Y::Float(-1.5))], [Ok(None); 4]);
        assert_eq!([days(Y::Int(0)), days(Y::Float(-0.5)), days(Y::Float(2.9))], [Ok(Some(0)), Ok(Some(0)), Ok(Some(2))]);
        for (written, expected) in [
            ("30", Some(30)), (" \"30\" ", Some(30)), ("'30'", Some(30)), ("2 moons", Some(60)), ("1.5MOON", Some(45)),
            ("0.5 tides", Some(0)), ("1.5 tides", Some(2)), ("2.5\u{1f}tide", Some(2)), ("0.05 moon", Some(2)),
            ("-3", None), ("3.5", None), (".5 tides", None), ("2 tidess", None), ("about 2 tides", None), ("ongoing", None),
            ("1.2.3 tides", None), ("", None), ("''", None), ("1. tide", None), ("4 weeks", None), ("+3", None),
        ] {
            assert_eq!(text(written), Ok(expected), "{written:?}");
        }
        assert_eq!([text(&"9".repeat(30)), text(&format!("{} tides", "9".repeat(30)))], [Ok(Some(i64::MAX)); 2]);
        for doubtful in ["\u{663}", "3\u{a0}tides", "2 tide\u{17f}"] {
            assert_eq!(text(doubtful), Err(Reason::PageUnported), "{doubtful:?}");
        }
        assert_eq!(days(Y::Float(f64::INFINITY)), Err(Reason::PageUnported));
    }
}
