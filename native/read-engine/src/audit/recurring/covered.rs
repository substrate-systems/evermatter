//! The words that the collections of records already claim (`due_state._recompute_claims`, `due_state.released_targets`).

use std::collections::BTreeSet;

use crate::note::routing::Basis;
use crate::protocol::Reason;
use crate::records::{Collection, Kept};
use crate::save::Refusal;
use crate::yaml::Y;

use super::super::outcomes::claims::{self, Target, MATCH};
use super::super::outcomes::{self, Shelf, RECORDS};

/// Every claim of each collection that takes pages: one that names enough words, or that says which pages are its own.
pub fn terms(shelf: &Shelf, state: &outcomes::State, rules: &claims::Rules, fewest: usize) -> Result<BTreeSet<String>, Reason> {
    let mut targets = Vec::new();
    let mut matching = Vec::new();
    for listed in shelf.of(RECORDS) {
        shelf.corpus.live()?;
        // The manifest decides also when it takes no page.
        shelf.rests_on(&listed.path);
        match shelf.declared(listed, "lifecycle")? {
            Some(Y::Str(lifecycle)) if lifecycle == rules.active => {}
            Some(Y::Str(_)) => continue,
            _ => return Err(Reason::CollectionShape),
        }
        let declared = shelf.declared(listed, "claims")?.filter(|declared| *declared != Y::Null);
        let mut words = Vec::new();
        let mut has_match = false;
        match &declared {
            None => {}
            Some(Y::Map(members)) => {
                for (name, list) in members {
                    if name == MATCH {
                        has_match = matches!(list, Y::Map(facets) if !facets.is_empty());
                        if !has_match {
                            return Err(Reason::CollectionShape);
                        }
                    } else if rules.lists.contains(name) {
                        words.extend(claims::strings(list, rules.most_words)?);
                    } else {
                        return Err(Reason::CollectionShape);
                    }
                }
            }
            Some(_) => return Err(Reason::CollectionShape),
        }
        let words = state.words.terms(words).map_err(|_| Reason::NameUnresolved)?.into_iter().collect();
        let collection = shelf.collection(listed, RECORDS)?;
        shelf.bounded(&collection)?;
        rows_rest_on(shelf, &collection)?;
        let title = shelf.title(listed)?;
        targets.push(Target { listed, title, collection, declares: Default::default(), signal: String::new(), words });
        matching.push(has_match);
    }
    let unicode = state.words.unicode.ok_or(Reason::BadFrame)?;
    let routing = claims::routing(rules, &targets, unicode)?;
    let corpus = shelf.corpus;
    let mut covered = BTreeSet::new();
    for (target, has_match) in routing.targets.iter().zip(matching) {
        corpus.live()?;
        let claims = routing.claims(corpus.reader.conn, target, &mut Basis::default()).map_err(|refusal| match refusal {
            Refusal::Engine(reason) => reason,
            _ => corpus.control.refusal(Reason::StoreError),
        })?;
        if has_match || claims.len() >= fewest {
            covered.extend(claims);
        }
    }
    Ok(covered)
}

/// The files of the rows, whose repeated values are words of the collection, get a record each.
fn rows_rest_on(shelf: &Shelf, collection: &Collection) -> Result<(), Reason> {
    match collection.kept {
        Kept::Summary => {}
        Kept::Log { .. } => shelf.rests_on(&collection.source),
        Kept::Files => {
            let reader = shelf.corpus.reader;
            let files: Vec<String> = reader
                .conn
                .prepare_cached("SELECT view_path FROM items WHERE collection_id=? AND view_path IS NOT NULL")
                .and_then(|mut rows| rows.query_map([&collection.id], |row| row.get(0))?.collect())
                .map_err(reader.fail(Reason::StoreError))?;
            for file in files {
                shelf.rests_on(&file);
            }
        }
    }
    Ok(())
}
