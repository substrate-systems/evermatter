//! The reply of a preview (`reclassify_source.ReclassifyProposal.as_dict`).

use super::inbound::Outcome;
use crate::json::J;

/// What a correction would do, and the evidence for each value.
pub struct Proposal<'a> {
    pub path: &'a str,
    pub current_kind: &'a str,
    pub current_domain: Option<&'a str>,
    pub proposed_kind: Option<&'a str>,
    pub proposed_domain: Option<&'a str>,
    pub kind_evidence: Vec<String>,
    pub domain_evidence: Vec<String>,
    pub destination: Option<&'a str>,
    pub references: usize,
    pub outcome: Outcome,
}

impl Proposal<'_> {
    /// `scope` says what the refusals cover. It stands only beside a destination.
    pub fn reply(self, scope: &str) -> J {
        let text = |value: Option<&str>| value.map_or(J::Null, J::str);
        let list = |values: Vec<String>| J::Arr(values.into_iter().map(J::str).collect());
        let Outcome { rewritten, unchanged, refusals, digest, .. } = self.outcome;
        let unchanged = unchanged.into_iter().map(|(form, pages)| (form, list(pages))).collect();
        let mut entries = vec![
            ("path", J::str(self.path)),
            ("current_kind", J::str(self.current_kind)),
            ("current_domain", text(self.current_domain)),
            ("proposed_kind", text(self.proposed_kind)),
            ("proposed_domain", text(self.proposed_domain)),
            ("kind_evidence", list(self.kind_evidence)),
            ("domain_evidence", list(self.domain_evidence)),
            ("destination", text(self.destination)),
            ("relocation_required", J::Bool(self.destination.is_some_and(|place| place != self.path))),
            ("references", J::Int(self.references as i64)),
            (
                "referrers",
                J::obj([
                    ("rewritten", list(rewritten)),
                    // The engine gives back a source that a captured page links to by its path.
                    ("pointer_repointed", J::Arr(Vec::new())),
                    ("append_only_unchanged", J::Obj(unchanged)),
                ]),
            ),
            ("refusals", J::Arr(refusals)),
        ];
        if self.destination.is_some() {
            entries.push(("refusal_scope", J::str(scope)));
        }
        if let Some(digest) = digest {
            entries.push(("preview_digest", J::str(digest)));
        }
        J::obj(entries)
    }
}
