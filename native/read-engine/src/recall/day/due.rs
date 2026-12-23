//! What is due on a page that the turn reached (`due_state.for_activation`).
//!
//! Python still finds the due rows. The due state is in the worker's memory alone, and it comes from derivations that
//! have no port, so the engine asks for the rows of all the reached pages in the middle of the recall (`ask.rs`), and
//! the other parts go on meanwhile. The rows have to come from the store before Python's own core can go.

use std::cell::RefCell;
use std::collections::BTreeMap;
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::{json, Value};

use super::super::anchors::Anchor;
use super::super::asked::Asked;
use super::super::parts::{Draft, Part};
use super::super::Recall;
use super::records::reach::{leads, text};
use crate::json::J;
use crate::protocol::{Reason, Record};

/// The worker's question for the due rows of some pages (`read_engine_recall_day.answers`).
const QUESTION: &str = "due_rows";
/// How long a recall may take for the rows, from its question on.
const WAIT: Duration = Duration::from_millis(150);
/// `vault_store.read.AUDIT_ROWS_PER_READ`: the most changes that are followed one by one.
const FOLLOWED: usize = 1024;

/// The pages that the turn reached, each with the reference of the lead that reached it.
#[derive(Default)]
struct Reached {
    /// The leads' own pages. What is due on one of them goes first.
    leads: BTreeMap<String, String>,
    linked: BTreeMap<String, String>,
}

#[derive(Deserialize)]
struct Answer {
    /// The commit that the due state covers. None when the worker holds no whole one.
    covers: Option<Covers>,
    /// The first row of each page, in the worker's order.
    rows: Vec<Row>,
}

#[derive(Deserialize)]
struct Covers {
    store: String,
    audit: i64,
    txn: i64,
}

#[derive(Deserialize)]
struct Row {
    path: String,
    #[serde(rename = "ref")]
    reference: String,
    fingerprint: J,
    id: J,
    category: J,
    due_since: J,
}

#[derive(Default)]
struct Due(RefCell<Option<(Reached, Instant)>>);

pub fn admit(_asked: &Asked, _sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::<Due>::default())
}

impl Part for Due {
    fn begin(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let reached = Reached::of(recall, draft);
        let paths: Vec<&String> = reached.linked.keys().chain(reached.leads.keys()).collect();
        if paths.is_empty() {
            return Ok(());
        }
        let asked = Instant::now();
        if !recall.client.ask(QUESTION, json!({"paths": paths}))? {
            return Err(Reason::DueRowsLate);
        }
        *self.0.borrow_mut() = Some((reached, asked));
        Ok(())
    }

    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let Some((reached, asked)) = self.0.take() else {
            return Ok(());
        };
        let Some(answer) = recall.client.answer::<Answer>(asked + WAIT)? else {
            return Err(recall.reader.control.stop_reason().unwrap_or(Reason::DueRowsLate));
        };
        if !answer.covers.map_or(Ok(false), |covers| covers.reach(recall))? {
            return Err(Reason::DueStateBehind);
        }
        let due = [&reached.leads, &reached.linked]
            .into_iter()
            .find_map(|pages| answer.rows.iter().find_map(|row| Some((row, pages.get(&row.path)?))));
        let Some((row, lead)) = due else {
            return Ok(());
        };
        let revision = match recall.pages.revision(&row.path) {
            // A collection's manifest has no revision among the pages.
            Err(Reason::PageUnported) => recall.generation(&row.path)?,
            revision => revision?,
        };
        let (path, unit) = (row.path.clone(), row.reference.clone());
        draft.records.push(Record { path, unit, revision, fragment: String::new() });
        let item = J::obj([
            ("ref", J::str(row.reference.as_str())),
            ("fingerprint", row.fingerprint.clone()),
            ("id", row.id.clone()),
            ("category", row.category.clone()),
            ("due_since", row.due_since.clone()),
            ("anchor", J::str(lead.as_str())),
        ]);
        draft.put("relevant_due_refs", J::Arr(vec![item]))
    }
}

impl Reached {
    /// `due_state.relevant_material` and `_lead_neighbourhoods`: a packet in the maps mode names its leads in the turn
    /// slice alone.
    fn of(recall: &Recall, draft: &Draft) -> Reached {
        let mut reached = Reached::default();
        if draft.get("abstained") == Some(&J::Bool(true)) {
            return reached;
        }
        for item in leads(draft) {
            let resolved = [text(item, "status"), text(item, "match")].contains(&Some("resolved"));
            let Some(lead) = text(item, "ref").filter(|lead| resolved && !lead.is_empty()) else {
                continue;
            };
            let path = text(item, "path").unwrap_or_default();
            let last = |named: &dyn Fn(&Anchor) -> bool| {
                recall.anchors.rows.iter().rev().find(|row| named(row))
            };
            let row = last(&|row| row.reference.as_deref() == Some(lead))
                .or_else(|| last(&|row| !path.is_empty() && row.path == path));
            for page in row.into_iter().flat_map(|row| &row.neighbourhood) {
                reached.linked.entry(page.clone()).or_insert_with(|| lead.to_owned());
            }
            if !path.is_empty() {
                reached.leads.insert(path.to_owned(), lead.to_owned());
            }
        }
        // A lead's own page is named for that lead, also when another lead links it.
        reached.linked.retain(|page, _| !reached.leads.contains_key(page));
        reached
    }
}

impl Covers {
    /// Whether the due state holds every commit of this snapshot that can change it (`due_state_queue._start_check`).
    /// A due state that is ahead is Python's own answer too.
    fn reach(&self, recall: &Recall) -> Result<bool, Reason> {
        let (conn, fail) = (recall.reader.conn, recall.reader.fail(Reason::StoreError));
        let (store, txn): (String, i64) = conn
            .prepare_cached(
                "SELECT (SELECT value FROM store_meta WHERE key = 'store_id') || ':' \
                 || (SELECT value FROM store_meta WHERE key = 'instance_id'), COALESCE(MAX(txn_id), 0) FROM txns",
            )
            .and_then(|mut statement| statement.query_row([], |row| Ok((row.get(0)?, row.get(1)?))))
            .map_err(&fail)?;
        if self.store != store || self.txn < txn {
            return Ok(false);
        }
        let mut statement = conn
            .prepare_cached("SELECT path, from_path FROM store_audit WHERE seq > ? ORDER BY seq LIMIT ?")
            .map_err(&fail)?;
        let changed = statement
            .query_map((self.audit, FOLLOWED as i64 + 1), |row| Ok([row.get(0)?, row.get(1)?]))
            .and_then(Iterator::collect::<Result<Vec<[Option<String>; 2]>, _>>)
            .map_err(&fail)?;
        let page = |path: &String| path.to_ascii_lowercase().ends_with(".md");
        let harmless = |paths: &[Option<String>; 2]| paths[0].is_some() && !paths.iter().flatten().any(page);
        Ok(changed.len() <= FOLLOWED && changed.iter().all(harmless))
    }
}
