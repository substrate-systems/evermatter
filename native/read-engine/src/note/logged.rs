//! The record of a save below its line in the log (`relation_census.operation_provenance`).

use super::existing::Held;
use super::page::is_reviewed;
use super::rules::Rules;
use super::stated::Row;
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
    /// The hash of the page whose place a new one takes.
    pub predecessor: Option<&'a str>,
    pub after: &'a str,
    pub at: &'a str,
    /// Why a new page stands where it does.
    pub placement: Option<&'static str>,
}

impl Record<'_> {
    /// `stated` are the relations that the text before the save states, and that the text after it does. `gained` are
    /// those that the vault did not have.
    pub fn block(&self, stated: [&[Row]; 2], gained: Vec<J>) -> String {
        let compared = stated.into_iter().flatten().filter(|row| row.is_compared());
        let (sure, unsure): (Vec<&Row>, Vec<&Row>) = compared.partition(|row| row.has_lasting_ends());
        let (sure, unsure) = (sure.len() as i64, unsure.len() as i64);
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
            ("predecessor_hash", self.predecessor.map_or(J::Null, J::str)),
            ("server_at", J::str(self.at)),
            ("version", J::Int(1)),
        ]);
        // A mark of code in the record would end its block.
        let record = dumps(&record, UNICODE_SORTED).replace('`', "\\u0060");
        format!("\n\n```exomem-operation-v1\n{record}\n```")
    }
}

/// What tells an edit of a stored page from another one. A repeated call has the same token all day.
pub fn edit_token(held: &Held, after: &Page, (operation, why): (&str, &str), second: &str) -> String {
    let day = second.split('T').next().unwrap_or_default();
    let token = [day, operation, &held.path, why, &after.reading.stored].join("\0");
    format!("edit:{}", hex_digest(token.as_bytes()))
}

/// The record of an edit of a stored note, or nothing for a page of which Python asks no relation.
pub fn edited(
    held: &Held,
    after: &Page,
    rules: &Rules,
    (operation, why): (&str, &str),
    [at, second]: &[String; 2],
    (stated, gained): ([&[Row]; 2], Vec<J>),
) -> Result<String, Refusal> {
    if !is_reviewed(after, rules)? {
        return Ok(String::new());
    }
    let record = Record {
        token: &edit_token(held, after, (operation, why), second),
        kind: "edit",
        path: &held.path,
        before: Some(&held.base.sha256),
        predecessor: None,
        after: &after.source_hash,
        at,
        placement: None,
    };
    Ok(record.block(stated, gained))
}
