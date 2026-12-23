//! The `skill` field of a read whose page is a vault skill (`skill_block.for_page`): how to follow the skill and how
//! it is offered. The port serves a skill that is on as each skill starts out, that names no other skill, and that
//! has its folder to itself.

use std::fs;
use std::io;
use std::path::Path;

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::shown;
use crate::yaml::Y;

/// `vault_skills.SKILL_FILE`, by its exact name.
pub const FILE: &str = "SKILL.md";

/// What the worker says about skills. The texts are its own, so they are never spelled here.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// `skill_block.FOLLOW`.
    follow: String,
    /// `vault_skills.MODE_DEFAULT`.
    mode: String,
    /// `skill_block.MODE_CHANGE`.
    mode_change: String,
    /// The keys that give a skill another mode.
    mode_keys: Vec<String>,
}

pub fn is_file(path: &str) -> bool {
    path.rsplit('/').next() == Some(FILE)
}

/// `vault_skills.recognise` for a skill file outside the captured text: the skill's name, or None for a file that names
/// or describes no skill.
pub fn name(frontmatter: &Y) -> Result<Option<String>, Reason> {
    let words = |key: &str| match frontmatter.get(key) {
        Some(Y::Str(text)) => Some(text.split(fold::is_space).filter(|word| !word.is_empty()).collect::<Vec<_>>()),
        _ => None,
    };
    let written = |key: &str| words(key).filter(|words| !words.is_empty());
    let (Some(name), Some(_)) = (written("name"), written("description")) else {
        return Ok(None);
    };
    let name = name.join(" ");
    // Python takes the brackets off a link.
    if name.contains("[[") { Err(Reason::PageUnported) } else { Ok(Some(name)) }
}

/// The field, for a skill whose page is at `path` below `root`. A read of the frontmatter alone (`body` is None) says
/// only how the skill is offered.
pub fn block(rules: &Rules, root: &Path, path: &str, frontmatter: &Y, body: Option<&str>) -> Result<J, Reason> {
    if rules.mode_keys.iter().any(|key| frontmatter.get(key).is_some()) {
        return Err(Reason::PageUnported);
    }
    let mut fields = Vec::new();
    if let Some(body) = body {
        if shown::targets(body)?.iter().any(|page| may_name_a_skill(page)) || !alone(&root.join(path))? {
            return Err(Reason::PageUnported);
        }
        fields.push(("follow".to_owned(), J::str(&rules.follow)));
        fields.push(("skills".to_owned(), J::Arr(Vec::new())));
    }
    fields.push(("mode".to_owned(), J::str(&rules.mode)));
    fields.push(("mode_change".to_owned(), J::str(&rules.mode_change)));
    Ok(J::Obj(fields))
}

/// `skill_block._targets`: a path to any other file is no skill, and a bare title may be one.
fn may_name_a_skill(page: &str) -> bool {
    match page.rsplit_once('/') {
        Some((_, leaf)) => leaf.strip_suffix(".md").unwrap_or(leaf) == "SKILL",
        None => !page.is_empty(),
    }
}

/// Whether the skill's folder holds nothing beside its page. Python lists what else is in it, down to each file below.
/// A page that was just saved may not have its folder yet.
fn alone(page: &Path) -> Result<bool, Reason> {
    let entries = match fs::read_dir(page.parent().unwrap_or(page)) {
        Ok(entries) => entries,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(true),
        Err(_) => return Err(Reason::VaultLayout),
    };
    for entry in entries {
        if entry.map_err(|_| Reason::VaultLayout)?.file_name() != FILE {
            return Ok(false);
        }
    }
    Ok(true)
}
