//! The graph lane: the pages one typed or plain edge away from the best text hits (`find_candidates.py`,
//! `epistemic_graph.GraphView.edges_touching_paths`).
//!
//! The worker expands and ranks by page. A node carries its page as a reference here, so an edge is read by the
//! node that the store keys it with, and the page is looked up from it.

use std::collections::{HashMap, HashSet};
use std::ops::Range;

use rusqlite::{params_from_iter, types};
use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;

use super::filters::Eligible;
use super::query::space;
use super::units;
use super::words;

/// What the lane reads of the relation registry, computed by the worker.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub enabled: bool,
    /// `DERIVED_ORIGINS`: edges the graph derives itself, which this lane never follows.
    pub derived_origins: Vec<String>,
    /// `epistemic_graph.CANDIDATE_STATUS`.
    pub candidate: String,
    /// Each registered relation by its key.
    relations: HashMap<String, Relation>,
    /// The key that each other spelling stands for.
    aliases: HashMap<String, String>,
    /// The shipped relations, and what a page can write before one's key.
    core: HashSet<String>,
    core_prefix: String,
}

impl Config {
    /// `GraphNeighbor.typed`: the edge says more than that a link exists.
    pub fn typed(&self, relation: &str) -> bool {
        !relation.is_empty() && !self.relations.get(relation).is_some_and(|known| known.plain)
    }

    /// `RelationRegistry.resolve(raw).canonical`. Text that lowers here otherwise than in the worker refuses.
    pub fn meaning(&self, raw: &str) -> Result<Option<String>, Reason> {
        if !words::portable(raw) {
            return Err(Reason::PageUnported);
        }
        let lower = raw.trim_matches(space).to_lowercase();
        let (mut label, mut gap) = (String::new(), false);
        for c in lower.trim_end_matches(':').chars() {
            let separates = space(c) || c == '-';
            match (separates, gap) {
                (false, _) => label.push(c),
                (true, false) => label.push('_'),
                (true, true) => {}
            }
            gap = separates;
        }
        let key = self.aliases.get(&label).unwrap_or(&label);
        if self.relations.contains_key(key) {
            return Ok(Some(key.clone()));
        }
        Ok(label.strip_prefix(&self.core_prefix).filter(|key| self.core.contains(*key)).map(str::to_owned))
    }

    /// What the registry says of the relation with this key.
    pub fn relation(&self, key: &str) -> Option<&Relation> {
        self.relations.get(key)
    }

    /// Whether Evermatter ships the relation.
    pub fn shipped(&self, key: &str) -> bool {
        self.core.contains(key)
    }

    /// A shipped relation's key as a page can write it to mean no other one.
    pub fn prefixed(&self, key: &str) -> Option<String> {
        self.shipped(key).then(|| format!("{}{key}", self.core_prefix))
    }

    /// Every key and every other spelling of one.
    pub fn spellings(&self) -> impl Iterator<Item = &String> {
        self.relations.keys().chain(self.aliases.keys())
    }
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Relation {
    label: String,
    /// The `plain_link` trait: the edge says that a link exists, not what it means.
    plain: bool,
    /// The relation that this one is a kind of.
    pub parent: Option<String>,
    /// Whether it says the same of both ends.
    pub symmetric: bool,
    /// Whether it is in use still, and not deprecated.
    pub active: bool,
    /// The relations that this one replaced, at any remove.
    pub predecessors: Vec<String>,
}

/// Why the lane brought a page in (`find_types.GraphProvenance`).
#[derive(Clone, Debug, PartialEq)]
pub struct Provenance {
    relation: Option<String>,
    label: Option<String>,
    direction: &'static str,
    pub seed: String,
    history: bool,
}

impl Provenance {
    pub fn to_json(&self) -> J {
        let text = |value: &Option<String>| value.as_ref().map_or(J::Null, J::str);
        let mut fields = vec![
            ("relation_type".to_owned(), text(&self.relation)),
            ("relation_label".to_owned(), text(&self.label)),
            ("direction".to_owned(), J::str(self.direction)),
            ("seed".to_owned(), J::str(&self.seed)),
        ];
        if self.history {
            fields.push(("history".to_owned(), J::Bool(true)));
        }
        J::Obj(fields)
    }
}

#[derive(Debug, Default, PartialEq)]
pub struct Expansion {
    pub ranking: Vec<String>,
    /// How many live edges reach each page from the seeds.
    pub in_degree: HashMap<String, i64>,
    pub provenance: HashMap<String, Provenance>,
}

struct Edge {
    source_path: String,
    rowid: i64,
    seed_key: String,
    other: String,
    relation: String,
    status: String,
    origin: String,
    history: bool,
    /// What the page wrote, of an edge whose meaning is decided when it is read.
    written: Option<Written>,
}

pub struct Written {
    pub raw: String,
    pub metadata: String,
}

/// What such an edge says.
#[derive(Default)]
pub struct Meant {
    /// The relation's key; empty when no registry has it.
    pub relation: String,
    /// The dates of the unit that states it, each followed by its precision.
    pub dates: Vec<(String, String)>,
    /// Whether that unit has ended.
    pub ended: bool,
}

/// What `GraphView.edge` reads of such an edge.
#[derive(Deserialize)]
struct Metadata {
    occurrence_key: Option<String>,
    #[serde(default)]
    canonical: Value,
    #[serde(default)]
    has_colon: Value,
    #[serde(default)]
    stored_relationship: Value,
    bound_target_path: Option<String>,
    bound_target_parent: Option<String>,
    bound_source_parent: Option<String>,
    #[serde(default)]
    target_fragment: Value,
}

/// Python's truth of a stored value.
fn holds(value: &Value) -> bool {
    match value {
        Value::Null | Value::Bool(false) => false,
        Value::String(text) => !text.is_empty(),
        Value::Number(number) => number.as_f64() != Some(0.0),
        _ => true,
    }
}

/// The pages whose units decide what such edges mean.
pub struct Proposed<'a> {
    reader: &'a Reader<'a>,
    config: &'a Config,
    units: &'a units::Vocabulary,
    today: (u32, u32, u32),
    pages: HashMap<String, Option<units::Page>>,
}

impl<'a> Proposed<'a> {
    pub fn new(reader: &'a Reader<'a>, config: &'a Config, units: &'a units::Vocabulary, today: (u32, u32, u32)) -> Self {
        Proposed { reader, config, units, today, pages: HashMap::new() }
    }

    /// What an edge that the page at `source_path` wrote says, or None when the worker does not serve it
    /// (`GraphView.edge`).
    pub fn read(&mut self, source_path: &str, Written { raw, metadata }: Written) -> Result<Option<Meant>, Reason> {
        let written: Metadata = serde_json::from_str(&metadata).map_err(|_| Reason::PageUnported)?;
        let mut paths = vec![source_path.to_owned()];
        let stored = holds(&written.stored_relationship);
        if stored {
            paths.push(written.bound_target_path.clone().ok_or(Reason::PageUnported)?);
        }
        for path in &paths {
            if !self.pages.contains_key(path) {
                let page = units::of_page(self.reader, self.units, path)?;
                self.pages.insert(path.clone(), page);
            }
        }
        let Some(source) = &self.pages[&paths[0]] else { return Ok(None) };
        if stored {
            let Some(target) = &self.pages[&paths[1]] else { return Ok(None) };
            // The unit that a stored relationship names in another page is not ported.
            if holds(&written.target_fragment) {
                return Err(Reason::PageUnported);
            }
            // A page without a reference of its own goes by its path in Python.
            let own = |page: &units::Page| page.parent_ref.as_deref().map(rest).map(str::to_owned).ok_or(Reason::PageUnported);
            let bound = |held: &Option<String>| held.as_deref().map(rest).map(str::to_owned);
            if bound(&written.bound_source_parent) != Some(own(source)?)
                || (written.bound_target_parent.is_some() && bound(&written.bound_target_parent) != Some(own(target)?))
            {
                return Ok(None);
            }
        }
        let unit = match written.occurrence_key.as_deref().filter(|key| !key.is_empty()) {
            None => None,
            Some(key) => match source.unit(key) {
                None => return Ok(None),
                unit => unit,
            },
        };
        let named = self.config.relations.contains_key(&raw);
        let spelled = holds(&written.canonical) || holds(&written.has_colon);
        if (stored && !named) || (unit.is_none() && !spelled && !named && !self.config.aliases.contains_key(&raw)) {
            return Ok(None);
        }
        Ok(Some(Meant {
            relation: self.config.meaning(&raw)?.unwrap_or_default(),
            dates: unit.map(|unit| self.units.dates(&unit.rows)).unwrap_or_default(),
            ended: unit.is_some_and(|unit| self.units.ended(&unit.rows, self.today)),
        }))
    }
}

/// A reference without its scheme (`context_refs.stored`).
fn rest(reference: &str) -> &str {
    reference.split_once("://").map_or(reference, |(_, rest)| rest)
}

/// A page that an edge reached, by its best edge so far.
struct Target {
    path: String,
    tier: u8,
    position: usize,
    rank: (u8, u8),
    provenance: Provenance,
}

fn marks(count: usize) -> String {
    vec!["?"; count].join(",")
}

/// A seed and a page that a live edge joins to it.
pub struct Tie<'a> {
    pub seed: &'a str,
    pub other: &'a str,
    pub direction: &'static str,
    /// The relation's key; empty when no registry has it.
    pub relation: &'a str,
    pub typed: bool,
}

/// A tie with its edge: the page that wrote it, its place there, where it comes from, and whether it has ended.
pub struct Drawn<'a> {
    pub tie: Tie<'a>,
    pub source: &'a str,
    pub rowid: i64,
    pub origin: &'a str,
    pub ended: bool,
}

/// An edge from a seed to a page that recall may return.
struct Step {
    seed: usize,
    direction: &'static str,
    edge: Edge,
}

/// Which seeds the lanes can give, by their places in `Reach`.
#[derive(Default)]
pub struct Seats {
    /// How many pages of the first lane are seeds.
    pub seats: usize,
    /// The groups of that lane's pages that share their places. The last one can hold more pages than seats.
    pub shared: Vec<Range<usize>>,
    /// The seeds of the second lane, which follow those of the first.
    pub words: Vec<usize>,
}

/// The edges at the seeds, by seed, then by the page that wrote the edge and the edge's place in it
/// (`neighbors_for`).
pub struct Reach {
    seeds: Vec<String>,
    steps: Vec<Step>,
}

impl Reach {
    pub fn read(
        reader: &Reader,
        config: &Config,
        units: &units::Vocabulary,
        today: (u32, u32, u32),
        seeds: Vec<String>,
        mut recalled: impl FnMut(&str) -> Result<bool, Reason>,
    ) -> Result<Reach, Reason> {
        let mut steps: Vec<Step> = Vec::new();
        if seeds.is_empty() {
            return Ok(Reach { seeds, steps });
        }
        let order: HashMap<&str, usize> = seeds.iter().enumerate().map(|(at, path)| (path.as_str(), at)).collect();
        let mut keys: HashMap<String, String> = HashMap::new();
        for (key, path) in nodes(reader, &seeds)? {
            keys.insert(key, path);
        }
        // A seed without its page node is one that the graph has not read yet, or a note outside the managed folder,
        // which it never reads. Python follows the links of both in another way.
        if let Some(seed) = seeds.iter().find(|path| !keys.values().any(|held| held == *path)) {
            let managed = seed.starts_with(&reader.state.vault.managed_prefix);
            return Err(if managed { Reason::GraphBehind } else { Reason::PageUnported });
        }
        let mut proposed = Proposed::new(reader, config, units, today);
        for (direction, near, far) in [("outbound", "src_key", "dst_key"), ("inbound", "dst_key", "src_key")] {
            for mut edge in edges(reader, config, &keys, near, far)? {
                let Some(seed) = keys.get(&edge.seed_key) else { continue };
                if edge.other == *seed || edge.other.is_empty() || !recalled(&edge.other)? {
                    continue;
                }
                if edge.status == config.candidate {
                    let written = edge.written.take().ok_or(Reason::StoreError)?;
                    let Some(meant) = proposed.read(&edge.source_path, written)? else { continue };
                    edge.relation = meant.relation;
                    edge.history |= meant.ended;
                }
                steps.push(Step { seed: order[seed.as_str()], direction, edge });
            }
        }
        steps.sort_by(|one, next| {
            let place = |step: &Step| (step.seed, step.edge.source_path.clone(), step.edge.rowid);
            place(one).cmp(&place(next))
        });
        Ok(Reach { seeds, steps })
    }

    /// The edges that hold now, each between a seed and the page that it reaches.
    pub fn ties<'a>(&'a self, config: &'a Config) -> impl Iterator<Item = Tie<'a>> {
        self.edges(config).filter(|edge| !edge.ended).map(|edge| edge.tie)
    }

    /// Every edge between a seed and a page, those that have ended too.
    pub fn edges<'a>(&'a self, config: &'a Config) -> impl Iterator<Item = Drawn<'a>> {
        self.steps.iter().map(|Step { seed, direction, edge }| Drawn {
            tie: Tie {
                seed: &self.seeds[*seed],
                other: &edge.other,
                direction,
                relation: &edge.relation,
                typed: config.typed(&edge.relation),
            },
            source: &edge.source_path,
            rowid: edge.rowid,
            origin: &edge.origin,
            ended: edge.history,
        })
    }

    /// The pages that the edges reach.
    pub fn others(&self) -> impl Iterator<Item = &String> {
        self.steps.iter().map(|step| &step.edge.other)
    }

    /// Whether an edge reaches `path`.
    pub fn reaches(&self, path: &str) -> bool {
        self.others().any(|other| other == path)
    }

    /// The seeds in each order that `lanes` leave open. The order of seeds that bring no page of their own changes
    /// nothing. None when there are too many orders.
    pub fn orders(&self, lanes: &Seats, primary: &HashSet<&str>) -> Option<Vec<Vec<usize>>> {
        let brings: HashSet<usize> = self
            .steps
            .iter()
            .filter(|step| !primary.contains(step.edge.other.as_str()))
            .map(|step| step.seed)
            .collect();
        let mut orders = vec![(0..lanes.seats).collect::<Vec<usize>>()];
        for group in &lanes.shared {
            let seats = group.start..group.end.min(lanes.seats);
            let (bringing, silent): (Vec<usize>, Vec<usize>) = group.clone().partition(|seed| brings.contains(seed));
            let mut filled = Vec::new();
            for taken in seats.len().saturating_sub(silent.len())..=seats.len().min(bringing.len()) {
                let ways = (0..taken).try_fold(1, |ways, at| Some(ways * (bringing.len() - at)).filter(|ways| *ways <= ORDERS));
                ways.filter(|ways| (filled.len() + ways) * orders.len() <= ORDERS)?;
                filled.extend(arrangements(&bringing, taken));
            }
            orders = orders
                .iter()
                .flat_map(|known| {
                    let silent = &silent;
                    let seats = &seats;
                    filled.iter().map(move |seeds| {
                        let mut order = known.clone();
                        seats.clone().zip(seeds.iter().chain(silent)).for_each(|(at, seed)| order[at] = *seed);
                        order
                    })
                })
                .collect();
        }
        for order in &mut orders {
            for seed in &lanes.words {
                if !order.contains(seed) {
                    order.push(*seed);
                }
            }
        }
        Some(orders)
    }

    /// The pages that the edges bring in, with the seeds in `order`. `primary` holds the pages that the text lanes
    /// ranked already, and `eligible` those that pass the caller's filters.
    pub fn expand(
        &self,
        config: &Config,
        order: &[usize],
        primary: &HashSet<&str>,
        eligible: Option<&Eligible>,
    ) -> Expansion {
        let mut expansion = Expansion::default();
        let mut targets: Vec<Target> = Vec::new();
        let mut at: HashMap<String, usize> = HashMap::new();
        let steps = order.iter().flat_map(|seed| self.steps.iter().filter(move |step| step.seed == *seed));
        for (position, Step { seed, direction, edge }) in steps.enumerate() {
            if !edge.history {
                *expansion.in_degree.entry(edge.other.clone()).or_insert(0) += 1;
            }
            if primary.contains(edge.other.as_str()) || eligible.is_some_and(|held| !held.holds(&edge.other)) {
                continue;
            }
            let known = config.relations.get(&edge.relation);
            let typed = config.typed(&edge.relation);
            let tier = u8::from(!typed || edge.history);
            let rank = (tier, u8::from(!typed));
            let target = Target {
                path: edge.other.clone(),
                tier,
                position,
                rank,
                provenance: Provenance {
                    relation: (!edge.relation.is_empty()).then(|| edge.relation.clone()),
                    label: known.map(|relation| relation.label.clone()),
                    direction,
                    seed: self.seeds[*seed].clone(),
                    history: edge.history,
                },
            };
            match at.get(&edge.other) {
                Some(held) if targets[*held].rank <= rank => {}
                Some(held) => targets[*held] = target,
                None => {
                    at.insert(edge.other.clone(), targets.len());
                    targets.push(target);
                }
            }
        }
        targets.sort_by_key(|target| (target.tier, target.position));
        for target in targets {
            expansion.ranking.push(target.path.clone());
            expansion.provenance.insert(target.path, target.provenance);
        }
        expansion
    }
}

/// More orders of the seeds than this cost more than Python's own answer.
const ORDERS: usize = 24;

/// Every way to take `count` of these in turn, their own order first.
pub fn arrangements(all: &[usize], count: usize) -> Vec<Vec<usize>> {
    if count == 0 {
        return vec![Vec::new()];
    }
    let mut found = Vec::new();
    for at in 0..all.len() {
        let mut rest = all.to_vec();
        let first = rest.remove(at);
        for mut order in arrangements(&rest, count - 1) {
            order.insert(0, first);
            found.push(order);
        }
    }
    found
}

/// The graph nodes of the seeds: the node's key and the page it belongs to.
fn nodes(reader: &Reader, seeds: &[String]) -> Result<Vec<(String, String)>, Reason> {
    reader
        .conn
        .prepare_cached(&format!("SELECT node_key, path FROM graph_nodes WHERE path IN ({})", marks(seeds.len())))
        .and_then(|mut statement| {
            let rows = statement.query_map(params_from_iter(seeds), |row| Ok((row.get(0)?, row.get(1)?)))?;
            rows.collect()
        })
        .map_err(reader.fail(Reason::StoreError))
}

/// How many node keys one statement carries.
const BATCH: usize = 400;

/// The edges at the seeds' nodes in one direction.
fn edges(
    reader: &Reader,
    config: &Config,
    keys: &HashMap<String, String>,
    near: &str,
    far: &str,
) -> Result<Vec<Edge>, Reason> {
    let mut found: Vec<Edge> = Vec::new();
    let keys: Vec<&String> = keys.keys().collect();
    for batch in keys.chunks(BATCH) {
        let sql = format!(
            "SELECT e.source_path, e.rowid, e.{near}, n.path, e.relation_type, e.registry_status, \
             coalesce(json_type(e.metadata, '$.history') = 'true', 0), e.raw_relation, \
             CASE WHEN e.registry_status = ? THEN e.metadata END, e.origin \
             FROM graph_edges e JOIN graph_nodes n ON n.node_key = e.{far} \
             WHERE e.{near} IN ({}) AND e.origin NOT IN ({})",
            marks(batch.len()),
            marks(config.derived_origins.len()),
        );
        let values = [&config.candidate]
            .into_iter()
            .chain(batch.iter().copied())
            .chain(&config.derived_origins)
            .map(|text| types::Value::Text(text.clone()));
        let rows: Vec<Edge> = reader
            .conn
            .prepare_cached(&sql)
            .and_then(|mut statement| {
                let rows = statement.query_map(params_from_iter(values), |row| {
                    Ok(Edge {
                        source_path: row.get::<_, Option<String>>(0)?.unwrap_or_default(),
                        rowid: row.get(1)?,
                        seed_key: row.get(2)?,
                        other: row.get::<_, Option<String>>(3)?.unwrap_or_default(),
                        relation: row.get::<_, Option<String>>(4)?.unwrap_or_default(),
                        status: row.get::<_, Option<String>>(5)?.unwrap_or_default(),
                        origin: row.get::<_, Option<String>>(9)?.unwrap_or_default(),
                        history: row.get(6)?,
                        written: match row.get::<_, Option<String>>(8)? {
                            Some(metadata) => Some(Written { raw: row.get(7)?, metadata }),
                            None => None,
                        },
                    })
                })?;
                rows.collect()
            })
            .map_err(reader.fail(Reason::StoreError))?;
        found.extend(rows);
    }
    Ok(found)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn config() -> Config {
        let relation = |label: &str| {
            json!({"label": label, "plain": false, "parent": null, "symmetric": false, "active": true, "predecessors": []})
        };
        serde_json::from_value(json!({
            "enabled": true, "derived_origins": [], "candidate": "candidate", "core": ["supports"], "core_prefix": "core.",
            "relations": {"supports": relation("supports"), "vault.moors_to": relation("moors to")},
            "aliases": {"backs": "supports"},
        }))
        .unwrap()
    }

    /// A page writes one relation in several ways, and one the vault does not know is a plain link.
    #[test]
    fn a_written_relation_means_what_the_registry_says() {
        let cases = [("Supports:", Some("supports")), ("backs", Some("supports")), ("vault.moors - to", Some("vault.moors_to")), ("core.supports", Some("supports")), ("core.moors", None), ("moors_to", None)];
        for (raw, meaning) in cases {
            assert_eq!(config().meaning(raw), Ok(meaning.map(str::to_owned)), "{raw}");
        }
    }

    /// Two seeds that score alike lead the graph's pages in either order, and Python holds only one of them.
    #[test]
    fn seeds_alike_bring_their_pages_in_each_order() {
        let step = |seed, other: &str| Step {
            seed,
            direction: "outbound",
            edge: Edge {
                source_path: String::new(),
                rowid: 1,
                seed_key: String::new(),
                other: other.to_owned(),
                relation: "supports".to_owned(),
                status: String::new(),
                origin: String::new(),
                history: false,
                written: None,
            },
        };
        let reach = Reach {
            seeds: ["a", "b", "c", "d"].map(str::to_owned).to_vec(),
            steps: vec![step(0, "x"), step(1, "y"), step(2, "a"), step(3, "z")],
        };
        let primary = HashSet::from(["a", "b", "c", "d"]);
        let lanes = |seats, shared: &[Range<usize>], words: &[usize]| Seats { seats, shared: shared.to_vec(), words: words.to_vec() };
        let orders = |lanes: Seats| -> Vec<Vec<String>> {
            let orders = reach.orders(&lanes, &primary).unwrap();
            orders.iter().map(|order| reach.expand(&config(), order, &primary, None).ranking).collect()
        };
        assert_eq!(orders(lanes(4, &[], &[])), [["x", "y", "z"]]);
        assert_eq!(orders(lanes(4, &[0..2], &[])), [["x", "y", "z"], ["y", "x", "z"]]);
        // The third seed brings a page that the text lanes hold, so its place among the seeds changes nothing.
        assert_eq!(orders(lanes(4, &[1..3], &[])).len(), 1);
        assert!(reach.orders(&lanes(4, &[0..2, 2..4], &[]), &HashSet::new()).is_some_and(|orders| orders.len() == 4));
        // Of three pages alike, any two are seeds, and one that the words give is a seed in every case.
        assert_eq!(orders(lanes(2, &[0..3], &[3])), [vec!["x", "z"], vec!["y", "z"], vec!["x", "y", "z"], vec!["y", "x", "z"]]);
        assert_eq!(orders(lanes(1, &[0..2], &[0])), [vec!["x"], vec!["y", "x"]]);
    }
}
