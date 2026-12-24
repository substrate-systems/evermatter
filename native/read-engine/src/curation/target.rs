//! Which paths a curation may name (`curation.normalize_target_path`).

use serde::Deserialize;

use crate::fold;
use crate::protocol::Reason;
use crate::read;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Targets {
    /// The folded names of the folders that another owner governs, and those of them that a corrected pointer may change.
    protected: Vec<String>,
    append_only: Vec<String>,
    /// The folder of the trash.
    trash: String,
    /// The entries at the top of a vault without a managed folder that are no part of it.
    outside: Vec<String>,
}

/// What the workflow contract's own files start with, however they are spelled.
const CONTRACT: &str = "workflow-contract/";

/// `_confined_path`: the path without the space and the slashes around it. None where Python refuses it.
pub fn confined(raw: &str) -> Option<String> {
    let path = raw.replace('\\', "/");
    let path = read::py_strip(&path).trim_start_matches('/');
    let whole = !raw.trim_matches(fold::is_space).is_empty()
        && !path.contains('\0')
        && path.split('/').all(|part| !matches!(part, "" | "." | ".."));
    whole.then(|| path.to_owned())
}

/// `_folded_segment`: a name as a file system may match it.
fn folded(part: &str) -> Result<String, Reason> {
    let folded = fold::nfkc(part).and_then(|part| fold::casefold(&part)).ok_or(Reason::NameUnresolved)?;
    Ok(read::py_strip(&folded).trim_end_matches(['.', ' ']).to_owned())
}

impl Targets {
    /// The path that `raw` names. Any that Python refuses goes back, and Python says why.
    pub fn path(&self, raw: &str, append_only: bool, state: &read::State) -> Result<String, Reason> {
        let path = confined(raw).ok_or(Reason::NameUnresolved)?;
        let prefix = &state.vault.managed_prefix;
        let below = path.strip_prefix(prefix.as_str()).ok_or(Reason::NameUnresolved)?;
        let parts: Vec<&str> = below.split('/').collect();
        if prefix.is_empty() && (parts[0].starts_with('.') || self.outside.iter().any(|name| name == parts[0])) {
            return Err(Reason::NameUnresolved);
        }
        let names = parts.iter().map(|part| folded(part)).collect::<Result<Vec<_>, _>>()?;
        let open = append_only && self.append_only.contains(&names[0]);
        let refused = (self.protected.contains(&names[0]) && !open)
            || names[0] == self.trash
            || names.join("/").replace('_', "-").starts_with(CONTRACT);
        if refused { Err(Reason::NameUnresolved) } else { Ok(path) }
    }
}
