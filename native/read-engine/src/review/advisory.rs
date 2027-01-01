//! A decision on the advisory of a saved page (`corpus_aware.triage_write_advisory`), named by its reference alone.
//!
//! The reference names a pair of pages. What the person decided on is one signal of that pair, and the newest stamp in
//! the state says which (`review_state.last_surfaced_fingerprint`). It is looked up before the wait for the state lock,
//! as Python does: a stamp that another writer makes during the wait is of a text that this person was not shown. The
//! decision is then made on the state as it is inside the lock. Python has the state alone to go by here too: it never
//! looks at the pages, which can be moved or gone.

use serde::Deserialize;

use super::state::{self, Outcome, Place};
use super::{apply, at, entries_of, loaded, lower, stamped, strip, text, Applied, Decision, Entries, Rules, J};
use crate::protocol::Principal;

/// The arguments of `decide_review_item` that such a decision has, as the tool names them. One with any other argument
/// is not for this module.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Call {
    review_item: String,
    decision: String,
    until: Option<String>,
    why: Option<String>,
    /// How much of the reply the door shows.
    #[serde(rename = "detail")]
    _detail: Option<String>,
}

/// What Python fixes about the references and the actions of these advisories.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Names {
    /// `context_refs.SCHEMES`.
    schemes: Vec<String>,
    /// `context_refs.WRITE_ADVISORY_REVIEW`, and the start of the reference that a reply gives.
    namespace: String,
    prefix: String,
    actions: Vec<String>,
    /// The action that needs a `why`.
    dismiss: String,
}

/// Why nothing changed.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refusal {
    NotOwner,
    ConnectorBoundary,
    /// Not the reference of a saved page's advisory.
    OtherReference,
    /// An action that such an advisory does not take.
    Action,
    WhyMissing,
    /// The state holds no stamp of this advisory. `record_surfaced` drops one when the lock is busy.
    NoStamp,
    /// The newest stamp names no signal that a decision can be kept under.
    Fingerprint,
    State(state::Refusal),
}

impl Refusal {
    pub fn as_str(self) -> &'static str {
        match self {
            Refusal::NotOwner => "not_owner",
            Refusal::ConnectorBoundary => "connector_boundary",
            Refusal::OtherReference => "other_reference",
            Refusal::Action => "action",
            Refusal::WhyMissing => "why_missing",
            Refusal::NoStamp => "no_stamp",
            Refusal::Fingerprint => "fingerprint",
            Refusal::State(refusal) => state_name(refusal),
        }
    }
}

impl From<super::Refusal> for Refusal {
    fn from(refusal: super::Refusal) -> Refusal {
        Refusal::State(state::Refusal::Change(refusal))
    }
}

/// Save the decision. `now` is the caller's clock as ISO text with its offset.
pub fn decide(who: &Principal, place: &Place, call: &Call, now: &str, names: &Names, rules: &Rules) -> Result<Outcome, Refusal> {
    if !who.is_owner {
        return Err(Refusal::NotOwner);
    }
    if !who.reads_everything() {
        return Err(Refusal::ConnectorBoundary);
    }
    let action = lower(strip(&call.decision));
    if !names.actions.contains(&action) {
        return Err(Refusal::Action);
    }
    if action == names.dismiss && call.why.as_deref().is_none_or(|why| strip(why).is_empty()) {
        return Err(Refusal::WhyMissing);
    }
    let id = named(&call.review_item, &names.schemes, &names.namespace).map(lower);
    let id = id.filter(|id| is_digest(id)).ok_or(Refusal::OtherReference)?;
    let mut decision = Decision {
        review_id: id,
        fingerprint: String::new(),
        action,
        until: call.until.clone(),
        why: call.why.clone(),
        origin: rules.manual.clone(),
        family: None,
        now: now.to_owned(),
    };
    // What is wrong with the call itself is said before the wait for a lock.
    apply(None, &decision, rules)?;
    let shown = state::read(place, rules.state_read_limit).map_err(Refusal::State)?;
    let shown = loaded(shown.as_ref().map(|(bytes, _)| bytes.as_slice()), rules)?;
    let surfaced = entries_of(at(&shown, "surfaced")).ok_or(super::Refusal::StateInvalid)?;
    let (fingerprint, family) = newest(surfaced, &decision.review_id)?.ok_or(Refusal::NoStamp)?;
    if decision.action != rules.reopen && !is_digest(fingerprint) {
        return Err(Refusal::Fingerprint);
    }
    (decision.fingerprint, decision.family) = (fingerprint.to_owned(), family.map(str::to_owned));
    let saved = state::replace(place, rules.state_read_limit, |stored| {
        let mut applied = apply(stored, &decision, rules)?;
        if let J::Obj(reply) = &mut applied.reply {
            for (_, value) in reply.iter_mut().filter(|(key, _)| key == "ref") {
                *value = J::Str(format!("{}{}", names.prefix, decision.review_id));
            }
        }
        Ok(applied)
    });
    saved.map_err(Refusal::State)
}

/// `last_surfaced_fingerprint`, with `surfaced_family` of the same stamp. Of two stamps with one time, the greater
/// fingerprint is the newest, as in Python's `max` of the pairs.
fn newest<'e>(surfaced: &'e Entries, id: &str) -> Result<Option<(&'e str, Option<&'e str>)>, Refusal> {
    let mut newest = None;
    for (key, row) in surfaced {
        let Some(fingerprint) = key.strip_prefix(id).and_then(|rest| rest.strip_prefix(':')) else { continue };
        let Some(row) = entries_of(Some(row)) else { continue };
        let Some(moment) = stamped(at(row, "first_surfaced_at"))? else { continue };
        newest = newest.max(Some((moment, fingerprint)));
    }
    let Some((_, fingerprint)) = newest else { return Ok(None) };
    let row = entries_of(at(surfaced, &format!("{id}:{fingerprint}")));
    let family = match row.and_then(|row| at(row, "family")) {
        None | Some(J::Null) => None,
        // Python makes a text of any other value. No release wrote one.
        Some(family) => Some(text(family).ok_or(super::Refusal::StateInvalid)?),
    };
    Ok(Some((fingerprint, family)))
}

/// `state::replace` for a change that has refusals of its own.
pub(super) fn replacing<R: Copy>(
    place: &Place,
    rules: &Rules,
    of_state: fn(state::Refusal) -> R,
    change: impl FnOnce(Option<&[u8]>) -> Result<Applied, R>,
) -> Result<Outcome, R> {
    let mut own = None;
    let replaced = state::replace(place, rules.state_read_limit, |stored| {
        change(stored).map_err(|refusal| {
            own = Some(refusal);
            super::Refusal::StateInvalid // `own` says it better
        })
    });
    replaced.map_err(|refusal| own.unwrap_or_else(|| of_state(refusal)))
}

/// `context_refs.parse_ref` of a stripped value.
pub(super) fn named<'r>(reference: &'r str, schemes: &[String], namespace: &str) -> Option<&'r str> {
    let reference = strip(reference);
    schemes.iter().find_map(|scheme| {
        let head = format!("{scheme}://{namespace}");
        let end = reference.char_indices().nth(head.chars().count()).map_or(reference.len(), |(end, _)| end);
        (lower(&reference[..end]) == head).then(|| &reference[end..])
    })
}

/// 24 lowercase hexadecimal digits: the id of an item, and the fingerprint of a signal.
fn is_digest(text: &str) -> bool {
    text.len() == 24 && text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

/// The name of a refusal as `state.rs` and `mod.rs` serialize it, for a reply that holds no other text.
pub(super) fn state_name(refusal: state::Refusal) -> &'static str {
    use super::Refusal as Change;
    use state::Refusal as State;
    match refusal {
        State::StateBusy => "state_busy",
        State::DomainBusy => "domain_busy",
        State::LockUnavailable => "lock_unavailable",
        State::FolderMissing => "folder_missing",
        State::StateUnsafe => "state_unsafe",
        State::StateTooLarge => "state_too_large",
        State::StateChanged => "state_changed",
        State::Publication => "publication",
        State::Change(Change::Action) => "action",
        State::Change(Change::SnoozeDate) => "snooze_date",
        State::Change(Change::Reference) => "reference",
        State::Change(Change::Clock) => "clock",
        State::Change(Change::StateInvalid) => "state_invalid",
        State::Change(Change::StateUnreadable) => "state_unreadable",
        State::Change(Change::StampSpelling) => "stamp_spelling",
        State::Change(Change::CompactionMarker) => "compaction_marker",
        State::Change(Change::Offer) => "offer",
        State::Change(Change::Unrecorded) => "unrecorded",
        State::Change(Change::Late) => "late",
        State::Change(Change::Moved) => "moved",
    }
}

#[cfg(test)]
mod tests {
    use std::fs::OpenOptions;
    use std::io::Write;
    use std::path::PathBuf;

    use serde_json::{json, Value};

    use super::super::family;
    use super::*;
    use crate::derive::pyjson::{dumps, UNICODE};

    /// The file of the calls of `native/test_review_advisory_family.py`. Each answer is one line of `answers`.
    const CALLS: &str = "EVERMATTER_REVIEW_DECISIONS";

    #[derive(Deserialize)]
    struct Calls {
        answers: PathBuf,
        rules: Vec<Rules>,
        advisory: Names,
        family: family::Names,
        calls: Vec<Asked>,
    }

    #[derive(Deserialize)]
    struct Asked {
        name: String,
        who: Principal,
        place: Value,
        rules: usize,
        now: String,
        kind: Kind,
        call: Value,
        /// Ask again while another writer has the locks, and give the others a turn afterwards.
        is_patient: bool,
    }

    #[derive(Clone, Copy, Deserialize)]
    #[serde(rename_all = "snake_case")]
    enum Kind {
        Advisory,
        Family,
    }

    #[test]
    #[ignore = "native/test_review_advisory_family.py gives the calls and runs it"]
    fn decide_the_calls() {
        let given = std::fs::read(std::env::var_os(CALLS).expect("the file of the calls")).expect("the calls");
        let calls: Calls = serde_json::from_slice(&given).expect("the calls are JSON");
        let mut answers = OpenOptions::new().append(true).create(true).open(&calls.answers).expect("the answers");
        answers.write_all(b"\"begun\"\n").expect("an answer");
        for asked in calls.calls {
            let file = PathBuf::from(asked.place["file"].as_str().expect("the state's path"));
            let place: Place = serde_json::from_value(asked.place).expect("a place");
            let rules = &calls.rules[asked.rules];
            let decided = || match asked.kind {
                Kind::Advisory => {
                    let call: Call = serde_json::from_value(asked.call.clone()).expect("a call");
                    decide(&asked.who, &place, &call, &asked.now, &calls.advisory, rules).map_err(Refusal::as_str)
                }
                Kind::Family => {
                    let call: family::Call = serde_json::from_value(asked.call.clone()).expect("a call");
                    family::decide(&asked.who, &place, &call, &asked.now, &calls.family, rules).map_err(family::Refusal::as_str)
                }
            };
            let mut answer = loop {
                match decided() {
                    Err("state_busy" | "domain_busy") if asked.is_patient => {}
                    Err(refusal) => break json!({"refused": refusal}),
                    Ok(Outcome::Unsettled) => break json!({"unsettled": true}),
                    Ok(Outcome::Saved { reply, vocabulary }) => {
                        break json!({"reply": dumps(&reply, UNICODE), "vocabulary": vocabulary})
                    }
                }
            };
            answer["name"] = asked.name.into();
            if asked.is_patient {
                std::thread::sleep(std::time::Duration::from_millis(5));
            } else {
                answer["file"] = std::fs::read(&file).ok().map(|bytes| String::from_utf8_lossy(&bytes).into_owned()).into();
            }
            answers.write_all(format!("{answer}\n").as_bytes()).expect("an answer");
        }
    }

    #[test]
    fn a_refusal_has_one_name() {
        use super::super::Refusal as Change;
        use state::Refusal as State;
        let changes = [
            Change::Action, Change::SnoozeDate, Change::Reference, Change::Clock, Change::StateInvalid,
            Change::StateUnreadable, Change::StampSpelling, Change::CompactionMarker,
        ];
        let states = [
            State::StateBusy, State::DomainBusy, State::LockUnavailable, State::FolderMissing, State::StateUnsafe,
            State::StateTooLarge, State::StateChanged, State::Publication,
        ];
        for refusal in changes.map(State::Change).into_iter().chain(states) {
            assert_eq!(json!(refusal), json!(state_name(refusal)));
        }
    }

    #[test]
    fn a_reference_is_read_by_its_letters() {
        let schemes = ["exomem".to_owned(), "evermatter".to_owned()];
        let read = |reference| named(reference, &schemes, "review/family/");
        assert_eq!(read(" Evermatter://Review/FAMILY/Overlap\n"), Some("Overlap"));
        assert_eq!(read("exomem://review/family/"), Some(""));
        assert_eq!((read("exomem://review/famil"), read("exomem://révïew/family/x"), read("")), (None, None, None));
    }
}
