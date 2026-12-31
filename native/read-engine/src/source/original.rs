//! What a save of a text as a Source stores and answers (`commands.op_capture_source`, `add.add`).
//!
//! Python states the kinds, domains, forms and projects that its registries hold
//! (`evermatter.save_state_originals`). A value that none of them has is a new entry of a registry, and that save is
//! Python's. So is every call whose answer Python words by what the vault already holds.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{Map, Value};

use super::recap::may_hold_a_secret;
use super::rules::Rules;
use super::{activity, filed, listing, named_page, slug, SOURCES};
use crate::derive::carriers;
use crate::derive::page::MEMORY;
use crate::derive::rows_lexical::canonical_url;
use crate::derive::temporal::DateTime;
use crate::derive::text::{is_line_end, lines};
use crate::derive::unicode::{casefold, lower, nfkc, strip};
use crate::edge::text::original::Original;
use crate::edge::text::SharedEdit;
use crate::json::J;
use crate::note::links::repr;
use crate::note::naming::beside;
use crate::note::page::stored;
use crate::note::tags::others;
use crate::note::words::Words;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, DerivationBehind, Governance, PageUnported, RegistrySkew, VaultLayout};
use crate::save::plan::{Plan, Write};
use crate::save::rotation::rotate;
use crate::save::secrets::Secrets;
use crate::save::terminal::{committed, dashed};
use crate::save::{Refusal, Request};
use crate::sha256::hex_digest;

/// How the audit rows name the save, and how the log of the writes does.
const COMMAND: &str = "capture_source";
const LOGGED: &str = "add";
/// The name of a title without letters, the most letters of a name, and those of a reason in the log.
const UNNAMED: &str = "untitled";
const SLUG: usize = 100;
const REASON: usize = 280;
/// The most projects that one page has, and the longest path that the answer gives a route for.
const MAX_PROJECTS: usize = 64;
pub(super) const MAX_PATH: usize = 2048;
/// The fewest filled lines that Python reads as a table.
const TABLE: usize = 3;
/// The pages whose rows are still to be made. The log is behind after most saves and holds nothing that is looked up.
pub(super) const WAITING: &str = "SELECT EXISTS (SELECT 1 FROM store_derivation_queue WHERE path LIKE '%.md' AND path != ?1)";
const SAME_TEXT: &str = "SELECT EXISTS (SELECT 1 FROM pages WHERE payload_hash = ?1)";
const SAME_ADDRESS: &str = "SELECT EXISTS (SELECT 1 FROM pages WHERE source_url = ?1)";

/// The public tool's arguments (`public_tools.SaveSource`). A field that this engine does not know gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Wire {
    title: String,
    source_kind: Option<String>,
    content: Option<String>,
    url: Option<String>,
    files: Option<Vec<super::filed::Handle>>,
    upload: Option<super::UploadFile>,
    domain: Option<String>,
    projects: Option<Vec<String>>,
    tags: Option<Vec<String>>,
    why: Option<String>,
    document_form: Option<String>,
    sensitivity: Option<Vec<String>>,
    options: Option<Map<String, Value>>,
    /// How long the reply is. The door makes the reply from the stored terminal.
    #[serde(rename = "detail")]
    _detail: Option<crate::save::wire::Detail>,
}

#[derive(Deserialize)]
pub(super) struct Stated {
    pub(super) originals: Originals,
}

/// What the vault's registries and settings say of a kept text.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Originals {
    /// Whether the registries can be read, need no approval that a save would have to bind, and a page is named by the
    /// words of its title.
    pub(super) is_sound: bool,
    /// The active kinds that a caller may choose.
    pub(super) kinds: BTreeMap<String, Kind>,
    /// The key of the kind that each other name stands for, of a kind that a caller may not choose too.
    pub(super) kind_names: BTreeMap<String, String>,
    /// The folder of each active domain, and whether the vault files a source by its kind alone.
    pub(super) domains: BTreeMap<String, String>,
    pub(super) is_flat: bool,
    /// What the answer names the registry of the domains by. None for one that Python refuses to read.
    pub(super) snapshot: Option<String>,
    pub(super) forms: BTreeSet<String>,
    pub(super) projects: BTreeSet<String>,
    /// What the index of the sources says of each folder that is described.
    pub(super) folder_texts: BTreeMap<String, String>,
    /// The folders whose pages have no chosen kind, and how the answer names what they are.
    pub(super) unchosen: BTreeSet<String>,
    pub(super) debt: String,
    pub(super) words: Words,
    /// What the answer says of the page's sensitivity, as JSON. None in a vault with an access policy.
    pub(super) sensitivity: Option<String>,
    /// The sentence of what comes next.
    pub(super) next_action: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Kind {
    pub(super) folder: String,
    /// What the index says of the folder where nothing else describes it.
    pub(super) text: String,
    pub(super) needs_url: bool,
    pub(super) has_classes: bool,
    /// The folders of domains that are there under another name than the registry's. None for a domain with several.
    pub(super) domain_folders: BTreeMap<String, Option<String>>,
}

/// One call that Python would save as it stands.
pub(super) struct Call {
    /// As written. Python spells the page's name from it, and shows it without the blanks at its ends.
    pub(super) title: String,
    pub(super) kind: String,
    pub(super) text: String,
    pub(super) url: Option<String>,
    pub(super) domain: Option<String>,
    pub(super) projects: Vec<String>,
    pub(super) tags: Vec<String>,
    pub(super) why: Option<String>,
    pub(super) form: Option<String>,
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    if filed::is_asked(request) {
        return filed::plan(request, store);
    }
    // Another caller has a folder of its own.
    require(request.principal.unrestricted, Governance)?;
    let inputs = request.inputs()?;
    request.agrees(inputs.hold(store)?, "a page that the state was read from changed since")?;
    let mut rules: Rules = request.stated("source")?;
    let Stated { mut originals } = request.stated("source")?;
    request.agrees(originals.is_sound, "the vault's registries or its file names are not as a save of a text needs them")?;
    let sensitivity = originals.sensitivity.as_deref().ok_or_else(|| back(Governance))?;
    let sensitivity = J::from_compact(sensitivity).ok_or_else(|| back(RegistrySkew))?;
    require(stored(store, &rules.manifest)?.is_some(), VaultLayout)?;
    let given = &request.given;
    let call = read(&request.args, &originals, &rules.secrets)?;
    originals.words.unicode = Some(inputs.versions.unicode);
    unknown(store, &call, &rules.log, &originals.words)?;

    let kind = originals.kinds.get(&call.kind).ok_or_else(|| back(ArgsUnported))?;
    let kind_folder = format!("{}/{}", rules.sources, kind.folder);
    let (folder, resolution) = match &call.domain {
        None => (kind_folder, None),
        Some(domain) => {
            let named = match kind.domain_folders.get(domain) {
                Some(held) => held.as_ref(),
                None => originals.domains.get(domain),
            };
            let named = named.ok_or_else(|| back(ArgsUnported))?;
            let snapshot = originals.snapshot.as_ref().ok_or_else(|| back(ArgsUnported))?;
            let (folder, destination) = match originals.is_flat {
                true => (kind_folder, format!("{SOURCES}/{}", kind.folder)),
                false => (format!("{kind_folder}/{named}"), named.clone()),
            };
            let resolution = J::obj([
                ("family", J::str("domain")),
                ("requested", J::str(domain)),
                ("canonical", J::str(domain)),
                ("destination", J::Str(destination)),
                ("match_kind", J::str("exact")),
                ("snapshot", J::str(snapshot)),
            ]);
            (folder, Some(resolution))
        }
    };
    let (words, warnings) = named(&call.title)?;
    let beside = beside(store, &folder)?;
    let first = format!("{}-{words}", given.day);
    let is_held = |stem: &str| {
        beside.contains(&casefold(&nfkc(&format!("{stem}.md")))) || inputs.loose_files.contains(&format!("{folder}/{stem}.md"))
    };
    let mut stem = first.clone();
    for number in 2.. {
        if !is_held(&stem) {
            break;
        }
        stem = format!("{first}-{number}");
    }
    let path = format!("{folder}/{stem}.md");
    let plain = (stem != first).then(|| named_page(&format!("{folder}/{first}.md"))).transpose()?;
    require(path.len() <= MAX_PATH && !path.contains(['#', '|']) && stored(store, &path)?.is_none(), PageUnported)?;

    let title = strip(&call.title);
    let id = dashed(given.ids().take()?)?;
    let second = DateTime { micros: 0, ..DateTime::at(given.at_ns) }.iso('T').replace("+00:00", "Z");
    let page = Original {
        id: (&rules.id_field, &id),
        title,
        kind: &call.kind,
        domain: call.domain.as_deref(),
        projects: &call.projects,
        captured: &second,
        form: call.form.as_deref(),
        url: call.url.as_deref(),
        tags: &call.tags,
        why: call.why.as_deref(),
        text: &call.text,
    };
    let body = page.page().ok_or_else(|| back(PageUnported))?;

    // The index pages say of this kind what they say of a recap's.
    rules.kind = call.kind.clone();
    rules.folder_name = kind.folder.clone();
    rules.folder_texts = originals.folder_texts;
    rules.folder_texts.entry(kind.folder.clone()).or_insert_with(|| kind.text.clone());
    let mut writes = vec![Write::Create { page: named_page(&path)?, plain, body }];
    let mut shared = activity(store, &inputs, &rules, &path, title, (&given.day, &second), true)?;
    call.told(&mut shared)?;
    writes.extend(shared);
    rotate(store, &inputs, &mut writes, &rules.log, None)?;

    let mut counts = listing::sources(store, &rules.sources, &rules.on_disk, &rules.scratch, &inputs.loose_files)?;
    *counts.entry(kind.folder.clone()).or_default() += 1;
    let reference = format!("{MEMORY}{id}");
    let warnings_count = warnings.len();
    let source = [
        Some(("path", J::str(&path))),
        Some(("ref", J::str(&reference))),
        Some(("warnings", J::Arr(warnings.into_iter().map(J::Str).collect()))),
        Some(("slug", J::str(&words))),
        debt(&counts, &originals.unchosen, &originals.debt)?.map(|debt| ("structure_suggestion", debt)),
        resolution.clone().map(|resolution| ("vocabulary_resolution", resolution)),
        Some(("sensitivity", sensitivity.clone())),
    ];
    let leaf = [
        Some(("source", J::obj(source.into_iter().flatten()))),
        Some(("text_only", J::Bool(true))),
        resolution.map(|resolution| ("vocabulary_resolution", resolution)),
        Some(("sensitivity", sensitivity)),
        Some(("semantic_compilation", guidance(&path))),
        Some(("cite_as", J::Arr(vec![J::str(&path)]))),
        Some(("next_action", J::str(&originals.next_action))),
    ];
    let leaf = J::obj(leaf.into_iter().flatten());
    let answer = committed(given, ("path", J::str(&path)), warnings_count, leaf, &[]);
    let logged = J::obj([("tool", J::str(LOGGED)), ("cited_sources", J::Arr(Vec::new()))]);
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
        // No `advice_skipped`: a source is no write for Python's reminder after a pause, and what the source is near to
        // the door says itself (`save_route._advise_text`).
        intents: vec![J::obj([("logged", logged)])],
        finish: Box::new(move |_| answer),
    })
}

pub(super) fn read(args: &Value, originals: &Originals, secrets: &Secrets) -> Result<Call, Refusal> {
    let wire = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?;
    let has_more = wire.files.is_some()
        || wire.upload.is_some()
        || wire.sensitivity.is_some()
        || wire.options.is_some_and(|options| !options.is_empty());
    let (Some(kind), Some(text)) = (wire.source_kind, wire.content) else { return Err(back(ArgsUnported)) };
    require(!has_more && !strip(&text).is_empty() && !may_be_a_table(&text), ArgsUnported)?;
    // As `source_taxonomy._resolve`: a name comes before a key. From here on only the key counts, as in Python.
    let kind = originals.kind_names.get(&kind).cloned().unwrap_or(kind);
    let is_said = |text: &String| !strip(text).is_empty();
    let mut projects: Vec<String> = Vec::new();
    for project in wire.projects.unwrap_or_default() {
        if !projects.contains(&project) {
            projects.push(project);
        }
    }
    let call = Call {
        title: wire.title,
        kind,
        text,
        url: wire.url.filter(|url| !url.is_empty()),
        domain: wire.domain,
        projects,
        tags: cleaned(&wire.tags.unwrap_or_default()),
        why: wire.why.filter(is_said),
        form: wire.document_form.filter(is_said),
    };
    let known = originals.kinds.get(&call.kind).ok_or_else(|| back(ArgsUnported))?;
    require(!known.has_classes && (!known.needs_url || call.url.is_some()), ArgsUnported)?;
    require(call.domain.as_ref().is_none_or(|domain| originals.domains.contains_key(domain)), ArgsUnported)?;
    require(call.form.as_ref().is_none_or(|form| originals.forms.contains(form)), ArgsUnported)?;
    let is_few = call.projects.len() <= MAX_PROJECTS;
    require(is_few && call.projects.iter().all(|project| originals.projects.contains(project)), ArgsUnported)?;
    // Each of these is one line of a page.
    let is_line = |text: &str| !text.contains(|c: char| c.is_control() || is_line_end(c));
    require(!strip(&call.title).is_empty() && is_line(&call.title), ArgsUnported)?;
    require(call.url.as_ref().is_none_or(|url| is_line(url) && strip(url) == url), ArgsUnported)?;
    // The log has the reason on one line, and Python makes one of line feeds alone.
    require(call.why.as_ref().is_none_or(|why| strip(why).split('\n').all(is_line)), ArgsUnported)?;
    let written = [&call.title, &call.text].into_iter().chain(&call.url).chain(&call.why).chain(&call.tags);
    for text in written {
        // Python resolves a link in a page's text, and reads an origin comment as attribution.
        require(!text.contains("[[") && !carriers::may_carry(text), ArgsUnported)?;
    }
    require(![Some(&call.text), call.why.as_ref()].into_iter().flatten().any(|text| may_hold_a_secret(text, secrets)), ArgsUnported)?;
    Ok(call)
}

/// Whether Python might tell the caller that the text is a table (`table_calls._text_table`). A text in quotes can have
/// a field of several lines.
fn may_be_a_table(text: &str) -> bool {
    let filled = || lines(text).into_iter().map(|line| line.body).filter(|line| !strip(line).is_empty());
    let is_quoted = || filled().any(|line| line.starts_with('"') || line.contains(",\""));
    strip(text).starts_with(['{', '[']) || filled().count() >= TABLE && (filled().all(|line| line.contains(',')) || is_quoted())
}

/// `add._clean_tags`.
fn cleaned(tags: &[String]) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for tag in tags {
        let tag = lower(strip(tag)).replace([' ', '_'], "-");
        if !tag.is_empty() && !out.contains(&tag) {
            out.push(tag);
        }
    }
    out
}

/// Refuses a text or an address that the vault has already, and a tag that it also has in another form: Python words
/// each of these answers. The rows say so only while they are made for every page.
fn unknown(store: &Connection, call: &Call, log: &str, words: &Words) -> Result<(), Refusal> {
    let holds = |sql: &str, value: &str| store.query_row(sql, [value], |row| row.get::<_, bool>(0));
    require(!holds(WAITING, log)?, DerivationBehind)?;
    require(!holds(SAME_TEXT, &hex_digest(strip(&call.text).as_bytes()))?, ArgsUnported)?;
    if let Some(url) = &call.url {
        // Python reads an address that this refuses in some way of its own.
        if let Some(plain) = canonical_url(url).map_err(|_| back(ArgsUnported))? {
            require(!holds(SAME_ADDRESS, &plain)?, ArgsUnported)?;
        }
    }
    if call.tags.is_empty() {
        return Ok(());
    }
    let keyed = call.tags.iter().map(|tag| Ok((tag, words.key(tag)?))).collect::<Result<Vec<_>, Refusal>>()?;
    let (related, _) = others(store, &keyed, words)?;
    require(related.is_empty(), ArgsUnported)
}

/// The words of the title in the page's name, and what Python tells the caller of them (`vault.resolve_filename_slug`).
pub(super) fn named(title: &str) -> Result<(String, Vec<String>), Refusal> {
    let words = |max| {
        let words = slug::of(title, max).ok_or_else(|| back(ArgsUnported))?;
        Ok::<_, Refusal>(if words.is_empty() { UNNAMED.to_owned() } else { words })
    };
    let (slug, whole) = (words(SLUG)?, words(usize::MAX)?);
    let mut warnings = Vec::new();
    if slug != whole {
        warnings.push(format!(
            "SLUG_TRUNCATED: slug truncated to '{slug}'; link to this note by that slug, not one re-derived from the \
             title. Shorten the title if the truncation drops meaning."
        ));
    }
    if !title.is_ascii() {
        warnings.push(
            "automatic filename slug used lossy, language-blind ASCII transliteration; the Unicode display title was \
             preserved. Pass an explicit ASCII `slug` to control the filename."
                .to_owned(),
        );
    }
    Ok((slug, warnings))
}

impl Call {
    /// Adds what the lines of a new page say of a kept text besides its title (`add._activity_summary`,
    /// `add._log_entry_body`).
    pub(super) fn told(&self, writes: &mut [Write]) -> Result<(), Refusal> {
        let tags = self.tags.iter().map(|tag| repr(tag)).collect::<Result<Vec<_>, _>>()?.join(", ");
        for write in writes {
            let Write::Shared { edits, .. } = write else { continue };
            for edit in edits {
                match edit {
                    SharedEdit::Recent { line, .. } if !tags.is_empty() => line.push_str(&format!("; tags: [{tags}]")),
                    SharedEdit::Log { text, .. } => {
                        if let Some(url) = &self.url {
                            text.push_str(&format!(" url: {url}."));
                        }
                        if !tags.is_empty() {
                            text.push_str(&format!(" tags: [{tags}]."));
                        }
                        if let Some(why) = &self.why {
                            text.push_str(&format!(" Why captured: {}", shortened(why)));
                        }
                    }
                    _ => {}
                }
            }
        }
        Ok(())
    }
}

/// The reason on one line of the log.
fn shortened(why: &str) -> String {
    let why = strip(why).replace('\n', " ");
    if why.chars().count() <= REASON {
        return why;
    }
    why.chars().take(REASON - 3).chain(['…']).collect()
}

/// `add._classification_suggestion`: how many sources have no chosen kind. None where all have one.
fn debt(counts: &BTreeMap<String, u64>, unchosen: &BTreeSet<String>, name: &str) -> Result<Option<J>, Refusal> {
    let mut folders = Vec::new();
    let mut pages = 0;
    for folder in unchosen {
        let mut held = counts.iter().filter(|(name, _)| casefold(name) == casefold(folder));
        let count = held.next().map_or(0, |(_, count)| *count);
        // Python counts one of two folders whose names differ in case alone.
        require(held.next().is_none(), PageUnported)?;
        if count > 0 {
            pages += count;
            folders.push(J::str(folder));
        }
    }
    Ok((!folders.is_empty()).then(|| {
        J::obj([
            ("kind", J::str(name)),
            ("strength", J::str("moderate")),
            ("reasons", J::Arr(vec![J::str("unclassified_sources_present")])),
            ("unclassified_sources", J::Int(pages as i64)),
            ("folders", J::Arr(folders)),
        ])
    }))
}

/// `source_coverage.compilation_routes` of a page that nobody has worked through yet.
pub(super) fn guidance(path: &str) -> J {
    let route = |tool: &str, args| J::obj([("tool", J::str(tool)), ("args", J::obj(args))]);
    let whole = Vec::from([("path", J::str(path)), ("include_raw", J::Bool(true))]);
    J::obj([
        ("state", J::str("unassessed")),
        ("full_source_reads", J::Arr(vec![route("read_memory", whole)])),
        ("preparation_route", route("compile_source", vec![("sources", J::Arr(vec![J::str(path)]))])),
    ])
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn originals() -> Originals {
        let kind = |has_classes, needs_url| {
            json!({"folder": "Leaflets", "text": "leaflets", "needs_url": needs_url, "has_classes": has_classes,
                   "domain_folders": {}})
        };
        let stated = json!({
            "is_sound": true, "is_flat": true, "snapshot": "00", "forms": ["leaf"],
            "kinds": {"leaflet": kind(false, false), "classed": kind(true, false), "addressed": kind(false, true)},
            "kind_names": {"flyer": "leaflet", "diagnosis": "classed", "retired": "gone"},
            "domains": {"tides": "Tides"}, "projects": ["pier"], "folder_texts": {}, "unchosen": ["Unsorted"],
            "debt": "debt", "words": {"glue": [], "singular": []}, "sensitivity": "{}", "next_action": "",
        });
        Originals::deserialize(stated).unwrap()
    }

    fn asked(fields: Value) -> Result<Call, Refusal> {
        let mut args = json!({"title": "Rope price", "source_kind": "leaflet", "content": "Two coins."});
        args.as_object_mut().unwrap().extend(fields.as_object().unwrap().clone());
        read(&args, &originals(), &Secrets::default())
    }

    /// Python answers each of these with words of its own, writes a registry too or keeps something else than the text.
    #[test]
    fn a_call_that_python_does_not_save_as_it_stands_goes_back() {
        for refused in [
            json!({"files": []}),
            json!({"upload": {"path": "/a"}}),
            json!({"options": {"custody_only": true}}),
            json!({"sensitivity": []}),
            json!({"content": null, "url": "https://a.invalid"}),
            json!({"content": "\u{1c} \n"}),
            json!({"title": "\u{85}"}),
            json!({"title": "Rope\nprice"}),
            json!({"source_kind": null}),
            json!({"source_kind": "Leaflet"}),
            json!({"source_kind": "classed"}),
            json!({"source_kind": "addressed"}),
            json!({"source_kind": "Flyer"}),
            json!({"source_kind": "diagnosis"}),
            json!({"source_kind": "retired"}),
            json!({"domain": ""}),
            json!({"domain": "Tides"}),
            json!({"document_form": "leaf "}),
            json!({"projects": ["pier", "quay"]}),
            json!({"url": " https://a.invalid"}),
            json!({"why": "one\r\ntwo"}),
            json!({"content": "see [[Rope store]]"}),
            json!({"tags": ["[[rope]]"]}),
            json!({"why": format!("key {}AB", "0123456789abcdef".repeat(2))}),
            json!({"unheard": 1}),
        ] {
            assert!(asked(refused.clone()).is_err(), "{refused}");
        }
    }

    #[test]
    fn a_value_that_says_nothing_counts_as_none() {
        let call = asked(json!({
            "options": {}, "url": "", "why": " \n", "document_form": " ", "projects": ["pier", "pier"],
            "tags": [" Ice_Cold rope\u{1f}", "ice-cold-rope", " "], "detail": "full",
        }));
        let call = call.unwrap();
        assert_eq!((call.url, call.why, call.form), (None, None, None));
        assert_eq!((call.projects, call.tags), (vec!["pier".to_owned()], vec!["ice-cold-rope".to_owned()]));
    }

    /// The page, its folder and the answer have the key alone, so the caller's word must not get further than here.
    #[test]
    fn another_name_of_a_kind_is_read_as_its_key() {
        assert_eq!(asked(json!({"source_kind": "flyer"})).unwrap().kind, "leaflet");
        assert_eq!(asked(json!({})).unwrap().kind, "leaflet");
    }

    /// Python's answer names a table in the text, and the engine never does.
    #[test]
    fn a_text_that_may_be_a_table_goes_back() {
        for table in ["\u{1f}{\"a\": 1}", " [1]", "a,b\n\n1,2\u{2028}3,4", "a,b\n1,\"two\nlines\"\n3,4", "a,b\n\"1\n2\",3\n4,5"] {
            assert!(may_be_a_table(table), "{table}");
        }
        for prose in ["a,b\n1,2\n", "Dear pier, hello\n\nthe rope is old\nyours, all", "a {b}"] {
            assert!(!may_be_a_table(prose), "{prose}");
        }
    }

    #[test]
    fn the_log_has_the_reason_on_one_short_line() {
        assert_eq!(shortened(" one\ntwo\n\nthree "), "one two  three");
        assert_eq!(shortened(&"é".repeat(280)), "é".repeat(280));
        assert_eq!(shortened(&"é".repeat(281)), format!("{}…", "é".repeat(277)));
    }

    #[test]
    fn the_caller_hears_of_a_name_that_says_less_than_the_title() {
        assert_eq!(named("Rope price").unwrap(), ("rope-price".to_owned(), Vec::new()));
        let (words, warnings) = named(&"Frayed é ropes ".repeat(9)).unwrap();
        assert!(words.len() <= SLUG && warnings.len() == 2 && warnings[0].contains(&format!("'{words}'")), "{warnings:?}");
        assert_eq!(named("?!").unwrap(), (UNNAMED.to_owned(), Vec::new()));
    }

    #[test]
    fn the_answer_counts_the_sources_without_a_kind() {
        let counts = |pages| BTreeMap::from([("Leaflets".to_owned(), 3), ("unsorted".to_owned(), pages)]);
        let unchosen = originals().unchosen;
        assert!(debt(&counts(0), &unchosen, "debt").unwrap().is_none());
        let found = crate::derive::pyjson::dumps(&debt(&counts(2), &unchosen, "debt").unwrap().unwrap(), crate::derive::pyjson::UNICODE);
        assert!(found.contains("\"unclassified_sources\": 2, \"folders\": [\"Unsorted\"]"), "{found}");
    }
}
