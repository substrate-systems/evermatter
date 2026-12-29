//! What a save of a source stores and answers, as one plan: the recap of a conversation (`episode_memory`), and a text
//! that is kept as a file of its own (`evidence`).
//!
//! Python's own save is the reference. The first recap of an episode is a new page. A later one rewrites that page, and
//! a history entry of the same commit keeps the old text. Whatever Python refuses, repeats or does another way goes
//! back to it before anything is written.

mod evidence;
mod evidence_filed;
mod evidence_page;
mod filed;
mod listing;
mod original;
pub(crate) mod recap;
mod rules;
mod slug;

pub use self::listing::Census;

use std::collections::BTreeMap;
use std::sync::Arc;

use rusqlite::Connection;

use self::recap::Recap;
use self::rules::Rules;
use crate::derive::carriers;
use crate::derive::inputs::Inputs;
use crate::derive::page::{identity, MEMORY};
use crate::derive::parse;
use crate::derive::resolve::landing;
use crate::derive::temporal::DateTime;
use crate::derive::unicode::casefold;
use crate::derive::value::V;
use crate::edge::text::history::{Change, HistoryEntry};
use crate::edge::text::recap::{captured, Filed, Shown};
use crate::edge::text::sensitivity::Classes;
use crate::edge::text::SharedEdit;
use crate::json::J;
use crate::model::{HistoryId, PageRef};
use crate::note::names::{referred, short};
use crate::note::page::{stored, Stored};
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, DerivationBehind, Governance, PageUnported, VaultLayout};
use crate::read::is_short_id;
use crate::save::plan::{Plan, Write};
use crate::save::rotation::rotate;
use crate::save::terminal::{committed, dashed};
use crate::save::{Decision, Refusal, Request};
use crate::sha256::hex_digest;

/// How the audit rows and the answer name the save.
const COMMAND: &str = "episode_memory";
/// The digits of a name's part that tells one episode from another, and of the part that tells one recap from another.
const GROUP: usize = 12;
const DIGEST: usize = 8;
/// The headings and the row that the index pages keep of every new source (`indexes`).
const FOLDERS: &str = "## By type";
const CAPTURES: &str = "## Recent captures";
const ACTIVITY: &str = "## Recent activity";
const SOURCES: &str = "Sources";

pub fn save_source(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    Ok(Decision::Commit(Box::new(original::plan(request, store)?)))
}

pub fn save_episode(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    Ok(Decision::Commit(Box::new(episode(request, store)?)))
}

pub fn save_evidence(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    Ok(Decision::Commit(Box::new(evidence::evidence(request, store)?)))
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(dead_code)] // A request to upload is Python's. The core only keeps a file that arrived.
struct UploadFile {
    path: String,
    filename: Option<String>,
}

pub(crate) fn check_frame(request: &Request) -> Result<(), crate::save::wire::BadField> {
    use crate::save::wire::check;
    use crate::save::Command::*;

    match request.command {
        SaveEpisode => check::<recap::Wire>(&request.args, "args"),
        SaveSource => check::<original::Wire>(&request.args, "args"),
        SaveEvidence if ["files", "upload"].iter().any(|key| request.args.get(*key)
            .is_some_and(|files| !files.is_null())) =>
        {
            check::<evidence::Wire<Option<String>>>(&request.args, "args")
        }
        SaveEvidence => check::<evidence::Wire>(&request.args, "args"),
        _ => unreachable!("a source command"),
    }
}

pub(crate) fn check_state(request: &Request) -> Result<(), crate::save::wire::BadField> {
    use crate::save::wire::check;
    use crate::save::Command::*;

    let source = &request.state["source"];
    check::<rules::Rules>(source, "state.source")?;
    check::<original::Stated>(source, "state.source")?;
    if let Some(evidence) = request.state.get("evidence") {
        check::<evidence::Tree>(evidence, "state.evidence")?;
    }
    match (request.command, request.state.get("file")) {
        (SaveSource, Some(file)) => check::<filed::Upload>(file, "state.file"),
        (SaveEvidence, Some(file)) => check::<evidence_filed::Upload>(file, "state.file"),
        _ => Ok(()),
    }
}

pub fn episode(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    // Another caller has a folder of its own.
    require(request.principal.unrestricted, Governance)?;
    let inputs = request.inputs()?;
    request.agrees(inputs.hold(store)?, "a page that the state was read from changed since")?;
    // Python answers there with a recap that is not in the caller's ledger yet: it waits until the classes of the page are
    // known. This commit settles both at once.
    if inputs.policy.selects_a_class() {
        return Err(Refusal::ClassScope);
    }
    let rules: Rules = request.stated("source")?;
    request.agrees(rules.is_sound, "the vault's kind of recaps is not the shipped one")?;
    require(stored(store, &rules.manifest)?.is_some(), VaultLayout)?;
    let given = &request.given;
    let recap = recap::read(&request.args, &rules.secrets)?;
    let about = about(store, &recap)?;
    let digest = recap.digest(&about);

    let mut ids = given.ids();
    let key = match &recap.key {
        Some(key) => key.clone(),
        None => format!("ep-{}", ids.take()?),
    };
    let group = &hex_digest(format!("{}\0{key}", given.audience).as_bytes())[..GROUP];
    let now = DateTime::at(given.at_ns);
    let second = DateTime { micros: 0, ..now }.iso('T').replace("+00:00", "Z");
    let revisions = revisions(store, &inputs, &rules.folder, &key, group)?;
    let mut speaking = Vec::new();
    for held in &revisions {
        let is_corrected = identity(&held.fields)?.id.is_some_and(|id| rules.corrected.contains(&id));
        speaking.extend((!is_corrected).then_some(held));
    }
    let is_live = |held: &&&Revision| !matches!(&held.fields.get("status"), Some(V::Str(status)) if casefold(status) == "superseded");
    let head = speaking.iter().filter(is_live).last().copied();
    let shown =
        Shown { title: &recap.title, summary: &recap.summary, digest: &digest, client: recap.client.as_deref(), body: &recap.body() };

    let classes = classes(&rules, head, recap.classes.as_deref())?;
    let (path, id, changed) = match head {
        Some(head) => {
            let id = own(head, &rules, &digest)?;
            let changed = revised(request, &rules, &shown, head, &id, &second, ids.take()?, recap.decided())?;
            (head.path.clone(), id, changed)
        }
        None => {
            let order = order(now);
            require(revisions.last().is_none_or(|held| held.order < order), PageUnported)?;
            let named = format!("{}-{}-ep{group}-{order}-{}", given.day, recap.stem()?, &digest[..DIGEST]);
            let path = format!("{}/{named}.md", rules.folder);
            require(!inputs.loose_files.contains(&path) && stored(store, &path)?.is_none(), PageUnported)?;
            let id = dashed(ids.take()?)?;
            let classes = Classes { field: &rules.class_field, names: &classes };
            let page = Filed { id: (&rules.id_field, &id), kind: &rules.kind, key: &key, captured: &second, classes };
            let body = shown.filed(&page).ok_or_else(|| back(PageUnported))?;
            (path.clone(), id, vec![Write::Create { page: named_page(&path)?, plain: None, body }])
        }
    };
    let is_new = head.is_none();
    let mut writes = changed;
    writes.extend(activity(store, &inputs, &rules, &path, &recap.title, (&given.day, &second), is_new)?);
    rotate(store, &inputs, &mut writes, &rules.log, None)?;

    let reference = format!("{MEMORY}{id}");
    // A door that stops before it binds the caller's ledger leaves what Python says of a recap that its ledger missed.
    let mut leaf = vec![
        ("operation", J::str(COMMAND)),
        ("episode", J::str(&key)),
        ("revision", J::Null),
        ("source", J::obj([("ref", J::str(&reference)), ("path", J::str(&path)), ("title", J::str(&recap.title))])),
        ("idempotent", J::Bool(false)),
        ("recovery", J::str("unavailable")),
        ("ledger", J::str("unbound")),
        ("about_skipped", J::Int(0)),
    ];
    if recap.is_client_omitted {
        leaf.push(("input_omitted", J::Arr(vec![J::str("client")])));
    }
    if let Some(known) = rules.classes.as_ref().filter(|_| !classes.is_empty()) {
        leaf.push(("sensitivity", known.report(&classes)?));
    }
    let answer = committed(given, ("path", J::str(&path)), 0, J::obj(leaf), &[]);
    let texts = |items: Vec<&String>| J::Arr(items.into_iter().map(J::str).collect());
    let pages = speaking.iter().map(|held| &held.path).chain(is_new.then_some(&path));
    let bound = J::obj([
        ("client", recap.client.as_ref().map_or(J::Null, J::str)),
        ("about", texts(about.iter().collect())),
        ("decided", J::Int(recap.decided().len() as i64)),
        ("revisions", texts(pages.collect())),
    ]);
    Ok(Plan {
        operation: COMMAND.to_owned(),
        writes,
        reads: Vec::new(),
        relations: None,
        landings: Vec::new(),
        entities: rules.entities.clone(),
        meta: Vec::new(),
        records: None,
        derived: Some(Arc::new(inputs)),
        collection_free: true,
        governed: Some(path),
        intents: vec![J::obj([("episode_recorded", bound)])],
        finish: Box::new(move |_| answer),
    })
}

fn named_page(path: &str) -> Result<PageRef, Refusal> {
    PageRef::new(path).ok_or_else(|| back(PageUnported))
}

/// `episode_capture.order_token`: the time of the recap, to the microsecond, as its page's name holds it.
fn order(now: DateTime) -> String {
    let digits = DateTime { micros: 0, ..now }.iso('t').replace("+00:00", "").replace(['-', ':'], "");
    format!("{digits}{:06}", now.micros)
}

/// The references of the pages that the recap is about. The first spelling of each page stands.
fn about(store: &Connection, recap: &Recap) -> Result<Vec<String>, Refusal> {
    let mut pages: Vec<(String, String)> = Vec::new();
    for name in &recap.about {
        let (id, reference) = match referred(store, name)? {
            Some((_, id)) => (id, name.clone()),
            None => {
                // Python saves the recap without any other name, and says so.
                require(is_short_id(name), ArgsUnported)?;
                let (_, id) = short(store, name)?;
                (id.clone(), format!("{MEMORY}{id}"))
            }
        };
        if pages.iter().all(|(known, _)| *known != id) {
            pages.push((id, reference));
        }
    }
    require(pages.len() <= recap::MAX_PAGES, ArgsUnported)?;
    Ok(pages.into_iter().map(|(_, reference)| reference).collect())
}

/// One page of an episode.
struct Revision {
    /// The time in its name, which orders it.
    order: String,
    path: String,
    page: Stored,
    fields: V,
}

/// `episode_memory.group_pages`: the pages of the episode in the folder, the oldest first.
fn revisions(store: &Connection, inputs: &Inputs, folder: &str, key: &str, group: &str) -> Result<Vec<Revision>, Refusal> {
    let in_group = |path: &str| {
        let name = path.strip_prefix(folder)?.strip_prefix('/').filter(|name| !name.contains('/'))?;
        order_in(name, group).map(|order| (order.to_owned(), path.to_owned()))
    };
    // Python also reads the files that the store does not hold.
    require(!inputs.loose_files.iter().any(|path| in_group(path).is_some()), PageUnported)?;
    let mut rows = store.prepare("SELECT path FROM store_pages WHERE path > ?1 || '/' AND path < ?1 || '0'")?;
    let mut named = Vec::new();
    for path in rows.query_map([folder], |row| row.get::<_, String>(0))? {
        named.extend(in_group(&path?));
    }
    named.sort();
    let mut found = Vec::new();
    for (order, path) in named {
        let page = stored(store, &path)?.ok_or_else(|| back(PageUnported))?;
        let fields = parse::lenient_fields(&page.text)?;
        if fields.get("episode").and_then(V::as_str) == Some(key) {
            found.push(Revision { order, path, page, fields });
        }
    }
    Ok(found)
}

/// The time in the name of a page of the episode `group` (`episode_capture.FILENAME_RE`). None for any other name.
fn order_in<'a>(name: &'a str, group: &str) -> Option<&'a str> {
    let is = |text: &str, length: usize, is_digit: fn(&u8) -> bool| text.len() == length && text.bytes().all(|b| is_digit(&b));
    let mark = format!("-ep{group}-");
    let (_, rest) = name.strip_suffix(".md")?.rsplit_once(&mark)?;
    let mut parts = rest.split('-');
    let (order, digest, copy) = (parts.next()?, parts.next()?, parts.next());
    let (day, time) = order.split_once('t')?;
    let is_hex = |b: &u8| matches!(b, b'0'..=b'9' | b'a'..=b'f');
    let is_named = is(day, 8, u8::is_ascii_digit)
        && is(time, 12, u8::is_ascii_digit)
        && is(digest, DIGEST, is_hex)
        && copy.is_none_or(|copy| !copy.is_empty() && is(copy, copy.len(), u8::is_ascii_digit))
        && parts.next().is_none();
    is_named.then_some(order)
}

/// The id of the page that a new recap of the episode rewrites, once the recorder made the page and it says other words.
fn own(head: &Revision, rules: &Rules, digest: &str) -> Result<String, Refusal> {
    let says = |name: &str, text: &str| head.fields.get(name).and_then(V::as_str) == Some(text);
    // The answer to the same words again names the page and saves nothing.
    require(!says("episode_digest", digest), ArgsUnported)?;
    let is_recorded = says("type", "source") && says("source_type", &rules.kind);
    // A history entry names the origin that the page states.
    let is_plain = !carriers::may_carry(&head.page.text);
    require(is_recorded && is_plain, PageUnported)?;
    identity(&head.fields)?.id.ok_or_else(|| back(PageUnported))
}

/// The classes that the recap's page has after the save: those that `declared` names for a new page, and those that the
/// page `head` had. Any class gives the save back where Python states no rules of classes: in a vault with a policy.
fn classes(rules: &Rules, head: Option<&Revision>, declared: Option<&[String]>) -> Result<Vec<String>, Refusal> {
    let stored = head.and_then(|head| head.fields.get(&rules.class_field));
    if stored.is_none() && (head.is_some() || declared.is_none_or(<[String]>::is_empty)) {
        // Python refuses a class that the page does not have.
        require(declared.is_none_or(<[String]>::is_empty), ArgsUnported)?;
        return Ok(Vec::new());
    }
    let unported = if stored.is_some() { PageUnported } else { ArgsUnported };
    let known = rules.classes.as_ref().ok_or_else(|| back(unported))?;
    match (stored, declared) {
        (Some(V::Seq(items)), _) => {
            known.kept(items.iter().map(|item| item.as_str().map(str::to_owned)).collect(), declared)
        }
        (Some(_), _) => Err(back(PageUnported)),
        (None, declared) => known.new_page(declared.unwrap_or_default()),
    }
}

/// The page with the new recap, and the entry that keeps its old text.
#[allow(clippy::too_many_arguments)]
fn revised(
    request: &Request,
    rules: &Rules,
    shown: &Shown,
    head: &Revision,
    id: &str,
    second: &str,
    transition: &str,
    decided: &[String],
) -> Result<Vec<Write>, Refusal> {
    let given = &request.given;
    let old = &head.page.text;
    let before = parse::split(old).body;
    let was = captured(before).map(recap::decided_in).ok_or_else(|| back(PageUnported))?;
    let body = shown.revised(old, second, was != decided).ok_or_else(|| back(PageUnported))?;
    let now = DateTime::at(given.at_ns);
    // Python leaves out a zero fraction, and the entry's name then has another form.
    require(now.micros != 0, PageUnported)?;
    let kept_by = HistoryId(transition.to_owned());
    let entry = HistoryEntry::keep(
        Change {
            transition: kept_by.clone(),
            of: named_page(&head.path)?,
            folder: named_page(&rules.history)?,
            memory: id.to_owned(),
            at: now.iso('T').replace("+00:00", "Z"),
            operation: rules.operation.clone(),
            after_sha256: hex_digest(body.bytes()),
            units: Vec::new(),
            reason: None,
            audience: given.audience.clone(),
            surface: given.surface.clone(),
            binding: J::Null,
            release: given.release.clone(),
        },
        old.as_bytes(),
    )?;
    let base = head.page.base.clone();
    let page = Write::Replace { page: named_page(&head.path)?, base, body, kept_by };
    Ok(vec![page, Write::History(entry)])
}

/// The lines of the index pages and of the log (`add.revision_activity_writes`), and the counts of the sources, which
/// Python writes anew from its pages with each save. With a new page it does so for notes and entities too, so where
/// those rows trail their pages the save is Python's.
fn activity(
    store: &Connection,
    inputs: &Inputs,
    rules: &Rules,
    path: &str,
    title: &str,
    (day, second): (&str, &str),
    is_new: bool,
) -> Result<Vec<Write>, Refusal> {
    let (kind, page) = (&rules.kind, path.strip_suffix(".md").unwrap_or(path));
    let link = if inputs.layout.is_root() {
        landing(store, path, &rules.others)?.ok_or_else(|| back(DerivationBehind))?
    } else {
        inputs.layout.linked(path, rules.is_inside).to_owned()
    };
    let [line, asked] = [link.as_str(), page].map(|link| format!("- {day} — [[{link}]]"));
    let mut sources = vec![SharedEdit::Capture { section: CAPTURES.to_owned(), line, asked }];
    let page = inputs.layout.relative(page);
    let line = format!("- {day} — `{page}` (source, {kind}, mobile capture via evermatter) — \"{title}\"");
    let mut top = vec![SharedEdit::Recent { section: ACTIVITY.to_owned(), line }];
    let mut counts = listing::sources(store, &rules.sources, &rules.on_disk, &rules.scratch, &inputs.loose_files)?;
    if is_new {
        *counts.entry(rules.folder_name.clone()).or_default() += 1;
        let index = stored(store, &rules.index)?.ok_or_else(|| back(VaultLayout))?;
        require(rules.listed.stands(store, &index.text)?, DerivationBehind)?;
    }
    let (folders, counted) = listed(rules, &counts)?;
    sources.insert(0, folders);
    top.push(counted);
    let log = SharedEdit::Log {
        heading: format!("## [{second}] add | {page}"),
        text: format!("Mobile capture via evermatter. source_type={kind}. \"{title}\"."),
        names_trim: true,
    };
    let edits = [(&rules.sources_index, sources), (&rules.index, top), (&rules.log, vec![log])];
    edits
        .into_iter()
        .map(|(page, edits)| {
            keeps_links(store, inputs, rules.is_inside, page)?;
            Ok(Write::Shared { page: named_page(page)?, edits })
        })
        .collect()
}

/// The rows of the sources' own index, and the row of the vault's index that sums them up.
fn listed(rules: &Rules, counts: &BTreeMap<String, u64>) -> Result<(SharedEdit, SharedEdit), Refusal> {
    let text = |name| rules.folder_texts.get(name).unwrap_or(&rules.other_text);
    // Python writes the links of the page anew.
    require(!counts.keys().any(|name| name.contains("[[") || text(name).contains("[[")), PageUnported)?;
    let rows = counts.iter().map(|(name, pages)| format!("- {name} — {} ({pages})", text(name))).collect();
    let parts: Vec<String> = counts.iter().map(|(name, pages)| format!("{}: {pages}", name.to_lowercase())).collect();
    let value = format!("{} ({})", counts.values().sum::<u64>(), parts.join(", "));
    let folders = SharedEdit::Folders { section: FOLDERS.to_owned(), rows };
    Ok((folders, SharedEdit::Counted { row: SOURCES.to_owned(), value }))
}

/// Refuses a shared page with a link that Python, which writes each link of the page anew, would make shorter. Where
/// links are names, `folder/name` stays as it is while another page has the same name. `is_inside`: the editor opens
/// the managed folder as its root.
pub fn keeps_links(store: &Connection, inputs: &Inputs, is_inside: bool, page: &str) -> Result<(), Refusal> {
    let held = stored(store, page)?.ok_or_else(|| back(VaultLayout))?;
    for link in held.text.split("[[").skip(1) {
        let target = link.split("]]").next().unwrap_or(link);
        let target = target.split(['|', '#']).next().unwrap_or(target).trim();
        if !inputs.layout.is_root() {
            require(!is_inside || inputs.layout.split(target).is_none(), PageUnported)?;
            continue;
        }
        let Some((folder, name)) = target.rsplit_once('/') else { continue };
        let path = format!("{target}.md");
        if stored(store, &path)?.is_none() && !inputs.loose_files.contains(&path) {
            continue; // Python leaves a link to no page alone
        }
        let twin = "SELECT count(*) FROM store_pages WHERE path = ?1 || '.md' OR substr(path, -length(?1) - 4) = '/' || ?1 || '.md'";
        let named: i64 = store.query_row(twin, [name], |row| row.get(0))?;
        require(named > 1 && !folder.contains('/'), PageUnported)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::letters::{answered, end_no_reader};

    /// A name that the engine reads otherwise than Python hides an episode's page, and the next recap makes a second one.
    #[test]
    fn a_page_is_of_its_episode_by_its_name() {
        let of = |name: &str| order_in(name, "0123456789ab").is_some();
        assert!(of("2026-03-10-rope-ep0123456789ab-20260310t090015250000-1790b13e.md"));
        assert!(of("2026-03-10-rope-ep0123456789ab-20260310t090015250000-1790b13e-2.md"));
        for other in [
            "2026-03-10-rope-ep0123456789ab-20260310t090015250000-1790b13e-x.md",
            "2026-03-10-rope-ep0123456789ab-20260310t0900-1790b13e.md",
            "2026-03-10-rope-ep0123456789ac-20260310t090015250000-1790b13e.md",
            "2026-03-10-rope-ep0123456789ab-20260310t090015250000-1790B13E.md",
            "2026-03-10-rope.md",
        ] {
            assert!(!of(other), "{other}");
        }
    }

    #[test]
    fn a_letter_of_several_bytes_ends_no_reader_of_a_source() {
        end_no_reader(&[
            ("slug", &|text| answered(slug::of(text, 9))),
            ("order_in", &|text| answered(order_in(&format!("a-ep01-{text}.md"), "01"))),
            ("decided_in", &|text| answered(recap::decided_in(text))),
            ("title", &|text| answered(evidence_page::title(None, Some(text)))),
            ("logged", &|text| answered(evidence_page::logged(&text.repeat(9)))),
            ("ending", &|text| answered(evidence::ending(text))),
        ]);
    }

    #[test]
    fn the_time_in_a_name_has_every_microsecond() {
        assert_eq!(order(DateTime::at(1_773_133_215_000_042_000)), "20260310t090015000042");
    }
}
