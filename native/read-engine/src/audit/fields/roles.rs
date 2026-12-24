//! The words that say how a person relates to the owner, against the registry of the roles
//! (`audit._check_unmapped_relationship_roles`).

use std::collections::{HashMap, HashSet};

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::recall::tokens;
use crate::sha256;
use crate::yaml::Y;

use super::super::corpus::Corpus;
use super::super::finding::{Finding, Outcome};
use super::{compliance::token, quoted, Source};

pub const CATEGORY: &str = "relationship_role_unmapped";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    sources: Vec<Source>,
    /// The folder of the entity pages, below the managed root, and the types of a page there that is one.
    folder: String,
    hubs: HashSet<String>,
    /// The folded forms of the active roles, and the key of every role.
    forms: HashSet<String>,
    keys: HashSet<String>,
    most_words: usize,
    most_chars: usize,
    most_key: usize,
    examples: usize,
    hash: String,
    save: String,
}

pub fn check(corpus: &Corpus, config: &Config) -> Result<Outcome, Reason> {
    let registry = super::held(&config.sources, corpus)?;
    let mut places: HashMap<String, usize> = HashMap::new();
    let mut held: Vec<(String, String, Vec<String>)> = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        let Some(Y::Str(value)) = page.front.get("relationship") else { continue };
        let value = read::py_strip(value);
        if value.is_empty() || !config.person(corpus, &page.path, &page.front)? {
            continue;
        }
        let folded = tokens::normalize(value).map_err(|_| Reason::PageUnported)?;
        if config.forms.contains(read::py_strip(&folded)) {
            continue;
        }
        let at = *places.entry(folded.clone()).or_insert(held.len());
        if at == held.len() {
            held.push((folded, value.to_owned(), Vec::new()));
        }
        held[at].2.push(page.path.clone());
    }
    held.sort_by(|left, right| right.2.len().cmp(&left.2.len()).then_with(|| left.0.cmp(&right.0)));
    let mut findings = Vec::new();
    for (folded, spelling, mut paths) in held {
        corpus.live()?;
        paths.sort();
        let shown = paths.iter().take(config.examples).map(|path| J::str(path.as_str())).collect();
        let mut meta = vec![
            ("value", J::str(spelling.as_str())),
            ("page_count", J::Int(paths.len() as i64)),
            ("examples", J::Arr(shown)),
            ("review_partition", J::str(folded.as_str())),
            ("signal_version", J::str(&sha256::hex_digest(folded.as_bytes())[..16])),
        ];
        let mut fix = "If this value is not a relative or partner of the vault owner (a colleague, a friend), dismiss this \
                       item: recall leaves the value alone."
            .to_owned();
        if let Some(key) = config.role(&spelling)? {
            let label = J::obj([("label", J::str(spelling.as_str()))]);
            meta.push(("proposal", J::obj([("upsert", J::Obj(vec![(key, label)]))])));
            meta.push(("expected_hash", J::str(config.hash.as_str())));
            fix = format!(
                "If it names a role of the owner, save `meta.proposal` via `{}`, or add it as an alias of an existing role \
                 with an `alias` delta. Otherwise dismiss this item: recall leaves the value alone.",
                config.save
            );
        }
        findings.push(Finding {
            category: CATEGORY,
            severity: "info",
            path: paths[0].clone(),
            detail: format!("Unmapped relationship: {spelling}"),
            proposed_fix: Some(fix),
            paths: Vec::new(),
            meta: Some(J::obj(meta)),
            decided_by: paths.into_iter().chain(registry.iter().cloned()).collect(),
        });
    }
    Ok(Outcome::from(findings))
}

impl Config {
    /// `working_set_index.is_entity_page`.
    fn person(&self, corpus: &Corpus, path: &str, front: &Y) -> Result<bool, Reason> {
        let below = path.strip_prefix(corpus.reader.state.vault.managed_prefix.as_str());
        if below.and_then(|below| below.split('/').next()) != Some(self.folder.as_str()) {
            return Ok(false);
        }
        match front.get("type") {
            Some(Y::Str(kind)) => {
                Ok(self.hubs.contains(&fold::casefold(read::py_strip(kind)).ok_or(Reason::PageUnported)?))
            }
            _ => Ok(false),
        }
    }

    /// `relationship_roles.role_proposal`: the key of a new role with this label, or none when it cannot be one.
    fn role(&self, label: &str) -> Result<Option<String>, Reason> {
        let key = token(label)?;
        if !key.starts_with(|c: char| c.is_ascii_lowercase()) || key.len() > self.most_key || self.keys.contains(&key) {
            return Ok(None);
        }
        for name in [key.as_str(), label] {
            let form = tokens::normalize(name).map_err(|_| Reason::PageUnported)?;
            let form = read::py_strip(&form);
            let words = tokens::tokens_of(form).map_err(|_| Reason::PageUnported)?;
            // Python's `repr` escapes what `str.isprintable` refuses. A form with a backslash is no plain word either.
            let shown = quoted(form)?;
            let printable = shown.get(1..shown.len() - 1) == Some(form);
            let plain = (1..=self.most_words).contains(&words.len()) && words.join(" ") == form;
            if !printable || form.chars().count() > self.most_chars || !plain || self.forms.contains(form) {
                return Ok(None);
            }
        }
        Ok(Some(key))
    }
}
