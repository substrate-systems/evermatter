//! One review item by its reference (`review_memory` in the mode `item`).
//!
//! Python asks first which kind of reference it has, by its shape. Here are the two kinds that stored rows and a few
//! pages settle: a proposal of the worker, and a finding that has a stored entry. Each other kind goes back, and so does
//! a reference that names nothing now, for Python words that.

pub(super) mod proposal;
pub(super) mod signal;
pub(super) mod stored;

use std::path::Path;

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::store::{Window, STORE_FILE};

use super::dispositions::revision;
use super::page::{self, Loader};
use super::request::{admit_vault, served, Args, DOORS};
use super::upkeep;

/// The `review_item` part of a request's `state` (`read_engine_review_item_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// What a review reference starts with, and what one of the worker's proposals does.
    review: String,
    upkeep: String,
    /// What a finding is checked by. None in a frame for a reference of another kind.
    pub signals: Option<signal::State>,
}

impl State {
    pub fn of(request: &Request) -> Result<State, Reason> {
        request.state.get("review_item").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)
    }
}

/// What a reference names, with its id.
#[derive(Debug, PartialEq)]
pub enum Kind {
    Proposal(String),
    Signal(String),
}

impl Kind {
    /// Of the kinds that both reads ask for, in the order in which they ask.
    pub fn of(asked: &str, state: &State) -> Result<Kind, Reason> {
        // Python makes the letters small, which can turn another letter into a plain one.
        if !asked.is_ascii() {
            return Err(Reason::NameUnresolved);
        }
        let after = |start: &str| -> Option<String> {
            let rest = links::unschemed(asked.trim_matches(fold::is_space))?.to_ascii_lowercase();
            Some(rest.strip_prefix(links::unschemed(start)?)?.to_owned())
        };
        let id = |id: String| {
            let whole = id.len() == 24 && id.bytes().all(|digit| digit.is_ascii_hexdigit());
            if whole { Ok(id) } else { Err(Reason::NotPorted) }
        };
        match after(&state.upkeep) {
            Some(rest) => id(rest).map(Kind::Proposal),
            None => after(&state.review).ok_or(Reason::NotPorted).and_then(id).map(Kind::Signal),
        }
    }
}

pub struct Admitted {
    read: read::State,
    asked: String,
    way: Way,
}

enum Way {
    Proposal(Box<upkeep::State>, String),
    Signal(Box<signal::State>, String),
}

pub fn admit(request: &Request, args: &Args) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &DOORS)?;
    let state = State::of(request)?;
    admit_vault(&read)?;
    args.only(&["ref"])?;
    let asked = args.text("ref")?.filter(|asked| !asked.is_empty()).ok_or(Reason::ArgsUnported)?.to_owned();
    let way = match Kind::of(&asked, &state)? {
        Kind::Proposal(id) => Way::Proposal(Box::new(proposal::state(request)?), id),
        Kind::Signal(id) => {
            let signals = state.signals.ok_or(Reason::BadFrame)?;
            signals.inert()?;
            Way::Signal(Box::new(signals), id)
        }
    };
    Ok(Admitted { read, asked, way })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let read = &admitted.read;
    let (signals, id) = match &admitted.way {
        Way::Proposal(upkeep, id) => return proposal::serve(request, read, upkeep, id, &admitted.asked, window),
        Way::Signal(signals, id) => (signals, id),
    };
    let control = window.control();
    read::custody_known(window, read, &control)?;
    window.read(Path::new(STORE_FILE))?;
    let window: &Window = window;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state: read };
    let loader = Loader::new(&reader, &control)?;
    let (ledger, mark) = stored::ledger(&signals.decisions)?;
    let item = signals.item(id, None, &reader, &loader, window, &ledger)?;
    let records = item.pages.iter().map(|path| Ok(page::record(path, revision(&reader, path)?)));
    let records = records.collect::<Result<Vec<_>, Reason>>()?;
    control.stop_reason().map_or(Ok(()), Err)?;
    stored::unchanged(&signals.decisions, mark)?;
    // A rule that came while the page was read can hide it, or bar a write to it.
    signals.inert()?;
    read::governance_inert(&read.vault)?;
    let reply: J = item.shown;
    Ok(served(request, reply, records, window.commit_seq))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_shape_of_a_reference_tells_its_kind() {
        let state = State {
            review: "evermatter://review/".to_owned(),
            upkeep: "evermatter://review/upkeep/".to_owned(),
            signals: None,
        };
        let id = "0123456789abcdef01234567";
        let kind = |asked: &str| Kind::of(asked, &state);
        assert_eq!(kind(&format!("evermatter://review/{id}")), Ok(Kind::Signal(id.to_owned())));
        assert_eq!(kind(&format!(" EXOMEM://Review/{}\n", id.to_uppercase())), Ok(Kind::Signal(id.to_owned())));
        assert_eq!(kind(&format!("exomem://review/UPKEEP/{id}")), Ok(Kind::Proposal(id.to_owned())));
        let others = ["upkeep/x", "upkeep/", "", "vocabulary/a/b", "0123456789abcdef0123456", "g123456789abcdef01234567"];
        for other in others {
            assert_eq!(kind(&format!("evermatter://review/{other}")), Err(Reason::NotPorted), "{other}");
        }
        assert_eq!(kind(id), Err(Reason::NotPorted));
        assert_eq!(kind(&format!("evermatter://vault/{id}")), Err(Reason::NotPorted));
        // A sign that the small form turns into a plain k.
        assert_eq!(kind(&format!("evermatter://review/up\u{212a}eep/{id}")), Err(Reason::NameUnresolved));
    }
}
