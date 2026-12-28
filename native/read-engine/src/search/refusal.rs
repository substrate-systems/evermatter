//! A search that Python answers with an error. The worker words each one in the frame (`read_engine_search_state._refused`);
//! the engine decides only which one a request gets.

use serde::Deserialize;

use crate::json::J;
use crate::protocol::{Reason, Reply, Request, Status, Timings};

/// Why a request gets no result.
#[derive(Debug, PartialEq)]
pub(super) enum Stop {
    /// Python answers it.
    HandBack(Reason),
    /// This is Python's answer: the `error` of its reply.
    Refused(J),
}

impl From<Reason> for Stop {
    fn from(reason: Reason) -> Stop {
        Stop::HandBack(reason)
    }
}

/// An `error` that repeats a word of the caller's: its message is cut at each place of that word.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Naming {
    code: String,
    message: Vec<String>,
}

impl Naming {
    pub fn of(&self, word: &str) -> J {
        J::obj([("code", J::str(&self.code)), ("message", J::str(&self.message.join(word)))])
    }
}

/// The reply with `error`. Python refuses before it logs a search and shows no page, so nothing else goes with it.
pub(super) fn reply(request: &Request, error: &J, revision: Option<i64>) -> Reply {
    Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply: J::obj([("error", error.clone())]),
        records: Vec::new(),
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    }
}
