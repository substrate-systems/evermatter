//! `audit._check_prediction_window` and `audit._check_question_aging`: units whose date has passed or whose page is old,
//! and that record no verdict and no relation that bears on them.

use std::cmp::Reverse;

use regex::Regex;
use serde::Deserialize;

use crate::calendar::Day;
use crate::fold;
use crate::json::J;
use crate::links::quoted;
use crate::protocol::Reason;
use crate::recall::spell;
use crate::read::py_strip;
use crate::units::{self, Form, Shown, Units, Vocabulary};
use crate::yaml::Y;

use super::super::corpus::{Corpus, Page};
use super::super::finding::Finding;
use super::{days, info, since, standing, stored, truthy, State};

pub const PREDICTIONS: &str = "prediction_window";
pub const QUESTIONS: &str = "question_aging";

const PREDICTION_FIX: &str = "Surfaced for REVIEW only — nothing is judged, written, or expired. Record a categorical \
                              `verdict:` on the unit, attach the evidence that settles it with a \
                              `supports`/`contradicts`/`resolves`/`evidenced_by` relation, or move `check_by` out if \
                              the question is still genuinely open.";
const QUESTION_FIX: &str = "Surfaced for REVIEW only, and on a threshold this system chose rather than one you declared. \
                            Answer it by recording a categorical `verdict:` on the unit or attaching what settles it \
                            with a `supports`/`contradicts`/`resolves`/`evidenced_by` relation, or leave it open — an \
                            open question is a legitimate long-lived state.";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    units: Vocabulary,
    /// Python's patterns for the pages worth a look: `audit._CHECK_BY_PREFILTER` and `audit._question_prefilter`.
    dated: String,
    asking: String,
    /// The kinds of unit and the categories that make one a question.
    kinds: Vec<String>,
    categories: Vec<String>,
    /// Every spelling of a relation that bears on the unit that names it.
    bears_on: Vec<String>,
    aging_days: i64,
}

/// The findings of one of the two categories.
pub fn check(
    corpus: &Corpus, state: &State, rules: &Rules, today: Day, category: &'static str,
) -> Result<Vec<Finding>, Reason> {
    let managed = &corpus.reader.state.vault.managed_prefix;
    let named = pattern(if category == PREDICTIONS { &rules.dated } else { &rules.asking })?;
    let mut found = Vec::new();
    for page in corpus.pages()? {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        if !named.is_match(&fold::caseless(&page.body)) || !standing(page, state, managed)? {
            continue;
        }
        // A question is as old as its page, and one on a page without a date has no age.
        let mut authored = None;
        if category == QUESTIONS {
            let written = [page.front.get("created"), page.front.get("updated")].into_iter().flatten().find(|date| truthy(date));
            match days::day_of(written)? {
                Some(day) if since(day, today) >= rules.aging_days => authored = Some(day),
                _ => continue,
            }
        }
        // Python reads the units of a page that only the disk has from its text.
        let sha256 = &stored(corpus, &page.path)?.ok_or(Reason::DerivationBehind)?;
        let parent = units::vault_ref(&page.path);
        let source = units::Source { path: &page.path, sha256, revision: page.revision, body: &page.body, parent };
        let read = Units::read(corpus.reader, &rules.units, source)?;
        for shown in read.units.iter().filter(|shown| shown.unit.form == Form::Rich) {
            let day = match authored {
                Some(authored) if rules.asks(shown) => authored,
                Some(_) => continue,
                None => match shown.governed("check_by", &rules.units)? {
                    Some(due) => match days::day_of(Some(&Y::Str(due)))? {
                        Some(due) if due <= today => due,
                        _ => continue,
                    },
                    None => continue,
                },
            };
            if shown.governed("verdict", &rules.units)?.is_some_and(|verdict| !verdict.is_empty()) || rules.answered(shown)? {
                continue;
            }
            let count = since(day, today);
            let finding = match authored {
                Some(_) => question(page, shown, &read, day, count, rules.aging_days)?,
                None => prediction(page, shown, &read, day, count)?,
            };
            found.push((count, shown.unit.fingerprint.clone(), finding));
        }
    }
    found.sort_by(|(left, one, a), (right, other, b)| {
        (Reverse(left), &a.path, one).cmp(&(Reverse(right), &b.path, other))
    });
    Ok(found.into_iter().map(|(_, _, finding)| finding).collect())
}

/// Python's pattern, whose `\s` takes four separators more than that of `regex`.
fn pattern(python: &str) -> Result<Regex, Reason> {
    // The supported Pythons may not agree on the case of a letter that a later Unicode added.
    if !python.chars().all(fold::settled) {
        return Err(Reason::RegistrySkew);
    }
    Regex::new(&format!("(?i){}", python.replace(r"\s", r"\s\x1c-\x1f"))).map_err(|_| Reason::RegistrySkew)
}

impl Rules {
    /// `unit_has(unit, "question")`: the kind or any category makes it one.
    fn asks(&self, shown: &Shown) -> bool {
        self.kinds.contains(&shown.unit.kind) || shown.categories.iter().any(|category| self.categories.contains(category))
    }

    /// `audit._bears_on_unit`, with each name as `relation_registry.normalize_relation` makes it.
    fn answered(&self, shown: &Shown) -> Result<bool, Reason> {
        for relation in &shown.unit.relations {
            let name = fold::lower(py_strip(&relation.kind)).ok_or(Reason::PageUnported)?;
            let mut label = String::new();
            let mut gap = false;
            for c in name.trim_end_matches(':').chars() {
                let joins = c == '-' || fold::is_space(c);
                match (joins, gap) {
                    (true, false) => label.push('_'),
                    (true, true) => {}
                    (false, _) => label.push(c),
                }
                gap = joins;
            }
            if self.bears_on.contains(&label) {
                return Ok(true);
            }
        }
        Ok(false)
    }
}

/// `{label!r}`, of the unit's heading.
fn label(shown: &Shown) -> Result<String, Reason> {
    let unit = &shown.unit;
    let title = unit.heading.as_ref().map(|(title, _)| title).filter(|title| !title.is_empty());
    let mut spelled = String::new();
    // Python spells a letter that its version does not know as a code.
    spell(&J::str(title.or(unit.anchor.as_ref()).unwrap_or(&unit.kind)), &mut spelled).map_err(|_| Reason::PageUnported)?;
    Ok(spelled)
}

/// What both checks tell of a unit. Its fingerprint tells it from the page's other units, also once a reader dismisses it.
fn identity(shown: &Shown, read: &Units, page: &Page) -> Vec<(&'static str, J)> {
    let unit = &shown.unit;
    let parent = units::vault_ref(&page.path);
    let reference = match &unit.anchor {
        None => Some(format!("{parent}#unit-{}", unit.fingerprint)),
        // A name that two units have leads to neither.
        Some(name) => {
            let sharing = read.units.iter().filter(|other| other.unit.anchor.as_ref() == Some(name)).count();
            (sharing == 1).then(|| format!("{parent}#{}", quoted(name)))
        }
    };
    vec![
        ("signal_version", J::str(&unit.fingerprint)),
        ("review_partition", J::str(&unit.fingerprint)),
        ("unit_ref", reference.map_or(J::Null, J::Str)),
        ("anchor", unit.anchor.as_ref().map_or(J::Null, J::str)),
        ("kind", J::str(&unit.kind)),
    ]
}

fn prediction(page: &Page, shown: &Shown, read: &Units, due: Day, overdue: i64) -> Result<Finding, Reason> {
    let (due, label) = (due.iso(), label(shown)?);
    let detail = format!(
        "Check window closed on {due} ({overdue}d ago) for {label} with no verdict and no resolving relation recorded \
         on the unit."
    );
    let mut meta = identity(shown, read, page);
    meta.extend([("check_by", J::Str(due)), ("overdue_days", J::Int(overdue))]);
    Ok(info(PREDICTIONS, page, detail, PREDICTION_FIX, J::obj(meta)))
}

fn question(page: &Page, shown: &Shown, read: &Units, authored: Day, age: i64, aging: i64) -> Result<Finding, Reason> {
    let since = Day::from_ordinal(authored.ordinal() + aging).ok_or(Reason::PageUnported)?;
    let (authored, label) = (authored.iso(), label(shown)?);
    let detail = format!(
        "Open question {label} has stood unanswered for {age}d (page authored {authored}) with no verdict and no \
         answering relation on the unit. A review candidate, never a defect — nothing here is overdue by anyone's \
         declaration."
    );
    let mut meta = identity(shown, read, page);
    meta.extend([
        ("authored", J::Str(authored)),
        ("age_days", J::Int(age)),
        ("threshold_days", J::Int(aging)),
        ("due_since", J::Str(since.iso())),
    ]);
    Ok(info(QUESTIONS, page, detail, QUESTION_FIX, J::obj(meta)))
}
