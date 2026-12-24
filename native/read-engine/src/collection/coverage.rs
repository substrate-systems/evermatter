//! What a collection holds beside its rows: the writes that wait for the owner, the pages that wait for a row, and the
//! views that wait for their publication (`coverage` and `projection` of an inspection).

use serde::Deserialize;

use super::contract::Contract;
use super::{proof, whole, Collection, Inspection};
use crate::browse::history::History;
use crate::json::J;
use crate::protocol::Reason;

/// `due_state.collection_observation_coverage` for the collection that the call names, with the store's last commit
/// that Python counted at.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Observations {
    collection_id: String,
    revision: Option<i64>,
    complete: bool,
    measured: bool,
    unreflected: Vec<String>,
    pending: Vec<String>,
}

/// The rows of `held_candidates` that belong to one collection.
pub(super) struct Held {
    /// How many there are, and the first of them as the reply shows them.
    total: usize,
    shown: Vec<J>,
    /// The code of each correction of a view.
    pub(super) corrections: Vec<String>,
}

impl Inspection<'_> {
    pub(super) fn held(&self, collection: &Collection) -> Result<Held, Reason> {
        let mut statement = self
            .conn
            .prepare(
                "SELECT held_id,updated_at,candidate_json,diagnostics_json,kind='write-refusal',code,\
                 quarantined,governance_json \
                 FROM held_candidates WHERE collection_id=? ORDER BY held_id",
            )
            .map_err(|error| self.failed(error))?;
        let mut rows = statement.query([&collection.id]).map_err(|error| self.failed(error))?;
        let mut held = Held { total: 0, shown: Vec::new(), corrections: Vec::new() };
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            self.live()?;
            type Read = (String, Option<String>, Option<String>, Option<String>, bool, Option<String>, bool, Option<String>);
            let read = || -> rusqlite::Result<Read> {
                Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?, row.get(6)?, row.get(7)?))
            };
            let (id, at, candidate, diagnostics, refused, code, quarantined, labels) = read().map_err(|error| self.failed(error))?;
            // A class of its own or a quarantine can keep a row from a reader, which Python decides.
            if quarantined || !labels.is_some_and(|labels| plain(&labels)) {
                return Err(Reason::Governance);
            }
            if !refused {
                held.corrections.push(code.ok_or(Reason::CollectionShape)?);
            }
            held.total += 1;
            if held.shown.len() < self.state.limits.held {
                let parsed = |text: Option<String>| text.and_then(|text| J::from_canonical(&text));
                let action = match parsed(candidate) {
                    Some(candidate @ J::Obj(_)) => candidate.get("action").cloned().unwrap_or(J::str("update")),
                    _ => return Err(Reason::CollectionShape),
                };
                let said = parsed(diagnostics).and_then(|found| said(&found)).ok_or(Reason::CollectionShape)?;
                held.shown.push(J::obj([
                    ("held_id", J::Str(id)),
                    ("held_at", at.map_or(J::Null, J::Str)),
                    ("attempted_action", action),
                    ("diagnostics", J::Str(said)),
                ]));
            }
        }
        Ok(held)
    }

    /// How many views of the collection wait for their publication. The path of a view gives no page away here: only
    /// the count is shown.
    pub(super) fn pending(&self, collection: &Collection, store: &proof::Identity) -> Result<usize, Reason> {
        let histories = self.pending_histories(collection, store)?;
        let pending: i64 = self
            .conn
            .query_row(
                "SELECT COUNT(*) FROM projection_state p WHERE p.collection_id=?1 AND p.state='pending' \
                 AND (p.kind IN ('manifest','log','summary') OR (p.kind='held' AND EXISTS \
                 (SELECT 1 FROM held_candidates h WHERE h.collection_id=?1 AND h.view_path=p.path)))",
                [&collection.id],
                |row| row.get(0),
            )
            .map_err(|error| self.failed(error))?;
        usize::try_from(pending).map(|pending| pending + histories).map_err(|_| Reason::StoreError)
    }

    /// How many pages of the history wait with other bytes than the published ones. A save queues a page also where
    /// it then reads as before, and that one does not count. No page gets a record of its own: Python decides its
    /// release here by the manifest, which has one, and the door would hold back the old file that still stands there.
    fn pending_histories(&self, collection: &Collection, store: &proof::Identity) -> Result<usize, Reason> {
        let waiting: Vec<(String, Option<String>)> = self
            .conn
            .prepare(
                "SELECT path,published_sha256 FROM projection_state \
                 WHERE collection_id=? AND state='pending' AND kind='history' ORDER BY path",
            )
            .and_then(|mut found| found.query_map([&collection.id], |row| Ok((row.get(0)?, row.get(1)?)))?.collect())
            .map_err(|error| self.failed(error))?;
        if waiting.is_empty() {
            return Ok(0);
        }
        let history = History { conn: self.conn, control: self.control, controls: &self.state.controls, store };
        let pages = history.pages(&collection.id)?;
        let mut counted = 0;
        for (path, published) in waiting {
            // A page that the history does not have, which Python leaves out, goes back.
            let digest = pages.digest(&path).ok_or_else(|| self.unread())?;
            counted += usize::from(published.as_deref() != Some(digest));
        }
        Ok(counted)
    }

    /// The `coverage` of an inspection (`record_governance.observation_coverage`).
    pub(super) fn coverage(&self, collection: &Collection, contract: &Contract, held: &Held) -> Result<J, Reason> {
        let counted = self.state.observations.as_ref().ok_or(Reason::NameUnresolved)?;
        // Another collection can have taken the title meanwhile, and a row that was saved since then can hold a page
        // that Python counted as one without a row.
        if counted.collection_id != collection.id || counted.revision.is_none() || counted.revision != self.revision {
            return Err(Reason::DueStateBehind);
        }
        let compared = contract.profile == self.state.compared;
        let unknown = if compared && !contract.claimed {
            Some("no_declaration")
        } else if compared && !counted.measured {
            Some("not_measured")
        } else if compared && !counted.complete {
            Some("incomplete")
        } else {
            None
        };
        let state = match unknown {
            _ if held.total > 0 => "blocked",
            Some(_) => "unknown",
            None if counted.unreflected.is_empty() => "complete",
            None => "partial",
        };
        let number = |pages: &[String]| unknown.map_or_else(|| whole(pages.len()), |_| J::Null);
        let named = |pages: &[String]| {
            J::Arr(pages.iter().take(self.state.limits.observations).map(|page| J::str(page.as_str())).collect())
        };
        let mut shown = vec![
            ("committed", whole(self.count("items", &collection.id)?)),
            ("held", whole(held.total)),
            ("unreadable", J::Int(0)),
            ("held_refs", J::Arr(held.shown.clone())),
            ("unreflected", number(&counted.unreflected)),
            ("unreflected_refs", named(&counted.unreflected)),
            ("pending", number(&counted.pending)),
            ("pending_refs", named(&counted.pending)),
            ("state", J::str(state)),
        ];
        let why = match unknown.filter(|_| held.total == 0) {
            None => None,
            Some(reason) => {
                let text = self.state.unknown.get(reason).ok_or(Reason::RegistrySkew)?;
                Some(J::from_compact(text).ok_or(Reason::BadFrame)?)
            }
        };
        if let Some(J::Obj(members)) = &why {
            shown.extend(members.iter().map(|(name, value)| (name.as_str(), value.clone())));
        }
        Ok(J::obj(shown))
    }
}

/// Whether the labels of a held row are the three lists that Python reads, without a class (`governance._metadata`).
fn plain(labels: &str) -> bool {
    let Some(J::Obj(lists)) = J::from_canonical(labels) else { return false };
    let texts = |list: &J| matches!(list, J::Arr(items) if items.iter().all(|item| matches!(item, J::Str(_))));
    lists.iter().map(|(name, _)| name.as_str()).eq(["classes", "projects", "tags"])
        && matches!(&lists[0].1, J::Arr(items) if items.is_empty())
        && lists.iter().all(|(_, list)| texts(list))
}

/// `record_governance._diagnostics_summary`. None for a shape that Python would write in its own notation.
fn said(diagnostics: &J) -> Option<String> {
    let J::Arr(found) = diagnostics else { return None };
    let Some(first) = found.first() else { return Some(String::new()) };
    let member = |entry: &J, name: &str| match (entry, entry.get(name)) {
        (J::Obj(_), None) => Some(String::new()),
        (J::Obj(_), Some(J::Str(text))) => Some(text.clone()),
        _ => None,
    };
    let codes = found.iter().map(|entry| member(entry, "code")).collect::<Option<Vec<_>>>()?;
    let code = &codes[0];
    if code == "SCHEMA_UNKNOWN_FIELD" {
        let undeclared = codes.iter().filter(|other| *other == code).count();
        return Some(format!("{code}: {undeclared} undeclared fields"));
    }
    let more = if found.len() > 1 { format!(" (+{} more)", found.len() - 1) } else { String::new() };
    Some(format!("{code}: {}{more}", member(first, "field")?))
}

#[cfg(test)]
mod tests {
    use super::said;
    use crate::json::J;

    #[test]
    fn a_held_write_is_told_by_its_first_field_and_never_by_an_undeclared_name() {
        let told = |text: &str| said(&J::from_canonical(text).unwrap());
        assert_eq!(told("[]").as_deref(), Some(""));
        assert_eq!(told(r#"[{"code":"A","field":"shelf"}]"#).as_deref(), Some("A: shelf"));
        assert_eq!(told(r#"[{"code":"A","field":"shelf"},{"code":"B"},{"code":"C"}]"#).as_deref(), Some("A: shelf (+2 more)"));
        let undeclared = r#"[{"code":"SCHEMA_UNKNOWN_FIELD","field":"zinc"},{"code":"B"},{"code":"SCHEMA_UNKNOWN_FIELD"}]"#;
        assert_eq!(told(undeclared).as_deref(), Some("SCHEMA_UNKNOWN_FIELD: 2 undeclared fields"));
        assert_eq!(told(r#"[{"code":7}]"#), None);
        assert_eq!(told("{}"), None);
    }
}
