//! The findings about both kinds of pairs, and the order and the cut of the queue
//! (`audit._asserted_contradictions`, `audit._proximity_contradictions`).

use std::collections::BTreeSet;

use crate::dataset::rows::repr;
use crate::fold;
use crate::json::{float_repr, J};
use crate::protocol::Reason;
use crate::yaml::Y;

use super::super::corpus::Page;
use super::super::dump::{self, short};
use super::super::finding::Finding;
use super::sweep::{Near, Rules, Span};
use super::{Eligible, CATEGORY};

const NEAR_FIX: &str = "Surfaced for REVIEW only — a proximity measurement, not an asserted contradiction. Read both: if \
    they genuinely conflict, `replace` (supersede) the stale one or `reconcile` them; otherwise leave as-is. Never \
    auto-acted.";
const REST_FIX: &str = "Work the surfaced pairs first; raise EVERMATTER_CONTRADICTION_TOP_N (or set it to 0) to surface \
    the remainder. Ordering/capping is measurement-only — nothing is mutated or auto-acted.";

fn finding(one: &str, other: &str, detail: String, fix: &str, meta: J) -> Finding {
    Finding {
        category: CATEGORY,
        severity: "info",
        path: one.to_owned(),
        detail,
        proposed_fix: Some(fix.to_owned()),
        paths: vec![one.to_owned(), other.to_owned()],
        meta: Some(meta),
        decided_by: Vec::new(),
    }
}

/// The versions of both pages, a line each.
fn versions(eligible: &Eligible, one: &str, other: &str) -> Result<String, Reason> {
    let of = |path: &str| eligible.page(path).map(Page::signal_version).ok_or(Reason::StoreError);
    Ok(format!("{}\n{}", of(one)?, of(other)?))
}

/// The pairs that an author opposed. No cap cuts them.
pub fn asserted(pairs: &BTreeSet<(String, String)>, eligible: &Eligible, fix: &str) -> Result<Vec<Finding>, Reason> {
    let told = |(one, other): &(String, String)| {
        let detail = format!(
            "Authored `contradicts` edge with {} — you asserted these conflict. Is the conflict still live, or has one \
             side become the stale view?",
            repr(&J::str(other))?,
        );
        let meta = J::obj([
            ("signal_version", J::Str(short(&format!("asserted\n{}", versions(eligible, one, other)?)))),
            ("provenance", J::str("asserted")),
            // Python names every opposing relation by this one.
            ("relation_type", J::str("contradicts")),
        ]);
        Ok(finding(one, other, detail, fix, meta))
    };
    pairs.iter().map(told).collect()
}

struct Scored<'a> {
    near: Near<'a>,
    family: bool,
    dormancy: Span,
    priority: Span,
}

/// The pairs in the band: other projects first, then by priority, and a last line about those that the cap leaves out.
pub fn proximity(
    near: Vec<Near>, rules: &Rules, eligible: &Eligible, managed: &str, vault: &str,
) -> Result<Vec<Finding>, Reason> {
    let weight = rules.weight.ok_or(Reason::ArgsUnported)?;
    let mut scored = Vec::with_capacity(near.len());
    for near in near {
        let project = |path: &str| eligible.page(path).map_or(Ok(None), |page| home(&page.front));
        let one = project(near.one)?;
        let family = one.is_some() && one == project(near.other)?;
        let (one, other) = (dormancy(near.one, rules, managed)?, dormancy(near.other, rules, managed)?);
        let dormancy = Span(one.0.max(other.0), one.1.max(other.1));
        // Both sums round as Python's do, so the numbers between them do as well.
        let ends = [near.score.0 + weight * dormancy.0, near.score.0 + weight * dormancy.1,
                    near.score.1 + weight * dormancy.0, near.score.1 + weight * dormancy.1];
        let priority = Span(ends.iter().copied().fold(f64::INFINITY, f64::min), ends.iter().copied().fold(f64::NEG_INFINITY, f64::max));
        scored.push(Scored { near, family, dormancy, priority });
    }
    scored.sort_by(|left, right| {
        let middle = |pair: &Scored| pair.priority.0 + pair.priority.1;
        left.family
            .cmp(&right.family)
            .then_with(|| middle(right).total_cmp(&middle(left)))
            .then_with(|| (left.near.one, left.near.other).cmp(&(right.near.one, right.near.other)))
    });
    let shown = match usize::try_from(rules.top) {
        Ok(top) if top > 0 => top.min(scored.len()),
        _ => scored.len(),
    };
    ordered(&scored, shown)?;
    let mut findings = scored[..shown].iter().map(|pair| told(pair, eligible)).collect::<Result<Vec<_>, Reason>>()?;
    if shown < scored.len() {
        let (rest, all) = (scored.len() - shown, scored.len());
        let hidden: BTreeSet<&str> = scored[shown..].iter().flat_map(|pair| [pair.near.one, pair.near.other]).collect();
        findings.push(Finding {
            category: CATEGORY,
            severity: "info",
            path: vault.to_owned(),
            detail: format!(
                "{rest} more lower-priority/same-family contradiction pair(s) not shown (showing top {shown} of {all}; \
                 raise EVERMATTER_CONTRADICTION_TOP_N or set it to 0 to see all)."
            ),
            proposed_fix: Some(REST_FIX.to_owned()),
            paths: Vec::new(),
            meta: Some(J::obj([
                ("truncated", J::Int(rest as i64)), ("shown", J::Int(shown as i64)), ("total", J::Int(all as i64)),
            ])),
            decided_by: hidden.into_iter().map(str::to_owned).collect(),
        });
    }
    Ok(findings)
}

/// Refuses an order that the bounds of the priorities leave open, among the pairs that are shown and between these and
/// the rest. Two pairs with one and the same number stand by their paths.
fn ordered(scored: &[Scored], shown: usize) -> Result<(), Reason> {
    let mut before: Option<(bool, f64, bool)> = None;
    for (at, pair) in scored.iter().enumerate() {
        let Span(low, high) = pair.priority;
        let sure = low == high;
        let held = before.filter(|(family, ..)| *family == pair.family);
        if let Some((_, least, exact)) = held {
            if high > least || (high == least && !(exact && sure)) {
                return Err(Reason::VectorLane);
            }
        }
        if at < shown {
            before = Some(match held {
                Some((family, least, exact)) if least < low => (family, least, exact),
                Some((family, least, exact)) if least == low => (family, least, exact && sure),
                _ => (pair.family, low, sure),
            });
        }
    }
    Ok(())
}

fn told(pair: &Scored, eligible: &Eligible) -> Result<Finding, Reason> {
    let Near { one, other, score } = pair.near;
    let cosine = shown(score)?;
    let note = if pair.family { " Same-family adjacency (likely architecture-cluster noise) — demoted." } else { "" };
    let detail = format!(
        "Active conclusion overlaps active conclusion {} (cosine {}) — close enough to restate, refine, or contradict. Do \
         they conflict?{note}",
        repr(&J::str(other))?,
        float_repr(cosine),
    );
    let meta = J::obj([
        ("signal_version", J::Str(short(&versions(eligible, one, other)?))),
        ("cosine", J::Float(cosine)),
        ("priority", J::Float(shown(pair.priority)?)),
        ("dormancy", J::Float(shown(pair.dormancy)?)),
        ("same_family", J::Bool(pair.family)),
        ("provenance", J::str("proximity")),
    ]);
    Ok(finding(one, other, detail, NEAR_FIX, meta))
}

/// Python's `round(value, 4)`, when every number of the span gives the same.
fn shown(span: Span) -> Result<f64, Reason> {
    // Both write the exact value to four places, half to even.
    let rounded = |value: f64| format!("{value:.4}").parse::<f64>().map_err(|_| Reason::VectorLane);
    let (low, high) = (rounded(span.0)?, rounded(span.1)?);
    if low.to_bits() == high.to_bits() { Ok(low) } else { Err(Reason::VectorLane) }
}

/// `audit._pair_dormancy` for one page: 1 for a page that no log names, less the more it was used.
///
/// Python takes a power for each use, their sum, its logarithm and the logistic of that. Each step rounds by a few units
/// in the last place, the sum by one more for each use, and the logistic falls no faster than its argument grows. So the
/// result moves by at most so many units of 1. Another step library moves it no further.
fn dormancy(path: &str, rules: &Rules, managed: &str) -> Result<Span, Reason> {
    let Some(events) = &rules.events else { return Ok(Span(1.0, 1.0)) };
    let below = path.strip_suffix(".md").unwrap_or(path);
    let key = fold::lower(below.strip_prefix(managed).unwrap_or(below)).ok_or(Reason::PageUnported)?;
    let Some(uses) = events.get(&key).filter(|uses| !uses.is_empty()) else { return Ok(Span(1.0, 1.0)) };
    let decay = rules.decay.ok_or(Reason::ArgsUnported)?;
    let sum: f64 = uses.iter().map(|(days, weight)| weight * days.powf(-decay)).sum();
    // A sum of weights below zero may cancel, and Python has no logarithm of zero or less.
    if uses.iter().any(|(_, weight)| *weight <= 0.0) || !sum.is_normal() || sum > 1.0e300 {
        return Err(Reason::ArgsUnported);
    }
    let value = 1.0 / (1.0 + sum.ln().exp());
    let error = (uses.len() + 1024) as f64 * f64::EPSILON;
    Ok(Span(value - error, value + error))
}

/// `project_membership.single_project`, folded: the one project that names the page's home.
fn home(front: &Y) -> Result<Option<String>, Reason> {
    for key in ["project", "projects"] {
        let mut names = BTreeSet::new();
        if let Some(value) = front.get(key) {
            read(value, &mut names);
        }
        if let Some(name) = names.first() {
            let home = (names.len() == 1).then(|| fold::casefold(name).ok_or(Reason::PageUnported));
            return home.transpose();
        }
    }
    Ok(None)
}

fn read(value: &Y, names: &mut BTreeSet<String>) {
    let text = match value {
        Y::Str(text) => text.clone(),
        Y::Seq(items) => return items.iter().for_each(|item| read(item, names)),
        Y::Int(number) if *number != 0 => number.to_string(),
        Y::Float(number) if *number != 0.0 => float_repr(*number),
        Y::Time(stamp) => dump::time(stamp),
        Y::Null | Y::Bool(_) | Y::Map(_) | Y::Int(_) | Y::Float(_) => return,
    };
    let name = text.trim_matches(fold::is_space);
    if !name.is_empty() {
        names.insert(name.to_owned());
    }
}
