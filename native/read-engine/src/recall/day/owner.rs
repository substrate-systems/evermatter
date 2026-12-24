//! The page that the vault's owner marked as their own (`owner_identity.block_for_caller`, in its compact form).

use serde::Deserialize;
use serde_json::Value;

use super::super::asked::Asked;
use super::super::parts::{rules, Draft, Part};
use super::super::Recall;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::search::rank::registry_token;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    /// Whether the vault has the one field that marks a page.
    marked: bool,
    /// The spellings of the entity types whose pages may carry the mark (`EntityTypeRegistry.carries_self_mark`).
    types: Vec<String>,
    live: String,
    /// The most pages that the block names when several are marked.
    most: usize,
}

struct Claimant {
    path: String,
    title: String,
    reference: Option<String>,
}

pub fn admit(_asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<Rules>(sent)?))
}

impl Part for Rules {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let state = |state: &str| ("state", J::str(state));
        let Some(live) = self.live(recall)? else {
            return draft.put("owner_page", J::obj([state("unknown")]));
        };
        // Each page that the block names or counts.
        for page in &live {
            draft.records.push(Record {
                path: page.path.clone(),
                unit: page.reference.clone().unwrap_or_else(|| page.path.clone()),
                revision: recall.pages.revision(&page.path)?,
                fragment: page.title.clone(),
                whole: false,
            });
        }
        let named = |page: &Claimant, path: bool| {
            let reference = page.reference.as_ref().map(|reference| ("ref", J::str(reference.as_str())));
            let path = path.then(|| ("path", J::str(page.path.as_str())));
            [("title", J::str(page.title.as_str()))].into_iter().chain(path).chain(reference).collect::<Vec<_>>()
        };
        let block = match live.as_slice() {
            [] => J::obj([state("unidentified")]),
            [page] => J::obj([state("identified")].into_iter().chain(named(page, false))),
            pages => {
                let listed = pages.iter().take(self.most).map(|page| J::obj(named(page, true))).collect();
                let total = (pages.len() > self.most).then(|| ("pages_total", J::Int(pages.len() as i64)));
                J::obj([state("ambiguous"), ("pages", J::Arr(listed))].into_iter().chain(total))
            }
        };
        draft.put("owner_page", block)
    }
}

impl Rules {
    /// The marked pages that are current, by path. None when the rows do not say which are.
    fn live(&self, recall: &Recall) -> Result<Option<Vec<Claimant>>, Reason> {
        if !self.marked {
            return Ok(None);
        }
        let fail = recall.reader.fail(Reason::StoreError);
        let mut statement = recall
            .catalogue
            .prepare_cached(
                "SELECT path, title, ref, entity_type, lifecycle_class FROM entries WHERE self_mark = 1 ORDER BY path",
            )
            .map_err(&fail)?;
        let mut rows = statement.query([]).map_err(&fail)?;
        let (mut live, mut unclassed) = (Vec::new(), false);
        while let Some(row) = rows.next().map_err(&fail)? {
            let kind: String = row.get(3).map_err(&fail)?;
            if !self.types.contains(&registry_token(&kind)?) {
                continue;
            }
            match row.get::<_, Option<String>>(4).map_err(&fail)? {
                None => unclassed = true,
                Some(class) if class == self.live => live.push(Claimant {
                    path: row.get(0).map_err(&fail)?,
                    title: row.get(1).map_err(&fail)?,
                    reference: row.get::<_, Option<String>>(2).map_err(&fail)?.filter(|held| !held.is_empty()),
                }),
                Some(_) => {}
            }
        }
        Ok((!unclassed).then_some(live))
    }
}
