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

/// What the names mean (`traversal_profiles.relation_query_plan`).
struct Plan<'a> {
    config: &'a Config,
    /// Each name as the caller wrote it, with the key and the entry that it stands for.
    asked: Vec<(&'a str, String, &'a Relation)>,
    exact: HashSet<String>,
    replaced: HashSet<String>,
}

impl<'a> Plan<'a> {
    /// Python answers a name that no registry has with the nearest ones, so such a search goes there.
    fn of(asked: &'a Asked, config: &'a Config) -> Result<Plan<'a>, Reason> {
        let mut plan = Plan { config, asked: Vec::new(), exact: HashSet::new(), replaced: HashSet::new() };
        for name in &asked.names {
            let key = config.meaning(name).ok().flatten().ok_or(Reason::ArgsUnported)?;
            let known = config.relation(&key).ok_or(Reason::ArgsUnported)?;
            if known.active {
                plan.replaced.extend(known.predecessors.iter().cloned());
            }
            plan.exact.insert(key.clone());
            plan.asked.push((name, key, known));
        }
        plan.replaced.retain(|key| !plan.exact.contains(key));
        Ok(plan)
    }

    /// The ways to write a relation that can match (`epistemic_graph._relation_labels`).
    fn labels(&self) -> Result<HashSet<String>, Reason> {
        let mut labels: HashSet<String> = self.exact.union(&self.replaced).cloned().collect();
        let shipped: Vec<String> = labels.iter().filter_map(|key| self.config.prefixed(key)).collect();
        labels.extend(shipped);
        for label in self.config.spellings() {
            let Some(key) = self.config.meaning(label)? else { continue };
            let parent = self.config.relation(&key).and_then(|known| known.parent.as_deref());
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
        let stands = |known: &Relation, resolved: &str| match via {
            Via::Replacement => known.predecessors.iter().any(|held| held == key),
            Via::Relation | Via::Parent => resolved == key,
        };
        let found = self.asked.iter().find(|(_, resolved, known)| stands(known, resolved));
        found.map(|(name, resolved, _)| ((*name).to_owned(), resolved.clone()))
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
}

impl Match {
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

/// A stored edge that can match, between the pages of its two nodes.
struct Row {
    rowid: i64,
    /// The page that wrote it.
    source: String,
    from: String,
    to: String,
    relation: Option<String>,
    parent: Option<String>,
    /// What the page wrote, of an edge whose meaning is decided when it is read.
    written: Option<Written>,
}

/// The pages that qualify, each by the first edge that matches best. One that still holds comes before one that ended.
pub fn pages(
    reader: &Reader,
    config: &Config,
    vocabulary: &units::Vocabulary,
    today: (u32, u32, u32),
    asked: &Asked,
    pages: &Pages,
) -> Result<HashMap<String, Match>, Reason> {
    let plan = Plan::of(asked, config)?;
    if !config.enabled {
        return Err(Reason::RegistrySkew);
    }
    // Such a page may state a relation that its rows do not hold yet, or no longer state one that they hold.
    if !pages.behind()?.is_empty() {
        return Err(Reason::DerivationBehind);
    }
    let rows = rows(reader, &plan)?;
    if rows.len() > SURVEYED {
        pages.survey()?;
    }
    let mut proposed = Proposed::new(reader, config, vocabulary, today);
    let mut matched = Vec::new();
    for mut row in rows {
        let written = row.written.take();
        let candidate = written.is_some();
        let meant = match written {
            Some(written) => proposed.read(&row.source, written)?,
            None => row.relation.take().map(|relation| Meant { relation, ..Meant::default() }),
        };
        let Some(meant) = meant.filter(|meant| !meant.relation.is_empty()) else { continue };
        let known = config.relation(&meant.relation);
        let parent = if candidate { known.and_then(|known| known.parent.clone()) } else { row.parent.take() };
        let Some((via, key)) = plan.matches(&meant.relation, parent.as_deref()) else { continue };
        // The meaning of an edge that was decided when it was stored is the shipped one, whatever the vault adds.
        let shipped = config.shipped(&meant.relation);
        let family = parent.is_some_and(|key| plan.exact.contains(&key) && config.shipped(&key));
        if !candidate && !family && (via == Via::Parent || !shipped) {
            continue;
        }
        let symmetric = known.is_some_and(|known| known.symmetric) && (candidate || shipped);
        matched.push((via, key, symmetric, meant, row));
    }
    matched.sort_by(|(one, .., first), (next, .., second)| {
        (one, &first.source, first.rowid).cmp(&(next, &second.source, second.rowid))
    });
    let mut found: HashMap<String, Match> = HashMap::new();
    for (via, key, symmetric, meant, row) in matched {
        if row.from == row.to || !admitted(pages, &row.from)? || !admitted(pages, &row.to)? {
            continue;
        }
        // The hit and its counterpart are the pages that the reply hands to the door.
        if row.source != row.from && row.source != row.to {
            return Err(Reason::PageUnported);
        }
        let ends = [
            (Direction::Outbound, "outbound", &row.from, &row.to),
            (Direction::Inbound, "inbound", &row.to, &row.from),
        ];
        for (direction, shown, page, counterpart) in ends {
            let counts = symmetric || asked.direction == Direction::Any || asked.direction == direction;
            if !counts || found.get(page).is_some_and(|held| !held.ended || meant.ended) {
                continue;
            }
            found.insert(page.clone(), Match {
                relation: meant.relation.clone(),
                direction: shown,
                counterpart: counterpart.clone(),
                via,
                named: plan.named(via, &key),
                dates: meant.dates.clone(),
                ended: meant.ended,
            });
        }
    }
    Ok(found)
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

/// The edges that a page wrote and that can match (`epistemic_graph._relation_candidates`).
fn rows(reader: &Reader, plan: &Plan) -> Result<Vec<Row>, Reason> {
    let list = |held: Vec<&String>| serde_json::to_string(&held).map_err(|_| Reason::StoreError);
    let labels = plan.labels()?;
    let direct = list(plan.exact.union(&plan.replaced).collect())?;
    let parents = list(plan.exact.iter().collect())?;
    let labels = list(labels.iter().collect())?;
    let derived = list(plan.config.derived_origins.iter().collect())?;
    reader
        .conn
        .prepare_cached(
            "SELECT e.rowid, e.source_path, s.path, d.path, e.relation_type, e.parent_relation, \
             e.registry_status = ?4, e.raw_relation, CASE WHEN e.registry_status = ?4 THEN e.metadata END \
             FROM graph_edges e JOIN graph_nodes s ON s.node_key = e.src_key JOIN graph_nodes d ON d.node_key = e.dst_key \
             WHERE e.rowid IN (\
             SELECT rowid FROM graph_edges WHERE relation_type IN (SELECT value FROM json_each(?1)) \
             UNION SELECT rowid FROM graph_edges WHERE parent_relation IN (SELECT value FROM json_each(?2)) \
             UNION SELECT rowid FROM graph_edges \
             WHERE registry_status = ?4 AND raw_relation IN (SELECT value FROM json_each(?3))) \
             AND e.origin NOT IN (SELECT value FROM json_each(?5))",
        )
        .and_then(|mut statement| {
            let text = |row: &rusqlite::Row, at: usize| row.get::<_, Option<String>>(at).map(Option::unwrap_or_default);
            let rows = statement.query_map([&direct, &parents, &labels, &plan.config.candidate, &derived], |row| {
                let candidate = row.get::<_, Option<bool>>(6)?.unwrap_or_default();
                Ok(Row {
                    rowid: row.get(0)?,
                    source: text(row, 1)?,
                    from: text(row, 2)?,
                    to: text(row, 3)?,
                    relation: row.get(4)?,
                    parent: row.get(5)?,
                    written: if candidate { Some(Written { raw: text(row, 7)?, metadata: text(row, 8)? }) } else { None },
                })
            })?;
            rows.collect()
        })
        .map_err(reader.fail(Reason::StoreError))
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
        let mut labels: Vec<String> = Plan::of(&asked, &config).unwrap().labels().unwrap().into_iter().collect();
        labels.sort();
        assert_eq!(labels, ["backs", "core.supports", "supports", "vault.guards"]);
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
