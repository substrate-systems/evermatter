//! The agenda of invented collections against the blocks that Python made of them.
//!
//! `cases.json` is written by `native/test_recall_day_parity.py`, which also checks that it is still Python's answer.

use std::collections::HashMap;
use std::sync::Arc;
use std::time::{Duration, Instant};

use serde::Deserialize;

use crate::json::J;
use crate::store::Control;

use super::super::manifest::Manifest;
use super::block::{counts_line, fitted};
use super::day::{Kind, Today, When, Zone};
use super::read::{gather, Named, Source};
use super::rows::{Dated, Tally};
use super::Rules;

#[derive(Deserialize)]
struct Fixture {
    rules: Rules,
    zones: Vec<Zone>,
    manifests: Vec<Declared>,
    cases: Vec<Case>,
}

#[derive(Deserialize)]
struct Declared {
    id: String,
    /// Its `item_schema` is JSON on one line, which is what the store keeps beside the text.
    text: String,
}

#[derive(Deserialize)]
struct Case {
    now: i64,
    zone: usize,
    collections: Vec<Collection>,
    /// The block for each cap, and its counts in one sentence.
    blocks: Vec<(i64, String, String)>,
}

#[derive(Deserialize)]
struct Collection {
    manifest: usize,
    index: Option<(bool, String)>,
    rows: Vec<Stored>,
}

/// A row of `item_dates` in the order of its columns, then the row's title and its deferral.
#[derive(Deserialize)]
struct Stored(
    i64,
    Option<String>,
    Option<String>,
    Option<String>,
    Option<String>,
    Option<String>,
    Option<String>,
    Option<String>,
    Option<String>,
    Option<String>,
    Option<String>,
    Option<String>,
    String,
    Option<(String, String)>,
);

impl Stored {
    fn dated(&self) -> Dated {
        let when = |text: &Option<String>, kind: &Option<String>| {
            let kind = if kind.as_deref()? == "date" { Kind::Date } else { Kind::Instant };
            Some(When { text: text.clone()?, kind })
        };
        Dated {
            row: self.0,
            status: self.1.clone(),
            starts: when(&self.2, &self.3),
            finishes: when(&self.4, &self.5),
            due: when(&self.6, &self.7),
            commitment: self.8.clone(),
            owner: self.9.clone(),
            deferred: when(&self.10, &self.11),
            ending: false,
        }
    }

    fn named(&self) -> Named {
        Named {
            title: self.12.clone(),
            id: format!("row{}", self.0),
            key: format!("key{}", self.0),
            version: 1,
            deferral: self.13.as_ref().map(|(until, words)| (J::str(until), J::str(words))),
        }
    }
}

/// Catches a row that lands in another part than Python's, a count that is off, a draw of other rows, a date in the
/// wrong zone, and a block that is cut in another place.
#[test]
fn every_block_is_the_one_that_python_makes() {
    let fixture: Fixture = serde_json::from_str(include_str!("cases.json")).unwrap();
    let rules = &fixture.rules;
    let control = Control::until(Instant::now() + Duration::from_secs(60));
    let manifests: Vec<Arc<Manifest>> = fixture
        .manifests
        .iter()
        .map(|Declared { id, text }| {
            let schema = text.lines().find_map(|line| line.strip_prefix("item_schema: ")).unwrap();
            Manifest::held(id, &control, || Ok((text.clone(), schema.to_owned()))).unwrap()
        })
        .collect();
    for (at, case) in fixture.cases.iter().enumerate() {
        let day = Today::at(case.now, fixture.zones[case.zone].clone(), rules.horizon).unwrap();
        let sources: Vec<Source> = case
            .collections
            .iter()
            .map(|one| {
                let id = fixture.manifests[one.manifest].id.clone();
                Source::test(id, manifests[one.manifest].clone(), one.index.clone())
            })
            .collect();
        let rows: HashMap<&str, &Collection> =
            sources.iter().zip(&case.collections).map(|(source, one)| (source.id.as_str(), one)).collect();
        let tally = |source: &Source| {
            let rows = rows[source.id.as_str()].rows.iter().map(Stored::dated);
            let manifest = &source.manifest;
            Ok(Arc::new(if manifest.planning {
                let known = &rules.values;
                let follow_up = manifest.follow_up.as_ref();
                let open = rows.clone().filter(|row| row.status.as_ref().is_some_and(|one| known.open.contains(one)));
                let mut tally = Tally::plan(open, &day, known, follow_up, manifest.paired(&rules.window_end), rules.kept);
                tally.strange = rows.filter_map(|row| row.status).filter(|one| !known.statuses.contains(one)).collect();
                tally
            } else {
                Tally::records(rows, &day, &manifest.dated.as_ref().unwrap().closed, rules.kept)
            }))
        };
        let name = |source: &Source, wanted: &[i64], names: &mut HashMap<i64, Named>| {
            let rows = rows[source.id.as_str()].rows.iter().filter(|row| wanted.contains(&row.0));
            names.extend(rows.map(|row| (row.0, row.named())));
            Ok(())
        };
        let reading = gather(&sources, rules, &day, tally, name).unwrap();
        for (cap, block, line) in &case.blocks {
            let made = fitted(&reading, &rules.texts, *cap).unwrap();
            let mut found = String::new();
            made.write_compact(&mut found, false);
            assert_eq!(found, *block, "case {at}, cap {cap}");
            assert_eq!(counts_line(&made, rules.horizon), *line, "case {at}, cap {cap}");
        }
    }
}
