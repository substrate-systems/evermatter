//! A question that the engine asks in the middle of a request, on the request's own connection.
//!
//! The client answers it before it reads the reply (`read_engine_client._Connection.call`). The engine waits for a
//! short time only. An answer that comes later is read and dropped with the connection's next frame.

use std::cell::Cell;
use std::time::Instant;

use serde::de::DeserializeOwned;
use serde_json::{json, Value};

use crate::frame::{decode_object, Line, Next, MAX_REQUEST_BYTES};
use crate::protocol::{Reason, Request};

/// The operation of the frame that asks, and of the one that answers.
const ASK: &str = "ask";
pub const ANSWER: &str = "answer";

/// What came of one question.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Outcome {
    /// The request ended before it read an answer.
    Unread,
    Answered,
    Late,
    /// The client could not say.
    Failed,
}

#[derive(Clone, Copy)]
pub struct Asked {
    outcome: Outcome,
    /// How long the request stood still for the answer.
    waited_ms: f64,
    /// How long the client worked for it, by its own clock.
    worked_ms: f64,
}

/// The client of one request.
pub struct Client<'a> {
    line: &'a Line,
    request: &'a Request,
    /// The end of the request, which ends a wait too.
    deadline: Instant,
    asked: Cell<Option<Asked>>,
}

impl<'a> Client<'a> {
    pub fn new(line: &'a Line, request: &'a Request, deadline: Instant) -> Client<'a> {
        Client { line, request, deadline, asked: Cell::new(None) }
    }

    /// Send a question, and go on. `answer` reads what comes back. False when this client answers none.
    pub fn ask(&self, question: &str, about: Value) -> Result<bool, Reason> {
        if self.request.answers {
            let frame = json!({"id": self.request.id, "op": ASK, "ask": question, "about": about});
            self.line.send(frame.to_string().as_bytes()).map_err(|_| Reason::DoorGone)?;
            self.asked.set(Some(Asked { outcome: Outcome::Unread, waited_ms: 0.0, worked_ms: 0.0 }));
        }
        Ok(self.request.answers)
    }

    /// The client's answer. None when it does not come before `until`, or says that the client could not look.
    pub fn answer<T: DeserializeOwned>(&self, until: Instant) -> Result<Option<T>, Reason> {
        let started = Instant::now();
        let read = self.line.next(MAX_REQUEST_BYTES, Some(until.min(self.deadline)));
        let told = |outcome, worked_ms| {
            self.asked.set(Some(Asked { outcome, waited_ms: started.elapsed().as_secs_f64() * 1000.0, worked_ms }));
        };
        let body = match read {
            Ok(Next::Frame(body)) => body,
            Ok(Next::Late) => {
                told(Outcome::Late, 0.0);
                return Ok(None);
            }
            Ok(Next::Ended) | Err(_) => return Err(Reason::DoorGone),
        };
        let mut answer = decode_object(&body).map_err(|_| Reason::BadFrame)?;
        let mine = ["id", "op"].map(|key| answer.get(key).and_then(Value::as_str));
        if mine != [Some(self.request.id.as_str()), Some(ANSWER)] {
            return Err(Reason::BadFrame);
        }
        let worked_ms = answer.get("worked_ms").and_then(Value::as_f64).unwrap_or(0.0);
        match answer.remove("answer") {
            None | Some(Value::Null) => {
                told(Outcome::Failed, worked_ms);
                Ok(None)
            }
            Some(said) => {
                told(Outcome::Answered, worked_ms);
                serde_json::from_value(said).map(Some).map_err(|_| Reason::BadFrame)
            }
        }
    }

    /// The worker encodes only the text of this request, under the same deadline as the read.
    pub fn query_vector(&self) -> Result<Vec<f32>, Reason> {
        if !self.ask("query_vector", Value::Null)? {
            return Err(Reason::VectorLane);
        }
        self.answer::<Vec<f32>>(self.deadline)?
            .filter(|query| crate::resident::matrix::unit(query))
            .ok_or(Reason::VectorLane)
    }

    pub fn asked(&self) -> Option<Asked> {
        self.asked.get()
    }
}

/// The questions of this engine so far, for its status: what the client's answers cost the requests.
#[derive(Default)]
pub struct Asks {
    asked: u64,
    answered: u64,
    late: u64,
    failed: u64,
    waited: Times,
    worked: Times,
}

#[derive(Default)]
struct Times {
    total: f64,
    longest: f64,
}

impl Times {
    fn add(&mut self, ms: f64) {
        self.total += ms;
        self.longest = self.longest.max(ms);
    }

    fn report(&self) -> Value {
        json!({"total": self.total, "longest": self.longest})
    }
}

impl Asks {
    pub fn add(&mut self, asked: Asked) {
        self.asked += 1;
        match asked.outcome {
            Outcome::Unread => {}
            Outcome::Answered => self.answered += 1,
            Outcome::Late => self.late += 1,
            Outcome::Failed => self.failed += 1,
        }
        self.waited.add(asked.waited_ms);
        self.worked.add(asked.worked_ms);
    }

    pub fn report(&self) -> Value {
        json!({
            "asked": self.asked, "answered": self.answered, "late": self.late, "failed": self.failed,
            "waited_ms": self.waited.report(), "worked_ms": self.worked.report(),
        })
    }
}
