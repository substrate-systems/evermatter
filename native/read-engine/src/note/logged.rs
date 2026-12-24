//! The record of a save below its line in the log (`relation_census.operation_provenance`), of a save that adds no
//! relation.

use crate::derive::pyjson::{dumps, COMPACT_SORTED, UNICODE_SORTED};
use crate::json::J;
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
    pub fn block(&self) -> String {
        let before = self.before.map_or(J::Null, J::str);
        let id = J::Arr(vec![J::str(self.token), before.clone(), J::str(self.after)]);
        let record = J::obj([
            ("added_edges", J::Arr(Vec::new())),
            ("after_hash", J::str(self.after)),
            ("before_hash", before),
            // Only the relations that a text states are compared, and a note with one is given back.
            ("identity_coverage", J::obj([
                ("denominator", J::Int(0)),
                ("limitation", J::str(LIMITATION)),
                ("numerator", J::Int(0)),
                ("unavailable_facts", J::Int(0)),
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
