//! `audit._check_note_cohesion`: a compiled page that has reached a size step is asked whether it answers one question.

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;

use super::super::corpus::{Corpus, Page};
use super::super::dates::{days, truthy};
use super::super::finding::Finding;

pub const CATEGORY: &str = "note_cohesion";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The first step in units, and by what each next one grows.
    base: u64,
    factor: f64,
    question: String,
}

pub fn check(corpus: &Corpus, rules: &super::Rules, own: &Rules, today: &str) -> Result<Vec<Finding>, Reason> {
    let mut found = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        if !rules.asks(corpus, page)? {
            continue;
        }
        let units = rules.units(corpus, page)?.len() as u64;
        if let Some(reached) = own.step(units)? {
            found.push(finding(page, own, units, reached, today)?);
        }
    }
    Ok(found)
}

impl Rules {
    /// `note_cohesion.step_for`: the last step that the count reached and the one after it.
    fn step(&self, units: u64) -> Result<Option<(u64, u64)>, Reason> {
        let mut step = self.base;
        if units < step {
            return Ok(None);
        }
        loop {
            let next = (step as f64 * self.factor).ceil() as u64;
            if units < next {
                return Ok(Some((step, next)));
            }
            // Steps that do not grow would never end.
            if next <= step {
                return Err(Reason::BadFrame);
            }
            step = next;
        }
    }
}

fn finding(page: &Page, own: &Rules, units: u64, (step, next): (u64, u64), today: &str) -> Result<Finding, Reason> {
    let authored = [page.front.get("updated"), page.front.get("created")].into_iter().flatten().find(|date| truthy(date));
    // A page without a date is due on the day of the call.
    let due = days::day_of(authored)?.map_or_else(|| today.to_owned(), |day| day.iso());
    let count = |number: u64| J::Int(number as i64);
    Ok(Finding {
        category: CATEGORY,
        severity: "info",
        path: page.path.clone(),
        detail: format!(
            "This page holds {units} semantic units and has reached the size step of {step} (next step {next}). {}",
            own.question
        ),
        meta: Some(J::obj([
            ("signal_version", J::Str(step.to_string())),
            ("review_partition", J::str(CATEGORY)),
            ("units", count(units)),
            ("step_units", count(step)),
            ("next_step_units", count(next)),
            ("due_since", J::Str(due)),
        ])),
        ..Finding::default()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a step that is rounded down, one that is reached a unit late, and a loop without an end.
    #[test]
    fn a_step_is_the_last_one_rounded_up() {
        let rules = |factor| Rules { base: 9, factor, question: String::new() };
        let own = rules(1.5);
        for (units, expected) in [
            (0, None), (8, None), (9, Some((9, 14))), (13, Some((9, 14))), (14, Some((14, 21))), (20, Some((14, 21))),
            (21, Some((21, 32))), (31, Some((21, 32))), (32, Some((32, 48))), (100, Some((72, 108))),
        ] {
            assert_eq!(own.step(units), Ok(expected), "{units}");
        }
        assert_eq!(rules(1.0).step(9), Err(Reason::BadFrame));
    }
}
