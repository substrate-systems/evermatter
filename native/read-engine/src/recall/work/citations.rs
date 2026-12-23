//! The rows and plan items that cite the pages which lead a turn (`commands._cite_packet_leads`).

use serde::Deserialize;
use serde_json::Value;

use crate::citations::Citations;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::canonical_uuid;
use crate::recall::asked::Asked;
use crate::recall::handed::Ledgers;
use crate::recall::parts::{self, Draft, Part};
use crate::recall::{pyjson, Recall};

/// `page_citations.RECALL_HITS` and `RECALL_CITATIONS`.
const LEADS: usize = 10;
const LISTED: usize = 3;
/// `page_citations._HIT_ITEM`: what a lead keeps of a citation.
const KEPT: [&str; 4] = ["ref", "label", "collection_title", "field"];
/// The reference of a page (`memory_refs`).
const PAGE: &str = "evermatter://memory/";

/// `read_engine_recall_work._citations`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Cited {
    /// Whether the worker holds a corpus that tells which page an identity names. Python gives no number without one.
    corpus: bool,
}

pub fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(parts::rules::<Cited>(sent)?))
}

/// The id of the page that a lead of the turn slice serves.
fn page(lead: &J) -> Option<&str> {
    match lead.get("ref") {
        Some(J::Str(reference)) => reference.strip_prefix(PAGE).filter(|id| canonical_uuid(id)),
        _ => None,
    }
}

fn leads(slice: &mut J) -> Option<&mut Vec<J>> {
    let J::Obj(entries) = slice else { return None };
    entries.iter_mut().find_map(|(key, value)| match value {
        J::Arr(items) if key == "items" => Some(items),
        _ => None,
    })
}

/// Whether the id names one page and no other. Python tells of no citation where it does not.
fn sole(recall: &Recall, id: &str) -> Result<bool, Reason> {
    let read = || -> rusqlite::Result<Vec<String>> {
        let mut statement = recall
            .reader
            .conn
            .prepare_cached("SELECT path FROM identities WHERE status='valid' AND exomem_id=? LIMIT 2")?;
        let paths = statement.query_map([id], |row| row.get(0))?.collect();
        paths
    };
    let paths = read().map_err(recall.reader.fail(Reason::StoreError))?;
    Ok(matches!(paths.as_slice(), [_]))
}

impl Part for Cited {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let ids: Vec<Option<String>> = match draft.get("turn_slice").and_then(|slice| slice.get("items")) {
            Some(J::Arr(items)) => items.iter().take(LEADS).map(|lead| page(lead).map(str::to_owned)).collect(),
            _ => return Ok(()),
        };
        if ids.iter().all(Option::is_none) {
            return Ok(());
        }
        if !self.corpus {
            return Err(Reason::Citations);
        }
        let citations = Citations::open(recall.reader.conn, recall.control)?;
        for (at, id) in ids.iter().enumerate() {
            let Some(id) = id else { continue };
            // The ledger of a lead lists the rows of these fields already.
            let ledgers = draft.held::<Ledgers>()?.0.get(&format!("{PAGE}{id}")).cloned().unwrap_or_default();
            let apart = |collection: &str, field: &str| !ledgers.contains(&(collection.to_owned(), field.to_owned()));
            let (count, items, records) = citations.first(id, LISTED, apart)?;
            if count > 0 && !sole(recall, id)? {
                return Err(Reason::Citations);
            }
            let count = ("cited_by_count".to_owned(), J::Int(count));
            let whole = (!items.is_empty()).then(|| {
                let kept = items.iter().map(|item| {
                    let of = |key: &str| item.iter().find(|(name, _)| name == key).map(|(name, value)| (name.clone(), value.clone()));
                    J::Obj(KEPT.iter().filter_map(|key| of(key)).collect())
                });
                vec![count.clone(), ("cited_by".to_owned(), J::Arr(kept.collect()))]
            });
            // The citations first, then the count alone, then nothing.
            for (added, records) in whole.map(|whole| (whole, records)).into_iter().chain([(vec![count], Vec::new())]) {
                let size = pyjson::sorted(&J::Obj(added.clone()))?.len() as i64;
                if draft.used + size > draft.limit {
                    continue;
                }
                if let Some(J::Obj(lead)) =
                    draft.get_mut("turn_slice").and_then(leads).and_then(|leads| leads.get_mut(at))
                {
                    lead.extend(added);
                }
                draft.used += size;
                draft.records.extend(records);
                break;
            }
        }
        Ok(())
    }
}
