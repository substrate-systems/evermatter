//! The review queue that every review of findings shares (`attention._rank` and `_apply_review_state`): it fuses the
//! findings of its categories into one ranked list and tells what the owner decided on each item.
//!
//! It takes findings of any category. The frame says which categories need more than this queue does.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::path::Path;

use serde::de::DeserializeOwned;
use serde::Deserialize;
use serde_json::Value;

use crate::audit;
use crate::calendar::{self, Day};
use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Record, Reply, Request};
use crate::read::{self, Reader};
use crate::search::{self, pages::Pages};
use crate::store::{Control, Window, STORE_FILE};

use super::backlog::{Corpus, PageRules};
use super::decisions::{self, Decision, Ledger, Signal, STATES};
use super::page::{self, Loader};
use super::request::{served, Args, State, DOORS};

/// The key of a finding's `meta` that keeps it apart from the page's other findings, and that of its version.
const PARTITION: &str = "review_partition";
const VERSION: &str = "signal_version";
/// The view of every item, whatever its state.
const ALL: &str = "all";

/// What the worker sends for one mode, in its own part of `state.queue` (`read_engine_queue_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Part<R> {
    /// False where Python's answer rests on what this frame does not carry: a pass that a background worker holds, or a
    /// place that a vault moved away from.
    served: bool,
    today: String,
    /// The categories that the mode stands for. None for a mode whose caller names some.
    named: Option<Vec<String>>,
    access: read::Access,
    queue: Config,
    decisions: decisions::Config,
    pages: PageRules,
    rules: R,
}

/// What the worker sends for the queue of one mode, and what the caller asks of it.
pub struct Called<R> {
    part: Part<R>,
    today: Day,
    asked: Asked,
}

impl<R: DeserializeOwned> Called<R> {
    /// `name` is the mode's part of `state.queue`.
    pub fn of(request: &Request, args: &Args, name: &str) -> Result<Called<R>, Reason> {
        let sent = request.state.get("queue").and_then(|queue| queue.get(name)).ok_or(Reason::BadFrame)?;
        let part = Part::<R>::deserialize(sent).map_err(|_| Reason::BadFrame)?;
        if !part.served {
            return Err(Reason::UpkeepDue);
        }
        part.access.inert()?;
        let asked = Asked::of(request, args, &part.queue, part.named.as_deref())?;
        let today = calendar::iso_date(&part.today).ok_or(Reason::BadFrame)?;
        Ok(Called { part, today, asked })
    }
}

impl<R> Called<R> {
    /// The categories that the mode stands for, and the day that its items are judged on.
    pub fn stands_for(&self) -> (&[String], &str) {
        (self.part.named.as_deref().unwrap_or_default(), &self.part.today)
    }

    /// The queue's reply over these findings, and a record for each page that it rests on.
    pub fn answer(&self, reader: &Reader, found: Found) -> Result<(J, Vec<Record>), Reason> {
        let Called { part, today, asked } = self;
        let queue = Queue { reader, control: reader.control, config: &part.queue, decisions: &part.decisions, today: *today };
        let Listed { reply, mut pages } = queue.list(asked, &found)?;
        pages.extend(found.beside);
        let records = records(reader, &pages)?;
        // A rule that came while the pages were read can hide one of them.
        part.access.inert()?;
        Ok((reply, records))
    }
}

pub struct Admitted<R> {
    read: read::State,
    search: search::State,
    review: State,
    called: Called<R>,
}

/// The decisions that a mode takes before its window opens. `name` is its part of `state.queue`.
pub fn admit<R: DeserializeOwned>(request: &Request, args: &Args, name: &str) -> Result<Admitted<R>, Reason> {
    let (read, search) = search::open(request, &DOORS)?;
    let review = State::of(request)?;
    Ok(Admitted { read, search, review, called: Called::of(request, args, name)? })
}

/// What a check reads the vault by.
pub struct Checked<'a, R> {
    pub loader: &'a Loader<'a>,
    pub pages: &'a Pages<'a>,
    pub search: &'a search::State,
    pub corpus: &'a Corpus,
    pub page_rules: &'a PageRules,
    pub rules: &'a R,
    pub today: Day,
    pub asked: &'a Asked,
}

/// What a check found.
#[derive(Default)]
pub struct Found {
    /// In the order in which Python's check emits them.
    pub findings: Vec<Finding>,
    /// The pages beside those of the findings that decided a text or a number.
    pub beside: BTreeSet<String>,
    pub coverage: Option<J>,
    /// How many findings a category has whose own check left them out.
    pub cut: HashMap<String, i64>,
    pub pairs: Option<Pairs>,
}

/// The category whose findings each ask about two pages, on which the owner can decide apart from the item
/// (`contradiction_stance`), and the version of each of these pages.
pub struct Pairs {
    pub category: &'static str,
    pub versions: HashMap<String, String>,
}

/// Serve the admitted mode, whose findings `check` makes.
pub fn serve<R>(
    request: &Request,
    admitted: &Admitted<R>,
    window: &mut Window,
    check: impl FnOnce(&Checked<R>) -> Result<Found, Reason>,
) -> Result<Reply, Reason> {
    let Admitted { read: state, search, review, called } = admitted;
    let Called { part, today, asked } = called;
    let control = window.control();
    read::custody_known(window, state, &control)?;
    window.read(Path::new(STORE_FILE))?;
    let revision = window.commit_seq;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state };
    // Python reads a page whose rows are behind from its bytes, and this port reads rows.
    search::whole(&reader, search)?;
    let loader = Loader::new(&reader, &control)?;
    let corpus = Corpus::read(&loader, &review.walk, &part.pages)?;
    let pages = search.pages(&reader);
    let (loader, page_rules, rules) = (&loader, &part.pages, &part.rules);
    let found = check(&Checked { loader, pages: &pages, search, corpus: &corpus, page_rules, rules, today: *today, asked })?;
    let (reply, records) = called.answer(&reader, found)?;
    control.stop_reason().map_or(Ok(()), Err)?;
    read::governance_inert(&state.vault)?;
    Ok(served(request, reply, records, revision))
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// The categories in their order of preference.
    order: Vec<String>,
    /// `_RRF_K`.
    k: i64,
    /// The severities from the least to the greatest.
    severities: Vec<String>,
    /// What an item of this queue proposes.
    fix: String,
    /// What stands before the page's reference in the identity of an item.
    namespace: Option<String>,
    default_limit: i64,
    /// The categories whose items Python gives more than this queue does: a finding of one goes back.
    foreign: Vec<String>,
}

/// One finding of a check (`audit.AuditFinding`).
#[derive(Debug, Clone)]
pub struct Finding {
    pub category: String,
    pub severity: String,
    pub path: String,
    /// The pages that the finding relates, when it names more than its own.
    pub paths: Vec<String>,
    pub detail: String,
    pub meta: Vec<(String, J)>,
}

/// The audit's finding as the queue takes it, and the further pages that decided it.
pub fn ranking(found: audit::finding::Finding) -> (Finding, Vec<String>) {
    let meta = match found.meta {
        Some(J::Obj(meta)) => meta,
        _ => Vec::new(),
    };
    let (category, severity) = (found.category.to_owned(), found.severity.to_owned());
    (Finding { category, severity, path: found.path, paths: found.paths, detail: found.detail, meta }, found.decided_by)
}

impl Finding {
    fn text(&self, key: &str) -> Result<Option<&str>, Reason> {
        match self.meta.iter().find(|(name, _)| name == key) {
            None | Some((_, J::Null)) => Ok(None),
            Some((_, J::Str(text))) => Ok(Some(text)),
            Some(_) => Err(Reason::PageUnported),
        }
    }
}

/// What the caller asks of the queue.
#[derive(Debug, PartialEq)]
pub struct Asked {
    pub(super) state: String,
    pub(super) limit: i64,
    /// The categories that the caller names, which show a quiet family too.
    pub(super) named: Option<BTreeSet<String>>,
}

impl Asked {
    /// `named` are the categories of a mode that stands for them. Without them the caller can name some.
    pub fn of(request: &Request, args: &Args, config: &Config, named: Option<&[String]>) -> Result<Asked, Reason> {
        let known = |category: &str| config.order.iter().any(|known| known == category);
        let named = match named {
            Some(named) => {
                args.only(&["limit", "state"])?;
                Some(named.iter().cloned().collect())
            }
            None => {
                args.only(&["limit", "state", "categories"])?;
                match request.args.get("categories") {
                    None | Some(Value::Null) => None,
                    Some(Value::Array(asked)) => {
                        let asked = asked.iter().map(|category| category.as_str().map(str::to_owned));
                        asked.collect::<Option<BTreeSet<String>>>().ok_or(Reason::ArgsUnported).map(Some)?
                    }
                    Some(_) => return Err(Reason::ArgsUnported),
                }
            }
        };
        let named = named.filter(|named: &BTreeSet<String>| !named.is_empty());
        let state = args.text("state")?.filter(|state| !state.is_empty()).unwrap_or(STATES[0]);
        let state = state.trim_matches(crate::fold::is_space).to_ascii_lowercase();
        let served = named.iter().flatten().all(|category| known(category)) && (state == ALL || STATES.contains(&state.as_str()));
        // Python answers any other with an error of its own words.
        if !served {
            return Err(Reason::ArgsUnported);
        }
        Ok(Asked { state, limit: args.number("limit")?.unwrap_or(config.default_limit), named })
    }

    pub fn selects(&self, category: &str) -> bool {
        self.named.as_ref().is_none_or(|named| named.contains(category))
    }
}

/// One item before the owner's decisions: where it stands, and which findings made it.
pub struct Item<'f> {
    pub anchor: (&'f str, &'f str),
    score: f64,
    /// Each finding with its rank in its category and the category's own rank.
    pub reasons: Vec<(usize, usize, &'f Finding)>,
}

/// The queue's whole answer, and every page that its text or its numbers rest on.
struct Listed {
    reply: J,
    pages: BTreeSet<String>,
}

/// What a reason says beside its finding, in the order of an item's reasons. Empty for an item whose reasons say no more.
pub type Beside = Vec<Vec<(&'static str, J)>>;

pub struct Queue<'a> {
    pub reader: &'a Reader<'a>,
    pub control: &'a Control,
    pub config: &'a Config,
    pub decisions: &'a decisions::Config,
    pub today: Day,
}

impl Queue<'_> {
    /// `findings` come in the order in which their checks emit them, which ranks them within their category.
    fn list(&self, asked: &Asked, found: &Found) -> Result<Listed, Reason> {
        let ledger = Ledger::read(self.decisions)?;
        let mut quieted: HashMap<String, String> = HashMap::new();
        let mut dropped: HashSet<String> = HashSet::new();
        for (family, disposition) in ledger.dispositions()? {
            // `_excluded_families`: who names a family still sees it when it is quiet, or when every state is asked.
            let named = asked.named.as_ref().is_some_and(|named| named.contains(&family));
            if named && (disposition == "quiet" || asked.state == ALL) {
                quieted.insert(family, disposition);
            } else {
                dropped.insert(family);
            }
        }
        let takes = |category: &String| asked.selects(category) && !dropped.contains(category);
        let kept: Vec<&Finding> = found.findings.iter().filter(|finding| takes(&finding.category)).collect();
        let cut: i64 = found.cut.iter().filter(|(category, _)| takes(category)).map(|(_, count)| count).sum();
        if kept.iter().any(|finding| self.config.foreign.contains(&finding.category)) {
            return Err(Reason::ArgsUnported);
        }
        let (items, summary) = ranked(self.config, &kept)?;
        let mut targets: HashMap<&str, String> = HashMap::new();
        for path in kept.iter().flat_map(|finding| std::iter::once(&finding.path).chain(&finding.paths)) {
            if !targets.contains_key(path.as_str()) {
                self.control.stop_reason().map_or(Ok(()), Err)?;
                targets.insert(path, self.decisions.target(self.reader, path)?);
            }
        }
        let mut counts = [0; STATES.len()];
        let mut eligible = 0;
        let mut shown = Vec::new();
        let mut families: Vec<&str> = Vec::new();
        let most = usize::try_from(asked.limit).ok().filter(|most| *most > 0).unwrap_or(usize::MAX);
        for item in &items {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            let named = Named::of(self, item, &targets)?;
            let (mut state, mut decision) = ledger.state(&named.id, &named.fingerprint, self.today)?;
            let mut beside = Beside::new();
            if let Some(pairs) = found.pairs.as_ref().filter(|_| state == STATES[0]) {
                let stance;
                (beside, stance) = self.stances(pairs, item, &targets, &ledger)?;
                if stance.is_some() {
                    (state, decision) = (STATES[3], stance);
                }
            }
            counts[STATES.iter().position(|known| *known == state).ok_or(Reason::BadFrame)?] += 1;
            if asked.state != ALL && asked.state != state {
                continue;
            }
            eligible += 1;
            if shown.len() < most {
                let family = if let [family] = named.categories.as_slice() { Some(family.as_str()) } else { None };
                let stamp = ledger.stamp(&named.id, &named.fingerprint, family)?;
                for (_, _, finding) in &item.reasons {
                    if !families.contains(&finding.category.as_str()) {
                        families.push(&finding.category);
                    }
                }
                let disposition = named.categories.iter().find_map(|category| quieted.get(category));
                shown.push(self.shown(item, &named, (state, decision), disposition, stamp, &beside)?);
            }
        }
        for family in families {
            if ledger.offer_due(family)? {
                return Err(Reason::UpkeepDue);
            }
        }
        let count = |number: usize| J::Int(number as i64);
        let left = eligible - shown.len();
        let note = note(shown.len(), eligible, cut);
        let mut reply = vec![
            ("shown", count(shown.len())),
            ("total", count(eligible)),
            ("truncated", count(left)),
            ("upstream_truncated", J::Int(cut)),
            ("note", note),
            ("all_total", count(items.len())),
            ("state_summary", J::obj(STATES.into_iter().zip(counts.map(count)))),
        ];
        reply.splice(0..0, [("items", J::Arr(shown)), ("summary", J::Obj(summary))]);
        reply.extend(found.coverage.clone().map(|coverage| ("coverage", coverage)));
        let pages = kept.iter().flat_map(|finding| std::iter::once(&finding.path).chain(&finding.paths)).cloned().collect();
        Ok(Listed { reply: J::obj(reply), pages })
    }

    /// `contradiction_stance.annotate_reasons`: how to name the pair of each reason, and whether the owner lets both sides
    /// stand. The decision is the one on the first pair by path, where every pair has one.
    fn stances(
        &self, pairs: &Pairs, item: &Item, targets: &HashMap<&str, String>, ledger: &Ledger,
    ) -> Result<(Beside, Option<Decision>), Reason> {
        let mut decided: BTreeMap<(&str, &str), Option<Decision>> = BTreeMap::new();
        let mut beside = Beside::new();
        for (_, _, finding) in &item.reasons {
            let mut told = Vec::new();
            let related: BTreeSet<&str> = finding.paths.iter().map(String::as_str).collect();
            let related: Vec<&str> = related.into_iter().collect();
            if let ([left, right], true) = (related.as_slice(), finding.category == pairs.category) {
                let side = |path: &str| {
                    let known = targets.get(path).zip(pairs.versions.get(path)).ok_or(Reason::BadFrame)?;
                    Ok::<_, Reason>((known.0.as_str(), known.1.as_str()))
                };
                let (id, version) = decisions::pair(side(left)?, side(right)?);
                let (state, decision) = ledger.state(&id, &version, self.today)?;
                let decision = decision.filter(|_| state == STATES[3]);
                told.push(("pair_ref", J::Str(self.decisions.review_ref(&id))));
                told.extend(decision.as_ref().map(|decision| ("stance", J::str(&decision.action))));
                decided.insert((*left, *right), decision);
            }
            beside.push(told);
        }
        let every = decided.values().all(Option::is_some);
        Ok((beside, decided.into_values().next().flatten().filter(|_| every)))
    }

    pub fn shown(
        &self,
        item: &Item,
        named: &Named,
        (state, decision): (&str, Option<Decision>),
        disposition: Option<&String>,
        stamp: &str,
        beside: &Beside,
    ) -> Result<J, Reason> {
        let action = decision.as_ref().map_or(J::Null, |decision| J::str(&decision.action));
        let texts = |texts: &[String]| J::Arr(texts.iter().map(J::str).collect());
        let mut worst = 0;
        let mut reasons = Vec::new();
        for (at, (rank, _, finding)) in item.reasons.iter().enumerate() {
            let severity = self.config.severities.iter().position(|severity| *severity == finding.severity);
            worst = worst.max(severity.ok_or(Reason::BadFrame)?);
            let mut reason =
                vec![("category", J::str(&finding.category)), ("rank", J::Int(*rank as i64)), ("detail", J::str(&finding.detail))];
            if !finding.paths.is_empty() {
                reason.push(("related_paths", texts(&finding.paths)));
            }
            if !finding.meta.is_empty() {
                reason.push(("meta", J::Obj(finding.meta.clone())));
            }
            reason.extend(beside.get(at).into_iter().flatten().cloned());
            reason.push(("decision", action.clone()));
            reasons.push(J::obj(reason));
        }
        let score = format!("{:.6}", item.score).parse().map_err(|_| Reason::BadFrame)?;
        let mut shown = vec![
            ("path", J::str(item.anchor.0)),
            ("score", J::Float(score)),
            ("severity", J::str(&self.config.severities[worst])),
            ("categories", texts(&named.categories)),
            ("reasons", J::Arr(reasons)),
            ("proposed_fix", J::str(&self.config.fix)),
        ];
        shown.extend(disposition.map(|disposition| ("disposition", J::str(disposition))));
        let reference = self.decisions.review_ref(&named.id);
        let id = read::part_id(&links::stored(&reference), &named.fingerprint);
        shown.extend([
            ("first_surfaced_at", J::str(stamp)),
            ("item_id", J::str(&named.id)),
            ("ref", J::Str(reference)),
            ("target_ref", J::str(&named.target)),
            ("related_refs", texts(&named.related)),
            ("fingerprint", J::str(&named.fingerprint)),
            ("state", J::str(state)),
        ]);
        shown.extend(decision.map(|decision| ("state_detail", decision.shown())));
        // `review_ids.mark_items` adds it to each item last.
        shown.push(("id", J::Str(id)));
        Ok(J::obj(shown))
    }
}

/// `_build_note`: what the list leaves out, and what a check left out before it.
fn note(shown: usize, eligible: usize, cut: i64) -> J {
    let left = eligible - shown;
    let mut told = match (left, cut) {
        (0, ..=0) => return J::Null,
        (0, _) => format!("Showing all {eligible} review item(s)."),
        _ => format!("Showing top {shown} of {eligible} review items ({left} more not shown; raise `limit`)."),
    };
    if cut > 0 {
        told.push_str(&format!(
            " (+{cut} contradiction pair(s) capped upstream by EVERMATTER_CONTRADICTION_TOP_N; raise it to surface more.)"
        ));
    }
    J::Str(told)
}

/// The items, best first, and how many findings each category has.
pub type Ranked<'f> = (Vec<Item<'f>>, Vec<(String, J)>);

/// `_rank`: the items, best first, and how many findings each category has.
pub fn ranked<'f>(config: &Config, findings: &[&'f Finding]) -> Result<Ranked<'f>, Reason> {
    let mut items: BTreeMap<(&str, &str), Item> = BTreeMap::new();
    let mut summary = Vec::new();
    for (preference, category) in config.order.iter().enumerate() {
        let mut rank = 0;
        for finding in findings.iter().filter(|finding| finding.category == *category) {
            rank += 1;
            let anchor = (finding.path.as_str(), finding.text(PARTITION)?.unwrap_or_default());
            let item = items.entry(anchor).or_insert_with(|| Item { anchor, score: 0.0, reasons: Vec::new() });
            // The best rank in a category votes, and the first one is the best.
            if item.reasons.iter().all(|(_, known, _)| *known != preference) {
                item.score += 1.0 / (config.k + rank as i64) as f64;
            }
            item.reasons.push((rank, preference, *finding));
        }
        if rank > 0 {
            summary.push((category.clone(), J::Int(rank as i64)));
        }
    }
    let mut items: Vec<Item> = items.into_values().collect();
    for item in &mut items {
        item.reasons.sort_by_key(|(rank, preference, _)| (*rank, *preference));
    }
    let first = |item: &Item| item.reasons.iter().map(|(_, preference, _)| *preference).min();
    // The map holds the items by path and partition, and this sort keeps that order between equals.
    items.sort_by(|a, b| b.score.total_cmp(&a.score).then_with(|| first(a).cmp(&first(b))));
    Ok((items, summary))
}

/// The names of an item, by which a decision finds it.
pub struct Named {
    pub categories: Vec<String>,
    pub target: String,
    pub related: Vec<String>,
    pub id: String,
    pub fingerprint: String,
}

impl Named {
    pub fn of(queue: &Queue, item: &Item, targets: &HashMap<&str, String>) -> Result<Named, Reason> {
        let target = |path: &str| targets.get(path).cloned().ok_or(Reason::BadFrame);
        let (path, partition) = item.anchor;
        let mut categories: Vec<(usize, &String)> = item.reasons.iter().map(|(_, preference, finding)| (*preference, &finding.category)).collect();
        categories.sort();
        categories.dedup();
        let categories: Vec<String> = categories.into_iter().map(|(_, category)| category.clone()).collect();
        let own = target(path)?;
        // The partition is a part of the anchor, so all the findings of an item have the same one.
        let id = decisions::item_id(&own, queue.config.namespace.as_deref(), Some(partition).filter(|partition| !partition.is_empty()));
        let beside: BTreeSet<&String> = item.reasons.iter().flat_map(|(_, _, finding)| &finding.paths).filter(|other| *other != path).collect();
        let related = beside.into_iter().map(|other| target(other)).collect::<Result<Vec<String>, Reason>>()?;
        let signals = item.reasons.iter().map(|(_, _, finding)| {
            let version = finding.text(VERSION)?.map_or_else(|| decisions::worded(&finding.detail), str::to_owned);
            Ok(Signal { category: finding.category.clone(), version, related: finding.paths.clone() })
        });
        let fingerprint = decisions::fingerprint(&own, &categories, signals.collect::<Result<_, Reason>>()?, &related);
        Ok(Named { categories, target: own, related, id, fingerprint })
    }
}

/// One record for each of these pages, with the revision that the reply read.
pub(super) fn records(reader: &Reader, pages: &BTreeSet<String>) -> Result<Vec<Record>, Reason> {
    let mut revision = reader.conn.prepare_cached("SELECT revision FROM store_pages WHERE path = ?").map_err(reader.fail(Reason::StoreError))?;
    let record = |path: &String| {
        let found = rusqlite::OptionalExtension::optional(revision.query_row([path], |row| row.get(0)));
        // A page that the store does not own has no revision, as in the other reviews.
        Ok(page::record(path, found.map_err(reader.fail(Reason::StoreError))?.unwrap_or(0)))
    };
    pages.iter().map(record).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config() -> Config {
        let texts = |all: &[&str]| all.iter().map(|text| (*text).to_owned()).collect();
        Config {
            order: texts(&["second", "first"]),
            k: 60,
            severities: texts(&["info", "warn"]),
            fix: "look".to_owned(),
            namespace: None,
            default_limit: 25,
            foreign: Vec::new(),
        }
    }

    fn finding(category: &str, path: &str, partition: Option<&str>) -> Finding {
        let meta = partition.map(|partition| (PARTITION.to_owned(), J::str(partition)));
        let [category, severity, path, detail] = [category, "info", path, "seen"].map(str::to_owned);
        Finding { category, severity, path, paths: Vec::new(), detail, meta: meta.into_iter().collect() }
    }

    /// A page of two categories rises, equals stand by preference and then by path, and a partition stands alone.
    #[test]
    fn findings_fuse_into_one_ranked_list() {
        let found = [
            finding("first", "z.md", None),
            finding("first", "b.md", None),
            finding("second", "a.md", None),
            finding("second", "b.md", None),
            finding("second", "b.md", None),
            finding("first", "a.md", Some("unit")),
        ];
        let config = config();
        let ranked = rank(&config, &found.iter().collect::<Vec<_>>());
        assert_eq!(ranked.0, ["b.md/", "a.md/", "z.md/", "a.md/unit"]);
        assert_eq!(ranked.1, ["second 3", "first 3"]);
    }

    fn rank(config: &Config, findings: &[&Finding]) -> (Vec<String>, Vec<String>) {
        let (items, summary) = ranked(config, findings).unwrap();
        let number = |value: &J| if let J::Int(number) = value { *number } else { 0 };
        (
            items.iter().map(|item| format!("{}/{}", item.anchor.0, item.anchor.1)).collect(),
            summary.iter().map(|(category, count)| format!("{category} {}", number(count))).collect(),
        )
    }
}
