//! The record of a save below its line in the log (`relation_census.operation_provenance`).

use super::existing::Held;
use super::page::is_reviewed;
use super::rules::Rules;
use super::stated::{rows, Row};
use crate::derive::page::Page;
use crate::derive::pyjson::{dumps, COMPACT_SORTED, UNICODE_SORTED};
use crate::json::J;
use crate::save::Refusal;
use crate::sha256::hex_digest;

const LIMITATION: &str = "Anonymous unit fingerprints do not prove stable identity across authored changes.";

pub struct Record<'a> {
    /// What tells this save from another one with the same texts.
    pub token: &'a str,
    pub kind: &'static str,
    pub path: &'a str,
    /// The hash of the page before the save, or None for a new one, and after it.
    pub before: Option<&'a str>,
    pub after: &'a str,
    pub at: &'a str,
    /// Why a new page stands where it does.
    pub placement: Option<&'static str>,
}

impl Record<'_> {
    /// `stated` are the relations that the text states, which an edit of it leaves as they were. `gained` are those
    /// that the vault did not have before.
    pub fn block(&self, stated: &[Row], gained: Vec<J>) -> String {
        // Python compares the relations of the text before the save, where there is one, with those after it.
        let sides = if self.before.is_some() { 2 } else { 1 };
        let compared = stated.iter().filter(|row| row.is_compared());
        let (sure, unsure): (Vec<&Row>, Vec<&Row>) = compared.partition(|row| row.has_lasting_ends());
        let of = |rows: Vec<&Row>| rows.len() as i64 * sides;
        let (sure, unsure) = (of(sure), of(unsure));
        let before = self.before.map_or(J::Null, J::str);
        let id = J::Arr(vec![J::str(self.token), before.clone(), J::str(self.after)]);
        let record = J::obj([
            ("added_edges", J::Arr(gained)),
            ("after_hash", J::str(self.after)),
            ("before_hash", before),
            ("identity_coverage", J::obj([
                ("denominator", J::Int(sure + unsure)),
                ("limitation", J::str(LIMITATION)),
                ("numerator", J::Int(sure)),
                ("unavailable_facts", J::Int(unsure)),
            ])),
            ("mutation_kind", J::str(self.kind)),
            ("operation_id", J::Str(hex_digest(dumps(&id, COMPACT_SORTED).as_bytes()))),
            ("path", J::str(self.path)),
            ("placement", self.placement.map_or(J::Null, |basis| J::obj([("basis", J::str(basis))]))),
            ("predecessor_hash", J::Null),
            ("server_at", J::str(self.at)),
            ("version", J::Int(1)),
        ]);
        // A mark of code in the record would end its block.
        let record = dumps(&record, UNICODE_SORTED).replace('`', "\\u0060");
        format!("\n\n```exomem-operation-v1\n{record}\n```")
    }
}

/// The record of an edit of a stored note, or nothing for a page of which Python asks no relation.
pub fn edited(
    held: &Held,
    after: &Page,
    rules: &Rules,
    (operation, why): (&str, &str),
    [at, second]: &[String; 2],
) -> Result<String, Refusal> {
    if !is_reviewed(after, rules)? {
        return Ok(String::new());
    }
    // Without the time of the day the token of a repeated call is the same.
    let day = second.split('T').next().unwrap_or_default();
    let token = [day, operation, &held.path, why, &after.reading.stored].join("\0");
    let record = Record {
        token: &format!("edit:{}", hex_digest(token.as_bytes())),
        kind: "edit",
        path: &held.path,
        before: Some(&held.base.sha256),
        after: &after.source_hash,
        at,
        placement: None,
    };
    Ok(record.block(&rows(after, rules)?.0, Vec::new()))
}
