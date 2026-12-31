//! The choice offered by `page_names._ambiguous` after title or stem resolution.

use std::collections::{BTreeSet, HashSet};
use std::path::Path;

use super::{fold, identity, page_id, served_path, sha256, skill_of, steady_file, Identity, Reader, Reason, J, Y};

/// `page_names._MAX_CANDIDATES_READ` bounds the reads done for ordering.
const READ: usize = 100;
/// `page_names.MAX_CANDIDATES` bounds the choice shown to the caller.
const SHOWN: usize = 5;

pub(super) enum Match {
    One(String),
    Several(J),
}

struct Candidate {
    title: String,
    kind: Option<String>,
    date: Option<String>,
    id: String,
    path: String,
}

fn field(value: Option<&Y>) -> Result<Option<String>, Reason> {
    match value {
        None | Some(Y::Null) => Ok(None),
        Some(Y::Str(text)) => Ok((!text.is_empty()).then(|| text.clone())),
        Some(Y::Time(text)) => Ok(Some(text.replace('Z', "+00:00"))),
        _ => Err(Reason::PageUnported),
    }
}

impl Reader<'_> {
    fn candidate(&self, path: String, check_status: bool) -> Result<Candidate, Reason> {
        self.control.stop_reason().map_or(Ok(()), Err)?;
        let page = self.found(&path)?;
        let fm = &page.frontmatter;
        // Python orders the projected files. An old projection can even change which page wins.
        let (bytes, _) = steady_file(Path::new(&self.state.vault.root), &path).ok_or(Reason::NameUnresolved)?;
        if sha256::hex_digest(&bytes) != page.sha256 {
            return Err(Reason::DerivationBehind);
        }
        // Only a blank status is known live without the worker's lifecycle registry.
        if check_status && matches!(fm.get("status"), Some(Y::Str(s)) if !super::py_strip(s).is_empty()) {
            return Err(Reason::NameUnresolved);
        }
        if self.state.refuse_keys.iter().any(|key| fm.get(key).is_some())
            || !self.stored_frontmatter_lacks(&path, &self.state.refuse_keys)? || self.superseded(&path)?
        {
            return Err(Reason::PageUnported);
        }
        let held = match identity(fm, &self.state.names.identity_keys)? {
            Identity::Valid(id) => Some(id),
            Identity::Missing => None,
        };
        let date = match field(fm.get("updated"))? {
            None => field(fm.get("created"))?,
            date => date,
        };
        Ok(Candidate {
            title: page.title(skill_of(&page, self.state)?.as_deref(), &page.body)?,
            // Only dates use isoformat(). Python takes the type as ordinary text.
            kind: match fm.get("type") {
                Some(Y::Time(_)) => return Err(Reason::PageUnported),
                value => field(value)?,
            },
            date,
            id: page_id(held.as_deref(), &path, &page.sha256),
            path,
        })
    }

    pub(super) fn choose(&self, mut paths: BTreeSet<String>, raw: &str, title: bool) -> Result<Match, Reason> {
        let count = paths.len();
        if count == 1 {
            return Ok(Match::One(paths.pop_first().expect("one path")));
        }
        if count == 0 || !paths.iter().all(|path| served_path(path, self.state)) {
            return Err(Reason::NameUnresolved);
        }
        // A stable sort preserves the resolver's path order for equal dates.
        let mut rows = paths.into_iter().take(READ).map(|p| self.candidate(p, count <= READ))
            .collect::<Result<Vec<_>, _>>()?;
        rows.sort_by(|a, b| b.date.cmp(&a.date));
        rows.truncate(SHOWN);
        let mut ids = HashSet::new();
        let twins = rows.iter().any(|row| !ids.insert(&row.id));
        let optional = |value: Option<String>| value.map_or(J::Null, J::Str);
        let candidates = rows.into_iter().map(|row| {
            let fields = [("title", J::Str(row.title)), ("type", optional(row.kind)),
                          ("date", optional(row.date)), ("id", J::Str(row.id))];
            J::obj(fields.into_iter().chain(twins.then_some(("path", J::Str(row.path)))))
        }).collect();
        let what = if title { "are titled" } else { "have the file name" };
        let name = raw.split(fold::is_space).filter(|s| !s.is_empty()).collect::<Vec<_>>().join(" ");
        let message = format!("{count} pages {what} “{name}”. Nothing was read or changed.");
        let arguments = J::obj([("page", J::str(if twins { "<path>" } else { "<id>" }))]);
        let retry = J::obj([("tool", J::str("read_page")), ("arguments", arguments)]);
        let error = J::obj([("code", J::str("AMBIGUOUS_REFERENCE")), ("message", J::Str(message)),
                            ("retry", retry), ("candidates", J::Arr(candidates))]);
        Ok(Match::Several(J::obj([("error", error)])))
    }
}
