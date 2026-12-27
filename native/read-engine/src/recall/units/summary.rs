//! What the reply tells the person in words: `user_summary`, and `limits` for what the recall did not read
//! (`recall_summary.attach`). Python's own copy travels in the frame.

use std::collections::{BTreeSet, HashMap};

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::asked::Asked;
use crate::recall::handed::{AgendaLine, Unread};
use crate::recall::map::length;
use crate::recall::parts::{rules, Draft, Entry, Part};
use crate::recall::Recall;

use super::moves::Move;
use super::{items, truthy};

pub const PART: Entry = Entry::ported(
    "user_summary",
    &["next_action", "next_action_settled", "agenda", "records", "registry_notice"],
    admit,
);

const COLLECTION: &str = "collection";
const PLANNING: &str = "planning";
const RECORDS: &str = "records";
const UNAVAILABLE: &str = "unavailable";
/// The most names that one sentence gives.
const NAMES: usize = 3;

/// `read_engine_recall_units._user_summary`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Summary {
    /// `recall_summary`'s sentences, by the names of their constants.
    say: HashMap<String, String>,
    /// The blocks that `limits` names, with their words.
    blocks: Vec<(String, String)>,
    /// The reasons of a missing entry that say that more matched than the reply holds.
    no_room: Vec<String>,
    /// The reasons that say that the operator turned the check of the rules off.
    rules_off: Vec<String>,
    /// The states of a Records entry that carries rows.
    served: Vec<String>,
    /// The most sentences in `limits`.
    most: usize,
    /// Which vault answered.
    vault: String,
    /// The move of a recall that did not finish and found nothing. None where the surface has no search.
    unfinished: Option<Move>,
    /// The states whose move such a recall keeps.
    kept: Vec<String>,
}

/// Why a recall is not the whole answer, in the order of the sentences.
#[derive(Clone, Copy, PartialEq)]
enum Cause {
    OutOfTime,
    DidNotFit,
    Unavailable,
    RulesOff,
    ProfilesUnread,
    CollectionsUnavailable,
    Stale,
    CollectionsReached,
    PlanningReached,
    IncompleteRecords,
    NamesUnchecked,
}

/// The causes that a sentence of another cause makes room for: the ways to a collection's rows, and that the rows of the
/// index or the catalogue can be older than the vault.
const HELD: [Cause; 6] = [
    Cause::NamesUnchecked,
    Cause::CollectionsUnavailable,
    Cause::Stale,
    Cause::CollectionsReached,
    Cause::PlanningReached,
    Cause::IncompleteRecords,
];
/// The causes that leave what a person has, bought or planned open.
const INCOMPLETE: [Cause; 5] =
    [Cause::OutOfTime, Cause::DidNotFit, Cause::Unavailable, Cause::CollectionsUnavailable, Cause::Stale];

fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<Summary>(sent)?))
}

impl Part for Summary {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        // The person said nothing yet that a recall could leave unanswered.
        let asked = !recall.asked.turn.is_empty();
        let mut fired = self.causes(draft, recall.names.is_some())?;
        let empty = leads(draft).is_empty() && !self.unchanged(draft);
        let unread = draft.held::<Unread>().is_ok_and(|rows| rows.0);
        let unchecked =
            recall.names.as_ref().is_some_and(|names| names.cut || unread || empty && (names.uncovered || recall.filed));
        let weak = recall.names.as_ref().and_then(|names| names.weak.as_ref()).filter(|_| empty);
        if unchecked {
            fired.push((Cause::NamesUnchecked, self.say("_LIMIT_NAMES_UNCHECKED")?.to_owned()));
        }
        fired.retain(|(cause, _)| asked || *cause != Cause::ProfilesUnread);
        let agenda = match draft.held::<AgendaLine>()?.0.as_str() {
            "" => String::new(),
            line => format!(" {line}"),
        };
        let cut = fired.iter().any(|(cause, _)| matches!(cause, Cause::OutOfTime | Cause::Unavailable));
        let unfinished = asked && cut && leads(draft).is_empty() && !self.unchanged(draft);
        let opening = opening(unfinished, weak.is_some(), unchecked && empty);
        if let Some(title) = weak.filter(|_| !unfinished) {
            // `read_next_action.attach_title`: only the plain search step gives way.
            if draft.get("next_action").is_some_and(|action| text(action, "state") == "slice_empty") {
                if let Some(mut action) = recall.frame.row_names.as_ref().and_then(|rules| rules.title_move.clone()) {
                    let J::Obj(fields) = &mut action else { return Err(Reason::BadFrame) };
                    let Some((_, J::Obj(args))) = fields.iter_mut().find(|(name, _)| name == "args") else {
                        return Err(Reason::BadFrame);
                    };
                    args.retain(|(name, _)| name != "title");
                    args.push(("title".to_owned(), J::str(title)));
                    replace_action(draft, action)?;
                }
            }
        }
        let summary = match opening {
            Some(sentence) => self.say(sentence)?.to_owned(),
            None => self.found(draft, !fired.is_empty())?,
        };
        if unfinished {
            self.search_instead(draft)?;
        }
        draft.put("user_summary", J::Str(format!("{summary}{agenda} {}", self.vault)))?;
        let limits: Vec<J> = capped(fired, self.most).into_iter().map(|(_, sentence)| J::Str(sentence)).collect();
        if limits.is_empty() {
            return Ok(());
        }
        draft.put("limits", J::Arr(limits))
    }
}

/// The sentence that opens a reply without a find: the first that applies. A sentence on names in Records is about one
/// part of what an unfinished search left out, so it never stands before that one.
fn opening(unfinished: bool, weak: bool, unchecked: bool) -> Option<&'static str> {
    [(unfinished, "_SUMMARY_UNFINISHED"), (weak, "_SUMMARY_WEAK_NAME"), (unchecked, "_LIMIT_NAMES_UNCHECKED")]
        .into_iter()
        .find_map(|(holds, sentence)| holds.then_some(sentence))
}

impl Summary {
    fn say(&self, name: &str) -> Result<&str, Reason> {
        self.say.get(name).map(String::as_str).ok_or(Reason::BadFrame)
    }

    /// `_limits`: each cause that holds, with its sentence.
    fn causes(&self, draft: &Draft, names_checked: bool) -> Result<Vec<(Cause, String)>, Reason> {
        let block = |name: &str| draft.get(name);
        let missing: Vec<&J> =
            items_of(block("missing")).iter().chain(draft.values().flat_map(|value| items(Some(value), "missing"))).collect();
        let reasons: BTreeSet<&str> = missing.iter().map(|entry| text(entry, "reason")).collect();
        let records_missing = missing.iter().any(|entry| text(entry, "role") == RECORDS);
        let mut fired: Vec<(Cause, String)> = Vec::new();

        let out_of_time = reasons.contains("task_lookup_budget");
        if out_of_time {
            fired.push((Cause::OutOfTime, self.say("_LIMIT_OUT_OF_TIME")?.to_owned()));
        } else if reasons.contains("task_candidates_truncated") || self.no_room.iter().any(|one| reasons.contains(one.as_str())) {
            fired.push((Cause::DidNotFit, self.say("_LIMIT_DID_NOT_FIT")?.to_owned()));
        }

        let (mut unread, mut rules_off, mut unlisted): (Vec<&str>, bool, bool) = (Vec::new(), false, false);
        for (name, words) in &self.blocks {
            let Some(block) = block(name) else { continue };
            let reason = text(block, "reason");
            let state = Some(text(block, "state")).filter(|state| !state.is_empty()).unwrap_or(reason);
            if state != UNAVAILABLE {
                continue;
            }
            if name == "standing_rules" && self.rules_off.iter().any(|one| one == reason) {
                rules_off = true;
            } else if name == "skills" {
                unlisted = true;
            } else if !unread.contains(&words.as_str()) {
                unread.push(words);
            }
        }
        if reasons.contains("task_lookup_unavailable") {
            let words = self.blocks.iter().find(|(name, _)| name == "task_context").ok_or(Reason::BadFrame)?.1.as_str();
            if !unread.contains(&words) {
                unread.push(words);
            }
        }
        if !unread.is_empty() {
            let sentence = self.say("_LIMIT_UNAVAILABLE")?.replace("<blocks>", &joined(&unread));
            fired.push((Cause::Unavailable, sentence));
        } else if reasons.contains("lane_failed") {
            fired.push((Cause::Unavailable, self.say("_LIMIT_UNAVAILABLE")?.replace(" (<blocks>)", "")));
        }
        if rules_off {
            fired.push((Cause::RulesOff, self.say("_LIMIT_RULES_OFF")?.to_owned()));
        }
        if block("domain_profiles").is_some_and(|one| text(one, "state") == "ready" && text(one, "selection") == "none") {
            fired.push((Cause::ProfilesUnread, self.say("_LIMIT_PROFILES_UNREAD")?.to_owned()));
        }
        if unlisted {
            fired.push((Cause::CollectionsUnavailable, self.say("_LIMIT_COLLECTIONS_UNAVAILABLE")?.to_owned()));
        }
        if truthy(block("lag")) || truthy(block("map").and_then(|map| map.get("stale"))) {
            fired.push((Cause::Stale, self.say("_LIMIT_STALE")?.to_owned()));
        }

        let of = |profile: &str| {
            items(block("turn_slice"), "items").iter().filter(|item| text(item, "collection_profile") == profile).collect::<Vec<_>>()
        };
        let served = self.served(draft);
        let turn_items = items(block("skills"), "turn_items").iter().chain(of(RECORDS));
        let reached = names(turn_items, &served);
        if !reached.is_empty() {
            let sentence = self.say("_LIMIT_COLLECTIONS_REACHED")?.replace("<names>", &joined(&reached));
            fired.push((Cause::CollectionsReached, sentence));
        }
        let planning = self.planning(draft, &of(PLANNING))?;
        if !planning.is_empty() {
            fired.push((Cause::PlanningReached, planning));
        }
        let listed = items(block("skills"), "items").iter().chain(items(block("skills"), "turn_items"));
        let listed = listed.into_iter().any(|item| text(item, "kind") == COLLECTION)
            || truthy(block("skills").and_then(|skills| skills.get("names")).and_then(|names| names.get(COLLECTION)));
        if reached.is_empty() && (listed || records_missing) && fired.iter().any(|(cause, _)| INCOMPLETE.contains(cause)) {
            let whole = if records_missing { Vec::new() } else { whole(draft) };
            let sentence = if whole.is_empty() {
                self.say(if names_checked { "_LIMIT_INCOMPLETE_RECORDS_WORDS" } else { "_LIMIT_INCOMPLETE_RECORDS" })?.to_owned()
            } else {
                self.say("_LIMIT_INCOMPLETE_BEYOND_RECORDS")?.replace("<names>", &joined(&whole))
            };
            fired.push((Cause::IncompleteRecords, sentence));
        }
        Ok(fired)
    }

    /// The references of the collections whose rows the reply holds (`_served_collections`).
    fn served<'d>(&self, draft: &'d Draft) -> BTreeSet<&'d str> {
        items(draft.get(RECORDS), "entries")
            .iter()
            .filter(|entry| self.served.iter().any(|state| state == text(entry, "state")))
            .filter_map(|entry| entry.get("collection"))
            .map(|collection| text(collection, "ref"))
            .filter(|reference| !reference.is_empty())
            .collect()
    }

    /// What the reply did not read of the plans that the turn reached, and the tool that reads them.
    fn planning(&self, draft: &Draft, plans: &[&J]) -> Result<String, Reason> {
        let none = BTreeSet::new();
        let mut sentence = match self.read_by_agenda(draft) {
            None => match names(plans.iter().copied(), &none) {
                names if names.is_empty() => String::new(),
                names => format!("Agenda coverage for {} is unclear.", joined(&names)),
            },
            Some(read) => {
                let (covered, unread): (Vec<&J>, Vec<&J>) = plans.iter().copied().partition(|item| read.contains(titled(item)));
                let mut said = Vec::new();
                for (name, plans) in [("_LIMIT_PLANNING_REACHED", unread), ("_LIMIT_PLANNING_AGENDA", covered)] {
                    let names = names(plans, &none);
                    if !names.is_empty() {
                        said.push(self.say(name)?.replace("<names>", &joined(&names)));
                    }
                }
                said.join(" ")
            }
        };
        let tool = plans.iter().map(|item| text(item, "collection_read_tool")).find(|tool| !tool.is_empty());
        if let (Some(tool), false) = (tool, sentence.is_empty()) {
            sentence.push_str(&self.say("_LIMIT_PLANNING_ROUTE")?.replace("<tool>", tool));
        }
        Ok(sentence)
    }

    /// `_agenda_plans`: the plans that the agenda names, or None when it does not say which it read.
    fn read_by_agenda<'d>(&self, draft: &'d Draft) -> Option<BTreeSet<&'d str>> {
        let Some(agenda) = draft.get("agenda") else { return Some(BTreeSet::new()) };
        if agenda.get("available") == Some(&J::Bool(false)) || agenda.get("counts").is_none() {
            return Some(BTreeSet::new());
        }
        let Some(J::Arr(plans)) = agenda.get("plans") else { return None };
        Some(plans.iter().filter_map(|plan| if let J::Str(name) = plan { Some(name.as_str()) } else { None }).collect())
    }

    /// Whether the caller holds a block from an earlier recall (`_any_unchanged`).
    fn unchanged(&self, draft: &Draft) -> bool {
        self.blocks.iter().filter_map(|(name, _)| draft.get(name)).any(|block| {
            block.get("unchanged") == Some(&J::Bool(true)) || text(block, "state") == "unchanged"
        })
    }

    /// `_user_summary` of a recall that finished.
    fn found(&self, draft: &Draft, limited: bool) -> Result<String, Reason> {
        let leads = leads(draft);
        let mut summary = if leads.is_empty() {
            self.say(if self.unchanged(draft) { "_SUMMARY_HELD" } else { "_SUMMARY_NONE" })?.to_owned()
        } else {
            let titles: Vec<&str> = leads.iter().map(|item| titled(item)).filter(|title| !title.is_empty()).take(NAMES).collect();
            let (name, one) = if leads.len() == 1 { ("_SUMMARY_LEAD_ONE", "it") } else { ("_SUMMARY_LEADS", "one") };
            let said = self.say(name)?.replace("<n>", &leads.len().to_string()).replace("<titles>", &joined(&titles));
            if leads.iter().any(|item| text(item, "collection_profile") != PLANNING) {
                format!("{said} Open {one} with read_page before relying on it.")
            } else {
                said
            }
        };
        if limited {
            summary = format!("{summary} {}", self.say("_SUMMARY_INCOMPLETE")?);
        }
        Ok(summary)
    }

    /// `read_next_action.attach_unfinished`.
    fn search_instead(&self, draft: &mut Draft) -> Result<(), Reason> {
        let earlier = draft.get("next_action");
        if earlier.is_some_and(|action| self.kept.iter().any(|state| state == text(action, "state"))) {
            return Ok(());
        }
        let Some(search) = &self.unfinished else { return Ok(()) };
        replace_action(draft, search.written("unfinished"))
    }
}

fn replace_action(draft: &mut Draft, action: J) -> Result<(), Reason> {
    let earlier = draft.get("next_action").map_or(0, |move_| length(text(move_, "say")));
    let used = draft.used + length(text(&action, "say")) - earlier;
    if used > draft.limit {
        draft.diagnose("next_action_unavailable");
        return Ok(());
    }
    draft.used = used;
    draft.put_at("next_action", "initiator", action)
}

/// The first sentences of the causes that hold. One of `HELD` takes the place of the last other one.
fn capped(fired: Vec<(Cause, String)>, most: usize) -> Vec<(Cause, String)> {
    let mut kept = fired;
    let rest = kept.split_off(kept.len().min(most));
    for one in rest.into_iter().filter(|(cause, _)| HELD.contains(cause)) {
        let Some(at) = kept.iter().rposition(|(cause, _)| !HELD.contains(cause)) else {
            if one.0 == Cause::NamesUnchecked {
                if let Some((_, sentence)) = kept.last_mut() {
                    sentence.push(' ');
                    sentence.push_str(&one.1);
                }
            }
            continue;
        };
        kept.remove(at);
        kept.push(one);
    }
    kept
}

/// `_leads`: the leads that the summary counts.
fn leads(draft: &Draft) -> Vec<&J> {
    [("task_context", "candidates"), ("turn_slice", "items"), ("positions", "items")]
        .into_iter()
        .flat_map(|(block, list)| items(draft.get(block), list))
        .collect()
}

/// `_collection_names`: the titles of up to three collections whose rows the reply does not hold.
fn names<'d>(leads: impl IntoIterator<Item = &'d J>, served: &BTreeSet<&str>) -> Vec<&'d str> {
    let mut names = Vec::new();
    for item in leads {
        let held = served.contains(text(item, "ref")) || served.contains(text(item, "path"));
        let name = titled(item);
        if text(item, "kind") == COLLECTION && !held && !name.is_empty() && !names.contains(&name) {
            names.push(name);
        }
    }
    names.truncate(NAMES);
    names
}

/// `_served_whole`: the titles of the reached collections, when the reply holds every row and value of each.
fn whole(draft: &Draft) -> Vec<&str> {
    let entries = items(draft.get(RECORDS), "entries");
    let whole = |entry: &J| {
        text(entry, "state") == "ready" && entry.get("truncated") == Some(&J::Bool(false)) && !truthy(entry.get("left_out"))
    };
    if !entries.iter().all(whole) {
        return Vec::new();
    }
    entries.iter().filter_map(|entry| entry.get("collection")).map(titled).filter(|name| !name.is_empty()).collect()
}

/// `_title`.
fn titled(item: &J) -> &str {
    ["title", "name", "ref"].into_iter().map(|key| text(item, key)).find(|found| !found.is_empty()).unwrap_or_default()
}

/// `_join_names`.
fn joined(names: &[&str]) -> String {
    match names {
        [] => String::new(),
        [one] => (*one).to_owned(),
        [most @ .., last] => format!("{} and {last}", most.join(", ")),
    }
}

fn items_of(list: Option<&J>) -> &[J] {
    if let Some(J::Arr(items)) = list { items } else { &[] }
}

fn text<'j>(value: &'j J, key: &str) -> &'j str {
    if let Some(J::Str(text)) = value.get(key) { text } else { "" }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a reply that names four gaps and leaves out the one way to the rows, or that its rows can be old.
    #[test]
    fn a_way_to_the_rows_and_their_age_take_the_place_of_another_limit() {
        use Cause::*;
        let kept = |causes: &[Cause]| -> Vec<Cause> {
            let fired = causes.iter().map(|cause| (*cause, String::new())).collect();
            capped(fired, 4).into_iter().map(|(cause, _)| cause).collect()
        };
        let causes = [OutOfTime, Unavailable, RulesOff, ProfilesUnread, CollectionsReached, PlanningReached];
        assert!(kept(&causes) == [OutOfTime, Unavailable, CollectionsReached, PlanningReached]);
        assert!(kept(&[OutOfTime, Unavailable, RulesOff, ProfilesUnread, Stale]) == [OutOfTime, Unavailable, RulesOff, Stale]);
        let held = [OutOfTime, Unavailable, RulesOff, CollectionsUnavailable, Stale, PlanningReached, IncompleteRecords];
        assert!(kept(&held) == [CollectionsUnavailable, Stale, PlanningReached, IncompleteRecords]);
    }

    /// Catches a recall that ran out of time and speaks only of names in Records.
    #[test]
    fn an_unfinished_search_is_said_before_a_name() {
        assert_eq!(opening(true, true, true), Some("_SUMMARY_UNFINISHED"));
        assert_eq!(opening(false, true, true), Some("_SUMMARY_WEAK_NAME"));
        assert_eq!(opening(false, false, true), Some("_LIMIT_NAMES_UNCHECKED"));
        assert_eq!(opening(false, false, false), None);
    }
}
