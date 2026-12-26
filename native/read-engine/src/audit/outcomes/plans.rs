//! `audit._check_unreflected_outcomes`: open plan items that recorded events already joined, by a binding that the
//! manifest of the events declares.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::records::Collection;
use crate::yaml::Y;

use super::super::finding::{Finding, Outcome};
use super::{quoted, referenced, row_ref, signal, text, word, Listed, Row, Shelf, State, PLANNING, RECORDS};

pub const CATEGORY: &str = "unreflected_outcomes";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The fields of a plan that say what an item is, whether it lives, and how it stands.
    title: String,
    lifecycle: String,
    status: String,
    /// The lifecycle of an item that is on, which one that says nothing has.
    live: String,
    /// The registered statuses that settle an item.
    settled: Vec<String>,
    /// How a finding calls the status of an item that has none.
    unsaid: String,
    /// The call that moves an item, as this surface spells it.
    triage: String,
}

/// One authored binding: the record's field and the plan's field of each pair, in the manifest's order.
struct Binding<'a> {
    records: &'a Listed,
    plan: &'a Listed,
    join: Vec<(String, String)>,
}

/// `audit._join_token` of each named value. None when one of them is missing.
fn key<'n>(names: impl Iterator<Item = &'n String>, values: &J) -> Result<Option<Vec<String>>, Reason> {
    let mut tokens = Vec::new();
    for name in names {
        let token = match values.get(name) {
            None | Some(J::Null | J::Bool(_)) => String::new(),
            Some(value) => py_strip(&text(value)?).to_owned(),
        };
        if token.is_empty() {
            return Ok(None);
        }
        tokens.push(token);
    }
    Ok(Some(tokens))
}

/// The pairs of a plan link. None for a link that joins nothing.
fn join(link: &Y) -> Result<Option<Vec<(String, String)>>, Reason> {
    match link.get("join") {
        None | Some(Y::Null) => Ok(None),
        Some(Y::Map(pairs)) if !pairs.is_empty() => {
            let pair = |(record, plan): &(String, Y)| match plan {
                Y::Str(plan) => Ok((record.clone(), plan.clone())),
                _ => Err(Reason::CollectionShape),
            };
            pairs.iter().map(pair).collect::<Result<_, _>>().map(Some)
        }
        Some(_) => Err(Reason::CollectionShape),
    }
}

/// `audit._resolve_planning_target`.
fn target<'a>(shelf: &'a Shelf, reference: &str) -> Result<Option<&'a Listed>, Reason> {
    let raw = py_strip(reference);
    Ok(match referenced(raw)? {
        // The id of a collection is the id of its manifest, so no other page's id names a plan.
        Some(id) => shelf.of(PLANNING).find(|plan| Some(plan.id.as_str()) == id),
        None => {
            let path = raw.replace('\\', "/");
            shelf.of(PLANNING).find(|plan| plan.path == path.trim_start_matches('/'))
        }
    })
}

/// `audit._outcome_bindings`: the bindings, and what is said of each that names no plan or no field of it.
fn bindings<'a>(shelf: &'a Shelf) -> Result<(Vec<Binding<'a>>, Vec<J>), Reason> {
    let (mut found, mut unevaluated) = (Vec::new(), Vec::new());
    for records in shelf.of(RECORDS) {
        shelf.corpus.live()?;
        let links = match shelf.declared(records, "links")? {
            None => continue,
            Some(links @ Y::Map(_)) => links,
            Some(_) => return Err(Reason::CollectionShape),
        };
        let plans = match links.get("plans") {
            None | Some(Y::Null) => continue,
            Some(Y::Seq(plans)) => plans,
            Some(_) => return Err(Reason::CollectionShape),
        };
        for link in plans {
            let Some(join) = join(link)? else { continue };
            let Some(Y::Str(reference)) = link.get("reference") else { return Err(Reason::CollectionShape) };
            shelf.rests_on(&records.path);
            let said = |reason: &'static str| {
                vec![
                    ("collection", J::str(records.path.as_str())),
                    ("reference", J::str(reference.as_str())),
                    ("reason", J::str(reason)),
                ]
            };
            let Some(plan) = target(shelf, reference)? else {
                unevaluated.push(J::obj(said("unresolved_planning_reference")));
                continue;
            };
            let declared = shelf.collection(plan, PLANNING)?;
            let undeclared: BTreeSet<&String> =
                join.iter().map(|(_, field)| field).filter(|field| declared.field(field).is_none()).collect();
            if !undeclared.is_empty() {
                let mut row = said("undeclared_plan_field");
                row.push(("fields", J::Arr(undeclared.into_iter().map(J::str).collect())));
                unevaluated.push(J::obj(row));
                continue;
            }
            found.push(Binding { records, plan, join });
        }
    }
    Ok((found, unevaluated))
}

pub fn check(shelf: &Shelf, state: &State) -> Result<Outcome, Reason> {
    let rules = &state.plans;
    let (bindings, unevaluated) = bindings(shelf)?;
    let mut findings: Vec<(String, Finding)> = Vec::new();
    for binding in &bindings {
        let records = shelf.collection(binding.records, RECORDS)?;
        let mut events: HashMap<Vec<String>, Vec<(String, String)>> = HashMap::new();
        shelf.rows(&records, RECORDS, |row| {
            if let Some(key) = key(binding.join.iter().map(|(record, _)| record), &row.values)? {
                events.entry(key).or_default().push((row.path, row.key));
            }
            Ok(())
        })?;
        let title = shelf.title(binding.records)?;
        let plan = shelf.collection(binding.plan, PLANNING)?;
        shelf.rows(&plan, PLANNING, |item| {
            if !rules.open(&item.values)? {
                return Ok(());
            }
            let Some(key) = key(binding.join.iter().map(|(_, plan)| plan), &item.values)? else { return Ok(()) };
            if let Some(events) = events.get(&key) {
                let finding = rules.finding(state, binding, (&records, &title), &plan, &item, events)?;
                findings.push((plan_item(&finding), finding));
            }
            Ok(())
        })?;
    }
    findings.sort_by(|(left, one), (right, other)| (&one.path, left).cmp(&(&other.path, right)));
    let mut outcome = Outcome::from(findings.into_iter().map(|(_, finding)| finding).collect::<Vec<_>>());
    if !unevaluated.is_empty() {
        outcome.metadata.push((CATEGORY, J::obj([("unevaluated", J::Arr(unevaluated))])));
        outcome.coverage.push((CATEGORY, J::str("unknown")));
    }
    Ok(outcome)
}

fn plan_item(finding: &Finding) -> String {
    match finding.told("plan_item") {
        Some(J::Str(item)) => item.clone(),
        _ => String::new(),
    }
}

impl Rules {
    /// `audit._open_plan_item`: the vault still intends the item. A status that nothing registers has not settled.
    fn open(&self, values: &J) -> Result<bool, Reason> {
        let lifecycle = word(values.get(&self.lifecycle), &self.live)?;
        let status = word(values.get(&self.status), "")?;
        Ok(lifecycle == self.live && !self.settled.contains(&status))
    }

    /// `audit.unreflected_component` of `outcome_component`.
    fn finding(
        &self, state: &State, binding: &Binding, (records, records_title): (&Collection, &str), plan: &Collection,
        item: &Row, events: &[(String, String)],
    ) -> Result<Finding, Reason> {
        let told = |name: &str, fallback: &str| match item.values.get(name) {
            Some(value) if super::super::holds(value) => text(value),
            _ => Ok(fallback.to_owned()),
        };
        let title = told(&self.title, &item.key)?;
        let status = told(&self.status, &self.unsaid)?;
        let keys: BTreeSet<&str> = events.iter().map(|(_, key)| key.as_str()).collect();
        let paths: BTreeSet<&str> = events.iter().map(|(path, _)| path.as_str()).collect();
        let pairs: BTreeMap<&str, &str> =
            binding.join.iter().map(|(record, plan)| (record.as_str(), plan.as_str())).collect();
        let pairs: Vec<String> = pairs.iter().map(|(record, plan)| format!("{record}={plan}")).collect();
        let detail = format!(
            "{} recorded event(s) in {} join to the open item {} (status {status}) on {}, and the item has not been moved.",
            events.len(), quoted(records_title)?, quoted(&title)?, pairs.join(", "),
        );
        let proposed_fix = format!(
            "Surfaced for REVIEW only -- nothing is judged, written, or transitioned. Read the joined events and, if they \
             settle the item, move it yourself with {}; remove the manifest binding if these events are not about this \
             work.",
            self.triage,
        );
        let joined = keys.iter().take(state.listed).map(|key| row_ref(RECORDS, &records.id, key));
        let signal = signal(&J::Arr(vec![
            J::str(item.key.as_str()), J::Arr(keys.iter().copied().map(J::str).collect()),
        ]));
        let meta = J::obj([
            ("signal_version", J::Str(signal)),
            ("review_partition", J::str(item.key.as_str())),
            ("due_since", J::str(state.undated.as_str())),
            ("plan_item", row_ref(PLANNING, &plan.id, &item.key)?),
            ("plan_title", J::Str(title)),
            ("plan_collection", J::str(plan.path.as_str())),
            ("records_collection", J::str(records.path.as_str())),
            ("joined_records", J::Arr(joined.collect::<Result<_, _>>()?)),
            ("joined_total", J::Int(keys.len() as i64)),
            ("binding", J::obj(binding.join.iter().map(|(record, plan)| (record.as_str(), J::str(plan.as_str()))))),
        ]);
        Ok(Finding {
            category: CATEGORY,
            severity: "info",
            path: item.path.clone(),
            detail,
            proposed_fix: Some(proposed_fix),
            paths: paths.iter().take(state.listed).map(|path| (*path).to_owned()).collect(),
            meta: Some(meta),
            decided_by: paths.iter().skip(state.listed).map(|path| (*path).to_owned()).collect(),
        })
    }
}
