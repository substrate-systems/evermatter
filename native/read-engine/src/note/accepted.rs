//! The relation that a caller accepts of those that Python suggests (`relation_queue.accept`), as the operation
//! `connections.accept_relation`: an edit of the page that writes one relation line.
//!
//! Python says which line that is. It finds a suggestion in an index beside the store, and keeps what a person said of it in
//! a file of its own. So it states its choice with the revision of the store that it chose at, and any other revision gives
//! the call back.

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::Value;

use super::edit::{self, Change, Chosen, Pair};
use super::edited::{is_one_at_most, Position};
use super::{back, require, Vault};
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, GraphBehind, PageUnported};
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};

const ASKED: &str = "connections.accept_relation";
/// How the audit rows name the save.
const COMMAND: &str = "connect_memory";
/// The section that a new line goes to (`relation_queue.accept`).
const SECTION: &str = "Relations";

/// A call as `evermatter.save_state_accept.spelled` gives it. A field that this engine does not know, such as a recorded
/// decision on the vocabulary, gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wire {
    #[serde(rename = "operation")]
    _operation: String,
    arguments: Arguments,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    #[serde(rename = "ref")]
    suggestion: String,
    expected_fingerprint: String,
    /// Python judges these for the choice that it states.
    #[serde(rename = "path")]
    _path: Option<String>,
    #[serde(rename = "expected_hash")]
    _expected_hash: String,
    #[serde(rename = "why")]
    _why: String,
    #[serde(rename = "requested_relation")]
    _requested_relation: Option<String>,
}

/// What Python chose (`evermatter.save_state_accept`).
#[derive(Deserialize)]
struct Choice {
    revision: i64,
    path: String,
    sha256: String,
    #[serde(rename = "ref")]
    suggestion: String,
    fingerprint: String,
    /// The caller's reason, with the reading that the suggestion rests on.
    why: String,
    bullet: String,
    /// The line of the page that the bullet takes the place of. None: the bullet is a new line.
    line: Option<String>,
    to: String,
    relation: String,
    relation_label: String,
    authored_label: String,
    method: String,
    /// Whether only this acceptance lets the relation in (`relation_barrier._accepted`).
    is_weak: bool,
    sensed: Option<Sensed>,
}

#[derive(Deserialize)]
struct Sensed {
    relation: String,
    reading_id: String,
}

pub fn is_asked(args: &Value) -> bool {
    args["operation"] == ASKED
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let asked = Wire::deserialize(&request.args).map_err(|_| back(ArgsUnported))?.arguments;
    let choice: Choice = request.stated("accept")?;
    request.agrees((&asked.suggestion, &asked.expected_fingerprint) == (&choice.suggestion, &choice.fingerprint), "choice")?;
    let revision: i64 = store.query_row("SELECT revision FROM store_mode WHERE id = 1", [], |row| row.get(0))?;
    require(revision == choice.revision, GraphBehind)?;
    let vault = Vault::of(request, store)?;
    let text = choice.bullet.clone();
    let change = match &choice.line {
        Some(line) => Change::Text(Pair { old_text: line.clone(), new_text: text, replace_all: None }),
        None => Change::Section { heading: SECTION.to_owned(), position: Position::Append, is_made: true, text },
    };
    let call = edit::Call::of(choice.path.clone(), choice.why.clone(), change, &vault.rules)?;
    let chosen = Chosen {
        command: COMMAND,
        edge: choice.is_weak.then_some((choice.relation.as_str(), choice.to.as_str())),
        // Python takes the first of several such sections, and sees none under a heading of another form.
        fits: &|path, sha256, body| {
            require((path, sha256) == (choice.path.as_str(), choice.sha256.as_str()), GraphBehind)?;
            require(choice.line.is_some() || is_one_at_most(body, SECTION), PageUnported)
        },
        answer: &|edited| answer(&choice, edited),
    };
    edit::made(request, store, &vault, call, Some(chosen))
}

/// The answer of `relation_queue.accept` around that of its edit.
fn answer(choice: &Choice, edited: J) -> J {
    let sensed = choice.sensed.as_ref().map(|sensed| {
        J::obj([("relation", J::str(&sensed.relation)), ("reading_id", J::str(&sensed.reading_id))])
    });
    let fields = [
        ("accepted", J::Bool(true)),
        ("ref", J::str(&choice.suggestion)),
        ("path", J::str(&choice.path)),
        ("from", J::str(&choice.path)),
        ("to", J::str(&choice.to)),
        ("relation_type", J::str(&choice.relation)),
        ("relation_label", J::str(&choice.relation_label)),
        ("authored_label", J::str(&choice.authored_label)),
        ("method", J::str(&choice.method)),
        ("fingerprint", J::str(&choice.fingerprint)),
        ("bullet", J::str(&choice.bullet)),
        ("edit", edited),
    ];
    J::obj(fields.into_iter().chain(sensed.map(|sensed| ("sensed", sensed))))
}
