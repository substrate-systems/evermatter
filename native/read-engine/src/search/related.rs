//! The pages that stand in a relation that the caller names (`epistemic_graph.relation_participants`), and what a hit
//! says of it (`find._relation_match_dict`).
//!
//! An edge matches by its own relation, by one that a named relation replaced, or by one that is a kind of it. The
//! registry says which those are; no relation is named here.

use std::collections::{HashMap, HashSet};

use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;

use super::graph::{Config, Meant, Proposed, Relation, Written};
use super::pages::Pages;
use super::units;

/// The most relations that one search names here, and the most text in them.
const NAMES: usize = 64;
const TEXT: usize = 2048;

/// The ends of an edge that count, each as the hit's own side (`find._RELATION_DIRECTIONS`).
#[derive(Clone, Copy, Debug, Default, PartialEq)]
enum Direction {
    #[default]
    Any,
    Outbound,
    Inbound,
}

/// What the caller asks of the relations of a hit.
#[derive(Debug, Default, PartialEq)]
pub struct Asked {
    names: Vec<String>,
    direction: Direction,
}

impl Asked {
    /// Takes `options.relations`. Null and an empty list ask for nothing.
    pub fn name(&mut self, value: &Value) -> Result<(), Reason> {
        let Value::Array(names) = value else {
            return if value.is_null() { Ok(()) } else { Err(Reason::ArgsUnported) };
        };
        let names: Option<Vec<String>> = names.iter().map(|name| name.as_str().map(str::to_owned)).collect();
        self.names = names.ok_or(Reason::ArgsUnported)?;
        let written: usize = self.names.iter().map(String::len).sum();
        if self.names.len() <= NAMES && written <= TEXT { Ok(()) } else { Err(Reason::ArgsUnported) }
    }

    /// Takes `options.relation_direction`.
    pub fn turn(&mut self, value: &Value) -> Result<(), Reason> {
        self.direction = match value.as_str() {
            Some("any") => Direction::Any,
            Some("outbound") => Direction::Outbound,
            Some("inbound") => Direction::Inbound,
            _ => return Err(Reason::ArgsUnported),
        };
        Ok(())
    }

    /// Whether the caller named a relation.
    pub fn any(&self) -> bool {
        !self.names.is_empty()
    }
}

/// How an edge matches, the best way first (`matched_via`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Via {
    Relation,
    Replacement,
    Parent,
}

impl Via {
    fn shown(self) -> &'static str {
        match self {
            Via::Relation => "relation_type",
            Via::Replacement => "replacement",
            Via::Parent => "parent_relation",
        }
    }
}

/// One name that the caller wrote, and what it stands for.
struct Named {
    written: String,
    key: String,
    /// The relations that this one replaced, at any remove.
    predecessors: HashSet<String>,
}

/// What the names mean (`traversal_profiles.relation_query_plan`).
pub struct Plan {
    names: Vec<Named>,
    direction: Direction,
    exact: HashSet<String>,
    replaced: HashSet<String>,
}

impl Plan {
    /// Reads no store. Python answers a name that no registry has with the nearest ones, so such a search goes there.
    pub fn of(asked: &Asked, config: &Config) -> Result<Plan, Reason> {
        let mut plan = Plan { names: Vec::new(), direction: asked.direction, exact: HashSet::new(), replaced: HashSet::new() };
        for name in &asked.names {
            let key = config.meaning(name).ok().flatten().ok_or(Reason::ArgsUnported)?;
            let known = config.relation(&key).ok_or(Reason::ArgsUnported)?;
            let predecessors: HashSet<String> = known.predecessors.iter().cloned().collect();
            if known.active {
                plan.replaced.extend(predecessors.iter().cloned());
            }
            plan.exact.insert(key.clone());
            plan.names.push(Named { written: name.clone(), key, predecessors });
        }
        plan.replaced.retain(|key| !plan.exact.contains(key));
        if config.enabled { Ok(plan) } else { Err(Reason::RegistrySkew) }
    }

    /// The ways to write a relation that can match (`epistemic_graph._relation_labels`).
    fn labels(&self, config: &Config) -> Result<HashSet<String>, Reason> {
        let mut labels: HashSet<String> = self.exact.union(&self.replaced).cloned().collect();
        let shipped: Vec<String> = labels.iter().filter_map(|key| config.prefixed(key)).collect();
        labels.extend(shipped);
        for label in config.spellings() {
            let Some(key) = config.meaning(label)? else { continue };
            let parent = config.relation(&key).and_then(|known| known.parent.as_deref());
            if self.matches(&key, parent).is_some() {
                labels.insert(label.clone());
            }
        }
        Ok(labels)
    }

    /// How an edge of this relation and this parent matches, and by which key.
    fn matches(&self, relation: &str, parent: Option<&str>) -> Option<(Via, String)> {
        if self.exact.contains(relation) {
            Some((Via::Relation, relation.to_owned()))
        } else if self.replaced.contains(relation) {
            Some((Via::Replacement, relation.to_owned()))
        } else {
            parent.filter(|parent| self.exact.contains(*parent)).map(|parent| (Via::Parent, parent.to_owned()))
        }
    }

    /// The first name that the caller wrote for `key`, and what it stands for.
    fn named(&self, via: Via, key: &str) -> Option<(String, String)> {
        let stands = |name: &&Named| match via {
            Via::Replacement => name.predecessors.contains(key),
            Via::Relation | Via::Parent => name.key == key,
        };
        self.names.iter().find(stands).map(|name| (name.written.clone(), name.key.clone()))
    }
}

/// The edge by which a page qualifies.
#[derive(Debug)]
pub struct Match {
    relation: String,
    direction: &'static str,
    pub counterpart: String,
    via: Via,
    named: Option<(String, String)>,
    dates: Vec<(String, String)>,
    ended: bool,
    /// The page that wrote the edge, and the edge's place in the store.
    source: String,
    rowid: i64,
}

/// The order in which edges qualify a page, the best first: one that still holds comes before one that ended.
type Place<'a> = (bool, Via, &'a str, i64);

impl Match {
    fn place(&self) -> Place<'_> {
        (self.ended, self.via, &self.source, self.rowid)
    }

    pub fn to_json(&self) -> J {
        let mut fields = vec![
            ("relation_type".to_owned(), J::str(&self.relation)),
            ("direction".to_owned(), J::str(self.direction)),
            ("counterpart".to_owned(), J::str(&self.counterpart)),
            ("matched_via".to_owned(), J::str(self.via.shown())),
            ("matched".to_owned(), J::str("self")),
        ];
        if let Some((requested, resolved)) = &self.named {
            fields.push(("requested_relation".to_owned(), J::str(requested)));
            fields.push(("resolved_relation".to_owned(), J::str(resolved)));
        }
        fields.extend(self.dates.iter().map(|(row, date)| (row.clone(), J::str(date))));
        if self.ended {
            fields.push(("history".to_owned(), J::Bool(true)));
        }
        J::Obj(fields)
    }
}

/// The pages that qualify, each by the edge that comes first (`Place`). A relation that every link has joins far more
/// edges than there are pages, so each edge is read and let go, and only the best one of a page is kept.
pub fn pages(
    reader: &Reader,
    config: &Config,
    vocabulary: &units::Vocabulary,
    today: (u32, u32, u32),
    plan: &Plan,
    pages: &Pages,
) -> Result<HashMap<String, Match>, Reason> {
    // Such a page may state a relation that its rows do not hold yet, or no longer state one that they hold. `current` has
    // refused while a page waits, so the store has tried each of these and could not make its rows.
    if !pages.behind()?.is_empty() {
        return Err(Reason::DerivationFailed);
    }
    let failed = reader.fail(Reason::StoreError);
    let mut statement = reader.conn.prepare_cached(EDGES).map_err(&failed)?;
    let mut rows = statement.query(wanted(plan, config)?).map_err(&failed)?;
    let mut proposed = Proposed::new(reader, config, vocabulary, today);
    let mut found: HashMap<String, Match> = HashMap::new();
    let mut read = 0;
    // SQLite looks at the clock while it steps from row to row (`store::PROGRESS_STEPS`).
    while let Some(row) = rows.next().map_err(&failed)? {
        read += 1;
        if read == SURVEYED {
            pages.survey()?;
        }
        let (source, from, to) = (text(row, 1)?, text(row, 2)?, text(row, 3)?);
        let candidate = row.get::<_, Option<bool>>(6).map_err(&failed)?.unwrap_or_default();
        let meant = if candidate {
            // What the page wrote, of an edge whose meaning is decided when it is read.
            let written = Written { raw: text(row, 7)?.to_owned(), metadata: text(row, 8)?.to_owned() };
            proposed.read(source, written)?
        } else {
            Some(Meant { relation: text(row, 4)?.to_owned(), ..Meant::default() })
        };
        let Some(meant) = meant.filter(|meant| !meant.relation.is_empty()) else { continue };
        let known = config.relation(&meant.relation);
        let parent = if candidate { known.and_then(|known| known.parent.as_deref()) } else { Some(text(row, 5)?) };
        let Some((via, key)) = plan.matches(&meant.relation, parent) else { continue };
        // The meaning of an edge that was decided when it was stored is the shipped one, whatever the vault adds.
        let shipped = config.shipped(&meant.relation);
        let family = parent.is_some_and(|key| plan.exact.contains(key) && config.shipped(key));
        if !candidate && !family && (via == Via::Parent || !shipped) {
            continue;
        }
        if from == to || !admitted(pages, from)? || !admitted(pages, to)? {
            continue;
        }
        // The hit and its counterpart are the pages that the reply hands to the door.
        if source != from && source != to {
            return Err(Reason::PageUnported);
        }
        let symmetric = known.is_some_and(|known| known.symmetric) && (candidate || shipped);
        let rowid: i64 = row.get(0).map_err(&failed)?;
        let place: Place = (meant.ended, via, source, rowid);
        for (direction, shown, page, counterpart) in
            [(Direction::Outbound, "outbound", from, to), (Direction::Inbound, "inbound", to, from)]
        {
            let counts = symmetric || plan.direction == Direction::Any || plan.direction == direction;
            if !counts || found.get(page).is_some_and(|held| held.place() <= place) {
                continue;
            }
            found.insert(page.to_owned(), Match {
                relation: meant.relation.clone(),
                direction: shown,
                counterpart: counterpart.to_owned(),
                via,
                named: plan.named(via, &key),
                dates: meant.dates.clone(),
                ended: meant.ended,
                source: source.to_owned(),
                rowid,
            });
        }
    }
    // The last rows can take long without a step of SQLite.
    reader.control.stop_reason().map_or(Ok(found), Err)
}

/// From this many edges on, one look at the whole catalogue costs less than a look at each page.
const SURVEYED: usize = 200;

/// Whether recall may name the page. Python looks for the file of a page that the store does not hold, so a search that
/// meets one goes there.
fn admitted(pages: &Pages, path: &str) -> Result<bool, Reason> {
    if pages.recalled(path)? {
        return Ok(true);
    }
    if pages.speaks(path)? { Err(Reason::PageUnported) } else { Ok(false) }
}

/// The edges that a page wrote and that can match, in no order (`epistemic_graph._relation_candidates`): each with the
/// page that wrote it and the pages of its two nodes.
const EDGES: &str = "SELECT e.rowid, e.source_path, s.path, d.path, e.relation_type, e.parent_relation, \
     e.registry_status = ?4, e.raw_relation, CASE WHEN e.registry_status = ?4 THEN e.metadata END \
     FROM graph_edges e JOIN graph_nodes s ON s.node_key = e.src_key JOIN graph_nodes d ON d.node_key = e.dst_key \
     WHERE e.rowid IN (\
     SELECT rowid FROM graph_edges WHERE relation_type IN (SELECT value FROM json_each(?1)) \
     UNION SELECT rowid FROM graph_edges WHERE parent_relation IN (SELECT value FROM json_each(?2)) \
     UNION SELECT rowid FROM graph_edges \
     WHERE registry_status = ?4 AND raw_relation IN (SELECT value FROM json_each(?3))) \
     AND e.origin NOT IN (SELECT value FROM json_each(?5))";

/// What `EDGES` asks for.
fn wanted(plan: &Plan, config: &Config) -> Result<[String; 5], Reason> {
    let list = |held: Vec<&String>| serde_json::to_string(&held).map_err(|_| Reason::StoreError);
    Ok([
        list(plan.exact.union(&plan.replaced).collect())?,
        list(plan.exact.iter().collect())?,
        list(plan.labels(config)?.iter().collect())?,
        config.candidate.clone(),
        list(config.derived_origins.iter().collect())?,
    ])
}

/// A column of the row that SQLite stands on; empty when it holds nothing.
fn text<'r>(row: &'r rusqlite::Row, at: usize) -> Result<&'r str, Reason> {
    let held = row.get_ref(at).ok().and_then(|value| value.as_str_or_null().ok());
    held.map(Option::unwrap_or_default).ok_or(Reason::StoreError)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn config() -> Config {
        let relation = |parent: Option<&str>, active: bool, predecessors: &[&str]| {
            json!({"label": "", "plain": false, "parent": parent, "symmetric": false, "active": active, "predecessors": predecessors})
        };
        serde_json::from_value(json!({
            "enabled": true, "derived_origins": [], "candidate": "candidate", "core": ["supports"], "core_prefix": "core.",
            "relations": {
                "supports": relation(None, true, &[]),
                "vault.guards": relation(Some("supports"), true, &["vault.keeps", "vault.kept"]),
                "vault.keeps": relation(None, false, &["vault.kept"]),
                "vault.kept": relation(None, false, &[]),
            },
            "aliases": {"backs": "supports", "holds": "vault.keeps"},
        }))
        .unwrap()
    }

    fn asked(names: &[&str]) -> Asked {
        let mut asked = Asked::default();
        asked.name(&json!(names)).unwrap();
        asked
    }

    /// A relation that a page still writes by an older key counts for the one that replaced it, and never the other way
    /// round.
    #[test]
    fn a_name_stands_for_its_kinds_and_for_what_it_replaced() {
        let config = config();
        let matched = |names: &[&str], key: &str| {
            let asked = asked(names);
            let plan = Plan::of(&asked, &config).unwrap();
            let parent = config.relation(key).and_then(|known| known.parent.as_deref());
            plan.matches(key, parent).map(|(via, key)| (via.shown(), plan.named(via, &key).map(|(name, _)| name).unwrap_or_default()))
        };
        let shown = |via, name: &str| Some((via, name.to_owned()));
        assert_eq!(matched(&["backs", "supports"], "supports"), shown("relation_type", "backs"));
        assert_eq!(matched(&["supports"], "vault.guards"), shown("parent_relation", "supports"));
        assert_eq!(matched(&["vault.guards"], "vault.kept"), shown("replacement", "vault.guards"));
        // One that is out of use brings nothing but itself. Python names the first that has the key behind it.
        assert_eq!(matched(&["holds"], "vault.kept"), None);
        assert_eq!(matched(&["holds", "vault.guards"], "vault.kept"), shown("replacement", "holds"));
        assert_eq!(matched(&["vault.guards"], "supports"), None);
    }

    /// The store keeps what a page wrote, so a spelling that is left out loses the pages that use it.
    #[test]
    fn every_spelling_that_can_match_is_looked_for() {
        let (config, asked) = (config(), asked(&["supports"]));
        let mut labels: Vec<String> = Plan::of(&asked, &config).unwrap().labels(&config).unwrap().into_iter().collect();
        labels.sort();
        assert_eq!(labels, ["backs", "core.supports", "supports", "vault.guards"]);
    }

    /// Edges come in no order, and each replaces a page's edge only when it comes before it.
    #[test]
    fn an_edge_that_holds_comes_before_one_that_ended_and_then_the_better_match() {
        let mut places: Vec<Place> = vec![
            (true, Via::Relation, "Bell", 1), (false, Via::Parent, "Bell", 2), (false, Via::Relation, "Shed", 3),
            (false, Via::Relation, "Bell", 9), (false, Via::Relation, "Bell", 4), (false, Via::Replacement, "Bell", 5),
        ];
        places.sort();
        assert_eq!(places.iter().map(|place| place.3).collect::<Vec<_>>(), [4, 9, 3, 5, 2, 1]);
    }

    #[test]
    fn a_name_that_no_registry_has_goes_to_python() {
        for names in [&["moors"][..], &["supports", ""], &["core.guards"]] {
            assert_eq!(Plan::of(&asked(names), &config()).err(), Some(Reason::ArgsUnported), "{names:?}");
        }
        for wrong in [json!("supports"), json!([1]), json!(vec!["supports"; 65]), json!(["a".repeat(2049)])] {
            assert_eq!(Asked::default().name(&wrong), Err(Reason::ArgsUnported), "{wrong}");
        }
        assert_eq!(Asked::default().turn(&json!("both")), Err(Reason::ArgsUnported));
    }
}
