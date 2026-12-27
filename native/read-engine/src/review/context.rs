//! What one review item rests on (`review_item_context`): its page, the pages beside it, where it comes from and how it
//! changed (`review_context.assemble`), or the two sides of a proposal of the worker (`upkeep.context`).
//!
//! Python shows a section that fails as one that is not available. Here such a call goes back whole. The filter that
//! Python lays over the reply takes out what a policy, a tombstone or raw protection withholds. The first two refuse
//! before and after the work, and a reply that has the mark of the third in any text goes back.

mod graph;
mod proposal;
mod sections;

use std::collections::HashMap;

use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::search;
use crate::shown;
use crate::store::Window;

use super::item::{proposal as proposals, signal, Kind, State as Items};
use super::page::Loader;
use super::request::{self, admit_vault, Args, DOORS};
use super::upkeep;

/// The `review_context` part of a request's `state` (`read_engine_review_item_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    limits: Limits<Limit>,
    proposal: proposal::Bounds,
    /// The fields of a header that the reply may show, and those of them that name evidence.
    safe: Vec<String>,
    evidence_fields: Vec<String>,
    /// The one of them that points at the original, whichever folder that is in.
    pointer_field: String,
    /// The end of the name of the page beside an original that is Markdown itself.
    notes_suffix: String,
    graph: graph::Rules,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Limit {
    default: i64,
    most: i64,
}

/// One of each limit that a caller can give.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits<T> {
    max_body_chars: T,
    max_related_pages: T,
    max_graph_nodes: T,
    max_graph_edges: T,
    max_history: T,
    max_evolution_versions: T,
}

const LIMITS: [&str; 6] =
    ["max_body_chars", "max_related_pages", "max_graph_nodes", "max_graph_edges", "max_history", "max_evolution_versions"];

impl Limits<Limit> {
    /// The limits as the caller gave them. Python words each other value.
    fn asked(&self, args: &Args) -> Result<Limits<i64>, Reason> {
        let one = |name: &str, limit: &Limit| match args.number(name)? {
            Some(asked) if asked < 0 => Err(Reason::ArgsUnported),
            asked => Ok(asked.unwrap_or(limit.default)),
        };
        let [body, related, nodes, edges, history, evolution] = LIMITS;
        Ok(Limits {
            max_body_chars: one(body, &self.max_body_chars)?,
            max_related_pages: one(related, &self.max_related_pages)?,
            max_graph_nodes: one(nodes, &self.max_graph_nodes)?,
            max_graph_edges: one(edges, &self.max_graph_edges)?,
            max_history: one(history, &self.max_history)?,
            max_evolution_versions: one(evolution, &self.max_evolution_versions)?,
        })
    }

    /// `review_context._limits`.
    fn bounded(&self, asked: &Limits<i64>) -> Limits<usize> {
        let one = |asked: i64, limit: &Limit| usize::try_from(asked.min(limit.most)).unwrap_or(0);
        Limits {
            max_body_chars: one(asked.max_body_chars, &self.max_body_chars),
            max_related_pages: one(asked.max_related_pages, &self.max_related_pages),
            max_graph_nodes: one(asked.max_graph_nodes, &self.max_graph_nodes),
            max_graph_edges: one(asked.max_graph_edges, &self.max_graph_edges),
            max_history: one(asked.max_history, &self.max_history),
            max_evolution_versions: one(asked.max_evolution_versions, &self.max_evolution_versions),
        }
    }

    /// The context of a proposal takes the first two limits only.
    fn plain(&self, asked: &Limits<i64>) -> bool {
        asked.max_graph_nodes == self.max_graph_nodes.default
            && asked.max_graph_edges == self.max_graph_edges.default
            && asked.max_history == self.max_history.default
            && asked.max_evolution_versions == self.max_evolution_versions.default
    }
}

pub struct Admitted {
    read: read::State,
    rules: Rules,
    /// The reference and the fingerprint as the caller wrote them.
    asked: String,
    expected: Option<String>,
    limits: Limits<i64>,
    id: String,
    way: Way,
}

enum Way {
    Proposal(Box<upkeep::State>),
    Signal(Box<Finding>),
}

/// What the context of a finding is read by.
struct Finding {
    signals: signal::State,
    search: search::State,
}

pub fn admit(request: &Request, args: &Args) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &DOORS)?;
    let items = Items::of(request)?;
    let rules = request.state.get("review_context").and_then(|sent| Rules::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    admit_vault(&read)?;
    let known: Vec<&str> = LIMITS.into_iter().chain(["ref", "expected_fingerprint"]).collect();
    args.only(&known)?;
    // A limit that is null is one that Python cannot count.
    let sent = request.args.as_object().ok_or(Reason::ArgsUnported)?;
    if LIMITS.iter().any(|name| sent.get(*name).is_some_and(serde_json::Value::is_null)) {
        return Err(Reason::ArgsUnported);
    }
    let asked = args.text("ref")?.filter(|asked| !asked.is_empty()).ok_or(Reason::ArgsUnported)?.to_owned();
    let expected = args.text("expected_fingerprint")?.map(str::to_owned);
    let limits = rules.limits.asked(args)?;
    let (id, way) = match Kind::of(&asked, &items)? {
        Kind::Proposal(id) => {
            if !rules.limits.plain(&limits) {
                return Err(Reason::ArgsUnported);
            }
            (id, Way::Proposal(Box::new(proposals::state(request)?)))
        }
        Kind::Signal(id) => {
            let signals = items.signals.ok_or(Reason::BadFrame)?;
            signals.inert()?;
            let (_, search) = search::open(request, &DOORS)?;
            request::State::of(request)?;
            (id, Way::Signal(Box::new(Finding { signals, search })))
        }
    };
    Ok(Admitted { read, rules, asked, expected, limits, id, way })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let reply = match &admitted.way {
        Way::Proposal(upkeep) => proposal::serve(request, admitted, upkeep, window)?,
        Way::Signal(finding) => sections::serve(request, admitted, finding, window)?,
    };
    if marked(&reply.reply, &admitted.read.sources.protected_prefix.to_ascii_lowercase()) {
        return Err(Reason::Governance);
    }
    Ok(reply)
}

/// Whether a text of the reply holds the mark of raw protection, or a sign written by its number, which can spell it.
fn marked(value: &J, mark: &str) -> bool {
    match value {
        J::Str(text) => {
            let text = text.to_ascii_lowercase();
            let quoted = mark.bytes().any(|byte| text.contains(&format!("%{byte:02x}")));
            text.contains(mark) || quoted
        }
        J::Arr(items) => items.iter().any(|item| marked(item, mark)),
        J::Obj(entries) => entries.iter().any(|(_, value)| marked(value, mark)),
        _ => false,
    }
}

/// `review_context._bounded`: the text, and whether it was cut. Python counts code points.
fn bounded(text: &str, limit: usize) -> (String, bool) {
    const MARK: &str = "\n\n[truncated]";
    let Some((end, _)) = text.char_indices().nth(limit) else { return (text.to_owned(), false) };
    if limit <= MARK.len() {
        return (MARK[..limit].to_owned(), true);
    }
    let kept = text[..end].char_indices().nth(limit - MARK.len()).map_or(end, |(at, _)| at);
    (format!("{}{MARK}", text[..kept].trim_end_matches(fold::is_space)), true)
}

/// The page at a path of the store, as `get_page` reads it. Python takes the words that say where a text came from out of
/// the page before it cuts it, so a page with such words goes back.
fn opened(loader: &Loader, path: &str) -> Result<read::Page, Reason> {
    loader.named(path)?;
    let page = loader.reader.page(path)?.ok_or(Reason::NameUnresolved)?;
    if shown::origins(&page.head).is_empty() && shown::origins(&page.body).is_empty() { Ok(page) } else { Err(Reason::PageUnported) }
}

/// A path as a reference spells it (`context_refs._clean_path`). One with white space at an end goes back.
fn clean(path: &str) -> Result<String, Reason> {
    let named = path.replace('\\', "/");
    let named = named.trim_start_matches('/');
    if named.trim_matches(fold::is_space) == named { Ok(named.to_owned()) } else { Err(Reason::NameUnresolved) }
}

/// `_ReferenceResolver.for_path` of a clean path. A page that the store does not have goes by its path.
fn reference(config: &super::decisions::Config, reader: &Reader, path: &str) -> Result<String, Reason> {
    let known = reader
        .conn
        .prepare_cached("SELECT 1 FROM identities WHERE path = ?")
        .and_then(|mut row| row.query_row([path], |_| Ok(())).optional())
        .map_err(reader.fail(Reason::StoreError))?;
    if known.is_some() || reader.stored(path)? {
        return config.target(reader, path);
    }
    if !path.starts_with(&config.sources) {
        return Ok(crate::units::vault_ref(path));
    }
    let bare = path.len().checked_sub(3).filter(|at| path.is_char_boundary(*at) && path[*at..].eq_ignore_ascii_case(".md"));
    let encoded: Vec<String> = bare.map_or(path, |at| &path[..at]).split('/').map(links::quoted).collect();
    Ok(format!("{}{}", config.source, encoded.join("/")))
}

/// The references of the pages of one reply.
type References = std::cell::RefCell<HashMap<String, String>>;

/// The revision of a stored page, or zero for one that the store does not have.
fn revision(reader: &Reader, path: &str) -> Result<i64, Reason> {
    super::dispositions::revision(reader, path)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A cut never splits a sign, but it can part a letter from the accent that follows it as a sign of its own.
    #[test]
    fn a_text_is_cut_by_its_code_points() {
        assert_eq!(bounded("elm", 3), ("elm".to_owned(), false));
        assert_eq!(bounded("", 0), (String::new(), false));
        assert_eq!(bounded("elm", 0), (String::new(), true));
        assert_eq!(bounded(&"x".repeat(40), 13), ("\n\n[truncated]".to_owned(), true));
        assert_eq!(bounded(&"x".repeat(40), 5), ("\n\n[tr".to_owned(), true));
        assert_eq!(bounded(&"\u{e9}".repeat(20), 15), ("\u{e9}\u{e9}\n\n[truncated]".to_owned(), true));
        assert_eq!(bounded(&"e\u{301}".repeat(10), 14), ("e\n\n[truncated]".to_owned(), true));
        assert_eq!(bounded(&format!("a \u{1f}{}", "x".repeat(20)), 16), ("a\n\n[truncated]".to_owned(), true));
    }

    #[test]
    fn a_mark_of_raw_protection_is_found_however_it_is_written() {
        let held = |text: &str| marked(&J::obj([("a", J::Arr(vec![J::Int(1), J::str(text)]))]), "__raw__");
        assert!(held("Shelf/__Raw__oak.md") && held("Shelf/%5f_raw__oak.md") && held("[[_%5FRAW__oak]]"));
        assert!(!held("Shelf/raw oak.md") && !held("100% oak"));
    }
}
