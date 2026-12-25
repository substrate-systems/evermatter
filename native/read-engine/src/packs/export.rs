//! `pack.export` of the vault's owner (`export.py`): a pack from the selected collections, skills and entries of
//! registries, checked text by text and written as one zip into the vault.
//!
//! It reads the manifest of each selected collection, the page of each selected skill and the stated entries, and no
//! row and no other page. Python words every refusal of a call, so such a call goes back. What the caller gets here is
//! the pack, or what it must first change or accept.

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::fs::{self, DirBuilder, File, OpenOptions};
use std::io::{self, ErrorKind, Read, Write as _};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{Map, Value};

use super::checks::{self, Finding, NameCheck, Roots, Text};
use super::format::{self, CAPABILITY_KEYS, COLLECTION, FORMAT_VERSION, MAX_PARTS, PACK_FILE, SKILL, VOCABULARY};
use super::record::is_slug;
use super::symbols::{split_target, uuid, Places, Schemes, METHOD};
use super::{archive, yaml_text};
use crate::derive::unicode::{casefold, require_assigned, strip, Version};
use crate::derive::value::{self, Loaded, V};
use crate::held::{path_of, Root};
use crate::json::J;
use crate::note::page::stored;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, DerivationBehind, Governance, PageUnported};
use crate::read::{plain_text, split_frontmatter};
use crate::save::plan::{Plan, Stage};
use crate::save::{terminal, Decision, Refusal, Request};

/// `format.MAX_PART_BYTES`.
const MAX_PART_BYTES: usize = 256 * 1024;

/// The public arguments of the grouped tool.
#[derive(Deserialize)]
struct Call {
    operation: String,
    arguments: Asked,
    /// How much of the answer the caller sees. The answer that is stored is the same.
    #[serde(default, rename = "detail")]
    _detail: Option<String>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// The arguments of the operation. `to`, a path of the machine, is among the others, which are Python's.
#[derive(Deserialize)]
struct Asked {
    pack: String,
    selection: Selection,
    #[serde(default)]
    accept: Option<Vec<String>>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Selection {
    version: String,
    title: String,
    description: String,
    #[serde(default)]
    collections: Option<Vec<Chosen>>,
    #[serde(default)]
    skills: Option<Vec<Chosen>>,
    #[serde(default)]
    vocabulary: Option<BTreeMap<String, Vec<String>>>,
    #[serde(default)]
    capabilities: Option<Vec<Map<String, Value>>>,
}

/// One selected page: its reference, and the id that its part gets.
#[derive(Deserialize)]
#[serde(untagged)]
enum Chosen {
    Plain(String),
    Named(Named),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Named {
    #[serde(rename = "ref")]
    reference: String,
    #[serde(default)]
    id: String,
}

impl Chosen {
    fn parts(&self) -> (&str, &str) {
        match self {
            Chosen::Plain(reference) => (reference, ""),
            Chosen::Named(named) => (&named.reference, &named.id),
        }
    }
}

/// What the door states with the call (`save_state_packs.export_state`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Stated {
    /// Whether no rule of access has to judge a page of the pack.
    is_open: bool,
    /// None where only Python can look for the names.
    facts: Option<Facts>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Facts {
    vault: PathBuf,
    /// Whether the caller sits at the machine, who needs no address to fetch the zip from.
    is_local: bool,
    unicode: Version,
    operation: String,
    roots: Roots,
    schemes: Schemes,
    /// The header keys of a page's own id, in the order in which they count.
    identity_keys: Vec<String>,
    system_keys: BTreeSet<String>,
    storage_key: String,
    status_key: String,
    /// The file name of a skill's page.
    skill: String,
    /// `semantic_profile` of the collections that a pack may carry.
    profile: String,
    /// The folders of captured text, in which no page is a skill.
    captured: Vec<String>,
    /// The folder of the exported zips.
    exports: String,
    format: format::Rules,
    not_covered: Vec<String>,
    /// Each selected collection, or none for one that the store does not own.
    collections: Vec<Option<Owned>>,
    /// The entries of each selected registry in the order of the call, or none for a selection that Python refuses.
    vocabulary: Option<Vec<Entries>>,
    relations: Relations,
    names: checks::Stated,
    /// Each page that the state was read from, with its hash then.
    rests_on: Vec<(String, Option<String>)>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Owned {
    id: String,
    manifest: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entries {
    registry: String,
    /// The entries by their keys, as JSON that keeps the order of its fields.
    entries: String,
}

/// The registry that the links of a collection take their relations from.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Relations {
    name: String,
    /// The relations that this vault added.
    vault_only: BTreeSet<String>,
}

/// `export._Part`: one selected part.
struct Part {
    id: String,
    kind: &'static str,
    title: String,
    /// The header of a page, or the entries of a registry.
    front: V,
    body: String,
    /// The page of a collection or a skill, and the id that the vault gave it.
    page: Option<String>,
    identity: Option<String>,
    registry: Option<String>,
    /// The fields of a collection that link by a relation, with it.
    links: Vec<(String, String)>,
    text: String,
}

impl Part {
    fn file(&self) -> String {
        match self.kind {
            COLLECTION => format!("collections/{}.md", self.id),
            SKILL => format!("skills/{}/SKILL.md", self.id),
            _ => format!("vocabulary/{}.yaml", self.id),
        }
    }
}

/// `operations.run` for the operation `export`.
pub fn export(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    let call: Call = serde_json::from_value(request.args.clone()).map_err(|_| back(ArgsUnported))?;
    let asked = call.arguments;
    require(call.operation == "pack.export", ArgsUnported)?;
    require(call.other.values().chain(asked.other.values()).all(Value::is_null), ArgsUnported)?;
    let stated: Stated = request.stated("export")?;
    require(stated.is_open, Governance)?;
    let facts = stated.facts.ok_or_else(|| back(PageUnported))?;
    require_assigned(facts.unicode, &request.args.to_string()).map_err(|_| back(ArgsUnported))?;
    for (page, sha256) in &facts.rests_on {
        // Another writer changed the page after the door read it.
        if stored(store, page)?.map(|page| page.base.sha256) != *sha256 {
            return Err(Refusal::Conflict);
        }
    }
    let root = Root::open(&facts.vault).map_err(|_| back(PageUnported))?;
    let mut parts = selected(&asked, &facts, store, &root)?;
    name_parts(&mut parts)?;
    let capabilities = capabilities(asked.selection.capabilities.as_deref().unwrap_or_default(), &parts)?;
    let mut findings = symbolise(&mut parts, &facts, store, &root)?;
    let manifest = manifest(&asked, &facts.roots.managed, &parts, capabilities)?;
    findings.extend(relations_outside(&parts, &facts.relations));
    let Facts { names, roots, .. } = facts;
    let facts = Kept { names: NameCheck::new(names, &texts(&parts, &manifest))?, roots, operation: facts.operation,
        not_covered: facts.not_covered, is_local: facts.is_local, exports: facts.exports, format: facts.format };
    findings.extend(checked(&parts, &manifest, &facts)?);
    decided(request, &asked, facts, root, &parts, &manifest, &findings)
}

/// What is left of the stated facts once the parts are read.
struct Kept {
    names: NameCheck,
    roots: Roots,
    operation: String,
    not_covered: Vec<String>,
    is_local: bool,
    exports: String,
    format: format::Rules,
}

/// The status of the export, and the write of one that nothing holds back.
fn decided(
    request: &Request, asked: &Asked, facts: Kept, root: Root, parts: &[Part], manifest: &V, findings: &[Finding],
) -> Result<Decision, Refusal> {
    let answer = |status: &str, outcome: String| {
        let shown = Shown::of(&facts, findings, parts);
        Ok(Decision::Answer(shown.result(status, outcome, Vec::new(), None)))
    };
    let plural = |count: usize| if count == 1 { "" } else { "s" };
    let refused = findings.iter().filter(|finding| finding.is_refused).count();
    if refused > 0 {
        return answer("refused", format!(
            "Nothing was written: {refused} finding{} cannot travel in a pack. Fix each one named in refused, then export \
             again.", plural(refused)));
    }
    let mut files = BTreeMap::from([(PACK_FILE.to_owned(), yaml_text::dump(manifest)?.into_bytes())]);
    files.extend(parts.iter().map(|part| (part.file(), part.text.clone().into_bytes())));
    let zip = archive::write(&files)?;
    // The reader of an import is the last check: the pack that would be written is one that it reads.
    let control = request.control();
    let read = archive::read(&zip, &|| control.stop_reason().map_or(Ok(()), Err))?;
    require(read == files, PageUnported)?;
    format::parse(&read, &facts.format, &control)?;
    let accepted: HashSet<&str> = asked.accept.iter().flatten().map(String::as_str).collect();
    let is_waiting = |finding: &&Finding| !finding.is_refused && !accepted.contains(finding.id().as_str());
    let waiting = findings.iter().filter(is_waiting).count();
    if waiting > 0 {
        return answer("needs_acceptance", format!(
            "Nothing was written yet: {waiting} item{} need the user's say. Show the user each item in listed, then export \
             again with accept set to the ids the user accepts.", plural(waiting)));
    }
    let (title, version) = (&asked.selection.title, &asked.selection.version);
    let place = Place::of(&root, &facts.exports, format!("{}-{version}.zip", asked.pack), &request.store.root)?;
    let path = format!("{}/{}", facts.exports, place.name);
    let sizes = files.iter().map(|(name, bytes)| (name.clone(), J::Int(bytes.len() as i64))).collect();
    let shown = Shown::of(&facts, findings, parts);
    let given = request.given.clone();
    let written = format!(
        "Exported {title} {version} to {path}. The name check misses the cases in not_covered, so check the pack before the \
         user shares it.");
    let fetched = if facts.is_local { String::new() } else {
        format!(" On a self-hosted vault, fetch it with GET /download?path={path} using the vault's own credential.")
    };
    let publish: Stage = Box::new(move |_, _| Ok(J::Bool(place.publish(&root, &zip, &settled)?)));
    Ok(Decision::Commit(Box::new(Plan {
        operation: facts.operation,
        writes: Vec::new(),
        reads: Vec::new(),
        relations: None,
        landings: Vec::new(),
        entities: String::new(),
        meta: Vec::new(),
        records: Some(publish),
        derived: None,
        // The zip stands beside the store.
        collection_free: true,
        intents: Vec::new(),
        finish: Box::new(move |committed| {
            let mut place = vec![("path", J::str(&path))];
            let (status, outcome) = if committed.records == J::Bool(true) {
                ("written", written)
            } else {
                place.push(("durability", J::str("unknown")));
                let outcome = format!("The new zip is readable at {path}. Its durability could not be verified.");
                ("publication_uncertain", outcome)
            };
            let leaf = shown.result(status, outcome + &fetched, place, Some(J::Obj(sizes)));
            terminal::committed(&given, ("path", J::str(&path)), 0, leaf, &[])
        }),
    })))
}

/// The parts of `export._result` that every status has.
struct Shown {
    operation: String,
    refused: J,
    listed: J,
    not_covered: J,
    parts: J,
}

impl Shown {
    fn of(facts: &Kept, findings: &[Finding], parts: &[Part]) -> Shown {
        let of = |is_refused: bool| {
            J::Arr(findings.iter().filter(|finding| finding.is_refused == is_refused).map(Finding::shown).collect())
        };
        let part = |part: &Part| {
            let from = part.page.as_ref().or(part.registry.as_ref()).map_or(J::Null, J::str);
            J::obj([("id", J::str(&part.id)), ("kind", J::str(part.kind)), ("from", from)])
        };
        Shown {
            operation: facts.operation.clone(),
            refused: of(true),
            listed: of(false),
            not_covered: J::Arr(facts.not_covered.iter().map(J::str).collect()),
            parts: J::Arr(parts.iter().map(part).collect()),
        }
    }

    /// `written` is where the zip stands, and `files` the size of each file in it.
    fn result(self, status: &str, outcome: String, written: Vec<(&str, J)>, files: Option<J>) -> J {
        let mut result = vec![
            ("operation", J::Str(self.operation)),
            ("outcome", J::Str(outcome)),
            ("status", J::str(status)),
            ("written", J::Bool(!written.is_empty())),
            ("refused", self.refused),
            ("listed", self.listed),
            ("not_covered", self.not_covered),
        ];
        result.extend(written);
        result.push(("parts", self.parts));
        result.extend(files.map(|files| ("diagnostics", J::obj([("files", files)]))));
        J::obj(result)
    }
}

/// The selected parts as the store and the state have them, in the order collections, skills, registries.
fn selected(asked: &Asked, facts: &Facts, store: &Connection, root: &Root) -> Result<Vec<Part>, Refusal> {
    let Selection { version, title, description, collections, skills, vocabulary, .. } = &asked.selection;
    require(is_slug(&asked.pack) && format::is_version(version), ArgsUnported)?;
    require([title, description].iter().all(|text| !strip(text).is_empty()), ArgsUnported)?;
    let (collections, skills) = (collections.as_deref().unwrap_or_default(), skills.as_deref().unwrap_or_default());
    let registries = facts.vocabulary.as_ref().ok_or_else(|| back(ArgsUnported))?;
    let named: BTreeSet<&String> = vocabulary.iter().flat_map(BTreeMap::keys).collect();
    require(named == registries.iter().map(|entries| &entries.registry).collect(), ArgsUnported)?;
    let count = collections.len() + skills.len() + registries.len();
    require((1..=MAX_PARTS).contains(&count), ArgsUnported)?;
    for (reference, id) in collections.iter().chain(skills).map(Chosen::parts) {
        require(!strip(reference).is_empty() && (id.is_empty() || is_slug(id)), ArgsUnported)?;
    }
    require(facts.collections.len() == collections.len(), ArgsUnported)?;
    let mut parts = Vec::with_capacity(count);
    for (chosen, owned) in collections.iter().zip(&facts.collections) {
        let owned = owned.as_ref().ok_or_else(|| back(PageUnported))?;
        parts.push(collection(owned, chosen.parts().1, facts, store)?);
    }
    let places = Places {
        store, root, schemes: &facts.schemes, managed: &facts.roots.managed, pages: BTreeMap::new(),
        identities: BTreeMap::new(),
    };
    for (reference, id) in skills.iter().map(Chosen::parts) {
        parts.push(skill(reference, id, facts, &places)?);
    }
    for Entries { registry, entries } in registries {
        require_assigned(facts.unicode, entries)?;
        let front = J::parse(entries, false).ok_or_else(|| back(PageUnported)).and_then(|entries| value_of(&entries))?;
        parts.push(Part {
            id: String::new(), kind: VOCABULARY, title: registry.clone(), front, body: String::new(), page: None,
            identity: None, registry: Some(registry.clone()), links: Vec::new(), text: String::new(),
        });
    }
    Ok(parts)
}

/// `export._collections` for a collection of the store.
fn collection(owned: &Owned, id: &str, facts: &Facts, store: &Connection) -> Result<Part, Refusal> {
    let row = "SELECT c.manifest_path, m.manifest_text FROM collections c JOIN collection_manifests m \
               ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version WHERE c.collection_id = ?";
    let row = store.query_row(row, [&owned.id], |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)));
    let (page, text) = row.optional()?.ok_or_else(|| back(PageUnported))?;
    if page != owned.manifest {
        return Err(Refusal::Conflict);
    }
    let (mut front, body) = document(&text, facts)?;
    let title = front.get("title").and_then(V::as_str).ok_or_else(|| back(PageUnported))?.to_owned();
    require(front.get("semantic_profile").and_then(V::as_str) == Some(&facts.profile), PageUnported)?;
    let fields = front.get("item_schema").and_then(|schema| schema.get("fields"));
    let links = pairs(fields).filter_map(|(name, spec)| Some((name.to_owned(), relation_of(spec)?.to_owned()))).collect();
    without_sql_views(&mut front);
    Ok(Part {
        id: id.to_owned(), kind: COLLECTION, title, front, body, page: Some(page), identity: Some(owned.id.clone()),
        registry: None, links, text: String::new(),
    })
}

/// The relation of a link field, or of an array of links (`structured_collections._link_spec`).
fn relation_of(spec: &V) -> Option<&str> {
    match spec.get("type")?.as_str()? {
        "link" => spec.get("relation")?.as_str(),
        "array" => relation_of(spec.get("items")?),
        _ => None,
    }
}

fn pairs(value: Option<&V>) -> impl Iterator<Item = (&str, &V)> {
    let entries = match value {
        Some(V::Map(entries)) => entries.as_slice(),
        _ => &[],
    };
    entries.iter().filter_map(|(key, value)| Some((key.as_str()?, value)))
}

/// `sql_views.without_sql_views`.
fn without_sql_views(front: &mut V) {
    let V::Map(entries) = front else { return };
    let Some(at) = entries.iter().position(|(key, _)| key.as_str() == Some("views")) else { return };
    let V::Map(views) = &mut entries[at].1 else { return };
    let held = views.len();
    views.retain(|(_, view)| !view.has("sql"));
    if views.is_empty() && held > 0 {
        entries.remove(at);
    }
}

/// `export._skills`: the page that a path, an address or an id names.
fn skill(reference: &str, id: &str, facts: &Facts, places: &Places) -> Result<Part, Refusal> {
    let named = split_target(reference).0;
    let wanted = facts.schemes.memory(&named)?;
    let page = match &wanted {
        Some(identity) => <[String; 1]>::try_from(places.owners(identity)?).ok().map(|[page]| page),
        None => places.exact(&named)?,
    };
    let page = page.ok_or_else(|| back(PageUnported))?;
    let (folder, file) = page.rsplit_once('/').unwrap_or(("", &page));
    let is_captured = facts.captured.iter().any(|captured| casefold(&page).starts_with(&casefold(captured)));
    require(file == facts.skill && !is_captured, PageUnported)?;
    // A folder that no pack takes a part from may be one that Python keeps to itself.
    format::managed_path(below(folder, &facts.roots.managed), &facts.format)?;
    let held = |of: &str| places.store.query_row(&format!("SELECT EXISTS({of})"), [&page], |row| row.get(0));
    if held("SELECT 1 FROM store_held WHERE path = ?")? {
        return Err(Refusal::PathHeld);
    }
    let waits: bool = held("SELECT 1 FROM store_derivation_queue WHERE path = ?")?;
    require(!waits, DerivationBehind)?;
    let text = stored(places.store, &page)?.ok_or_else(|| back(PageUnported))?.text;
    let (front, body) = document(&text, facts)?;
    let identity = match facts.identity_keys.iter().find_map(|key| front.get(key)) {
        Some(V::Str(identity)) => uuid(identity)?,
        Some(_) => return Err(back(PageUnported)),
        None => None,
    };
    require(wanted.is_none() || wanted == identity, PageUnported)?;
    let title = match front.get("name") {
        Some(name) if name.truthy() => name.text()?,
        _ => String::new(),
    };
    Ok(Part {
        id: id.to_owned(), kind: SKILL, title, front, body, page: Some(page), identity, registry: None, links: Vec::new(),
        text: String::new(),
    })
}

/// `symbols.below_managed_root`.
fn below<'p>(page: &'p str, managed: &str) -> &'p str {
    page.strip_prefix(managed).unwrap_or(page)
}

/// `export._Part.path`.
fn folder_of(page: &str, managed: &str) -> String {
    below(page, managed).rsplit_once('/').map_or(String::new(), |(folder, _)| folder.to_owned())
}

/// `yaml_text.frontmatter` for a page of the vault: its header and its body.
fn document(text: &str, facts: &Facts) -> Result<(V, String), Refusal> {
    require(text.len() <= MAX_PART_BYTES && plain_text(text), PageUnported)?;
    require_assigned(facts.unicode, text)?;
    let (header, body) = split_frontmatter(text).ok_or_else(|| back(PageUnported))?;
    let Loaded::Value { value: front @ V::Map(_), unique: true } = value::load(header)? else {
        return Err(back(PageUnported));
    };
    require(is_plain(&front), PageUnported)?;
    Ok((front, body.to_owned()))
}

/// Whether each key is text and each number finite.
fn is_plain(value: &V) -> bool {
    match value {
        V::Float(number) => number.is_finite(),
        V::Seq(items) => items.iter().all(is_plain),
        V::Map(entries) => entries.iter().all(|(key, value)| key.as_str().is_some() && is_plain(value)),
        _ => true,
    }
}

fn value_of(entry: &J) -> Result<V, Refusal> {
    Ok(match entry {
        J::Null => V::Null,
        J::Bool(value) => V::Bool(*value),
        J::Int(value) => V::Int(*value),
        J::Float(value) => V::Float(*value),
        J::Str(value) => V::str(value),
        J::Arr(items) => V::Seq(items.iter().map(value_of).collect::<Result<_, _>>()?),
        J::Obj(entries) => {
            let entry = |(key, value): &(String, J)| Ok((V::str(key), value_of(value)?));
            V::Map(entries.iter().map(entry).collect::<Result<_, Refusal>>()?)
        }
        J::Big(_) => return Err(back(PageUnported)),
    })
}

/// `export._name_parts`.
fn name_parts(parts: &mut [Part]) -> Result<(), Refusal> {
    let mut taken = HashSet::new();
    for part in parts.iter().filter(|part| !part.id.is_empty()) {
        require(taken.insert(part.id.clone()), ArgsUnported)?;
    }
    for part in parts.iter_mut().filter(|part| part.id.is_empty()) {
        let words = casefold(&part.title);
        let words: Vec<&str> = words.split(|c: char| !matches!(c, 'a'..='z' | '0'..='9')).filter(|word| !word.is_empty()).collect();
        let stem = if words.is_empty() { part.kind.to_owned() } else { words.join("-") };
        let mut numbered = (2..).map(|number| format!("{stem}-{number}"));
        part.id = stem.clone();
        while !taken.insert(part.id.clone()) {
            part.id = numbered.next().unwrap_or_default();
        }
    }
    Ok(())
}

/// `format.parse_capabilities` and `format.check_capability_skills`: each capability as `pack.yaml` holds it.
fn capabilities(asked: &[Map<String, Value>], parts: &[Part]) -> Result<Vec<V>, Refusal> {
    let mut ids = BTreeSet::new();
    let mut found = Vec::new();
    for item in asked {
        let text = |key: &str| item.get(key).and_then(Value::as_str).map(strip).filter(|text| !text.is_empty());
        let part = |id: &Value| {
            let id = id.as_str()?;
            parts.iter().any(|part| part.kind == SKILL && part.id == id).then(|| V::str(id))
        };
        let used_by = item.get("used_by").and_then(Value::as_array).and_then(|ids| ids.iter().map(part).collect());
        let capability = (|| {
            let known = item.len() == CAPABILITY_KEYS.len() && CAPABILITY_KEYS.iter().all(|key| item.contains_key(*key));
            let id = text("id").filter(|id| known && ids.insert(*id))?;
            Some(mapping([
                ("id", V::str(id)),
                ("description", V::str(text("description")?)),
                ("optional", V::Bool(item.get("optional")?.as_bool()?)),
                ("used_by", V::Seq(used_by?)),
                ("without_it", V::str(text("without_it")?)),
            ]))
        })();
        found.push(capability.ok_or_else(|| back(ArgsUnported))?);
    }
    Ok(found)
}

fn mapping<const N: usize>(entries: [(&str, V); N]) -> V {
    V::Map(entries.into_iter().map(|(key, value)| (V::str(key), value)).collect())
}

/// `export._symbolise`: each part's text, with symbols for the selected parts, and a finding for each name of another.
fn symbolise(parts: &mut [Part], facts: &Facts, store: &Connection, root: &Root) -> Result<Vec<Finding>, Refusal> {
    let page = |part: &Part| Some((part.page.clone()?, (part.id.clone(), part.identity.clone())));
    let identity = |part: &Part| Some((part.identity.clone()?, part.id.clone()));
    let places = Places {
        store, root, schemes: &facts.schemes, managed: &facts.roots.managed,
        pages: parts.iter().filter_map(page).collect(),
        identities: parts.iter().filter_map(identity).collect(),
    };
    let mut findings = Vec::new();
    for part in parts {
        if part.kind == VOCABULARY {
            part.text = yaml_text::dump(&mapping([("upsert", part.front.clone())]))?;
            continue;
        }
        let own = if part.kind == COLLECTION { &facts.storage_key } else { &facts.status_key };
        if let V::Map(entries) = &mut part.front {
            entries.retain(|(key, _)| key.as_str().is_some_and(|key| key != own && !facts.system_keys.contains(key)));
        }
        if part.kind == COLLECTION {
            findings.extend(places.manifest(&mut part.front)?.into_iter().map(|(place, found)| {
                let (kind, fix) = if place == METHOD {
                    ("method_outside", "Add the skill to the export, use its exact vault path, or remove capture.method from the manifest.")
                } else {
                    ("reference_outside", "Add the referenced collection to the export, or remove the reference from the field.")
                };
                Finding::refused(kind, &part.id, place, found, fix)
            }));
        }
        let mut outside = Vec::new();
        part.front = places.fields(std::mem::replace(&mut part.front, V::Null), "", &mut outside)?;
        let (body, links) = places.prose(&part.body)?;
        part.body = body;
        outside.extend(links.into_iter().map(|(line, page)| (format!("body line {line}"), page)));
        let fix = "Use an exact vault path to a selected part, include that part in the export, or remove the link.";
        let finding = |(place, page)| Finding::refused("link_outside", &part.id, place, page, fix);
        findings.extend(outside.into_iter().map(finding));
        let header = yaml_text::dump(&part.front)?;
        part.text = format!("---\n{}\n---\n\n{}", header.trim_end_matches('\n'), part.body);
    }
    Ok(findings)
}

/// `export._manifest`.
fn manifest(asked: &Asked, managed: &str, parts: &[Part], capabilities: Vec<V>) -> Result<V, Refusal> {
    let part = |part: &Part| {
        let last = match (&part.registry, &part.page) {
            (Some(registry), _) => ("registry", V::str(registry)),
            (None, Some(page)) => ("path", V::Str(folder_of(page, managed))),
            (None, None) => return Err(back(PageUnported)),
        };
        Ok(mapping([("id", V::str(&part.id)), ("kind", V::str(part.kind)), ("file", V::Str(part.file())), last]))
    };
    let Selection { version, title, description, .. } = &asked.selection;
    let mut manifest = vec![
        ("pack_format", V::Int(FORMAT_VERSION)),
        ("id", V::str(&asked.pack)),
        ("version", V::str(version)),
        ("title", V::str(title)),
        ("description", V::str(description)),
        ("parts", V::Seq(parts.iter().map(part).collect::<Result<_, _>>()?)),
    ];
    if !capabilities.is_empty() {
        manifest.push(("capabilities", V::Seq(capabilities)));
    }
    Ok(V::Map(manifest.into_iter().map(|(key, value)| (V::str(key), value)).collect()))
}

/// `export._vocabulary_findings`: a relation of this vault that a link field uses and the selection lacks.
fn relations_outside(parts: &[Part], relations: &Relations) -> Vec<Finding> {
    let carried: HashSet<&str> = parts
        .iter()
        .filter(|part| part.registry.as_ref() == Some(&relations.name))
        .flat_map(|part| pairs(Some(&part.front)).map(|(key, _)| key))
        .collect();
    let mut found = Vec::new();
    for part in parts {
        let lacking = |relation: &String| relations.vault_only.contains(relation) && !carried.contains(relation.as_str());
        for (field, relation) in part.links.iter().filter(|(_, relation)| lacking(relation)) {
            let name = &relations.name;
            let fix = format!("Add {relation} to the {name} vocabulary selection, or give the field a shipped relation.");
            let place = format!("item_schema.fields.{field}.relation");
            found.push(Finding::refused("vocabulary_outside", &part.id, place, relation.clone(), fix));
        }
    }
    found
}

/// Every text that the export writes, in the order in which it is checked.
fn texts(parts: &[Part], manifest: &V) -> Vec<Text> {
    let mut texts = Vec::new();
    checks::texts_of(PACK_FILE, manifest, "", &mut texts);
    for part in parts {
        checks::texts_of(&part.id, &part.front, "", &mut texts);
        if part.kind != VOCABULARY {
            texts.push(Text::body(&part.id, &part.body));
        }
    }
    texts
}

/// `export._checks`.
fn checked(parts: &[Part], manifest: &V, facts: &Kept) -> Result<Vec<Finding>, Refusal> {
    let mut found = Vec::new();
    for part in parts.iter().filter(|part| part.kind != VOCABULARY) {
        found.extend(checks::marks(&part.id, &part.front)?);
        if part.kind == COLLECTION {
            found.extend(checks::literals(&part.id, &part.front)?);
        }
    }
    found.extend(checks::check(&facts.roots, &texts(parts, manifest), &facts.names)?);
    found.extend(facts.names.unchecked());
    Ok(found)
}

/// Which file a name led to: its device, its number and when it was written.
type Identity = (u64, u64, i64, i64);

/// Where the zip goes.
struct Place {
    folder: String,
    name: String,
    /// The earlier zip of the same version, which the new one replaces.
    earlier: Option<Identity>,
    /// The engine's own folder outside the vault, for a zip that is not whole yet.
    private: PathBuf,
}

impl Place {
    fn of(root: &Root, folder: &str, name: String, state: &Path) -> Result<Place, Refusal> {
        let place = Place { folder: folder.to_owned(), name, earlier: None, private: state.join("save-core") };
        Ok(Place { earlier: place.held(root)?, ..place })
    }

    /// The file that has the name now. A name that differs from it only in its letters' case is Python's to judge.
    fn held(&self, root: &Root) -> Result<Option<Identity>, Refusal> {
        let entries = match root.list(&self.folder) {
            Ok(entries) => entries,
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
            Err(_) => return Err(back(PageUnported)),
        };
        let folded = casefold(&self.name);
        for entry in entries {
            let entry = entry.map_err(|_| back(PageUnported))?.file_name();
            let is_twin = entry.to_str().is_none_or(|entry| entry != self.name && casefold(entry) == folded);
            if is_twin {
                return Err(Refusal::CaseTwin);
            }
        }
        match root.look(&format!("{}/{}", self.folder, self.name)) {
            Ok(file) if file.is_file() && file.nlink() == 1 => {
                Ok(Some((file.dev(), file.ino(), file.mtime(), file.mtime_nsec())))
            }
            Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
            _ => Err(back(PageUnported)),
        }
    }

    /// Give the whole zip its name (`export._write`), and say whether it surely stays there. Before the name, a kill
    /// leaves the vault's files as they were: a new zip has no name until then, and one that replaces another waits
    /// outside the vault. `settle` is asked for the whole file before it has the name, and for the folder after.
    fn publish(&self, root: &Root, zip: &[u8], settle: &dyn Fn(&File) -> io::Result<()>) -> Result<bool, Refusal> {
        let failed = |_| back(PageUnported);
        if self.held(root)? != self.earlier {
            return Err(Refusal::Conflict);
        }
        let folder = self.made(root).map_err(failed)?;
        let target = format!("{}/{}", path_of(&folder), self.name);
        if self.earlier.is_some() {
            DirBuilder::new().recursive(true).mode(0o700).create(&self.private).map_err(failed)?;
            // One save commits at a time, so a file of this name is what a killed one left.
            let waiting = self.private.join("pack-export.zip");
            let staged = OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(&waiting);
            let whole = staged.and_then(|mut file| file.write_all(zip).and_then(|()| settle(&file)));
            // Another file system refuses the rename, and Python then writes the zip.
            if let Err(error) = whole.and_then(|()| fs::rename(&waiting, &target)) {
                let _ = fs::remove_file(&waiting);
                return Err(failed(error));
            }
        } else {
            let unnamed = OpenOptions::new().write(true).custom_flags(libc::O_TMPFILE).mode(0o600).open(path_of(&folder));
            let mut file = unnamed.map_err(failed)?;
            file.write_all(zip).and_then(|()| settle(&file)).map_err(failed)?;
            named(&file, &target).map_err(|_| Refusal::Conflict)?;
        }
        if settle(&folder).is_ok() {
            return Ok(true);
        }
        let mut found = Vec::new();
        let read = root.file(&format!("{}/{}", self.folder, self.name), libc::O_NONBLOCK);
        let is_whole = read.and_then(|mut file| file.read_to_end(&mut found)).is_ok() && found == zip;
        // Another writer has the name by now, so what this call wrote is gone.
        if is_whole { Ok(false) } else { Err(Refusal::Conflict) }
    }

    /// The open folder of the exports, which only the owner may enter where this makes it.
    fn made(&self, root: &Root) -> io::Result<File> {
        let mut at = String::new();
        let mut above = root.file(".", libc::O_DIRECTORY)?;
        for name in self.folder.split('/') {
            at = if at.is_empty() { name.to_owned() } else { format!("{at}/{name}") };
            above = match root.file(&at, libc::O_DIRECTORY) {
                Err(error) if error.kind() == ErrorKind::NotFound => {
                    DirBuilder::new().mode(0o700).create(format!("{}/{name}", path_of(&above)))?;
                    above.sync_all()?;
                    root.file(&at, libc::O_DIRECTORY)?
                }
                found => found?,
            };
        }
        Ok(above)
    }
}

#[cfg(not(test))]
fn settled(file: &File) -> io::Result<()> {
    file.sync_all()
}
#[cfg(test)]
use proof::settled;

/// Give an open file without a name this one, unless another file has it.
fn named(file: &File, target: &str) -> io::Result<()> {
    let from = std::ffi::CString::new(format!("/proc/self/fd/{}", file.as_raw_fd()))?;
    let to = std::ffi::CString::new(target)?;
    // SAFETY: both paths are strings that end with a zero and outlive the call.
    let linked =
        unsafe { libc::linkat(libc::AT_FDCWD, from.as_ptr(), libc::AT_FDCWD, to.as_ptr(), libc::AT_SYMLINK_FOLLOW) };
    if linked == 0 { Ok(()) } else { Err(io::Error::last_os_error()) }
}

/// The proof that `native/test_pack_export.py` runs on what Python itself answered.
#[cfg(test)]
mod proof {
    use std::sync::atomic::{AtomicUsize, Ordering};

    use rusqlite::params;
    use serde_json::json;

    use super::*;
    use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
    use crate::save::plan::{Committed, Turn};
    use crate::sha256::hex_digest;

    static SETTLED: AtomicUsize = AtomicUsize::new(0);

    /// Settle the file, or do at this call what the proof asks for: `<call>:die` or `<call>:fail`.
    pub fn settled(file: &File) -> io::Result<()> {
        let at = SETTLED.fetch_add(1, Ordering::SeqCst);
        let asked = std::env::var("EVERMATTER_EXPORT_FAULT").unwrap_or_default();
        if asked == format!("{at}:die") {
            // SAFETY: the process ends itself, with no cleanup, as a crash would.
            unsafe { libc::kill(libc::getpid(), libc::SIGKILL) };
        }
        if asked == format!("{at}:fail") { Err(io::Error::other("the fault of the proof")) } else { file.sync_all() }
    }

    /// The tables that an export reads, with the pages of the vault's files.
    fn opened(vault: &Value) -> Connection {
        let store = Connection::open_in_memory().expect("a store");
        store.execute_batch(
            "CREATE TABLE store_pages(path TEXT PRIMARY KEY, body BLOB, revision INTEGER, sha256 TEXT);
             CREATE TABLE store_held(path TEXT);
             CREATE TABLE store_derivation_queue(path TEXT, operation TEXT, claim TEXT, failed_code TEXT);
             CREATE TABLE identities(exomem_id TEXT, path TEXT, status TEXT);
             CREATE TABLE collections(collection_id TEXT, manifest_version INTEGER, manifest_path TEXT);
             CREATE TABLE collection_manifests(collection_id TEXT, manifest_version INTEGER, manifest_text TEXT)",
        ).expect("the tables");
        let text = |value: &Value| value.as_str().expect("a text").to_owned();
        let root = PathBuf::from(text(&vault["root"]));
        for page in vault["pages"].as_array().expect("the pages").iter().map(text) {
            let body = fs::read(root.join(&page)).expect("a page");
            store.execute("INSERT INTO store_pages VALUES (?, ?, 1, ?)", params![page, body, hex_digest(&body)]).expect("a row");
        }
        for owned in vault["identities"].as_array().expect("the identities") {
            store.execute("INSERT INTO identities VALUES (?, ?, 'valid')", [text(&owned[0]), text(&owned[1])]).expect("a row");
        }
        for owned in vault["collections"].as_array().expect("the collections") {
            let (id, page) = (text(&owned[0]), text(&owned[1]));
            let manifest = fs::read_to_string(root.join(&page)).expect("a manifest");
            store.execute("INSERT INTO collections VALUES (?, 1, ?)", [&id, &page]).expect("a row");
            store.execute("INSERT INTO collection_manifests VALUES (?, 1, ?)", [&id, &manifest]).expect("a row");
        }
        for sql in vault["then"].as_array().into_iter().flatten().map(text) {
            store.execute_batch(&sql).expect("a change of the store");
        }
        store
    }

    fn answered(call: &Value, store: &Connection, private: &str) -> Result<J, Refusal> {
        let request: Request = serde_json::from_value(json!({
            "id": "s1", "token": "0188c4a0b0007abc8def012345678901", "command": "manage_packs", "args": call["args"],
            "digests": {"due_state": null, "governance": "g", "access": null, "registry": null},
            "budget_ms": 60_000, "state": {"export": call["state"]}, "given": {
                "at_ns": 1_772_787_600_000_000_000_i64, "day": "2026-03-06", "release": "0", "audience": "o", "surface": "mcp",
                "request_id": "r", "receipt_id": null, "idempotency_key": null, "ids": [], "turn_ns": null},
            "principal": {"kind": "owner", "is_owner": true, "hash": "owner", "unrestricted": true},
            "store": {"root": private, "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {}},
        }))
        .expect("the call gives a request");
        match export(&request, store)? {
            Decision::Answer(answer) => Ok(answer),
            Decision::Commit(plan) => {
                if let Some(page) = call["taken"].as_str() {
                    fs::write(page, "Another writer's file.").expect("another writer's file");
                }
                let records = plan.records.expect("the write")(store, &Turn { revision: 2, at_ns: 0 })?;
                let terminal = (plan.finish)(&Committed { revision: 2, records });
                let J::Obj(fields) = terminal else { panic!("a terminal is an object") };
                Ok(fields.into_iter().find(|(name, _)| name == "leaf_result").expect("the answer").1)
            }
        }
    }

    #[test]
    #[ignore = "native/test_pack_export.py gives the calls and runs it"]
    fn answer_the_exports() {
        let folder = PathBuf::from(std::env::var_os("EVERMATTER_EXPORT_CALLS").expect("the folder of the calls"));
        let asked = fs::read(folder.join("calls.json")).expect("the calls");
        let asked: Value = serde_json::from_slice(&asked).expect("the calls are JSON");
        let store = opened(&asked["vault"]);
        let private = asked["private"].as_str().expect("the private folder");
        let one = |call: &Value| {
            answered(call, &store, private).unwrap_or_else(|refusal| J::obj([("back", J::str(refusal.as_str()))]))
        };
        let made = J::Arr(asked["calls"].as_array().expect("a list of calls").iter().map(one).collect());
        fs::write(folder.join("made.json"), dumps(&made, UNICODE_COMPACT)).expect("the answers are written");
    }
}
