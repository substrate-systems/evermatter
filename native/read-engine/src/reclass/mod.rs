//! `propose-reclassification` of `manage_memory_file` for the vault's owner: what a new kind or domain would do to a
//! captured source, answered from one snapshot of the store. The preview writes nothing.
//!
//! Python is the oracle: `reclassify_source._propose`. The worker computes the frame's `state.reclass`
//! (`read_engine_reclass_state.reclass_frame_state`): the registries as Python resolves them, never a verdict. The
//! correction itself is Python's, and so is each error, for its words are Python's.

pub(crate) mod inbound;
mod report;
mod taxonomy;

use std::collections::BTreeSet;
use std::path::Path;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use self::inbound::{Limits, Moves, Names, Outcome};
use self::report::Proposal;
use self::taxonomy::{Filed, Registry, Resolved, Spelling, Taxonomy};
use crate::note::links::repr;
use crate::protocol::Reason::{
    self, ArgsUnported, BadFrame, DerivationBehind, FileMode, LinksBehind, NameUnresolved, PageUnported, StoreError,
};
use crate::protocol::{Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::search;
use crate::store::{Window, STORE_FILE};
use crate::yaml::Y;

/// How much of an address the evidence shows.
const SHOWN_CHARS: usize = 80;
/// The parts of the path of a source that is filed by its domain, and which of them is the domain's folder.
const FILED_PARTS: usize = 5;
const DOMAIN_PART: usize = 3;

/// The `reclass` part of a request's `state`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    /// The `operation` of the call.
    operation: String,
    /// Whether a job of the worker's makes this preview.
    managed: bool,
    registry: Registry,
    /// What the refusals of a preview cover, in Python's words.
    scope: String,
    moves: Moves,
    limits: Most,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Most {
    pages: usize,
    page_bytes: usize,
    reply_bytes: usize,
}

/// A preview that the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    search: search::State,
    state: State,
    asked: Asked,
}

/// `op_propose_reclassification`'s arguments.
#[derive(Debug, Default, PartialEq)]
struct Asked {
    path: String,
    kind: Option<String>,
    domain: Option<String>,
}

/// The decisions that read no store. The state of a search goes with the request, for its checks of the derived rows are
/// the same.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let (read, search) = search::open(request, &["mcp"])?;
    let state = request.state.get("reclass").and_then(|sent| State::deserialize(sent).ok()).ok_or(BadFrame)?;
    if state.managed {
        return Err(FileMode);
    }
    let mut asked = asked(&request.args, &state.operation)?;
    asked.path = placed(&asked.path, &read.vault.managed_prefix);
    if !read::served_path(&asked.path, &read) {
        return Err(NameUnresolved);
    }
    Ok(Admitted { read, search, state, asked })
}

/// A preview that runs as a job has its own arguments, and Python answers it.
fn asked(args: &Value, operation: &str) -> Result<Asked, Reason> {
    let mut asked = Asked::default();
    for (key, value) in args.as_object().ok_or(ArgsUnported)? {
        let text = match value {
            Value::Null => continue,
            Value::String(text) => text.clone(),
            _ => return Err(ArgsUnported),
        };
        match key.as_str() {
            "operation" if text == operation => {}
            "path" => asked.path = text,
            "source_kind" => asked.kind = Some(text),
            "domain" => asked.domain = Some(text),
            _ => return Err(ArgsUnported),
        }
    }
    Ok(asked)
}

/// The path of the page that the caller names, as `reclassify_source._require_source` spells it.
fn placed(path: &str, managed_prefix: &str) -> String {
    let path = path.replace('\\', "/");
    let path = read::py_strip(&path).trim_start_matches('/');
    let root = if path.starts_with(managed_prefix) { "" } else { managed_prefix };
    let ending = if path.to_lowercase().ends_with(".md") { "" } else { ".md" };
    format!("{root}{path}{ending}")
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { read: state, search, state: rest, asked } = admitted;
    let control = window.control();
    // A write that waits may give a page other links than its rows have.
    if window.granted(Path::new(&state.store.deferred_index)) {
        read::recall_settled(window, state, &control)?;
    } else {
        read::custody_known(window, state, &control)?;
    }
    let revision = window.commit_seq;
    let store = window.read(Path::new(STORE_FILE))?;
    let reader = Reader { conn: store, control: &control, state };
    search::current(&reader, search)?;
    // A page whose rows failed has old ones, and Python then reads its links from its text.
    let is_behind: bool = store
        .query_row("SELECT EXISTS(SELECT 1 FROM store_derivation_queue)", [], |row| row.get(0))
        .map_err(reader.fail(DerivationBehind))?;
    if is_behind {
        return Err(DerivationBehind);
    }
    let taxonomy = rest.registry.current(&reader)?;
    if !asked.path.starts_with(&format!("{}{}/", state.vault.managed_prefix, taxonomy.sources)) {
        return Err(NameUnresolved);
    }
    let (reply, pages) = preview(&reader, rest, taxonomy, asked)?;
    let records = records(&reader, pages)?;
    // A policy that came while the pages were read may withhold one of them.
    read::governance_inert(&state.vault)?;
    window.check()?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    })
}

/// `reclassify_source._propose`: the reply, and each page that it names or counts.
fn preview(
    reader: &Reader,
    rest: &State,
    taxonomy: &Taxonomy,
    asked: &Asked,
) -> Result<(crate::json::J, BTreeSet<String>), Reason> {
    let limits = Limits { pages: rest.limits.pages, page_bytes: rest.limits.page_bytes };
    let page = reader.page(&asked.path)?.ok_or(NameUnresolved)?;
    if page.head.len() + page.body.len() > limits.page_bytes || !matches!(page.frontmatter, Y::Map(_)) {
        return Err(PageUnported);
    }
    let recorded = |key: &str| match page.frontmatter.get(key) {
        Some(Y::Str(value)) if !value.is_empty() => Some(value.as_str()),
        _ => None,
    };
    let current_kind = recorded("source_type").unwrap_or(&taxonomy.unclassified);
    let current_domain = recorded("domain");

    let supplied = || "supplied by the caller".to_owned();
    let (mut proposed_domain, mut domain_evidence) = (None, Vec::new());
    let parts: Vec<&str> = asked.path.split('/').collect();
    if let Some(domain) = &asked.domain {
        proposed_domain = Some(known(taxonomy.domain(domain)?)?.write.as_str());
        domain_evidence.push(supplied());
    } else if current_domain.is_none() && parts.len() == FILED_PARTS {
        // The folder is a domain that the vault asserted by filing the page there.
        let folder = parts[DOMAIN_PART];
        match taxonomy.domain(folder)? {
            Spelling::Known(Resolved { read: key, .. }) => {
                let named = repr(folder).map_err(|_| PageUnported)?;
                domain_evidence.push(format!("filed under the {named} folder, which resolves to the '{key}' domain"));
                proposed_domain = Some(key);
            }
            Spelling::New => return Err(PageUnported),
            Spelling::Unusable => {}
        }
    }

    let is_unchosen = |kind: &str| taxonomy.unchosen.iter().any(|other| other == kind);
    let is_reserved = |kind: &str| taxonomy.reserved.iter().any(|other| other == kind);
    let (mut proposed_kind, mut kind_evidence) = (None, Vec::new());
    if let Some(kind) = &asked.kind {
        proposed_kind = Some(known(taxonomy.kind(kind)?)?.write.as_str());
        kind_evidence.push(supplied());
    } else if is_unchosen(current_kind) {
        let address = match page.frontmatter.get("url") {
            Some(Y::Str(url)) => read::py_strip(url).chars().take(SHOWN_CHARS).collect(),
            _ => String::new(),
        };
        kind_evidence.push(if address.is_empty() {
            "records no origin URL".to_owned()
        } else {
            format!("records an origin URL ({address}), so the material came from a retrievable web artifact")
        });
        // No kind is guessed from a title or a file name: a guess reads as a decision once it is approved.
        kind_evidence.push(
            "no kind is proposed: the observable metadata does not establish what this artifact is, which is a \
             judgement the caller has to make"
                .to_owned(),
        );
    }
    // Each of these is an error in Python, with its own words.
    let is_asked = asked.kind.is_some() || asked.domain.is_some();
    if is_asked && (is_reserved(current_kind) || proposed_kind.is_some_and(is_reserved))
        || proposed_kind.is_some_and(is_unchosen)
    {
        return Err(ArgsUnported);
    }

    let mut destination = None;
    if proposed_kind.is_some() || proposed_domain.is_some() {
        let filed = Filed {
            kind: proposed_kind.unwrap_or(current_kind),
            domain: proposed_domain.or(current_domain),
            supplied: asked.domain.is_some(),
            leaf: parts[parts.len() - 1],
        };
        destination = taxonomy.destination(reader, &filed)?;
    }
    let names = Names::of(&asked.path, &reader.state.vault.managed_prefix);
    let inbound = inbound::links(reader, &names, limits)?;
    let outcome = match &destination {
        None => Outcome::default(),
        Some(place) if *place == asked.path => inbound.stay(reader, limits)?,
        Some(place) => {
            let text = [page.head.as_str(), &page.body].concat();
            rest.moves.go(reader, &inbound, &names, [&asked.path, place], &text, limits)?
        }
    };
    let mut pages: BTreeSet<String> = inbound.paths().chain(&outcome.shown).cloned().collect();
    pages.insert(asked.path.clone());
    let proposal = Proposal {
        path: &asked.path,
        current_kind,
        current_domain,
        proposed_kind,
        proposed_domain,
        kind_evidence,
        domain_evidence,
        destination: destination.as_deref(),
        references: inbound.count,
        outcome,
    };
    let reply = proposal.reply(&rest.scope);
    let mut written = String::new();
    reply.write_compact(&mut written, true);
    if written.len() > rest.limits.reply_bytes { Err(PageUnported) } else { Ok((reply, pages)) }
}

/// The key of a value that the caller gave. Python refuses the others, or registers them.
fn known(spelling: Spelling<'_>) -> Result<&Resolved, Reason> {
    match spelling {
        Spelling::Known(resolved) => Ok(resolved),
        Spelling::New | Spelling::Unusable => Err(ArgsUnported),
    }
}

/// One record for each page that the reply names or counts. A page that is only a file has none, and Python answers.
fn records(reader: &Reader, pages: BTreeSet<String>) -> Result<Vec<Record>, Reason> {
    let mut statement = reader
        .conn
        .prepare_cached("SELECT revision FROM store_pages WHERE path = ?")
        .map_err(reader.fail(StoreError))?;
    pages
        .into_iter()
        .map(|path| {
            let revision: Option<i64> =
                statement.query_row([&path], |row| row.get(0)).optional().map_err(reader.fail(StoreError))?;
            let revision = revision.ok_or(LinksBehind)?;
            Ok(Record { unit: path.clone(), path, revision, fragment: String::new(), whole: false })
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn a_page_is_named_as_python_names_it() {
        for (path, prefix, expected) in [
            ("Sources/Books/a.md", "Knowledge Base/", "Knowledge Base/Sources/Books/a.md"),
            (r" /Knowledge Base\Sources\Books\a ", "Knowledge Base/", "Knowledge Base/Sources/Books/a.md"),
            ("Sources/Books/A.MD", "", "Sources/Books/A.MD"),
            ("//Sources/Books/a", "", "Sources/Books/a.md"),
        ] {
            assert_eq!(placed(path, prefix), expected);
        }
    }

    #[test]
    fn only_the_arguments_of_a_preview_that_is_answered_at_once_are_taken() {
        let named = |kind: Option<&str>| {
            Ok(Asked { path: "a".to_owned(), kind: kind.map(str::to_owned), domain: None })
        };
        for (args, expected) in [
            (json!({"path": "a"}), named(None)),
            (json!({"operation": "propose", "path": "a", "domain": null}), named(None)),
            (json!({"path": "a", "source_kind": "book", "cursor": null}), named(Some("book"))),
            (json!({"operation": "move", "path": "a"}), Err(ArgsUnported)),
            (json!({"path": "a", "preview_run_id": "7"}), Err(ArgsUnported)),
            (json!({"path": "a", "cursor": "7"}), Err(ArgsUnported)),
            (json!({"path": "a", "source_kind": 7}), Err(ArgsUnported)),
        ] {
            assert_eq!(asked(&args, "propose"), expected, "{args}");
        }
    }
}
