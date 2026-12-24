//! The `skill` field of a read whose page is a vault skill (`skill_block.for_page`): how to follow the skill and how
//! it is offered. The port serves a skill that names no other skill by title.

use std::collections::HashMap;

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::skill_files;
use crate::units::status_class;
use crate::yaml::Y;

/// `vault_skills.SKILL_FILE`, by its exact name.
pub const FILE: &str = "SKILL.md";

/// What the worker says about skills. The texts are its own, so they are never spelled here.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// `skill_block.FOLLOW`.
    follow: String,
    /// `skill_block.LINKED_EXPLICIT_ONLY`, which follows `follow` where a skill links one of that mode.
    linked_explicit: String,
    /// `skill_block.EXPLICIT_ONLY`.
    explicit_only: String,
    /// `skill_block.SWITCHED_OFF`.
    switched_off: String,
    /// `skill_block.MODE_CHANGE`.
    mode_change: String,
    modes: Modes,
    /// The keys that give a skill its mode (`vault_skills.keys_mode`), and the one of its status.
    model_key: String,
    user_key: String,
    status_key: String,
    /// The lifecycle class of each spelling of a page's status. None while the vault's own have a fault.
    statuses: Option<HashMap<String, String>>,
    /// `skill_block.MAX_LINKS`, past which Python leaves links out.
    pub(crate) links: usize,
    pub(crate) files: skill_files::Rules,
}

/// The names of the modes (`vault_skills.MODES`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Modes {
    default: String,
    explicit: String,
    agent: String,
    disabled: String,
}

/// Who may use a skill: anyone, only the person who names it, only an agent by itself, or no one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Default,
    Explicit,
    Agent,
    Disabled,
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

/// `vault_skills.mode`: how the keys and the status of its page offer a skill. Only a real boolean counts.
pub fn mode(rules: &Rules, frontmatter: &Y) -> Result<Mode, Reason> {
    let is = |key: &str, value: bool| matches!(frontmatter.get(key), Some(Y::Bool(held)) if *held == value);
    let class = status_class(rules.statuses.as_ref(), frontmatter.get(&rules.status_key))?;
    // A page can select the registry that its status is read by.
    if class.is_some() && frontmatter.get("registry_scope").is_some() {
        return Err(Reason::PageUnported);
    }
    // `vault_skills.switched_off`.
    if class.is_some_and(|class| class != "live") {
        return Ok(Mode::Disabled);
    }
    Ok(match (is(&rules.model_key, true), is(&rules.user_key, false)) {
        (true, true) => Mode::Disabled,
        (true, false) => Mode::Explicit,
        (false, true) => Mode::Agent,
        (false, false) => Mode::Default,
    })
}

/// What a read shows of a skill beside its text.
pub struct Shown {
    /// The skills that its text links.
    pub skills: Vec<J>,
    /// Whether one of those is for the person alone to ask for.
    pub explicit: bool,
    /// The fields for the files in its folder.
    pub files: Vec<(String, J)>,
}

/// One linked skill, by its name and its address. One that the person alone may ask for says so.
pub fn linked(rules: &Rules, mode: Mode, name: String, reference: &str) -> J {
    let mut fields = vec![("name".to_owned(), J::Str(name)), ("ref".to_owned(), J::str(reference))];
    if mode == Mode::Explicit {
        fields.push(("mode".to_owned(), J::str(&rules.modes.explicit)));
    }
    J::Obj(fields)
}

/// The field of a skill. A read of the frontmatter alone shows no text, and says only how the skill is offered. A skill
/// that is off never says to follow it.
pub fn block(rules: &Rules, mode: Mode, shown: Option<Shown>) -> J {
    let mut fields = Vec::new();
    match shown {
        Some(_) if mode == Mode::Disabled => fields.push(("skills".to_owned(), J::Arr(Vec::new()))),
        Some(Shown { skills, explicit, files }) => {
            let follow = if explicit { format!("{} {}", rules.follow, rules.linked_explicit) } else { rules.follow.clone() };
            fields.push(("follow".to_owned(), J::Str(follow)));
            fields.push(("skills".to_owned(), J::Arr(skills)));
            if mode == Mode::Explicit {
                fields.push(("explicit_only".to_owned(), J::str(&rules.explicit_only)));
            }
            fields.extend(files);
        }
        None => {}
    }
    let name = match mode {
        Mode::Default => &rules.modes.default,
        Mode::Explicit => &rules.modes.explicit,
        Mode::Agent => &rules.modes.agent,
        Mode::Disabled => &rules.modes.disabled,
    };
    fields.push(("mode".to_owned(), J::str(name)));
    fields.push(("mode_change".to_owned(), J::str(&rules.mode_change)));
    if mode == Mode::Disabled {
        fields.push(("switched_off".to_owned(), J::str(&rules.switched_off)));
    }
    J::Obj(fields)
}

/// `skill_block._targets`: a path to any other file is no skill, and a bare title may be one.
pub fn may_be_linked(page: &str) -> bool {
    match page.rsplit_once('/') {
        Some((_, leaf)) => leaf.strip_suffix(".md").unwrap_or(leaf) == "SKILL",
        None => !page.is_empty(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::yaml;

    #[test]
    fn a_skill_is_offered_as_its_keys_and_its_status_say() {
        let mut rules: Rules = serde_json::from_value(serde_json::json!({
            "follow": "Follow it.", "linked_explicit": "Or not.", "explicit_only": "Ask.", "switched_off": "Off.",
            "mode_change": "Set a key.", "model_key": "model-off", "user_key": "user", "status_key": "status",
            "modes": {"default": "default", "explicit": "asked", "agent": "agent", "disabled": "off"},
            "statuses": {"active": "live", "laid-up": "retired"}, "links": 20,
            "files": {"listed": 50, "scanned": 1000, "sniffed": 8192, "relations": ".rel"},
        }))
        .unwrap();
        let read = |rules: &Rules, header: &str| mode(rules, &yaml::parse(header, yaml::Mode::Frontmatter).unwrap());
        for (header, found) in [
            ("name: a", Mode::Default), ("model-off: true", Mode::Explicit), ("user: false", Mode::Agent),
            ("model-off: true\nuser: false", Mode::Disabled), ("status: Active", Mode::Default),
            ("status: ' Laid UP '", Mode::Disabled), ("status: laid_up\nuser: false", Mode::Disabled),
            // Only a real boolean counts, and a status that no registry has leaves the skill on.
            ("model-off: 'true'\nuser: 0", Mode::Default), ("status: ashore", Mode::Default),
            ("status: 3\nmodel-off: true", Mode::Explicit), ("registry_scope: quay", Mode::Default),
        ] {
            assert_eq!(read(&rules, header), Ok(found), "{header}");
        }
        assert_eq!(read(&rules, "status: laid-up\nregistry_scope: quay"), Err(Reason::PageUnported));
        let told = |mode, shown| {
            let J::Obj(fields) = block(&rules, mode, shown) else { panic!() };
            fields.into_iter().map(|(name, _)| name).collect::<Vec<_>>().join(" ")
        };
        let shown = || Some(Shown { skills: Vec::new(), explicit: true, files: Vec::new() });
        assert_eq!(told(Mode::Agent, shown()), "follow skills mode mode_change");
        assert_eq!(told(Mode::Explicit, shown()), "follow skills explicit_only mode mode_change");
        assert_eq!(told(Mode::Disabled, shown()), "skills mode mode_change switched_off");
        assert_eq!(told(Mode::Disabled, None), "mode mode_change switched_off");
        rules.statuses = None;
        assert_eq!(read(&rules, "status: active"), Err(Reason::RegistrySkew));
        assert_eq!(read(&rules, "name: a"), Ok(Mode::Default));
    }
}
