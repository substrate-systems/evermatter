//! The conclusions that are old, seldom found and seldom linked (`audit._check_stale_review`).

use std::cmp::Ordering;
use std::collections::{BTreeSet, HashMap, HashSet};

use regex::Regex;
use serde::Deserialize;
use serde_json::Value;

use crate::calendar::Day;
use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Reply, Request};
use crate::store::Window;

use super::backlog::{day_of, first_set, text, Corpus, Page, PageRules};
use super::decisions;
use super::page::Loader;
use super::queue::{self, Checked, Finding};
use super::request::Args;

/// `audit.WIKILINK_PATTERN`.
pub(crate) const LINK: &str = r"\[\[([^\]\|\n]+?)(?:\|[^\]\n]*)?\]\]";
const OPENER: &str = "[[";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    category: String,
    severity: String,
    /// The types that the check looks at, and the lifecycle classes that still stand for a conclusion.
    types: HashSet<String>,
    classes: HashSet<String>,
    /// The names of the pages that every folder can have, and the catalogue below the managed folder whose rows are no links.
    listings: Vec<String>,
    catalogue: String,
    /// What the stem of a page of breadth ends with, and the tags of one.
    suffixes: Vec<String>,
    tags: Vec<String>,
    /// The folders whose pages nobody rewrites, by their folded names.
    append_only: HashSet<String>,
    least_age: i64,
    most_inbound: usize,
    most_uses: i64,
    /// The names of the two ages.
    buckets: [String; 2],
    uses: Uses,
}

/// An activation, whole and rounded, and the number of events behind it.
type Used = (Option<(f64, f64)>, i64);

/// What the worker's logs say of each page, by its key (`usage.canon`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Uses {
    /// How often a search found it. None without a log, which is not a page that no search found.
    counts: Option<HashMap<String, i64>>,
    /// Python's own activation, whole and rounded, with the number of events behind it. The worker computes it, because
    /// the last digit of a power and a logarithm depends on the library.
    events: Option<HashMap<String, Used>>,
}

pub type Admitted = queue::Admitted<Rules>;

pub fn admit(request: &Request, args: &Args) -> Result<Admitted, Reason> {
    queue::admit(request, args, "stale")
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    queue::serve(request, admitted, window, |checked| {
        let Checked { loader, corpus, page_rules, rules, today, .. } = *checked;
        let (findings, beside) = Stale { loader, corpus, page_rules, rules, today }.findings()?;
        Ok(queue::Found { findings, beside, ..queue::Found::default() })
    })
}

pub(crate) struct Stale<'a> {
    pub(crate) loader: &'a Loader<'a>,
    pub(crate) corpus: &'a Corpus,
    pub(crate) page_rules: &'a PageRules,
    pub(crate) rules: &'a Rules,
    pub(crate) today: Day,
}

impl Stale<'_> {
    /// The findings, the most dormant first, and the pages whose links they count.
    pub(crate) fn findings(&self) -> Result<(Vec<Finding>, BTreeSet<String>), Reason> {
        let rules = self.rules;
        let uses = &rules.uses;
        let events = uses.events.as_ref().filter(|events| !events.is_empty());
        let linked = self.linked()?;
        let mut found: Vec<(f64, i64, Finding)> = Vec::new();
        let mut beside = BTreeSet::new();
        for page in &self.corpus.pages {
            self.loader.control.stop_reason().map_or(Ok(()), Err)?;
            if !self.looks_at(page)? {
                continue;
            }
            let text = text(self.loader, page)?;
            let front = decisions::front_of(text.front.as_deref())?;
            let Some(updated) = first_set(&front, &["updated", "created"]).map(day_of).transpose()?.flatten() else { continue };
            let age = (self.today.ordinal() - updated.ordinal()).max(0);
            let key = self.key(&page.path)?;
            let linking = linked.get(&key).map_or(&[][..], Vec::as_slice);
            let count = uses.counts.as_ref().map(|counts| counts.get(&key).copied().unwrap_or(0));
            if age < rules.least_age || linking.len() > rules.most_inbound || count.is_some_and(|count| count > rules.most_uses) {
                continue;
            }
            // `_without_replaced_sources`.
            if self.loader.silent(&page.path, &text)? {
                continue;
            }
            beside.extend(linking.iter().map(|at| self.corpus.pages[*at].path.clone()));
            let inbound = linking.len();
            let used = count.map_or_else(String::new, |count| format!(", surfaced {count}x in find"));
            let (activation, observed) = events.and_then(|events| events.get(&key)).copied().unwrap_or((None, 0));
            let number = |number: Option<i64>| number.map_or(J::Null, J::Int);
            let bucket = &rules.buckets[usize::from(age >= 2 * rules.least_age)];
            let meta = [
                ("signal_version", J::Str(decisions::page_version(&front, &text.body))),
                ("age_days", J::Int(age)),
                ("age_bucket", J::str(bucket)),
                ("inbound_count", J::Int(inbound as i64)),
                ("access_count", number(count)),
                ("activation", activation.map_or(J::Null, |(_, rounded)| J::Float(rounded))),
                ("access_observations", number(events.map(|_| observed))),
            ];
            let finding = Finding {
                category: rules.category.clone(),
                severity: rules.severity.clone(),
                path: page.path.clone(),
                paths: Vec::new(),
                detail: format!("Possibly stale \u{2014} {age}d since updated, {inbound} inbound link(s){used}. Still true?"),
                meta: meta.into_iter().map(|(key, value)| (key.to_owned(), value)).collect(),
            };
            found.push((activation.map_or(f64::NEG_INFINITY, |(whole, _)| whole), age, finding));
        }
        found.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(Ordering::Equal).then(b.1.cmp(&a.1)));
        Ok((found.into_iter().map(|(_, _, finding)| finding).collect(), beside))
    }

    /// What the check asks of a page before it reads its text.
    fn looks_at(&self, page: &Page) -> Result<bool, Reason> {
        let rules = self.rules;
        let name = page.path.rsplit('/').next().unwrap_or(&page.path);
        if !page.typed(&rules.types)? || rules.listings.iter().any(|listing| listing == name) {
            return Ok(false);
        }
        if !rules.classes.contains(self.page_rules.class_of(page)?) || self.append_only(&page.path)? {
            return Ok(false);
        }
        let stem = name.strip_suffix(".md").unwrap_or(name).to_lowercase();
        let broad = |tag: &Value| tag.as_str().is_some_and(|tag| rules.tags.contains(&tag.to_lowercase()));
        let tagged = page.front.get("tags").and_then(Value::as_array).is_some_and(|tags| tags.iter().any(broad));
        Ok(!tagged && !rules.suffixes.iter().any(|suffix| stem.ends_with(suffix.as_str())))
    }

    fn below<'p>(&self, path: &'p str) -> &'p str {
        path.strip_prefix(&self.loader.reader.state.vault.managed_prefix).unwrap_or(path)
    }

    /// `access.in_append_only_area`.
    fn append_only(&self, path: &str) -> Result<bool, Reason> {
        let top = self.below(path).split('/').next().unwrap_or_default();
        Ok(self.rules.append_only.contains(&fold::casefold(top).ok_or(Reason::NameUnresolved)?))
    }

    /// `usage.canon`.
    fn key(&self, path: &str) -> Result<String, Reason> {
        let path = path.trim_matches(fold::is_space).replace('\\', "/");
        let cut = path.len().checked_sub(3).filter(|at| path.is_char_boundary(*at) && path[*at..].eq_ignore_ascii_case(".md"));
        fold::lower(self.below(cut.map_or(path.as_str(), |at| &path[..at]))).ok_or(Reason::NameUnresolved)
    }

    /// `_inbound_degree`: the pages that link each key, each page once and none for its link to itself.
    fn linked(&self) -> Result<HashMap<String, Vec<usize>>, Reason> {
        let link = Regex::new(LINK).map_err(|_| Reason::BadFrame)?;
        let bodies = self.loader.marked(OPENER)?;
        let mut linked: HashMap<String, Vec<usize>> = HashMap::new();
        for (at, page) in self.corpus.pages.iter().enumerate() {
            self.loader.control.stop_reason().map_or(Ok(()), Err)?;
            if self.below(&page.path) == self.rules.catalogue || page.path.ends_with(&format!("/{}", self.rules.catalogue)) {
                continue;
            }
            let mut targets = HashSet::new();
            let mut named = |text: &str| -> Result<(), Reason> {
                for found in link.captures_iter(text) {
                    let target = found[1].trim_matches(fold::is_space);
                    targets.insert(self.key(self.below(target).trim_start_matches('/'))?);
                }
                Ok(())
            };
            if !page.owned() || bodies.contains_key(&page.path) {
                named(&text(self.loader, page)?.body)?;
            }
            page.front.values().try_for_each(|value| texts(value, &mut named))?;
            targets.remove(&self.key(&page.path)?);
            for target in targets {
                linked.entry(target).or_default().push(at);
            }
        }
        Ok(linked)
    }
}

/// Each text inside a value of the front matter.
fn texts(value: &Value, take: &mut impl FnMut(&str) -> Result<(), Reason>) -> Result<(), Reason> {
    match value {
        Value::String(text) => take(text),
        Value::Array(items) => items.iter().try_for_each(|item| texts(item, take)),
        Value::Object(fields) => fields.values().try_for_each(|field| texts(field, take)),
        _ => Ok(()),
    }
}
