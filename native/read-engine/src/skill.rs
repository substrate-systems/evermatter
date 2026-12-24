//! The `skill` field of a read whose page is a vault skill (`skill_block.for_page`): how to follow the skill and how
//! it is offered. The port serves a skill that is on as each skill starts out and that names no other skill by title.

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::skill_files;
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
    /// `skill_block.MAX_LINKS`, past which Python leaves links out.
    pub(crate) links: usize,
    pub(crate) files: skill_files::Rules,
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

/// Refuse a skill that a key of its page gives another mode.
pub fn starts_on(rules: &Rules, frontmatter: &Y) -> Result<(), Reason> {
    match rules.mode_keys.iter().any(|key| frontmatter.get(key).is_some()) {
        true => Err(Reason::PageUnported),
        false => Ok(()),
    }
}

/// The skills that a skill's text links, and the fields for the files in its folder.
type Shown = (Vec<J>, Vec<(String, J)>);

/// The field of a skill that starts on. A read of the frontmatter alone shows no text, and says only how the skill is
/// offered.
pub fn block(rules: &Rules, shown: Option<Shown>) -> J {
    let mut fields = Vec::new();
    if let Some((skills, files)) = shown {
        fields.push(("follow".to_owned(), J::str(&rules.follow)));
        fields.push(("skills".to_owned(), J::Arr(skills)));
        fields.extend(files);
    }
    fields.push(("mode".to_owned(), J::str(&rules.mode)));
    fields.push(("mode_change".to_owned(), J::str(&rules.mode_change)));
    J::Obj(fields)
}

/// `skill_block._targets`: a path to any other file is no skill, and a bare title may be one.
pub fn may_be_linked(page: &str) -> bool {
    match page.rsplit_once('/') {
        Some((_, leaf)) => leaf.strip_suffix(".md").unwrap_or(leaf) == "SKILL",
        None => !page.is_empty(),
    }
}
