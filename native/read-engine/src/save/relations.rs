//! The rows of a save's relations and of the units that they join (`relationships.apply`, `unit_anchors.land`).

use std::collections::BTreeSet;

use rusqlite::{params, Connection, ErrorCode, OptionalExtension, Row};

use super::canonical::{Image, Stamp};
use super::Refusal;
use crate::model::{End, Landing, Placement, RelationChange, Unit};
use crate::protocol::Reason;

/// Store `change`, and return the pages at the ends of its relations, in the order of their paths.
pub fn apply(tx: &Connection, change: &RelationChange, stamp: &Stamp, reason: &str) -> Result<Vec<String>, Refusal> {
    unchanged(tx, change)?;
    for unit in &change.units {
        register(tx, unit)?;
    }
    for retired in &change.retired {
        let end = "UPDATE store_relationships SET retired_revision = ?1 WHERE id = ?2 AND retired_revision IS NULL";
        if tx.execute(end, params![stamp.revision, retired.id.0])? != 1 {
            return Err(Refusal::Conflict);
        }
    }
    for relation in &change.added {
        let (unit, page, page_ref) = match &relation.target {
            End::Unit(unit) => (Some(&unit.0), None, None),
            End::Page { page, page_ref } => (None, Some(page.as_str()), page_ref.as_ref()),
        };
        tx.execute(
            "INSERT INTO store_relationships(id, source_unit_id, relation_type, target_unit_id, target_page_path, \
             target_page_ref, created_revision) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            params![relation.id.0, relation.source.0, relation.label, unit, page, page_ref, stamp.revision],
        )
        .map_err(taken)?;
    }
    let reason = change.reason.as_deref().unwrap_or(reason);
    let history = change.added.iter().map(|relation| (&relation.id, "add", None)).chain(change.retired.iter().map(
        |retired| (&retired.id, if retired.successor.is_some() { "supersede" } else { "retire" }, retired.successor.as_ref()),
    ));
    let mut pages = BTreeSet::new();
    for (id, action, successor) in history {
        tx.execute(
            "INSERT INTO store_relationship_history(relationship_id, revision, action, actor, reason, at, \
             successor_id) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            params![id.0, stamp.revision, action, change.actor, reason, stamp.at, successor.map(|id| &id.0)],
        )
        .map_err(taken)?;
        let ends = "SELECT p.path FROM store_relationships r JOIN store_unit_ids s ON s.id = r.source_unit_id \
                    LEFT JOIN store_unit_ids t ON t.id = r.target_unit_id JOIN store_pages p \
                    ON p.path IN (s.parent_path, COALESCE(t.parent_path, r.target_page_path)) WHERE r.id = ?1";
        for page in tx.prepare(ends)?.query_map([&id.0], |row| row.get(0))? {
            pages.insert(page?);
        }
    }
    Ok(pages.into_iter().collect())
}

/// Give each landed unit its identity, or find the one that its place has, and let the older references find it.
pub fn land(tx: &Connection, landings: &[Landing], images: &[Image]) -> Result<(), Refusal> {
    for landing in landings {
        let place = placed(&landing.unit)?;
        if !images.iter().any(|image| image.page == place.page) {
            return Err(Refusal::Conflict); // the reference would lead to an anchor that no page shows
        }
        let at = "SELECT id FROM store_unit_ids WHERE parent_path = ?1 AND anchor = ?2 \
                  AND COALESCE(parent_ref, '') = COALESCE(?3, '')";
        let held: Option<String> =
            tx.query_row(at, params![place.page.as_str(), place.anchor, place.page_ref], |row| row.get(0)).optional()?;
        let id = match held {
            Some(id) => id,
            None => {
                register(tx, &landing.unit)?;
                landing.unit.id.0.clone()
            }
        };
        for old in &landing.old_refs {
            let alias = "INSERT INTO store_unit_aliases(old_ref, unit_id) VALUES (?1, ?2) ON CONFLICT(old_ref) DO NOTHING";
            tx.execute(alias, [old, &id])?;
            tx.execute("DELETE FROM store_unit_anchor_requests WHERE unit_ref = ?1", [old])?;
        }
    }
    Ok(())
}

/// Refuse a change that was decided on relations which another save has changed since.
fn unchanged(tx: &Connection, change: &RelationChange) -> Result<(), Refusal> {
    let since = "SELECT EXISTS(SELECT 1 FROM store_relationships WHERE source_unit_id = ?1 AND retired_revision IS NULL \
                 AND created_revision > ?2) OR EXISTS(SELECT 1 FROM store_relationships WHERE source_unit_id = ?1 \
                 AND retired_revision > ?2) OR EXISTS(SELECT 1 FROM store_relationships WHERE target_unit_id = ?1 \
                 AND retired_revision IS NULL AND created_revision > ?2)";
    for unit in &change.seen {
        if tx.query_row(since, params![unit.0, change.seen_at], |row: &Row| row.get(0))? {
            return Err(Refusal::Conflict);
        }
    }
    Ok(())
}

fn placed(unit: &Unit) -> Result<&Placement, Refusal> {
    unit.placed().ok_or(Refusal::Engine(Reason::NotPorted))
}

fn register(tx: &Connection, unit: &Unit) -> Result<(), Refusal> {
    let place = placed(unit)?;
    let add = "INSERT INTO store_unit_ids(id, parent_path, parent_ref, anchor) VALUES (?1, ?2, ?3, ?4)";
    tx.execute(add, params![unit.id.0, place.page.as_str(), place.page_ref, place.anchor]).map_err(taken)?;
    Ok(())
}

/// Another save took the place or made the relation, or removed what the relation needs.
fn taken(error: rusqlite::Error) -> Refusal {
    match error.sqlite_error_code() {
        Some(ErrorCode::ConstraintViolation) => Refusal::Conflict,
        _ => error.into(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{PageRef, Relation, RelationId, Retirement, UnitId};

    const PAGE: &str = "Notes/A.md";

    fn unit(id: &str) -> Unit {
        let place = Placement { page: PageRef::new(PAGE).unwrap(), anchor: id.into(), page_ref: None };
        Unit { id: UnitId(id.into()), placements: vec![place] }
    }

    /// The new claim `new` replaces `old`, decided on the store's revision 3.
    fn replaces(new: &str, old: &str) -> RelationChange {
        RelationChange {
            actor: "owner".into(),
            reason: None,
            units: vec![unit(new)],
            added: vec![Relation {
                id: RelationId(format!("{new}-{old}")),
                source: UnitId(new.into()),
                label: "supersedes".into(),
                target: End::Unit(UnitId(old.into())),
            }],
            retired: Vec::new(),
            seen: vec![UnitId(new.into()), UnitId(old.into())],
            seen_at: 3,
        }
    }

    fn store() -> Connection {
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(
                "PRAGMA foreign_keys = ON; CREATE TABLE store_pages(path);
                 CREATE TABLE store_unit_ids(id TEXT PRIMARY KEY, parent_path, parent_ref, anchor);
                 CREATE UNIQUE INDEX place ON store_unit_ids(parent_path, anchor, COALESCE(parent_ref, ''));
                 CREATE TABLE store_relationships(id TEXT PRIMARY KEY, source_unit_id REFERENCES store_unit_ids(id),
                   relation_type, target_unit_id REFERENCES store_unit_ids(id), target_page_path, target_page_ref,
                   created_revision, retired_revision);
                 CREATE TABLE store_relationship_history(relationship_id, revision, action, actor, reason, at,
                   successor_id);",
            )
            .unwrap();
        store.execute("INSERT INTO store_pages VALUES (?1)", [PAGE]).unwrap();
        register(&store, &unit("old")).unwrap();
        store
    }

    fn save(store: &Connection, change: &RelationChange, revision: i64) -> Result<Vec<String>, Refusal> {
        let at = "2026-03-10T09:00:00Z".to_owned();
        let stamp = Stamp { revision, at_ns: 0, audited: at.clone(), at };
        apply(store, change, &stamp, "governed write: add_observation")
    }

    /// A save of relations alone moves no page's revision, so only this check sees it. Without it, two saves that were
    /// decided on one store would each make themselves the successor of the same claim.
    #[test]
    fn a_change_is_refused_when_the_relations_that_it_rests_on_moved() {
        let store = store();
        assert_eq!(save(&store, &replaces("first", "old"), 4), Ok(vec![PAGE.to_owned()]));
        assert_eq!(save(&store, &replaces("second", "old"), 5), Err(Refusal::Conflict));
        let read_again = RelationChange { seen_at: 4, ..replaces("third", "old") };
        assert_eq!(save(&store, &read_again, 6).map(|pages| pages.len()), Ok(1));

        let retire = RelationChange {
            retired: vec![Retirement { id: RelationId("first-old".into()), successor: None }],
            ..RelationChange { units: Vec::new(), added: Vec::new(), seen: Vec::new(), ..replaces("first", "old") }
        };
        assert_eq!(save(&store, &retire, 7).map(|pages| pages.len()), Ok(1));
        assert_eq!(save(&store, &retire, 8), Err(Refusal::Conflict), "it is retired already");
        // Another save took the anchor between the decision and the turn.
        assert_eq!(save(&store, &RelationChange { seen_at: 8, ..replaces("old", "old") }, 9), Err(Refusal::Conflict));
    }
}
