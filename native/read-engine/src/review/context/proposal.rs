//! The context of a proposal of the worker (`upkeep.context`): the page that it is about and the pages that it rests on.

use std::collections::BTreeMap;
use std::path::Path;

use serde::Deserialize;

use crate::json::J;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::review::item::proposal as proposals;
use crate::review::page::{self, Loader};
use crate::review::request::served;
use crate::review::upkeep::decided::NORMAL;
use crate::review::upkeep::serve::{self, Standing};
use crate::review::upkeep::{Pages, State};
use crate::store::{Window, STORE_FILE};

use super::{bounded, opened, Admitted};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Bounds {
    /// The most of the page that a proposal is about, whatever the caller asks for, and of each other page.
    subject_chars: usize,
    evidence_chars: usize,
    /// The most pages of evidence.
    evidence: usize,
}

pub fn serve(request: &Request, admitted: &Admitted, upkeep: &State, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { read, rules, asked, expected, limits, id, .. } = admitted;
    let control = window.control();
    read::custody_known(window, read, &control)?;
    proposals::open(request, upkeep, window)?;
    let window: &Window = window;
    let view = upkeep.sidecar.view(window.opened(&upkeep.sidecar.file)?, &control)?;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state: read };
    let mut pages = Pages { loader: Loader::new(&reader, &control)?, named: BTreeMap::new() };
    let proposal = proposals::current(upkeep, &view, id, window, &control, &mut pages)?;
    if expected.as_ref().is_some_and(|expected| !expected.is_empty() && *expected != proposal.fingerprint) {
        return Err(Reason::NameUnresolved);
    }
    // The context asks for no decision, so it shows an item that the owner put off or away as one that is open.
    let standing = Standing { state: "open", delivered: 0, disposition: NORMAL };
    let item = serve::item(upkeep, &proposal, &standing, &mut pages)?.ok_or(Reason::NameUnresolved)?;
    let within = |asked: i64, most: usize| usize::try_from(asked).map_or(most, |asked| asked.min(most));
    let subject = &proposal.subject_path;
    let reference = item.get("subject").and_then(|subject| subject.get("ref")).cloned().ok_or(Reason::PageUnported)?;
    let excerpt = |pages: &Pages, path: &str, limit: usize| -> Result<Vec<(String, J)>, Reason> {
        // Python says of a page that it cannot read only that it is missing.
        let page = opened(&pages.loader, path)?;
        let (text, cut) = bounded(&page.body, limit);
        // The page that Python reads here has no field for its title.
        let shown = [("title", J::Null), ("content_hash", J::str(&page.sha256)), ("excerpt", J::Str(text)), ("truncated", J::Bool(cut))];
        Ok(shown.map(|(key, value)| (key.to_owned(), value)).into())
    };
    let mut about = vec![("path".to_owned(), J::str(subject)), ("ref".to_owned(), reference)];
    about.extend(excerpt(&pages, subject, within(limits.max_body_chars, rules.proposal.subject_chars))?);
    let mut evidence = Vec::new();
    let held = match &proposal.evidence {
        J::Arr(held) => held.as_slice(),
        _ => &[],
    };
    let most = within(limits.max_related_pages, rules.proposal.evidence);
    for entry in held {
        let Some(J::Str(path)) = entry.get("path") else { return Err(Reason::PageUnported) };
        if path == subject || !pages.visible(path)? || evidence.len() == most {
            continue;
        }
        let reference = match entry.get("ref") {
            None | Some(J::Null) => J::str(""),
            Some(J::Str(reference)) => J::str(reference),
            Some(_) => return Err(Reason::PageUnported),
        };
        let role = entry.get("role").cloned().unwrap_or(J::Null);
        let mut row = vec![("path".to_owned(), J::str(path)), ("ref".to_owned(), reference), ("role".to_owned(), role)];
        row.extend(excerpt(&pages, path, rules.proposal.evidence_chars)?);
        evidence.push(J::Obj(row));
    }
    let route = item.get("route").cloned().ok_or(Reason::PageUnported)?;
    let reply = J::obj([
        ("mode", J::str("upkeep")),
        ("mutated", J::Bool(false)),
        ("ref", J::str(asked)),
        ("fingerprint", J::str(&proposal.fingerprint)),
        ("expected_fingerprint", expected.as_ref().map_or(J::Null, J::str)),
        ("item", item),
        ("subject", J::Obj(about)),
        ("evidence", J::Arr(evidence)),
        ("route", route),
        ("permission", J::str(&upkeep.permission)),
    ]);
    control.stop_reason().map_or(Ok(()), Err)?;
    let records = pages.named.into_iter().map(|(path, revision)| page::record(&path, revision)).collect();
    // A rule that came while the pages were read can hide one of them.
    read::governance_inert(&read.vault)?;
    Ok(served(request, reply, records, window.commit_seq))
}
