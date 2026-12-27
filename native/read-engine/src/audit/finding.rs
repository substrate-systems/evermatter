//! One finding of an audit (`audit.AuditFinding`), and what a check gives beside its findings.

use crate::json::J;

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Finding {
    pub category: &'static str,
    pub severity: &'static str,
    pub path: String,
    pub detail: String,
    pub proposed_fix: Option<String>,
    /// An empty list is Python's None.
    pub paths: Vec<String>,
    pub meta: Option<J>,
    /// Further pages that decided the finding. They are never shown: the door decides each of them again.
    pub decided_by: Vec<String>,
}

impl Finding {
    /// `AuditFinding.as_dict`.
    pub fn to_json(&self) -> J {
        let mut fields = vec![
            ("category", J::str(self.category)),
            ("severity", J::str(self.severity)),
            ("path", J::str(self.path.as_str())),
            ("detail", J::str(self.detail.as_str())),
            ("proposed_fix", self.proposed_fix.as_deref().map_or(J::Null, J::str)),
        ];
        if !self.paths.is_empty() {
            fields.push(("paths", J::Arr(self.paths.iter().map(J::str).collect())));
        }
        if let Some(meta) = self.meta.as_ref().filter(|meta| **meta != J::Obj(Vec::new())) {
            fields.push(("meta", meta.clone()));
        }
        J::obj(fields)
    }

    pub fn told(&self, name: &str) -> Option<&J> {
        self.meta.as_ref()?.get(name)
    }
}

/// What one check found. A category without a coverage is complete.
#[derive(Debug, Default, PartialEq)]
pub struct Outcome {
    pub findings: Vec<Finding>,
    pub coverage: Vec<(&'static str, J)>,
    pub metadata: Vec<(&'static str, J)>,
}

impl From<Vec<Finding>> for Outcome {
    fn from(findings: Vec<Finding>) -> Outcome {
        Outcome { findings, ..Outcome::default() }
    }
}
