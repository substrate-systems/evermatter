//! `pack.disable` and `pack.enable` (`disable.py`): the pack's own mark, then the switch of its skills.
//!
//! Python makes one commit after the other: the record with the switch that begins, one for each page, and the record as
//! it is at the end. So `decide` gives them all, and everything that a refusal can depend on is decided before the first.
//! Python gives each page the time of its own commit. Here all pages of a call have one time, which its caller chooses.
//!
//! No command commits them yet. Python's commit of a record is a commit of the store, with a revision, an audit row and
//! the custody of the file, and the save core makes one revision for one request (`save::txn`).

use super::record::text;
use super::switch::{apply, Rules, Summary, Switched, Vault};
use super::written::Record;
use super::yaml_text::holds;
use super::{kept, truthy, Packs, UNPORTED};
use crate::json::J;
use crate::protocol::Reason;
use crate::save::Refusal;

// The closed states and steps of the record format (`record.py`), which the code of both sides implements.
const INSTALLING: &str = "installing";
const INSTALLED: &str = "installed";
const UPGRADING: &str = "upgrading";
const DISABLED: &str = "disabled";
const INSTALL: &str = "install";
const UPGRADE: &str = "upgrade";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    Disable,
    Enable,
}

impl Action {
    /// `record.DISABLE_ACTION` and `record.ENABLE_ACTION`.
    fn name(self) -> &'static str {
        match self {
            Action::Disable => "disable",
            Action::Enable => "enable",
        }
    }
}

/// One commit of the switch.
#[derive(Debug, PartialEq)]
pub enum Step {
    /// The record alone.
    Record(String),
    Skill(Switched),
}

pub struct Decided {
    pub steps: Vec<Step>,
    /// What `operations.run` answers once the last step is stored.
    pub answer: J,
}

/// `operations.run` for the two operations. `at` is the time that the pages get.
pub fn decide(
    packs: &mut Packs, rules: &Rules, vault: &Vault, action: Action, id: &str, at: &str,
) -> Result<Decided, Refusal> {
    let mut record = Record::read(packs, id, &rules.part_fields)?;
    let (state, pending, dropped) = (word(&record, "state")?, word(&record, "switch_pending")?, word(&record, "dropped")?);
    let (state, pending) = (state.ok_or(UNPORTED)?, pending.as_deref());
    let is_disable = action == Action::Disable;
    if !is_disable {
        // Python words what an enable of any other pack needs first.
        let is_settled = pending.is_none_or(|pending| pending == action.name());
        holds(dropped.is_none() && is_settled && [INSTALLED, DISABLED].contains(&state.as_str()))?;
    }
    let is_unfinished = is_disable
        && ([INSTALLING, UPGRADING].contains(&state.as_str())
            || pending.is_some_and(|pending| [INSTALL, UPGRADE].contains(&pending)));
    let incomplete = dropped.or_else(|| match state.as_str() {
        UPGRADING => Some(UPGRADE.to_owned()),
        INSTALLING => Some(INSTALL.to_owned()),
        _ => None,
    });
    let kept = if is_disable { None } else { Some(kept(packs, id, record.pack())?) };
    let target = if is_disable { DISABLED } else { INSTALLED };
    let version = record.text("version").ok_or(UNPORTED)?;
    let why = format!("pack {id} {version}: {}", action.name());

    let mut steps = Vec::new();
    if pending != Some(action.name()) {
        record.set("switch_pending", J::str(action.name()));
        record.set("dropped", incomplete.as_ref().map_or(J::Null, J::str));
        record.set("completed", J::Obj(Vec::new()));
        record.set("taking", J::Obj(Vec::new()));
        steps.push(Step::Record(record.render()?));
    }
    let (summary, switched) = apply(packs, rules, vault, &mut record, kept.as_ref(), at, &why)?;
    steps.extend(switched.into_iter().map(Step::Skill));
    record.set("state", J::str(target));
    record.set("switch_pending", J::Null);
    steps.push(Step::Record(record.render()?));

    let title = match &kept {
        Some(kept) => kept.title.as_str(),
        None => record.pack().get("title").filter(|title| truthy(title)).map_or(Some(id), |_| record.text("title")).ok_or(UNPORTED)?,
    };
    let is_dropped = incomplete.is_some();
    let outcome = match incomplete {
        Some(what) => format!(
            "{title} is marked disabled. The unfinished {what} was dropped. The parts that landed stay as they are. \
             To complete the pack, fix its source, raise its version, run pack.upgrade, then pack.enable."
        ),
        None => outcome(title, action, state != target, &summary),
    };
    let settled = if is_unfinished && !is_dropped {
        " The unfinished switch was settled. You can run pack.enable again."
    } else {
        ""
    };
    let answer = J::obj([
        ("operation", J::str(&packs.state.operation)),
        ("outcome", J::Str(format!("{outcome}{}{settled}", summary.exceptions()))),
        ("held", summary.held()),
        ("diagnostics", J::obj([("switch", summary.shown())])),
    ]);
    Ok(Decided { steps, answer })
}

/// A field of the record that holds a word or none.
fn word(record: &Record, name: &str) -> Result<Option<String>, Reason> {
    match record.pack().get(name) {
        Some(J::Null) => Ok(None),
        Some(J::Str(_)) => Ok(text(record.pack(), name).map(str::to_owned)),
        _ => Err(UNPORTED),
    }
}

/// The sentence of `disable._result`.
fn outcome(title: &str, action: Action, is_changed: bool, summary: &Summary) -> String {
    let stays = "Every collection, row, view and vocabulary entry stays and reads as before; pack.enable";
    let did = is_changed || !summary.written.is_empty();
    let is_kept = !summary.left_alone.is_empty();
    match action {
        Action::Disable if summary.on_by_hand => format!(
            "{title} is marked disabled, but a skill stays on because its status was set by hand. {stays} clears the mark."
        ),
        Action::Disable if is_kept => {
            format!("{title} is marked disabled. Your data stays in place. Run pack.enable to clear the mark.")
        }
        Action::Disable if did => format!("Switched off {title}. {stays} switches it back on."),
        Action::Disable => format!("{title} is already switched off; nothing changed."),
        Action::Enable if summary.off_by_hand && summary.held.is_empty() => format!(
            "{title} is enabled, but a skill stays off because its status was set by hand. \
             Change that status yourself to switch it on."
        ),
        Action::Enable if !summary.held.is_empty() => {
            format!("{title} is enabled. Managed skills stay off until you resolve {}.", summary.held.join(", "))
        }
        Action::Enable if is_kept => format!("{title} is marked enabled."),
        Action::Enable if did => format!("Switched on {title}."),
        Action::Enable => format!("{title} is already switched on; nothing changed."),
    }
}
