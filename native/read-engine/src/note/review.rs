//! Why a note stands as it is in the graph: the review that Python keeps for each note, and the transition that a save
//! prepares (`relation_review`, `semantic_writes._existing_transition_token`).

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{json, Map, Value};

use super::page::{is_reviewed, stored, Side, Stored};
use super::relations::{Direction, Relations};
use super::rules::Rules;
use super::terminal::{Cut, MAX_FACTS, MAX_ITEMS};
use super::{back, require, written};
use crate::derive::page::Page;
use crate::derive::temporal::DateTime;
use crate::edge::text::observation::reviewed_none;
use crate::edge::text::Body;
use crate::json::J;
use crate::model::PageRef;
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::read::canonical_uuid;
use crate::save::plan::Base;
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// The kinds of a note's creation receipt that say why it needs no relation.
pub const REVIEWED_NONE: &str = "reviewed_none";
pub const QUALIFYING: &str = "qualifying_relation";
const BOOTSTRAP: &str = "bootstrap";
/// How a note is connected: by a relation that says how two pages relate, or only as a link connects them.
pub const TYPED: &str = "typed";
pub const CONNECTIVITY: &str = "connectivity";
/// `relation_review`'s bound on the decisions of one note, and on the bytes of one.
const MAX_DECISIONS: i64 = 256;
const MAX_ARTIFACT_BYTES: usize = 16 * 1024;
/// In nanoseconds, as the clock.
const SECOND: i64 = 1_000_000_000;
/// How old a preview may be, and how far ahead of the clock (`semantic_writes._MAX_REVIEWED_STAMP_AGE`, `_SKEW`).
const OLDEST: i64 = 24 * 60 * 60 * SECOND;
const NEWEST: i64 = 5 * 60 * SECOND;
/// What the caller of a page that takes no review learns of a reason.
pub const UNREVIEWED: &str = "No link review applies to this page, so the unlinked reason was not recorded.";
/// The advice to the caller of a note whose review a relation makes needless: the review is of another text than the
/// note's (`STALE`), or of exactly this one, as where a save gives a note relations and keeps its text.
const STALE: &str = "cleanup_stale_review";
const CURRENT: &str = "cleanup_relation_review";

/// `semantic_contract.review_content_fingerprint` of a text with line feeds only. A text without a line end at its end
/// counts as one that has it.
pub fn fingerprint(id: &str, text: &str) -> String {
    let end = if text.ends_with('\n') { "" } else { "\n" };
    let source = hex_digest(format!("{text}{end}").as_bytes());
    let bound = json!({"schema_version": 1, "page_identity": id, "normalized_source_hash": source});
    hex_digest(bound.to_string().as_bytes())
}

/// The caller's reason for a note without a relation, where the save keeps it. Elsewhere `warnings` says that it does
/// not (`relation_review.check_review_fields`).
pub fn kept<'r>(
    reason: Option<&'r str>,
    note: &Page,
    rules: &Rules,
    warnings: &mut Vec<String>,
) -> Result<Option<&'r str>, Refusal> {
    let is_kept = is_reviewed(note, rules)?;
    warnings.extend(reason.filter(|_| !is_kept).map(|_| UNREVIEWED.to_owned()));
    Ok(reason.filter(|_| is_kept))
}

/// What the store keeps of the reviews of one note.
pub struct Reviews {
    folder: String,
    id: String,
    /// The kind of the receipt that the note's creation left, and the fingerprint of the text that it is of.
    creation: Option<(String, String)>,
    /// The fingerprint of the note before the save.
    before: String,
    /// The slot of the last prepared transition.
    pub slot: Option<Base>,
    /// The decision that the slot rests on.
    decided: Option<(PageRef, Base)>,
    /// The decision that says why the note, as it stands, needs no relation.
    pub(crate) current: Option<PageRef>,
}

/// The note on one side of the save.
pub struct Version<'a> {
    pub path: &'a str,
    pub sha256: &'a str,
    pub fingerprint: &'a str,
}

impl Reviews {
    pub fn load(store: &Connection, rules: &Rules, id: &str, before: &Version) -> Result<Reviews, Refusal> {
        let folder = format!("{}/lifecycle/{id}", rules.reviews);
        let count = "SELECT count(*) FROM store_pages WHERE path >= ?1 || '/' AND path < ?1 || '0'";
        let count: i64 = store.query_row(count, [&folder], |row| row.get(0))?;
        require(count <= MAX_DECISIONS, PageUnported)?;
        let creation = match stored(store, &format!("{}/{id}.json", rules.reviews))? {
            Some(receipt) => Some(created(&receipt, id)?),
            None => None,
        };
        let (id, was) = (id.to_owned(), before.fingerprint.to_owned());
        let mut reviews = Reviews { id, creation, before: was, slot: None, decided: None, current: None, folder };
        reviews.current = reviews.decision(store, before.fingerprint)?.map(|(page, _)| page);
        let Some(slot) = stored(store, reviews.slot_page()?.as_str())? else { return Ok(reviews) };
        let record = record(&slot)?;
        require(record["page_identity"] == reviews.id.as_str(), PageUnported)?;
        let shows = |path: &str, source: &str| record[path] == before.path && record[source] == before.sha256;
        let is_committed =
            shows("after_path", "after_source_hash") && record["after_fingerprint"] == before.fingerprint;
        // A slot whose earlier side is the note as it stands is pending: its save must end first.
        require(is_committed || !shows("before_path", "before_source_hash"), PageUnported)?;
        if let Some(reference) = record["decision_reference"].as_str() {
            let decision = reviews.referenced(store, reference)?;
            require(record["decision_bytes_hash"] == decision.1.sha256, PageUnported)?;
            reviews.decided = Some(decision);
        }
        // Where the note has changed since, by a save of another note that gave it an anchor or by hand, the slot says
        // nothing of it and is only replaced.
        if let (true, None, Some(carried)) = (is_committed, &reviews.current, record["carried_from"].as_str()) {
            reviews.current = Some(reviews.referenced(store, carried)?.0);
        }
        reviews.slot = Some(slot.base);
        Ok(reviews)
    }

    pub fn slot_page(&self) -> Result<PageRef, Refusal> {
        PageRef::new(format!("{}/prepared.json", self.folder)).ok_or_else(|| back(PageUnported))
    }

    pub(crate) fn decision_page(&self, fingerprint: &str) -> Result<PageRef, Refusal> {
        PageRef::new(format!("{}/{fingerprint}.json", self.folder)).ok_or_else(|| back(PageUnported))
    }

    /// The decision that a slot names.
    fn referenced(&self, store: &Connection, reference: &str) -> Result<(PageRef, Base), Refusal> {
        let name = reference.strip_prefix(&format!("{}/", self.folder)).and_then(|name| name.strip_suffix(".json"));
        self.decision(store, name.ok_or_else(|| back(PageUnported))?)?.ok_or_else(|| back(PageUnported))
    }

    /// The decision for the text with this fingerprint. Refuses one that this engine would write in other bytes.
    fn decision(&self, store: &Connection, fingerprint: &str) -> Result<Option<(PageRef, Base)>, Refusal> {
        let page = self.decision_page(fingerprint)?;
        let Some(held) = stored(store, page.as_str())? else { return Ok(None) };
        let reason = record(&held)?["reason"].as_str().map(str::to_owned).ok_or_else(|| back(PageUnported))?;
        let same = reviewed_none(&self.id, fingerprint, &reason);
        require(same.bytes() == held.text.as_bytes(), PageUnported)?;
        Ok(Some((page, held.base)))
    }

    /// The slot's decision, which the save must find as it was.
    pub fn read(&self) -> Option<(PageRef, Base)> {
        self.decided.clone()
    }

    /// The advice where a relation makes a review needless (`_satisfied_actions`). A decision that an earlier save
    /// carried is found by the text that it was carried to, and is of an older one.
    fn needless(&self, after: &str) -> Option<&'static str> {
        if self.current.is_some() && self.before == after {
            return Some(STALE);
        }
        let (kind, text) = self.creation.as_ref()?;
        let is_review = matches!(kind.as_str(), REVIEWED_NONE | BOOTSTRAP);
        is_review.then_some(if text == after { CURRENT } else { STALE })
    }
}

fn record(file: &Stored) -> Result<Value, Refusal> {
    require(file.text.len() <= MAX_ARTIFACT_BYTES, PageUnported)?;
    serde_json::from_str(&file.text).map_err(|_| back(PageUnported))
}

fn created(receipt: &Stored, id: &str) -> Result<(String, String), Refusal> {
    let receipt = record(receipt)?;
    require(receipt["page_identity"] == id, PageUnported)?;
    let text = |key: &str| receipt[key].as_str().map(str::to_owned).ok_or_else(|| back(PageUnported));
    Ok((text("kind")?, text("content_fingerprint")?))
}

/// Why the note may stand as the save leaves it.
pub enum Standing {
    /// It has relations, by direction and identity, that connect it so.
    Related { signal: &'static str, facts: Vec<(Direction, J)>, advice: Option<&'static str> },
    /// It has no such relation, but its prose links to this many pages.
    Linked { pages: usize, advice: Option<&'static str> },
    /// An earlier review still holds: a lifecycle decision, or the one of the note's creation.
    Carried(Option<PageRef>),
    /// The caller says why, in this save.
    Stated { page: PageRef, body: Body },
}

impl Standing {
    pub fn of(
        store: &Connection,
        reviews: &Reviews,
        (signal, facts): (&'static str, Vec<(Direction, J)>),
        linked: usize,
        after: &str,
        reason: Option<&str>,
        was_connected: impl FnOnce() -> Result<bool, Refusal>,
    ) -> Result<Standing, Refusal> {
        let decision = reviews.decision_page(after)?;
        require(stored(store, decision.as_str())?.is_none(), PageUnported)?;
        if !facts.is_empty() {
            return Ok(Standing::Related { signal, facts, advice: reviews.needless(after) });
        }
        if linked > 0 {
            return Ok(Standing::Linked { pages: linked, advice: reviews.needless(after) });
        }
        // The review lapses with the save that takes the note's last connection (`_relation_disposition`, `prior`).
        let is_kept = reviews.current.is_some() || reviews.creation.as_ref().is_some_and(|(kind, _)| kind == REVIEWED_NONE);
        if is_kept && !was_connected()? {
            return Ok(Standing::Carried(reviews.current.clone()));
        }
        let reason = reason.ok_or_else(|| back(PageUnported))?;
        Ok(Standing::Stated { page: decision, body: reviewed_none(&reviews.id, after, reason) })
    }

    /// The advice that an answer repeats: a note with relations needs no review that says it has none.
    pub fn actions(&self) -> J {
        J::Arr(self.advice().map(J::str).into_iter().collect())
    }

    pub(crate) fn advice(&self) -> Option<&'static str> {
        match self {
            Standing::Related { advice, .. } | Standing::Linked { advice, .. } => *advice,
            _ => None,
        }
    }

    /// Whether the note is connected, though no typed relation connects it.
    pub fn is_untyped(&self) -> bool {
        matches!(self, Standing::Related { signal: CONNECTIVITY, .. } | Standing::Linked { .. })
    }

    /// `relation_disposition` of a note with these relations.
    pub fn answer(&self, relations: &Relations, cut: &mut Cut) -> J {
        let rejected = relations.rejected();
        let outbound = |pages: &usize| vec![Direction::Outbound; *pages];
        let (signal, directions, facts) = match self {
            Standing::Related { signal, facts, .. } => {
                (Some(*signal), facts.iter().map(|fact| fact.0).collect(), facts.as_slice())
            }
            Standing::Linked { pages, .. } => (Some(CONNECTIVITY), outbound(pages), [].as_slice()),
            _ => (None, Vec::new(), [].as_slice()),
        };
        let mut omitted = Vec::new();
        for (name, count, most) in [
            ("qualifying_directions", directions.len(), MAX_ITEMS),
            ("qualifying_facts", facts.len(), MAX_FACTS),
            ("rejected_facts", rejected.len(), MAX_FACTS),
        ] {
            if count > most {
                omitted.push((name.to_owned(), J::Int((count - most) as i64)));
            }
        }
        let directions = directions.iter().take(MAX_ITEMS).map(|direction| J::str(direction.name()));
        let facts = facts.iter().take(MAX_FACTS).map(|(_, fact)| cut.value(fact)).collect();
        let rejected = rejected.iter().take(MAX_FACTS).map(|fact| cut.value(fact)).collect();
        let mut answer = vec![
            ("kind", J::str(signal.map_or(REVIEWED_NONE, |_| QUALIFYING))),
            ("satisfied", J::Bool(true)),
            ("current", J::Bool(true)),
            ("qualifying_directions", J::Arr(directions.collect())),
            ("qualifying_facts", J::Arr(facts)),
            ("rejected_facts", J::Arr(rejected)),
            ("actions", self.actions()),
            ("omitted_counts", J::Obj(omitted)),
        ];
        if let Some(signal) = signal {
            answer.push(("qualifying_signal", J::str(signal)));
        }
        J::Obj(answer.into_iter().map(|(key, value)| (key.to_owned(), value)).collect())
    }
}

/// The earlier preview of a save that the caller now commits (`review`): what its token holds that the engine cannot
/// work out again. A save whose own token is another one goes back, so nothing else of the token is read.
#[derive(Deserialize)]
pub struct Previewed {
    #[serde(skip)]
    pub token: String,
    /// The time of the preview, to the microsecond.
    #[serde(rename = "history_at")]
    pub at: String,
    #[serde(rename = "transition_id")]
    pub id: String,
    stamp: String,
}

impl Previewed {
    pub fn read(token: String) -> Result<Previewed, Refusal> {
        let preview = bytes(&token).and_then(|bytes| serde_json::from_slice::<Previewed>(&bytes).ok());
        let preview = preview.ok_or_else(|| back(ArgsUnported))?;
        let is_exact = DateTime::parse(&preview.at).is_some_and(|at| at.micros != 0 && written(&at) == preview.at);
        require(is_exact && canonical_uuid(&preview.id), ArgsUnported)?;
        Ok(Previewed { token, ..preview })
    }

    /// What the header's `updated` says, which the preview showed (`semantic_writes.reviewed_transition_stamp`).
    pub fn stamp(&self, now: i64) -> Result<&str, Refusal> {
        let second = |ns: i64| written(&DateTime { micros: 0, ..DateTime::at(ns) });
        let is_second = DateTime::parse(&self.stamp).is_some_and(|at| at.micros == 0 && written(&at) == self.stamp);
        // One second less than Python takes, for the part of a second that the stamp leaves out.
        let is_current = second(now - OLDEST + SECOND) <= self.stamp && self.stamp <= second(now + NEWEST - SECOND);
        require(is_second && is_current, ArgsUnported)?;
        Ok(&self.stamp)
    }
}

/// One change of a note, as its token binds it.
pub struct Transition<'a> {
    /// The time of the save or of its preview, to the microsecond.
    pub at: &'a str,
    /// The time of the save, to the microsecond.
    pub now: &'a str,
    /// A UUID with dashes.
    pub id: &'a str,
    pub operation: &'a str,
    pub before: Version<'a>,
    pub after: Version<'a>,
    pub day: &'a str,
    pub relations: Option<&'a str>,
    pub release: &'a str,
}

impl Transition<'_> {
    /// The token that a caller can repeat the save with.
    pub fn token(&self) -> String {
        let mut bound = json!({
            "version": 1, "history_at": self.at, "transition_id": self.id, "operation": self.operation,
            "path": self.after.path, "before_hash": self.before.sha256, "after_hash": self.after.sha256,
            "stamp": self.day, "exomem_version": self.release,
        });
        if let Some(digest) = self.relations {
            bound["relationship_digest"] = digest.into();
        }
        base64url(bound.to_string().as_bytes())
    }

    /// The prepared slot, without the digest that only the turn knows.
    pub fn slot(&self, note: &Side, token: &str, standing: &Standing) -> Map<String, Value> {
        let (decision, bytes) = match standing {
            Standing::Stated { page, body } => (Some(page.as_str()), Some(hex_digest(body.bytes()))),
            _ => (None, None),
        };
        let carried = match standing {
            Standing::Carried(Some(decision)) => Some(decision.as_str()),
            _ => None,
        };
        let slot = json!({
            "schema_version": 1, "contract_version": 1, "kind": "prepared_transition", "operation": self.operation,
            "page_identity": note.id, "transition_id": self.id, "provenance_server_at": self.now,
            "transition_token_hash": hex_digest(token.as_bytes()),
            "before_path": self.before.path, "before_source_hash": self.before.sha256,
            "after_path": self.after.path, "after_source_hash": self.after.sha256,
            "after_fingerprint": self.after.fingerprint,
            "decision_reference": decision, "decision_bytes_hash": bytes, "carried_from": carried,
        });
        match slot {
            Value::Object(slot) => slot,
            _ => unreachable!("the literal is an object"),
        }
    }
}

const LETTERS: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

/// The bytes that `base64url` made `text` of.
pub(super) fn bytes(text: &str) -> Option<Vec<u8>> {
    let mut bytes = Vec::with_capacity(text.len());
    for chunk in text.as_bytes().chunks(4) {
        let place = |letter: &u8| LETTERS.iter().position(|known| known == letter);
        let bits = chunk.iter().try_fold(0u32, |bits, letter| Some(bits << 6 | place(letter)? as u32))?;
        bytes.extend(&(bits << (6 * (4 - chunk.len()))).to_be_bytes()[1..chunk.len()]);
    }
    Some(bytes)
}

/// `base64.urlsafe_b64encode` without the padding.
pub fn base64url(bytes: &[u8]) -> String {
    let mut text = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let bits = chunk.iter().fold(0u32, |bits, &byte| bits << 8 | u32::from(byte)) << (8 * (3 - chunk.len()));
        for at in 0..=chunk.len() {
            text.push(LETTERS[(bits >> (18 - 6 * at) & 63) as usize] as char);
        }
    }
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    fn token(at: &str, id: &str, stamp: &str) -> String {
        base64url(json!({"history_at": at, "transition_id": id, "stamp": stamp, "version": 1}).to_string().as_bytes())
    }

    /// Catches a reason that is filed where Python does not look for it.
    #[test]
    fn a_missing_last_line_end_does_not_change_a_review() {
        assert_eq!(fingerprint("a", "Words."), fingerprint("a", "Words.\n"));
        assert_eq!(fingerprint("a", ""), fingerprint("a", "\n"));
        assert_ne!(fingerprint("a", "Words.\n"), fingerprint("a", "Words.\n\n"));
    }

    /// Catches the advice about an older review for a note that got a relation and kept the text that was reviewed.
    #[test]
    fn a_needless_review_is_named_by_the_text_that_it_is_of() {
        let reviews = |kind: &str, is_carried: bool| Reviews {
            folder: "reviews/a".to_owned(),
            id: "a".to_owned(),
            creation: Some((kind.to_owned(), "first".to_owned())),
            before: "second".to_owned(),
            slot: None,
            decided: None,
            current: is_carried.then(|| PageRef::new("reviews/a/first.json").unwrap()),
        };
        for kind in [REVIEWED_NONE, BOOTSTRAP] {
            assert_eq!(reviews(kind, false).needless("first"), Some(CURRENT));
            assert_eq!(reviews(kind, false).needless("second"), Some(STALE));
        }
        assert_eq!(reviews("qualifying", false).needless("first"), None);
        assert_eq!(reviews("qualifying", true).needless("second"), Some(STALE));
        assert_eq!(reviews("qualifying", true).needless("third"), None);
    }

    /// Catches a preview that commits after Python would refuse it as stale, and an id that names a file elsewhere.
    #[test]
    fn a_preview_holds_for_a_day_and_names_only_its_own_history() {
        const NOON: i64 = 1_773_144_000 * SECOND;
        let (at, id) = ("2026-03-10T11:59:59.000001Z", "11111111-1111-4111-8111-111111111111");
        let stamp = |stamp: &str| Previewed::read(token(at, id, stamp)).unwrap().stamp(NOON).map(str::to_owned);
        for held in ["2026-03-10T11:59:59Z", "2026-03-09T12:00:01Z", "2026-03-10T12:04:59Z"] {
            assert_eq!(stamp(held).unwrap(), held);
        }
        for refused in ["2026-03-09T11:59:59Z", "2026-03-10T12:05:01Z", "2026-03-10", "2026-03-10T11:59:59+00:00", ""] {
            assert!(stamp(refused).is_err(), "{refused}");
        }
        for (at, id) in [(at, "../../other"), ("2026-03-10T11:59:59Z", id), ("../2026", id)] {
            assert!(Previewed::read(token(at, id, "2026-03-10T11:59:59Z")).is_err());
        }
        assert!(Previewed::read("no token".to_owned()).is_err() && Previewed::read(String::new()).is_err());
    }
}
